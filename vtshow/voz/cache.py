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
        self._escribir(ruta, datos)
        self._escribir(ruta.with_suffix(".json"), json.dumps(info, ensure_ascii=False).encode())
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
        ruta.unlink(missing_ok=True)
        ruta.with_suffix(".json").unlink(missing_ok=True)

    def ruta(self, tipo: str, k: str) -> Path:
        return self._ruta(tipo, k)

    def estadisticas(self) -> dict:
        archivos = [a for a in self.carpeta.rglob("*.wav")] if self.carpeta.is_dir() else []
        return {"audios": len(archivos), "bytes": sum(a.stat().st_size for a in archivos), "corruptos": self.corruptos}

    def podar(self, max_bytes: int) -> int:
        """Borra lo menos usado hasta que la caché quepa en `max_bytes`. Los `fx` se rehacen gratis; los `limpio` cuestan."""
        if not self.carpeta.is_dir():
            return 0
        archivos = sorted(self.carpeta.rglob("*.wav"), key=lambda a: (a.parent.parent.name == "limpio", a.stat().st_mtime))
        total = sum(a.stat().st_size for a in archivos)
        borrados = 0
        for a in archivos:
            if total <= max_bytes:
                break
            total -= a.stat().st_size
            self._borrar(a)
            borrados += 1
        return borrados
