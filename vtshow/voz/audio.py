"""Audio mono de 16 bits: lo único que la capa de voz se pasa de una pieza a otra.

El WAV se escribe y se lee a mano (sin `wave`): un WAV cortado tiene que ser un
error, nunca «un audio un poco más corto», porque a la voz no se le corta ninguna frase.
"""
from __future__ import annotations

import shutil
import struct
import subprocess
from dataclasses import dataclass, field, replace

import numpy as np

FRECUENCIA = 22_050          # la de la voz local y la del sistema que hoy transmite
FRECUENCIA_ELEVENLABS = 44_100   # la del formato aprobado de ElevenLabs, `mp3_44100_128` (#22)
_TAMANOS_DE_TUBERIA = {0, 0x7FFFFFFF, 0xFFFFFFFF}   # un WAV escrito a una tubería no sabe su largo


def hay_ffmpeg() -> bool:
    """True si `ffmpeg` está en el PATH: sin él no se puede decodificar el MP3 de ElevenLabs."""
    return shutil.which("ffmpeg") is not None


class AudioInvalido(ValueError):
    """El WAV está cortado o no es el formato que la voz entiende (mono, 16 bits)."""


@dataclass(frozen=True, eq=False)
class Audio:
    muestras: np.ndarray            # int16, mono
    frecuencia: int = FRECUENCIA
    # El MP3 tal como lo entregó el proveedor, solo cuando este audio ES esa decodificación y nada más (`desde_mp3`): la
    # caché guarda esos bytes, que pesan ~5 veces menos que el PCM (#128). Cualquier audio que se calcule a partir de él
    # (un filtro, una ganancia) sale sin MP3: no es lo que el proveedor mandó y se guarda como WAV.
    mp3: bytes | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.muestras.dtype != np.int16 or self.muestras.ndim != 1:
            raise AudioInvalido("el audio es mono de 16 bits")

    @property
    def duracion_ms(self) -> int:
        return round(len(self.muestras) * 1000 / self.frecuencia)

    @property
    def pico(self) -> int:
        return int(np.abs(self.muestras.astype(np.int32)).max()) if len(self.muestras) else 0

    @classmethod
    def desde_pcm(cls, datos: bytes, frecuencia: int = FRECUENCIA) -> "Audio":
        if len(datos) % 2:
            raise AudioInvalido("PCM de 16 bits con un byte de más: llegó cortado")
        return cls(np.frombuffer(datos, dtype="<i2").astype(np.int16), frecuencia)

    @classmethod
    def desde_mp3(cls, datos: bytes, frecuencia: int = FRECUENCIA_ELEVENLABS) -> "Audio":
        """El MP3 del proveedor, decodificado a PCM con ffmpeg: mono, 16 bits, a su frecuencia.

        El MP3 no se puede leer a mano como el PCM: sin ffmpeg no hay audio, y un MP3 cortado
        decodifica más corto de lo que dura la frase (eso lo frena la comprobación de duración
        del proveedor, no esta función). El relleno del codificador agrega ~25 ms de silencio
        al inicio y ~20 ms al final (un tono de 1000 ms sale con ~1045 ms en total); no se
        recorta nada.
        """
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise AudioInvalido("falta ffmpeg: no hay ffmpeg para decodificar el MP3 del proveedor")
        try:
            r = subprocess.run([ffmpeg, "-v", "error", "-f", "mp3", "-i", "pipe:0", "-ac", "1",
                                "-ar", str(frecuencia), "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"],
                               input=datos, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            raise AudioInvalido(f"falta o falló ffmpeg al decodificar el MP3 del proveedor ({type(e).__name__})") from e
        if r.returncode != 0 or not r.stdout:
            raise AudioInvalido("ffmpeg no pudo decodificar el MP3 del proveedor: "
                                + r.stderr.decode(errors="replace")[:120])
        return replace(cls.desde_wav(r.stdout), mp3=bytes(datos))

    @classmethod
    def desde_float(cls, x: np.ndarray, frecuencia: int = FRECUENCIA) -> "Audio":
        """De decimales (-1 a 1) a 16 bits. Lo que pase del rango se recorta, nunca da la vuelta."""
        return cls(np.clip(np.rint(x * 32768.0), -32768, 32767).astype(np.int16), frecuencia)

    def a_float(self) -> np.ndarray:
        return self.muestras.astype(np.float32) / 32768.0

    def a_wav(self) -> bytes:
        datos = self.muestras.astype("<i2").tobytes()
        cabecera = (b"RIFF" + struct.pack("<I", 36 + len(datos)) + b"WAVEfmt "
                    + struct.pack("<IHHIIHH", 16, 1, 1, self.frecuencia, self.frecuencia * 2, 2, 16)
                    + b"data" + struct.pack("<I", len(datos)))
        return cabecera + datos

    @classmethod
    def desde_wav(cls, datos: bytes) -> "Audio":
        if len(datos) < 12 or datos[:4] != b"RIFF" or datos[8:12] != b"WAVE":
            raise AudioInvalido("no es un WAV")
        formato = None
        pos = 12
        while pos + 8 <= len(datos):
            id_, tam = datos[pos:pos + 4], struct.unpack_from("<I", datos, pos + 4)[0]
            cuerpo = pos + 8
            if id_ == b"fmt " and cuerpo + 16 <= len(datos):
                formato = struct.unpack_from("<HHIIHH", datos, cuerpo)
            elif id_ == b"data":
                if formato is None:
                    raise AudioInvalido("el WAV trae los datos antes que su formato")
                codigo, canales, frecuencia, _, _, bits = formato
                if (codigo, canales, bits) != (1, 1, 16):
                    raise AudioInvalido(f"se esperaba mono de 16 bits, llegó formato {codigo}, {canales} canales, {bits} bits")
                if tam in _TAMANOS_DE_TUBERIA:
                    fin = len(datos)
                elif cuerpo + tam > len(datos):
                    raise AudioInvalido("WAV cortado: faltan datos")
                else:
                    fin = cuerpo + tam
                return cls.desde_pcm(datos[cuerpo:fin], frecuencia)
            pos = cuerpo + tam + (tam & 1)
        raise AudioInvalido("el WAV no tiene datos")


def silencio(ms: int, frecuencia: int = FRECUENCIA) -> Audio:
    return Audio(np.zeros(round(ms * frecuencia / 1000), dtype=np.int16), frecuencia)
