"""Mide, con las canciones reales ya cocinadas, qué haría la letra de internet con cada una (#60).

Para cada canción de la lista: la envolvente de su voz guía, lo que Whisper oyó (`cancion-<kid>-letra.json`) y las letras
candidatas de LRCLIB. Dice si alguna se usaría (cuál, de dónde salen sus tiempos y con cuántas líneas) o ninguna, y
cruza cada canción con la letra de TODAS las demás (las «ajenas»: ninguna debería pasar, ni haciéndose pasar por la de
esta edición).

Lo que sale son SOLO números y conteos, por número de canción de la cocina (`kid`): ningún título, ningún artista ni
una palabra de ninguna letra, ni en pantalla ni en el archivo de salida. Las letras se bajan a la memoria y se olvidan.
Las pide LRCLIB con la cortesía de siempre (una petición cada 0.5 s); no se guarda nada de lo que contesta.
"""
from __future__ import annotations

import json
import wave
from dataclasses import dataclass, replace
from pathlib import Path

from . import alinear_voz, envolvente, letra_oida, partir
from .genero import mismo_artista, mismo_titulo
from .letra_internet import (FORZADA, PICO_MIN, PUNTAJE_MIN, PUNTAJE_MITAD_MIN, TEXTO, VOZ, Evaluacion,
                             LetraNoDisponible, LetraRechazada, Letras, alinear, evaluar)
from .pc import ConfigPC

@dataclass(frozen=True)
class Cancion:
    kid: int
    titulo: str
    artista: str


def leer_lista(ruta: Path) -> list[Cancion]:
    """`kid<TAB>título<TAB>artista` por línea; las vacías y las que empiezan con # se saltan."""
    out = []
    for n, linea in enumerate(Path(ruta).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not linea.strip() or linea.lstrip().startswith("#"):
            continue
        partes = [x.strip() for x in linea.split("\t")]
        if len(partes) != 3 or not partes[0].isdigit() or not partes[1] or not partes[2]:
            raise ValueError(f"línea {n}: se esperaba «kid<TAB>título<TAB>artista»")
        out.append(Cancion(int(partes[0]), partes[1], partes[2]))
    if len({c.kid for c in out}) != len(out):
        raise ValueError("hay un kid repetido en la lista")
    return out


def disponibles(cfg: ConfigPC) -> list[int]:
    """Los kid con guía y transcripción en la carpeta de canciones (solo números)."""
    kids = []
    for g in sorted(cfg.canciones.glob("cancion-*-guia.wav")):
        parte = g.name.removeprefix("cancion-").removesuffix("-guia.wav")
        if parte.isdigit() and (cfg.canciones / f"cancion-{parte}-letra.json").is_file():
            kids.append(int(parte))
    return kids


def _numeros(ev: Evaluacion) -> dict:
    """Todo lo medido, redondeado; nada de texto."""
    d = {"desfase_s": round(ev.desfase_s, 2), "puntaje": round(ev.puntaje, 2), "pico": round(ev.pico, 1),
         "mitades": [round(m, 2) for m in ev.mitades], "rechazo_voz": ev.rechazo_voz is not None,
         "estructural": ev.niveles is None, "modo": ev.modo}
    e = ev.emparejado
    if e is not None:
        d["oido_en_la_letra"] = {"palabras": e.palabras, "apoyadas": e.apoyadas, "cobertura": round(e.cobertura, 2)}
    c = ev.contraste
    if c is not None:
        d["texto"] = {"veredicto": c.veredicto, "palabras": c.palabras, "coincidencia": round(c.coincidencia, 2),
                      "pico": round(c.pico, 1), "desfase_s": round(c.desfase_texto_s, 2),
                      "coincidencia_en_su_desfase": round(c.coincidencia_texto, 2), "pico_en_su_desfase": round(c.pico_texto, 1)}
    return d


def _usar(letra, boca: dict, dura_ms: int, oidas, forzar=None):
    """La letra ya puesta en sus tiempos, o None si no se usaría."""
    try:
        return alinear(letra, boca, dura_ms, oidas, forzar)
    except LetraRechazada:
        return None


def _forzar(alineador, cfg: ConfigPC, kid: int):
    if alineador is None:
        return None
    return lambda textos: alineador(cfg.ruta_voz_original(kid), textos)


def _duracion_ms(guia: Path) -> int:
    with wave.open(str(guia), "rb") as w:
        return round(w.getnframes() * 1000 / w.getframerate())


def _en_pantalla(lineas) -> dict:
    """Cómo se vería partida: cuántos pedazos, el más largo y el que menos dura. Solo números."""
    p = partir.en_pedazos(lineas)
    if not p:
        return {}
    duran = [x["fin"] - x["inicio"] for x in p]
    return {"pedazos": len(p), "largo_max": max(len(x["texto"]) for x in p), "mas_corto_s": round(min(duran), 2),
            "destellos": sum(d < partir.MIN_EN_PANTALLA_S - 0.001 for d in duran)}


def medir(cfg: ConfigPC, canciones: list[Cancion], letras: Letras, alineador=None) -> dict:
    """El informe (solo números). Nunca levanta por una canción: cada una dice por qué no se pudo medir."""
    if alineador is None and cfg.alineador_python:
        alineador = alinear_voz.Alineador(cfg.alineador_python, cfg.alineador_modelo)
    medidas: dict[int, dict] = {}              # kid → lo necesario para cruzar con las demás
    filas = []
    for c in canciones:
        fila: dict = {"kid": c.kid}
        filas.append(fila)
        guia, transcrita = cfg.canciones / f"cancion-{c.kid}-guia.wav", cfg.canciones / f"cancion-{c.kid}-letra.json"
        if not guia.is_file():
            fila["estado"] = "sin_guia"
            continue
        try:
            dura_ms = _duracion_ms(guia)
            boca = envolvente.desde_wav(guia, dura_ms)
        except (envolvente.EnvolventeIlegible, wave.Error, EOFError, OSError, ZeroDivisionError):
            fila["estado"] = "guia_ilegible"
            continue
        try:
            oidas = letra_oida.oidas_de(json.loads(transcrita.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            oidas = []
        fila["oidas"] = len(oidas)
        try:
            candidatas = list(letras.candidatas(c.titulo, c.artista, dura_ms / 1000.0))
        except LetraNoDisponible:
            fila["estado"] = "internet_no_respondio"
            continue
        except Exception:                                           # una letra rara de LRCLIB no echa a perder las demás
            fila["estado"] = "internet_fallo"
            continue
        if not candidatas:
            fila["estado"] = "sin_letra_en_internet"
            continue
        elegida, usada = 0, None                                    # la primera que sirva, como al cocinar
        for n, letra in enumerate(candidatas, 1):
            usada = _usar(letra, boca, dura_ms, oidas, _forzar(alineador, cfg, c.kid))
            if usada is not None:
                elegida = n
                break
        letra = candidatas[max(elegida, 1) - 1]                     # si ninguna sirve, se cuentan los números de la primera
        ev = evaluar(letra, boca, dura_ms, oidas)
        fila.update(estado="medida", dura_s=round(dura_ms / 1000), candidatas=len(candidatas), elegida=elegida,
                    aceptada=usada is not None, lineas=len(usada.lineas) if usada else 0,
                    misma_edicion=letra.misma_edicion, **_numeros(ev))
        if usada is not None:
            fila["modo"] = usada.modo                               # de dónde salieron de verdad los tiempos
            fila.update(_en_pantalla(usada.lineas))
            if usada.aviso:
                fila["sin_alinear"] = True
        medidas[c.kid] = {"cancion": c, "boca": boca, "dura_ms": dura_ms, "oidas": oidas, "letra": letra}

    medidas_ok = [f for f in filas if f.get("aceptada")]
    veredictos: dict[str, int] = {}
    for f in filas:
        if f.get("texto"):
            veredictos[f["texto"]["veredicto"]] = veredictos.get(f["texto"]["veredicto"], 0) + 1

    ajenas = {"pares": 0, "aceptadas": 0, "mayor_cobertura": 0.0, "mayor_coincidencia": 0.0}
    for i, a in medidas.items():
        for j, b in medidas.items():
            ca, cb = a["cancion"], b["cancion"]
            if i == j or (mismo_titulo(ca.titulo, cb.titulo) and mismo_artista(ca.artista, cb.artista)):
                continue                                            # la misma canción cocinada dos veces NO es ajena
            letra = replace(b["letra"], misma_edicion=True)         # el peor caso: una mal rotulada en LRCLIB
            ev = evaluar(letra, a["boca"], a["dura_ms"], a["oidas"])
            ajenas["pares"] += 1
            ajenas["aceptadas"] += int(_usar(letra, a["boca"], a["dura_ms"], a["oidas"], _forzar(alineador, cfg, i)) is not None)
            if ev.emparejado is not None:
                ajenas["mayor_cobertura"] = max(ajenas["mayor_cobertura"], round(ev.emparejado.cobertura, 2))
            if ev.contraste is not None:
                ajenas["mayor_coincidencia"] = max(ajenas["mayor_coincidencia"], round(ev.contraste.coincidencia, 2))
    estados: dict[str, int] = {}
    for f in filas:
        estados[f["estado"]] = estados.get(f["estado"], 0) + 1
    return {"canciones": filas, "estados": estados,
            "verdaderas": {"medidas": len(medidas), "aceptadas": len(medidas_ok),
                           "por_voz": sum(f["modo"] == VOZ for f in medidas_ok),
                           "por_texto": sum(f["modo"] == TEXTO for f in medidas_ok),
                           "por_voz_original": sum(f["modo"] == FORZADA for f in medidas_ok),
                           "veredictos_del_texto": veredictos},
            "ajenas": ajenas,
            "umbrales": {"puntaje_min": PUNTAJE_MIN, "pico_min": PICO_MIN, "puntaje_mitad_min": PUNTAJE_MITAD_MIN,
                         "cobertura_min": letra_oida.COBERTURA_MIN, "apoyadas_min": letra_oida.APOYADAS_MIN,
                         "cobertura_ajena": letra_oida.COBERTURA_AJENA, "min_palabras": letra_oida.MIN_PALABRAS}}
