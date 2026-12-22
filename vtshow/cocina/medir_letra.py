"""Mide, con las canciones reales ya cocinadas, qué haría cada criterio con la letra de internet (#59 y #60).

Para cada canción de la lista: la envolvente de su voz guía, lo que Whisper oyó (`cancion-<kid>-letra.json`) y la letra
con tiempos de LRCLIB. Para cada una mide la letra VERDADERA (cuántas pasan hoy, con la segunda señal y con el criterio
ampliado) y, contra la voz y el oído de cada canción, la letra de TODAS las demás (las «ajenas»: ninguna debería pasar).

Lo que sale son SOLO números y conteos, por número de canción de la cocina (`kid`): ningún título, ningún artista ni
una palabra de ninguna letra, ni en pantalla ni en el archivo de salida. Las letras se bajan a la memoria y se olvidan.
Las pide LRCLIB con la cortesía de siempre (una petición cada 0.5 s); no se guarda nada de lo que contesta.

Los criterios que cuenta:
  - `hoy`: la regla de la envolvente sola (puntaje, pico y las dos mitades).
  - `con_texto`: lo de hoy, pero se descarta si lo que Whisper oyó contradice el desfase (lo que hace #59).
  - `borde`: la propuesta vieja sin segunda señal: |desfase| ≤ BORDE_DESFASE_S y ambas mitades ≥ PUNTAJE_MITAD_MIN
    (aunque falle el puntaje o el pico). Se mide para compararla; no está en uso.
  - `ampliado`: `con_texto`, o `borde` SI lo que Whisper oyó la confirma (el candidato de #60).
"""
from __future__ import annotations

import json
import wave
from dataclasses import dataclass
from pathlib import Path

from . import envolvente, letra_oida
from .genero import mismo_artista, mismo_titulo
from .letra_internet import (Evaluacion, LetraNoDisponible, Letras, PICO_MIN, PUNTAJE_MIN, PUNTAJE_MITAD_MIN,
                             evaluar)
from .pc import ConfigPC

BORDE_DESFASE_S = 1.5       # la propuesta de 17 dic: desfase cerca de cero…
CRITERIOS = ("hoy", "con_texto", "borde", "ampliado")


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


def _borde(ev: Evaluacion) -> bool:
    return ev.niveles is not None and abs(ev.desfase_s) <= BORDE_DESFASE_S and min(ev.mitades) >= PUNTAJE_MITAD_MIN


def criterios(ev: Evaluacion) -> dict[str, bool]:
    """Qué criterios aceptarían esta letra con esta voz."""
    confirma = ev.contraste is not None and ev.contraste.veredicto == letra_oida.CONFIRMA
    con_texto = ev.rechazo is None
    borde_solo = _borde(ev)
    return {"hoy": ev.rechazo_voz is None, "con_texto": con_texto,
            "borde": ev.rechazo_voz is None or borde_solo, "ampliado": con_texto or (borde_solo and confirma)}


def _numeros(ev: Evaluacion) -> dict:
    """Todo lo medido, redondeado; nada de texto."""
    d = {"desfase_s": round(ev.desfase_s, 2), "puntaje": round(ev.puntaje, 2), "pico": round(ev.pico, 1),
         "mitades": [round(m, 2) for m in ev.mitades], "rechazo_voz": ev.rechazo_voz is not None,
         "estructural": ev.niveles is None}
    c = ev.contraste
    if c is not None:
        d["texto"] = {"veredicto": c.veredicto, "palabras": c.palabras, "coincidencia": round(c.coincidencia, 2),
                      "pico": round(c.pico, 1), "desfase_s": round(c.desfase_texto_s, 2),
                      "coincidencia_en_su_desfase": round(c.coincidencia_texto, 2), "pico_en_su_desfase": round(c.pico_texto, 1)}
    return d


def _duracion_ms(guia: Path) -> int:
    with wave.open(str(guia), "rb") as w:
        return round(w.getnframes() * 1000 / w.getframerate())


def medir(cfg: ConfigPC, canciones: list[Cancion], letras: Letras) -> dict:
    """El informe (solo números). Nunca levanta por una canción: cada una dice por qué no se pudo medir."""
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
            letra = letras.buscar(c.titulo, c.artista, dura_ms / 1000.0)
        except LetraNoDisponible:
            fila["estado"] = "internet_no_respondio"
            continue
        except Exception:                                           # una letra rara de LRCLIB no echa a perder las demás
            fila["estado"] = "internet_fallo"
            continue
        if letra is None:
            fila["estado"] = "sin_letra_en_internet"
            continue
        ev = evaluar(letra, boca, dura_ms, oidas)
        fila.update(estado="medida", dura_s=round(dura_ms / 1000), **_numeros(ev), criterios=criterios(ev))
        medidas[c.kid] = {"cancion": c, "boca": boca, "dura_ms": dura_ms, "oidas": oidas, "letra": letra}

    cuenta = {k: sum(1 for f in filas if f.get("criterios", {}).get(k)) for k in CRITERIOS}
    veredictos: dict[str, int] = {}
    for f in filas:
        if f.get("texto"):
            veredictos[f["texto"]["veredicto"]] = veredictos.get(f["texto"]["veredicto"], 0) + 1

    ajenas = {"pares": 0, **{k: 0 for k in CRITERIOS}, "confirma": 0, "mayor_coincidencia": 0.0, "mayor_pico": 0.0}
    for i, a in medidas.items():
        for j, b in medidas.items():
            ca, cb = a["cancion"], b["cancion"]
            if i == j or (mismo_titulo(ca.titulo, cb.titulo) and mismo_artista(ca.artista, cb.artista)):
                continue                                            # la misma canción cocinada dos veces NO es ajena
            ev = evaluar(b["letra"], a["boca"], a["dura_ms"], a["oidas"])
            ajenas["pares"] += 1
            for k, ok in criterios(ev).items():
                ajenas[k] += int(ok)
            if ev.contraste is not None:
                ajenas["confirma"] += int(ev.contraste.veredicto == letra_oida.CONFIRMA)
                ajenas["mayor_coincidencia"] = max(ajenas["mayor_coincidencia"], round(ev.contraste.coincidencia, 2))
                ajenas["mayor_pico"] = max(ajenas["mayor_pico"], round(ev.contraste.pico, 1))
    estados: dict[str, int] = {}
    for f in filas:
        estados[f["estado"]] = estados.get(f["estado"], 0) + 1
    return {"canciones": filas, "estados": estados,
            "verdaderas": {"medidas": len(medidas), **cuenta, "veredictos_del_texto": veredictos},
            "ajenas": ajenas,
            "umbrales": {"puntaje_min": PUNTAJE_MIN, "pico_min": PICO_MIN, "puntaje_mitad_min": PUNTAJE_MITAD_MIN,
                         "coincide_min": letra_oida.COINCIDE_MIN, "pico_texto_min": letra_oida.PICO_TEXTO_MIN,
                         "ventaja_contradice": letra_oida.VENTAJA_CONTRADICE, "min_palabras": letra_oida.MIN_PALABRAS,
                         "borde_desfase_s": BORDE_DESFASE_S}}
