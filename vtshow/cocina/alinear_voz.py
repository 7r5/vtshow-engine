"""Cuándo suena cada línea de la letra en la voz ORIGINAL de la canción (#60): llama a `alinear_trabajador.py` con el
Python que tenga stable-ts y regresa las palabras con sus tiempos. La letra viaja por stdin y no se guarda ni se
registra."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

from .pc import ultimo_json
from .sinventana import sin_ventana

PRIORIDAD_BAJA = 0x00004000      # BELOW_NORMAL_PRIORITY_CLASS de Windows: que no estorbe a lo que se transmite
TRABAJADOR = Path(__file__).with_name("alinear_trabajador.py")


class AlineacionFallida(Exception):
    """No se pudo alinear (falta la voz, el programa falló o contestó algo raro); la canción se entrega igual."""


@dataclass(frozen=True)
class Palabra:
    inicio_s: float
    fin_s: float
    largo: int          # letras de la palabra, con el espacio de delante: sirve para saber dónde cae en su línea


@dataclass(frozen=True)
class Alineador:
    python: str
    modelo: str = "small"
    idioma: str = "es"
    espera_s: float = 600.0

    def _pedir(self, pedido: dict, espera: str) -> dict:
        try:
            r = subprocess.run([self.python, str(TRABAJADOR)], input=json.dumps(pedido).encode("utf-8"), capture_output=True,
                               timeout=self.espera_s, env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                               **sin_ventana(PRIORIDAD_BAJA))
        except (OSError, subprocess.SubprocessError) as e:
            raise AlineacionFallida(f"no pude correr el alineador ({type(e).__name__})") from None
        res = ultimo_json(r.stdout.decode("utf-8", "replace"))
        if espera not in res:
            raise AlineacionFallida(f"el alineador falló ({str(res.get('error') or f'salida {r.returncode}')[:60]})")
        return res

    def probar(self) -> None:
        """Que ese Python importe las bibliotecas y LEA un audio (un segundo de silencio), sin bajar el modelo."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ruta = Path(tmp) / "silencio.wav"
            with wave.open(str(ruta), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(44100)
                w.writeframes(bytes(4 * 44100))
            self._pedir({"probar": str(ruta)}, "muestras")

    def __call__(self, audio: Path, lineas: list[str]) -> list[list[Palabra]]:
        if not Path(audio).is_file():
            raise AlineacionFallida("no está la voz original separada")
        res = self._pedir({"audio": str(audio), "lineas": lineas, "modelo": self.modelo, "idioma": self.idioma}, "lineas")
        try:
            puestas = [[Palabra(float(i), float(f), int(n)) for i, f, n in palabras] for palabras in res["lineas"]]
        except (TypeError, ValueError):
            raise AlineacionFallida("el alineador contestó algo que no se entiende") from None
        if len(puestas) != len(lineas):
            raise AlineacionFallida(f"el alineador contestó {len(puestas)} líneas de {len(lineas)}")
        return puestas
