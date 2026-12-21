"""Caché de audio en disco: lo que ya se dijo no se vuelve a pagar ni a esperar.

Dos tipos: `limpio` (la voz tal como la entregó el proveedor, lo único que cuesta créditos) y
`fx` (esa voz ya con su filtro). Cada audio son dos archivos: el `.wav` y su `.json` con el SHA-256
y el largo; el `.json` se escribe al final y es lo que lo da por bueno.

La caché **nunca sirve un audio cortado**: lo que se escribe, se escribe entero o no se escribe
(archivo temporal y renombrado), y lo que se lee se revisa contra su SHA-256 y su largo. Si el disco
dejó algo a medias o alguien lo tocó, se borra y se pide de nuevo.

No guarda el texto, solo su cuenta de letras: en la caché hay nombres de fans dichos al aire.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

from .audio import Audio, AudioInvalido

TIPOS = ("limpio", "fx")


def clave(**partes) -> str:
    """SHA-256 de las partes, en orden y con formato fijo: dos peticiones iguales dan la misma clave."""
    return hashlib.sha256(json.dumps(partes, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class CacheVoz:
    def __init__(self, carpeta: Path | str):
        self.carpeta = Path(carpeta)
        self.corruptos = 0
        # Los bytes de los .wav, para saber si la caché pasó su tope sin recorrer el disco en cada línea: se calcula
        # una vez (la primera que se pide) y desde ahí lo que se guarda lo suma y `podar` lo vuelve a medir.
        self._bytes: int | None = None
        self._candado_bytes = threading.Lock()

    def _ruta(self, tipo: str, k: str) -> Path:
        if tipo not in TIPOS:
            raise ValueError(f"tipo de caché desconocido: {tipo}")
        return self.carpeta / tipo / k[:2] / f"{k}.wav"

    def leer(self, tipo: str, k: str) -> Audio | None:
        ruta = self._ruta(tipo, k)
        meta_ruta = ruta.with_suffix(".json")
        if not meta_ruta.is_file():
            if ruta.is_file():
                self._borrar(ruta)          # un wav sin su .json: se cayó a media escritura
            return None
        try:
            meta = json.loads(meta_ruta.read_text(encoding="utf-8"))
            datos = ruta.read_bytes()
            if hashlib.sha256(datos).hexdigest() != meta["sha256"] or len(datos) != meta["bytes"]:
                raise AudioInvalido("el archivo no es el que se guardó")
            audio = Audio.desde_wav(datos)
            if len(audio.muestras) != meta["muestras"]:
                raise AudioInvalido("faltan muestras")
        except (OSError, ValueError, KeyError, AudioInvalido):
            self.corruptos += 1
            self._borrar(ruta)
            with self._candado_bytes:
                self._bytes = None              # lo que pesaba ya no cuadra: se vuelve a medir
            return None
        try:
            os.utime(ruta)                  # lo usado hace poco no se poda
        except OSError:
            pass
        return audio

    def guardar(self, tipo: str, k: str, audio: Audio, **meta) -> Path:
        ruta = self._ruta(tipo, k)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        datos = audio.a_wav()
        info = {"sha256": hashlib.sha256(datos).hexdigest(), "bytes": len(datos), "muestras": len(audio.muestras),
                "frecuencia": audio.frecuencia, "duracion_ms": audio.duracion_ms, **meta}
        antes = ruta.stat().st_size if ruta.is_file() else 0
        self._escribir(ruta, datos)
        self._escribir(ruta.with_suffix(".json"), json.dumps(info, ensure_ascii=False).encode())
        with self._candado_bytes:
            if self._bytes is not None:
                self._bytes += len(datos) - antes
        return ruta

    @staticmethod
    def _escribir(ruta: Path, datos: bytes) -> None:
        temporal = ruta.with_name(f".{ruta.name}.{secrets.token_hex(4)}.tmp")
        try:
            with temporal.open("wb") as f:
                f.write(datos)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporal, ruta)
        finally:
            temporal.unlink(missing_ok=True)

    @staticmethod
    def _borrar(ruta: Path) -> None:
        # Primero el .json, que es lo que da por bueno al audio: quien lea a la vez no encuentra un .json sin su .wav
        # (eso se contaría como un audio corrupto) sino un audio que no está, y lo pide de nuevo.
        ruta.with_suffix(".json").unlink(missing_ok=True)
        ruta.unlink(missing_ok=True)

    def ruta(self, tipo: str, k: str) -> Path:
        return self._ruta(tipo, k)

    def estadisticas(self) -> dict:
        archivos = [a for a in self.carpeta.rglob("*.wav")] if self.carpeta.is_dir() else []
        total = sum(a.stat().st_size for a in archivos)
        with self._candado_bytes:
            self._bytes = total
        return {"audios": len(archivos), "bytes": total, "corruptos": self.corruptos}

    def bytes_totales(self) -> int:
        """Lo que pesan los .wav de la caché. Recorre el disco solo la primera vez."""
        with self._candado_bytes:
            if self._bytes is not None:
                return self._bytes
        return self.estadisticas()["bytes"]

    def podar(self, max_bytes: int, *, proteger_s: float = 0.0, ahora_s: float | None = None) -> int:
        """Borra lo menos usado hasta que la caché quepa en `max_bytes`. Los `fx` se rehacen gratis; los `limpio` cuestan.

        Un audio que se guardó o se usó hace menos de `proteger_s` segundos no se toca (`leer` y `guardar` renuevan su
        fecha): es el que el Cerebro acaba de precalentar y el Conductor está por decir. Si lo protegido solo ya pasa
        del tope, la caché se queda más grande que el tope hasta que esos audios envejezcan."""
        if not self.carpeta.is_dir():
            return 0
        ahora = time.time() if ahora_s is None else ahora_s
        archivos = []
        for a in self.carpeta.rglob("*.wav"):
            try:
                estado = a.stat()
            except OSError:                      # lo borró otro hilo mientras se recorría
                continue
            archivos.append((a, estado.st_size, estado.st_mtime))
        total = sum(tam for _, tam, _ in archivos)
        archivos.sort(key=lambda t: (t[0].parent.parent.name == "limpio", t[2]))
        borrados = 0
        for a, tam, modificado in archivos:
            if total <= max_bytes:
                break
            if proteger_s and ahora - modificado < proteger_s:
                continue
            total -= tam
            self._borrar(a)
            borrados += 1
        with self._candado_bytes:
            self._bytes = total
        return borrados
