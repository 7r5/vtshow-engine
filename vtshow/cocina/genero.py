"""El género de la canción, averiguado por internet (MusicBrainz) en vez de a mano.

La cocina no lo mide: lo busca. Solo se cree una canción que COINCIDE (todas las palabras del título y el artista
pedidos) y con puntaje alto; si no, no se inventa nada: regresa [] y la canción se canta con la rotación general
hasta que el manager diga el género. Lo que regresa son etiquetas con sus votos; quién decide cuál es el género
del personaje (y si alguna tiene rotación propia) es el Núcleo, no la PC.

Cortesía con el servicio (https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting): una petición por segundo,
con un User-Agent propio. El contacto en el User-Agent es opcional y sale de la configuración; nunca se inventa.
"""
from __future__ import annotations

import re
import time
from typing import Callable, Protocol

import httpx

from .. import __version__
from .fuente import normalizar

URL = "https://musicbrainz.org/ws/2"
MIN_PUNTAJE = 90
MAX_ETIQUETAS = 30
ETIQUETA = re.compile(r"^[^\W_][\w .'&/+-]{0,39}$")     # lo que se acepta como nombre de género


class GenerosNoDisponible(Exception):
    """No se pudo consultar (red, límite del servicio, respuesta rara). Quien llama lo avisa; nunca falla la canción."""


class Generos(Protocol):
    def buscar(self, titulo: str, artista: str) -> list[dict]:
        """Etiquetas [{nombre, votos, de: 'cancion'|'artista'}] de la canción que COINCIDE; [] si no hay nada de fiar."""


def _cita(texto: str) -> str:
    """Un texto entre comillas para la búsqueda: sin que se pueda salir de ellas."""
    return '"' + texto.replace("\\", " ").replace('"', " ") + '"'


def _palabras(texto: str | None) -> list[str]:
    return normalizar(texto).split()


def mismo_titulo(pedido: str, hallado: str) -> bool:
    """Todas las palabras pedidas están en el hallado, y este no trae mucho más (otra versión, otra canción)."""
    p, h = _palabras(pedido), _palabras(hallado)
    return bool(p) and set(p) <= set(h) and len(h) <= len(p) + 4


def mismo_artista(pedido: str, hallado: str) -> bool:
    p, h = _palabras(pedido), _palabras(hallado)
    if not p or not h:
        return False
    if p == h:
        return True
    # «Tigres del Norte» por «Los Tigres del Norte»: se vale si sobra algo de ≥ 2 palabras; con una sola palabra no
    return (len(p) >= 2 and set(p) <= set(h)) or (len(h) >= 2 and set(h) <= set(p))


class GenerosMusicBrainz:
    def __init__(self, *, contacto: str | None = None, cliente: httpx.Client | None = None, timeout_s: float = 10.0,
                 espera_s: float = 1.1, reintento_s: float = 3.0, max_s: float = 40.0,
                 dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], float] = time.monotonic):
        agente = f"vtshow-cocina/{__version__}" + (f" ( {contacto} )" if contacto else "")
        self.http = cliente or httpx.Client(timeout=timeout_s)
        self.cabeceras = {"User-Agent": agente, "Accept": "application/json"}
        self.espera_s, self.reintento_s, self.max_s = espera_s, reintento_s, max_s
        self.dormir, self.ahora = dormir, ahora
        self._ultimo: float | None = None
        self._limite = 0.0

    # ── una petición cortés ────────────────────────────────────────

    def _pedir(self, ruta: str, **params) -> dict:
        for intento in range(3):
            if self.ahora() > self._limite:
                raise GenerosNoDisponible("MusicBrainz tardó demasiado")
            if self._ultimo is not None:
                falta = self.espera_s - (self.ahora() - self._ultimo)
                if falta > 0:
                    self.dormir(falta)
            self._ultimo = self.ahora()
            try:
                r = self.http.get(f"{URL}/{ruta}", params={**params, "fmt": "json"}, headers=self.cabeceras)
            except httpx.HTTPError as e:
                raise GenerosNoDisponible(f"no pude hablar con MusicBrainz: {e.__class__.__name__}") from e
            if r.status_code in (429, 503):                  # el límite del servicio: se espera y se reintenta
                self.dormir(self.reintento_s)
                continue
            if r.status_code != 200:
                raise GenerosNoDisponible(f"MusicBrainz respondió {r.status_code}")
            try:
                datos = r.json()
            except ValueError as e:
                raise GenerosNoDisponible("MusicBrainz respondió algo que no es JSON") from e
            if not isinstance(datos, dict):
                raise GenerosNoDisponible("MusicBrainz respondió algo inesperado")
            return datos
        raise GenerosNoDisponible("MusicBrainz está limitando las peticiones")

    # ── la búsqueda ────────────────────────────────────────────────

    def buscar(self, titulo: str, artista: str) -> list[dict]:
        self._limite = self.ahora() + self.max_s
        consulta = f"recording:{_cita(titulo)} AND artist:{_cita(artista)}"
        encontrados = self._pedir("recording", query=consulta, limit=10).get("recordings")
        if not isinstance(encontrados, list):
            return []
        for r in encontrados:
            coincide = self._coincide(r, titulo, artista)
            if coincide is not None:
                grabacion, id_artista = coincide
                salida = self._etiquetas(self._pedir(f"recording/{grabacion}", inc="genres+tags"), "cancion")
                if id_artista:
                    salida += self._etiquetas(self._pedir(f"artist/{id_artista}", inc="genres+tags"), "artista")
                return sorted(salida, key=lambda e: (e["de"] != "cancion", -e["votos"], e["nombre"]))[:MAX_ETIQUETAS]
        return []

    @staticmethod
    def _coincide(r, titulo: str, artista: str) -> tuple[str, str | None] | None:
        """(id de la grabación, id del artista) si ESTA grabación es la pedida; si no, None."""
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not isinstance(r.get("title"), str):
            return None
        puntaje = r.get("score")
        if isinstance(puntaje, bool) or not isinstance(puntaje, (int, float)) or puntaje < MIN_PUNTAJE:
            return None
        if not mismo_titulo(titulo, r["title"]):
            return None
        for credito in r.get("artist-credit") or []:
            if not isinstance(credito, dict):
                continue
            a = credito.get("artist") if isinstance(credito.get("artist"), dict) else {}
            if any(isinstance(n, str) and mismo_artista(artista, n) for n in (credito.get("name"), a.get("name"))):
                return r["id"], a.get("id") if isinstance(a.get("id"), str) else None
        return None

    @staticmethod
    def _etiquetas(datos: dict, de: str) -> list[dict]:
        """Las etiquetas y géneros de MusicBrainz juntos, sumando los votos de un mismo nombre."""
        suma: dict[str, int] = {}
        for clave in ("genres", "tags"):
            for e in datos.get(clave) or []:
                if not isinstance(e, dict) or not isinstance(e.get("name"), str):
                    continue
                nombre = " ".join(e["name"].lower().split())
                votos = e.get("count")
                if not ETIQUETA.match(nombre):
                    continue
                suma[nombre] = suma.get(nombre, 0) + (votos if isinstance(votos, int) and not isinstance(votos, bool)
                                                      and votos > 0 else 0)
        return [{"nombre": n, "votos": v, "de": de} for n, v in suma.items()]
