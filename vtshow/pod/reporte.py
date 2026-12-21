"""El reporte del pod al Núcleo: lo que el preflight del Programador revisa antes de abrir un turno (#28).

El Conductor corre dentro del pod, junto a la página, FFmpeg y MediaMTX: cada ~30 s arma este
estado chico y lo manda por su propio endpoint (`reportar_pod` → `POST …/pod`, nunca con el
latido del Conductor). El Núcleo no se lo cree porque sí: cada
campo es una medición de verdad, no una declaración — la página se lee de su `/v1/estado`, el
audio se mide con `volumedetect` sobre el stream que MediaMTX ya está sirviendo, y FFmpeg vale
por la salud del supervisor (`pod salud`). Lo que no se pudo medir va en None: el preflight
prefiere un «no sé» que aborta el turno a un «todo bien» inventado.
"""
from __future__ import annotations

import re
import socket
import subprocess
from urllib.parse import urlsplit

import httpx

from .arranque import salud
from .config import Config

PISO_DB = -120.0          # el silencio digital (-inf de volumedetect) cuenta como esto
_MAX_VOLUMEN = re.compile(r"max_volume:\s*(-inf|-?[\d.]+)\s*dB")


def leer_pagina(url_escenas: str = "http://127.0.0.1:8773", cliente: httpx.Client | None = None) -> dict:
    """La página de escenas según su servidor: hace cuánto reportó y en qué escena está."""
    cliente = cliente or httpx.Client(timeout=2.0)
    try:
        d = cliente.get(f"{url_escenas}/v1/estado").json()
    except (httpx.HTTPError, ValueError):
        return {"pagina_ms": None, "escena": None}
    estado = d.get("estado") or {}
    return {"pagina_ms": d.get("edad_ms"), "escena": estado.get("escena")}


def medir_audio_db(destino: str, ffmpeg: str = "ffmpeg", segundos: int = 3,
                   correr=subprocess.run) -> float | None:
    """El nivel más alto (dB) de unos segundos del stream, tal como sale por MediaMTX.

    None si no se pudo medir (sin stream, ffmpeg falló, salida ilegible): medir mal no es medir.
    """
    argv = [ffmpeg, "-hide_banner", "-nostdin", "-i", destino, "-t", str(segundos),
            "-af", "volumedetect", "-vn", "-sn", "-dn", "-f", "null", "-"]
    try:
        r = correr(argv, capture_output=True, text=True, timeout=segundos + 15)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _MAX_VOLUMEN.search(r.stderr or "")
    if m is None:
        return None
    return PISO_DB if m.group(1) == "-inf" else float(m.group(1))


def pedir_escena_inicial(url_escenas: str = "http://127.0.0.1:8773",
                         cliente: httpx.Client | None = None) -> bool:
    """Pide la escena inicial a la página, si no está ya en ella. True si quedó pedida.

    El pod corre siempre y la receta de cierre deja la página en la escena de despedida:
    sin esto, el preflight del SIGUIENTE stream abortaba por «la página está en la escena
    GRACIAS». Pedirla es seguro solo sin show en curso (quien llama — el bucle de reporte
    del Conductor — lo garantiza con el estado de la sesión que responde el Núcleo:
    sin sesión activa o en `preflight`/`espera`, nunca en vivo); la verificación
    sigue siendo del preflight, que lee la escena de vuelta en el reporte.
    """
    cliente = cliente or httpx.Client(timeout=2.0)
    try:
        escenario = cliente.get(f"{url_escenas}/escenario.json").json()
        estado = cliente.get(f"{url_escenas}/v1/estado").json()
    except (httpx.HTTPError, ValueError):
        return False
    inicial = escenario.get("inicial")
    actual = (estado.get("estado") or {}).get("escena")
    if not inicial or actual is None or actual == inicial:
        return actual == inicial and bool(inicial)
    try:
        r = cliente.post(f"{url_escenas}/v1/ordenes", json={"tipo": "escena", "nombre": inicial})
    except httpx.HTTPError:
        return False
    return r.status_code == 200


def mediamtx_listo(destino: str, conectar=socket.create_connection) -> bool:
    """MediaMTX listo = su puerto RTMP acepta conexiones (el mismo destino que espera FFmpeg)."""
    partes = urlsplit(destino)
    if not partes.hostname:
        return False
    try:
        conectar((partes.hostname, partes.port or 1935), timeout=2).close()
    except OSError:
        return False
    return True


def armar_reporte(c: Config, *, url_escenas: str = "http://127.0.0.1:8773",
                  cliente: httpx.Client | None = None, correr=subprocess.run,
                  conectar=socket.create_connection) -> dict:
    """El estado del pod, campo por campo, listo para `ClienteNucleo.reportar_pod`."""
    pagina = leer_pagina(url_escenas, cliente)
    sano, _ = salud(c)
    return {"pagina_ms": pagina["pagina_ms"], "escena": pagina["escena"],
            "audio_db": medir_audio_db(c.destino, c.ffmpeg, correr=correr),
            "mediamtx": mediamtx_listo(c.destino, conectar),
            "ffmpeg": bool(sano)}
