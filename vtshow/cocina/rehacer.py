"""Rehace SOLO la letra de las canciones ya cocinadas, con las reglas de ahora y sin tocar el audio (#60).

Usa lo que la cocina dejó en la PC: la voz original separada, la guía, lo que Whisper oyó y la mezcla (para saber que
esos archivos son de esa canción). La canción que no tenga voz original se deja como está y se cuenta; si internet no
contesta, también. Si ninguna letra se puede comprobar, queda sin letra: la que tenía era la transcripción de Whisper."""
from __future__ import annotations

import json
import logging
import re
import wave

from . import alinear_voz, entrega, envolvente, letra, letra_internet, letra_oida, partir
from .cliente import ClienteCocina
from .pc import ConfigPC

log = logging.getLogger("vtshow.cocina")
MEZCLA = re.compile(r"(?:^|[/\\])cancion-(\d+)-completa\.mp3$")


def _de_otra_cancion(voz: Path, dura_ms: int) -> bool:
    """La carpeta de trabajo se puede reusar (`probar` vuelve a numerar desde 1): si la voz no dura lo que la canción,
    no es la suya. Si no se puede leer su duración, se intenta igual."""
    try:
        with wave.open(str(voz), "rb") as w:
            return abs(w.getnframes() * 1000 / w.getframerate() - dura_ms) > 2000
    except (wave.Error, EOFError, OSError, ZeroDivisionError):
        return False


def _una(cfg: ConfigPC, c: dict, letras: letra_internet.Letras, alineador) -> tuple[dict, list[dict] | None]:
    """(lo que se cuenta de la canción, las líneas nuevas). Líneas None: no se toca."""
    numero = MEZCLA.search(c.get("archivo_ref") or "")
    if not numero:
        return {"estado": "sin_numero_de_cocina"}, None
    kid = int(numero.group(1))
    mezcla, guia = cfg.canciones / f"cancion-{kid}-completa.mp3", cfg.canciones / f"cancion-{kid}-guia.wav"
    voz = cfg.ruta_voz_original(kid)
    fila: dict = {"kid": kid}
    if not mezcla.is_file() or entrega.sha256_archivo(mezcla) != c.get("sha256"):
        return {**fila, "estado": "sin_sus_archivos"}, None          # ese número ya es de otra cocinada
    if not voz.is_file() or _de_otra_cancion(voz, c["duracion_ms"]):
        return {**fila, "estado": "sin_voz_original"}, None
    dura_ms = c["duracion_ms"]
    try:
        boca = envolvente.desde_wav(guia, dura_ms)
        oidas = letra_oida.oidas_de(json.loads((cfg.canciones / f"cancion-{kid}-letra.json").read_text(encoding="utf-8")))
    except (envolvente.EnvolventeIlegible, wave.Error, EOFError, OSError, ValueError, ZeroDivisionError):
        return {**fila, "estado": "sin_sus_archivos"}, None

    def forzar(textos):
        return alineador(voz, textos)
    try:
        elegida = letra_internet.elegir(letras.candidatas(c["titulo"], c.get("artista"), dura_ms / 1000.0), boca, dura_ms,
                                        oidas, forzar if alineador is not None else None)
    except letra_internet.LetraNoDisponible:
        return {**fila, "estado": "internet_no_respondio"}, None
    except letra_internet.LetraRechazada:
        elegida = None
    if elegida is None:
        return {**fila, "estado": "sin_letra", "lineas": 0}, []
    hallada, alineada = elegida
    lineas, _ = letra.a_milisegundos(partir.en_pedazos({"lineas": alineada.lineas}), dura_ms)
    return {**fila, "estado": "rehecha", "lineas": len(lineas), "modo": alineada.modo,
            "otra_version": not hallada.misma_edicion}, lineas


def rehacer(cfg: ConfigPC, cliente: ClienteCocina, letras: letra_internet.Letras, alineador=None, *,
            solo: set[int] | None = None, ensayo: bool = False) -> dict:
    """El informe: una fila por canción (números y estados, sin texto de ninguna letra) y la cuenta por estado. Con
    `ensayo` no cambia nada en el Núcleo. Una canción que falle no detiene a las demás."""
    if alineador is None and cfg.alineador_python:
        alineador = alinear_voz.Alineador(cfg.alineador_python, cfg.alineador_modelo)
    filas = []
    for c in cliente.canciones():
        if solo and c["cancion_id"] not in solo:
            continue
        base = {"personaje": c["personaje"], "cancion_id": c["cancion_id"]}
        try:
            fila, lineas = _una(cfg, c, letras, alineador)
            if lineas is not None and not ensayo:
                cliente.letra(c["personaje"], c["cancion_id"], lineas)
        except Exception as e:                              # sin el mensaje: podría traer texto de la letra
            log.warning("canción %s: no pude rehacer la letra (%s)", c["cancion_id"], type(e).__name__)
            fila = {"estado": "fallo", "error": type(e).__name__}
        filas.append({**base, **fila})
    estados: dict[str, int] = {}
    for f in filas:
        estados[f["estado"]] = estados.get(f["estado"], 0) + 1
    return {"ensayo": ensayo, "canciones": filas, "estados": estados}
