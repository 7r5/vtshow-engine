"""Cliente del servicio de voz del Núcleo: lo que usa quien reproduce (el pod, la PC) para pedir el audio ya hecho.

Con el mismo token del Conductor. Un audio solo se acepta si llegó entero: su SHA-256 y su duración,
que el servidor manda en las cabeceras, tienen que coincidir con lo recibido. Si no, es un error y no
un audio más corto.
"""
from __future__ import annotations

import hashlib

import httpx

from ..errores import ErrorVtshow, Rechazado, VozNoDisponible
from .audio import Audio, AudioInvalido
from .servicio import Dicho


class ClienteVoz:
    def __init__(self, base_url: str, slug: str, token: str, cliente: httpx.Client | None = None,
                 tiempo_max_s: float = 60.0):
        self._base = f"{base_url.rstrip('/')}/v1/personajes/{slug}/voz"
        self._cabeceras = {"Authorization": f"Bearer {token}"}
        self._cliente = cliente or httpx.Client(timeout=tiempo_max_s)

    def __repr__(self) -> str:
        return f"ClienteVoz({self._base!r})"

    def _pedir(self, metodo: str, ruta: str, **kw) -> httpx.Response:
        try:
            r = self._cliente.request(metodo, f"{self._base}/{ruta}", headers=self._cabeceras, **kw)
        except httpx.HTTPError as e:
            raise VozNoDisponible("voz_servicio_caido", f"el servicio de voz no respondió ({type(e).__name__})") from e
        if r.status_code >= 400:
            try:
                cuerpo = r.json()
                codigo, detalle = cuerpo.get("codigo", f"http_{r.status_code}"), cuerpo.get("detalle", "")
            except ValueError:
                codigo, detalle = f"http_{r.status_code}", ""
            clase = Rechazado if r.status_code in (400, 422) else VozNoDisponible
            raise clase(codigo, detalle)
        return r

    def audio(self, texto: str, filtro: str | None = None, parametros: dict | None = None) -> Dicho:
        r = self._pedir("POST", "audio", json={"texto": texto, "filtro": filtro, "filtro_parametros": parametros})
        h = r.headers
        try:
            audio = Audio.desde_wav(r.content)
            if hashlib.sha256(r.content).hexdigest() != h["x-vtshow-sha256"] or str(audio.duracion_ms) != h["x-vtshow-duracion-ms"]:
                raise AudioInvalido("el audio que llegó no es el que mandó el servidor")
        except (AudioInvalido, KeyError) as e:
            raise VozNoDisponible("voz_audio_incompleto", f"el audio llegó incompleto o alterado ({e})") from e
        return Dicho(audio, h.get("x-vtshow-voz", "desconocida"), h.get("x-vtshow-de-pruebas") == "1",
                     h.get("x-vtshow-cache") == "acierto", filtro, h.get("x-vtshow-clave", ""),
                     de_respaldo=h.get("x-vtshow-de-respaldo") == "1")

    def precalentar(self, lineas: list[tuple[str, str | None, dict | None]]) -> int:
        r = self._pedir("POST", "precalentar", json={"lineas": [
            {"texto": t, "filtro": f, "filtro_parametros": p} for t, f, p in lineas]})
        return int(r.json()["sintetizadas"])

    def estado(self) -> dict:
        return self._pedir("GET", "estado").json()
