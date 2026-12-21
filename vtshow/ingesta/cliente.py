"""Cómo habla la ingesta con el Núcleo: por HTTP (el NAS) o en proceso (pruebas).

Es el mismo contrato que usan la cocina y el Conductor: el token del cliente
«ingesta» (alcances `eventos` y `chat`) y, si la API no contesta, `ErrorRed`:
se reintenta sin duplicar, porque el Núcleo deduplica los eventos por
(`red`, `mensaje_id`) y los mensajes salientes van con lease.
"""
from __future__ import annotations

from typing import Protocol

import httpx

from ..cocina.cliente import ErrorRed
from ..errores import ErrorVtshow, InvarianteRota, NoAutenticado, NoEncontrado, Rechazado, SinPermiso
from ..nucleo import consumo

__all__ = ["ClienteIngesta", "ClienteHttp", "ClienteLocal", "ErrorRed"]

_ERRORES = {401: NoAutenticado, 403: SinPermiso, 404: NoEncontrado, 409: InvarianteRota, 422: Rechazado}


class ClienteIngesta(Protocol):
    def evento(self, evento: dict) -> dict: ...
    def chat_tomar(self, dueno: str, red: str, espera_ms: int = 0) -> dict | None: ...
    def chat_enviado(self, mensaje_id: int, dueno: str) -> dict: ...
    def chat_fallido(self, mensaje_id: int, dueno: str, error: str) -> dict: ...
    def latido(self, detalle: str | None = None) -> dict: ...
    def alarma(self, severidad: str, mensaje: str, clave: str | None = None) -> dict: ...
    def resolver_alarma(self, clave: str) -> dict: ...
    def audiencia(self, red: str, espectadores: int) -> dict: ...


class ClienteHttp:
    def __init__(self, base_url: str, slug: str, token: str, cliente: httpx.Client | None = None,
                 timeout_s: float = 35.0):
        self.slug = slug
        self.http = cliente or httpx.Client(base_url=base_url, timeout=timeout_s)
        self.http.headers["Authorization"] = f"Bearer {token}"
        self._prefijo = f"/v1/personajes/{slug}"

    def _post(self, ruta: str, cuerpo: dict | None = None) -> dict | None:
        try:
            r = self.http.post(self._prefijo + ruta, json=cuerpo or {})
        except httpx.HTTPError as e:                       # red caída, tiempo agotado…
            raise ErrorRed(f"{type(e).__name__}: {e}") from e
        if r.status_code == 204:
            return None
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

    def evento(self, evento):
        return self._post("/eventos", dict(evento))

    def chat_tomar(self, dueno, red, espera_ms=0):
        return self._post("/chat/tomar", {"dueno": dueno, "red": red, "espera_ms": espera_ms})

    def chat_enviado(self, mensaje_id, dueno):
        return self._post(f"/chat/{mensaje_id}/enviado", {"dueno": dueno})

    def chat_fallido(self, mensaje_id, dueno, error):
        return self._post(f"/chat/{mensaje_id}/fallido", {"dueno": dueno, "error": str(error)[:500]})

    def latido(self, detalle=None):
        return self._post("/latido", {"componente": "ingesta", "detalle": detalle})

    def alarma(self, severidad, mensaje, clave=None):
        return self._post("/ingesta/alarmas", {"severidad": severidad, "mensaje": str(mensaje)[:500],
                                               "clave": clave})

    def resolver_alarma(self, clave):
        return self._post("/ingesta/alarmas/resolver", {"clave": clave})

    def audiencia(self, red, espectadores):
        return self._post("/audiencia", {"red": red, "espectadores": espectadores})


class ClienteLocal:
    """Llama directo al Núcleo (pruebas y simulaciones)."""

    def __init__(self, personaje):
        self.p = personaje

    def evento(self, evento):
        from ..nucleo.eventos import Evento, procesar
        return procesar(self.p, Evento(**evento))

    def chat_tomar(self, dueno, red, espera_ms=0):
        from ..nucleo import chat
        if espera_ms:
            return chat.tomar_esperando(self.p, dueno, red, espera_ms)
        return chat.tomar(self.p, dueno, red)

    def chat_enviado(self, mensaje_id, dueno):
        from ..nucleo import chat
        return chat.enviado(self.p, mensaje_id, dueno)

    def chat_fallido(self, mensaje_id, dueno, error):
        from ..nucleo import chat
        return chat.fallido(self.p, mensaje_id, dueno, str(error)[:500])

    def latido(self, detalle=None):
        self.p.salud.latido("ingesta", detalle)
        return {"ok": True}

    def alarma(self, severidad, mensaje, clave=None):
        mensaje = consumo.LLAVE.sub("«key»", str(mensaje))
        clave = f"ingesta-{clave}" if clave else None
        return {"alarma_id": self.p.salud.alarma("ingesta", severidad, mensaje, clave=clave)}

    def resolver_alarma(self, clave):
        self.p.salud.resolver(f"ingesta-{clave}")
        return {"ok": True}

    def audiencia(self, red, espectadores):
        from ..nucleo import ritmo
        ritmo.registrar_audiencia(self.p, red, espectadores)
        return {"ok": True}
