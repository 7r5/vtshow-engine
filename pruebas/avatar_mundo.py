"""Lo que comparten las pruebas del avatar web: el arte falso en su lugar, audio con señal conocida, el
servidor vivo en un hilo y el navegador. (Los ayudantes de verdad: nada de esto es del motor.)"""
from __future__ import annotations

import hashlib
import math
import os
import shutil
import socket
import struct
import threading
import time
import wave
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn
import yaml

import modelo_falso
from vtshow.cli import main
from vtshow.personajes import cargar

RAIZ = Path(__file__).resolve().parents[1]


@dataclass
class ArteFalso:
    personajes: Path
    datos: Path
    estados: list[str]

    @property
    def paquete(self):
        return cargar(self.personajes / "pixela")


def preparar_arte(base: Path) -> ArteFalso:
    """Un .pngRemix falso con los 40 estados de avatar.yaml, extraído con la misma línea de comandos del show."""
    personajes = base / "personajes"
    shutil.copytree(RAIZ / "personajes", personajes)
    estados = yaml.safe_load((personajes / "pixela" / "avatar.yaml").read_text(encoding="utf-8"))["estados"]
    modelo = modelo_falso.archivo(base / "Modelo-falso.pngRemix", modelo_falso.proyecto(estados))
    datos = base / "datos"
    assert main(["--datos", str(datos), "--personajes", str(personajes), "arte", "extraer", str(modelo),
                 "--personaje", "pixela"]) == 0
    return ArteFalso(personajes, datos, estados)


# ── audio con señal conocida ──────────────────────────────────────

def escribir_wav(ruta: Path, duracion_s: float, tramos: list[tuple[float, float, float]], *, tasa: int = 8000,
                 canales: int = 1, frecuencia: float = 220.0) -> str:
    """Un WAV de 16 bits con un seno de `frecuencia` en cada tramo (inicio_s, fin_s, amplitud) y silencio fuera. SHA-256."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    n = round(duracion_s * tasa)
    muestras = bytearray()
    for i in range(n):
        t = i / tasa
        a = next((amp for ini, fin, amp in tramos if ini <= t < fin), 0.0)
        v = int(32767 * a * math.sin(2 * math.pi * frecuencia * t))
        muestras += struct.pack("<h", v) * canales
    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(canales)
        w.setsampwidth(2)
        w.setframerate(tasa)
        w.writeframes(bytes(muestras))
    return hashlib.sha256(ruta.read_bytes()).hexdigest()


def envolvente_de(rafagas: list[tuple[float, float, int]], duracion_s: float, *, paso_ms: int = 20) -> dict:
    """La envolvente de la boca como la entrega la cocina (vtshow/nucleo/boca.py): un byte por paso, 0 = cerrada,
    255 = la voz más fuerte. Cada ráfaga es (inicio_s, fin_s, nivel 0–255)."""
    import base64
    n = round(duracion_s * 1000 / paso_ms)
    niveles = bytes(next((nivel for ini, fin, nivel in rafagas if ini * 1000 <= i * paso_ms < fin * 1000), 0) for i in range(n))
    return {"paso_ms": paso_ms, "niveles": base64.b64encode(niveles).decode("ascii")}


# ── servidor y navegador ──────────────────────────────────────────

def puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def servidor_vivo(app):
    puerto = puerto_libre()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=puerto, log_level="warning"))
    hilo = threading.Thread(target=server.run, daemon=True)
    hilo.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("el servidor del avatar no arrancó")
    try:
        yield f"http://127.0.0.1:{puerto}"
    finally:
        server.should_exit = True
        hilo.join(10)


def exigir_navegador() -> bool:
    """En CI el navegador es obligatorio: sin él, las pruebas fallan en vez de saltarse en silencio."""
    return os.environ.get("VTSHOW_EXIGIR_NAVEGADOR") == "1"


@contextmanager
def playwright_iniciado():
    """Playwright arranca una vez por proceso (el modo síncrono no admite dos a la vez)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if exigir_navegador():
            raise
        pytest.skip("falta playwright (pip install playwright && playwright install chromium)")
    pw = sync_playwright().start()
    try:
        yield pw
    finally:
        pw.stop()


def lanzar(pw, *, autoplay: bool = True):
    args = ["--no-sandbox", "--disable-dev-shm-usage"]
    if autoplay:
        args.append("--autoplay-policy=no-user-gesture-required")
    try:
        return pw.chromium.launch(executable_path=os.environ.get("VTSHOW_CHROMIUM") or None, args=args)
    except Exception as e:  # noqa: BLE001
        if exigir_navegador():
            raise
        pytest.skip(f"no hay un Chromium para las pruebas: {str(e)[:120]}")


@contextmanager
def navegador(*, autoplay: bool = True):
    with playwright_iniciado() as pw:
        b = lanzar(pw, autoplay=autoplay)
        try:
            yield b
        finally:
            b.close()
