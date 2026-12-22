"""De dónde se baja la canción: una versión VERIFICADA, nunca «un link cualquiera».

- Un link (del fan o del manager) solo vale si es de YouTube, es un video suelto, no es una
  transmisión en vivo y dura lo de una canción. Se normaliza a `watch?v=<id>`.
- Sin link, se busca y se elige solo si el resultado es claramente la subida oficial: el título
  trae todo lo pedido, el canal es el artista (o «- Topic», VEVO, «oficial») y no es un cover,
  karaoke, remix, en vivo, etc. Si no hay uno así, es «no encontrada»: se le pide el link a quien la pidió.
- Entre las que valen, se prefiere la que dura lo que la grabación (si se sabe) y el audio sin video clip: un
  video musical puede traer un intro hablado que se cocinaría como si fuera la canción (#173).

Todo lo que viene de un fan (título, artista, link) se trata como dato: va como argumento
de yt-dlp, nunca por un shell.
"""
from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from typing import Callable, Protocol
from urllib.parse import parse_qs, urlsplit

from .sinventana import sin_ventana

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
DURACION_MIN_S = 45
DURACION_MAX_S = 12 * 60
RESULTADOS = 8

# Lo que NO es la versión de estudio, salvo que el fan lo haya pedido tal cual.
_NO_ES_ESTUDIO = {"cover", "karaoke", "instrumental", "tutorial", "reaction", "reaccion", "remix", "slowed",
                  "reverb", "nightcore", "8d", "live", "vivo", "concierto", "acustico", "acoustic", "piano",
                  "mashup", "parodia", "sped", "tributo"}
_OFICIAL_EN_TITULO = {"oficial", "official"}
_DE_VIDEO_CLIP = {"video", "videoclip", "mv", "clip"}
_SOLO_AUDIO = {"audio", "letra", "lyrics", "lyric", "visualizer"}      # «video lyric» no tiene escenas que hablen
HOLGURA_DURACION_S = 10


class NoEncontrada(Exception):
    """No hay una fuente verificable: se le pide el link a quien la pidió."""


class FuenteNoDisponible(Exception):
    """No se pudo consultar YouTube (red, bloqueo, yt-dlp): es una falla, no «no encontrada»."""


@dataclass(frozen=True)
class Candidato:
    id: str
    titulo: str
    canal: str
    duracion_s: float | None
    en_vivo: bool = False

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


class Metadatos(Protocol):
    def ver(self, url: str) -> Candidato: ...
    def buscar(self, consulta: str, cuantos: int) -> list[Candidato]: ...


def normalizar(texto: str | None) -> str:
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def _palabras(texto: str | None) -> set[str]:
    return set(normalizar(texto).split())


def id_de_url(url: str) -> str | None:
    """El id del video si el link es de YouTube y apunta a UN video; None si no es de fiar."""
    if not isinstance(url, str) or len(url) > 300 or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        partes = urlsplit(url)
        host = (partes.hostname or "").lower()
        puerto = partes.port
    except ValueError:
        return None
    if partes.scheme not in ("http", "https") or host not in HOSTS or partes.username or partes.password or puerto:
        return None
    if host == "youtu.be":
        candidato = partes.path.strip("/").split("/")[0]
    elif partes.path == "/watch":
        candidato = (parse_qs(partes.query).get("v") or [""])[0]
    elif partes.path.startswith(("/shorts/", "/live/")):
        candidato = partes.path.split("/")[2] if partes.path.count("/") >= 2 else ""
    else:
        return None
    return candidato if _ID.match(candidato) else None


def _duracion_ok(c: Candidato) -> bool:
    return c.duracion_s is not None and DURACION_MIN_S <= c.duracion_s <= DURACION_MAX_S and not c.en_vivo


def puntuar(titulo: str, artista: str | None, c: Candidato) -> int | None:
    """None si no sirve; si sirve, qué tan «oficial» se ve (más es mejor)."""
    if not _duracion_ok(c):
        return None
    pedido, artista_p = _palabras(titulo), _palabras(artista)
    en_titulo, en_canal = _palabras(c.titulo), _palabras(c.canal)
    if not pedido <= en_titulo:
        return None                                                 # el título pedido tiene que estar completo
    if _NO_ES_ESTUDIO & (en_titulo | en_canal) - (pedido | artista_p):
        return None                                                 # cover, karaoke, en vivo…
    puntos = 0
    if artista_p:
        presentes = artista_p & (en_titulo | en_canal)
        faltan = len(artista_p) - len(presentes)
        if faltan > (0 if len(artista_p) <= 2 else len(artista_p) // 3):
            return None                                             # no es de ese artista
        if artista_p <= en_canal or (len(artista_p & en_canal) >= max(1, len(artista_p) - 1)):
            puntos += 3                                             # el canal ES el artista
    canal_n = normalizar(c.canal)
    if canal_n.endswith(" topic"):
        puntos += 3                                                 # subida automática de YouTube Music
    if canal_n.endswith("vevo"):
        puntos += 3
    if _OFICIAL_EN_TITULO & (en_titulo | en_canal):
        puntos += 2
    if {"audio", "letra", "lyrics", "lyric"} & en_titulo:
        puntos += 1
    return puntos


MINIMO_OFICIAL = 3


def es_video_clip(c: Candidato) -> bool:
    palabras = _palabras(c.titulo)
    return bool(palabras & _DE_VIDEO_CLIP) and not palabras & _SOLO_AUDIO


def dura_como_la_grabacion(c: Candidato, duraciones: tuple[float, ...]) -> bool:
    """True también si no se sabe cuánto dura: no hay contra qué comparar."""
    return not duraciones or any(abs((c.duracion_s or 0) - d) <= HOLGURA_DURACION_S for d in duraciones)


def elegir(titulo: str, artista: str | None, candidatos: list[Candidato], duraciones: tuple[float, ...] = (),
           evitar: frozenset[str] = frozenset()) -> Candidato | None:
    """La subida oficial más clara, o None. Entre las oficiales: primero la que dura como la grabación, luego la
    que no es video clip, luego la más «oficial»; empata el orden de la búsqueda. Sin señal de «oficial», no se elige."""
    mejor, mejor_clave = None, None
    for c in candidatos:
        p = None if c.id in evitar else puntuar(titulo, artista, c)
        if p is None or p < MINIMO_OFICIAL:
            continue
        clave = (dura_como_la_grabacion(c, duraciones), not es_video_clip(c), p)
        if mejor_clave is None or clave > mejor_clave:
            mejor, mejor_clave = c, clave
    return mejor


def resolver(titulo: str, artista: str | None, fuente_url: str | None, metadatos: Metadatos,
             duraciones: tuple[float, ...] = (), evitar: frozenset[str] = frozenset()) -> Candidato:
    """El video del que se cocina. Levanta NoEncontrada (pedir link) o FuenteNoDisponible (falla).
    `evitar`: videos que ya se cocinaron y se rechazaron (si el link es uno de ellos, se busca otro)."""
    if fuente_url:
        vid = id_de_url(fuente_url)
        if vid is None:
            raise NoEncontrada("el link no es de un video de YouTube")
        if vid not in evitar:
            c = metadatos.ver(f"https://www.youtube.com/watch?v={vid}")
            if not _duracion_ok(c):
                raise NoEncontrada("el video no dura lo de una canción o es una transmisión en vivo")
            return c
    consulta = " ".join(f"{artista or ''} {titulo}".split())[:120]
    consulta = "".join(ch for ch in consulta if ch.isprintable())
    if not normalizar(consulta):
        raise NoEncontrada("no hay título que buscar")
    candidatos = metadatos.buscar(consulta, RESULTADOS)
    c = elegir(titulo, artista, candidatos, duraciones, evitar)
    if c is None or es_video_clip(c) or not dura_como_la_grabacion(c, duraciones):
        # La versión «(Audio)» no siempre sale entre las primeras: se pregunta por ella.
        try:
            candidatos = [*candidatos, *metadatos.buscar(f"{consulta} audio", RESULTADOS)]
        except FuenteNoDisponible:
            if c is None:
                raise
        c = elegir(titulo, artista, candidatos, duraciones, evitar)
    if c is None:
        raise NoEncontrada("ningún resultado es claramente la versión oficial")
    return c


class MetadatosYtDlp:
    """Consulta YouTube con yt-dlp, sin descargar nada."""

    def __init__(self, yt_dlp: str, timeout_s: float = 90.0, correr: Callable = subprocess.run):
        self.yt_dlp, self.timeout_s, self._correr = yt_dlp, timeout_s, correr

    def _json(self, args: list[str]) -> dict:
        try:
            r = self._correr([self.yt_dlp, "--no-warnings", "--skip-download", "--dump-single-json", *args],
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=self.timeout_s, **sin_ventana())
        except (OSError, subprocess.SubprocessError) as e:
            raise FuenteNoDisponible(f"no pude correr yt-dlp: {e}") from e
        if r.returncode != 0:
            raise FuenteNoDisponible(f"yt-dlp falló: {(r.stderr or r.stdout or '')[-300:].strip()}")
        try:
            datos = json.loads(r.stdout)
        except ValueError as e:
            raise FuenteNoDisponible("yt-dlp no regresó JSON") from e
        if not isinstance(datos, dict):
            raise FuenteNoDisponible("yt-dlp no regresó JSON")
        return datos

    @staticmethod
    def _candidato(d: dict) -> Candidato | None:
        vid = d.get("id")
        if not isinstance(vid, str) or not _ID.match(vid):
            return None
        dur = d.get("duration")
        return Candidato(vid, str(d.get("title") or ""), str(d.get("channel") or d.get("uploader") or ""),
                         float(dur) if isinstance(dur, (int, float)) and not isinstance(dur, bool) else None,
                         bool(d.get("is_live")) or d.get("live_status") in ("is_live", "is_upcoming"))

    def ver(self, url: str) -> Candidato:
        c = self._candidato(self._json(["--no-playlist", "--", url]))
        if c is None:
            raise FuenteNoDisponible("yt-dlp no dio los datos del video")
        return c

    def buscar(self, consulta: str, cuantos: int) -> list[Candidato]:
        datos = self._json(["--flat-playlist", f"ytsearch{cuantos}:{consulta}"])
        return [c for c in (self._candidato(e) for e in datos.get("entries") or [] if isinstance(e, dict)) if c]
