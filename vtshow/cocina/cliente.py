"""Cómo habla la cocina con el Núcleo: por HTTP (la PC) o en proceso (pruebas)."""
from __future__ import annotations

from typing import Protocol

import httpx

from ..errores import ErrorVtshow, InvarianteRota, NoAutenticado, NoEncontrado, Rechazado, SinPermiso


class ErrorRed(Exception):
    """La API no contestó (red, 5xx): se reintenta; el trabajo sigue siendo nuestro mientras el Núcleo lo diga."""


class ClienteCocina(Protocol):
    def tomar(self, dueno: str) -> dict | None: ...
    def ver(self, trabajo_id: int) -> dict: ...
    def latido(self, trabajo_id: int, dueno: str, fase: str | None = None) -> dict: ...
    def resultado(self, trabajo_id: int, dueno: str, **datos) -> dict: ...
    def canciones(self) -> list[dict]: ...
    def letra(self, personaje: str, cancion_id: int, lineas: list[dict]) -> dict: ...


_ERRORES = {401: NoAutenticado, 403: SinPermiso, 404: NoEncontrado, 409: InvarianteRota, 422: Rechazado}


class ClienteHttp:
    def __init__(self, base_url: str, token: str, cliente: httpx.Client | None = None, timeout_s: float = 30.0):
        self.http = cliente or httpx.Client(base_url=base_url, timeout=timeout_s)
        self.http.headers["Authorization"] = f"Bearer {token}"

    def _post(self, ruta: str, cuerpo: dict | None):
        try:
            r = self.http.post(ruta, json=cuerpo) if cuerpo is not None else self.http.get(ruta)
        except httpx.HTTPError as e:                       # red caída, tiempo agotado…
            raise ErrorRed(f"{type(e).__name__}: {e}") from e
        if r.status_code >= 500:
            raise ErrorRed(f"la API respondió {r.status_code}")
        if r.status_code >= 400:
            try:
                datos = r.json()
            except ValueError:
                datos = {}
            clase = _ERRORES.get(r.status_code, ErrorVtshow)
            raise clase(datos.get("codigo", f"http_{r.status_code}"), datos.get("detalle", r.text[:200]))
        return r.json()

    def tomar(self, dueno):
        return self._post("/v1/cocina/tomar", {"dueno": dueno})

    def ver(self, trabajo_id):
        return self._post(f"/v1/cocina/{trabajo_id}", None)

    def latido(self, trabajo_id, dueno, fase=None):
        return self._post(f"/v1/cocina/{trabajo_id}/latido", {"dueno": dueno, "fase": fase})

    def resultado(self, trabajo_id, dueno, **datos):
        return self._post(f"/v1/cocina/{trabajo_id}/resultado", {"dueno": dueno, **datos})

    def canciones(self):
        return self._post("/v1/cocina/canciones", None)

    def letra(self, personaje, cancion_id, lineas):
        return self._post(f"/v1/cocina/canciones/{personaje}/{cancion_id}/letra", {"letra": lineas})

    def yo(self) -> dict:
        r = self.http.get("/v1/yo")
        r.raise_for_status()
        return r.json()


class ClienteLocal:
    """Llama directo al Núcleo (pruebas y simulaciones)."""

    def __init__(self, nucleo):
        self.n = nucleo

    def tomar(self, dueno):
        return self.n.cocina_tomar(dueno)

    def ver(self, trabajo_id):
        t = self.n.anfitrion.trabajo(trabajo_id)
        return {k: t[k] for k in ("id", "estado", "lease_dueno", "personaje_slug", "cancion_ref")}

    def latido(self, trabajo_id, dueno, fase=None):
        return self.n.anfitrion.cocina_latido(trabajo_id, dueno, fase)

    def resultado(self, trabajo_id, dueno, **datos):
        return self.n.cocina_resultado(trabajo_id, dueno, **datos)

    def canciones(self):
        return self.n.cocina_canciones()

    def letra(self, personaje, cancion_id, lineas):
        return self.n.cocina_letra(personaje, cancion_id, lineas)
