"""Con quién habla el Cerebro: el Núcleo en proceso (simulación y pruebas) o por HTTP (el servicio real).

Las dos caras hacen lo mismo con las mismas reglas: el Cerebro nunca toca la base. Todo lo que quiere decir
pasa por `proponer`, `respuesta_texto` o `redactar`, y el Núcleo revisa cada línea igual que siempre.
"""
from __future__ import annotations

from typing import Protocol

import httpx

from ..conductor.cliente import _ERRORES
from ..errores import ErrorVtshow, Rechazado
from ..nucleo import cerebro, consumo, redacciones
from ..nucleo.personaje import NucleoPersonaje


class Backend(Protocol):
    def config(self) -> dict: ...
    def contexto(self) -> dict: ...
    def proponer(self, **cuerpo) -> int | None: ...
    def respuesta_texto(self, *, texto: str, clave: str, atiende: list[int]) -> list[int]: ...
    def redacciones(self, espera_ms: int = 0) -> list[dict]: ...
    def redactar(self, redaccion_id: int, texto: str, intento: int) -> dict: ...
    def presupuesto(self, estimado_microusd: int) -> dict: ...
    def consumo(self, **fila) -> dict: ...
    def alarma(self, severidad: str, mensaje: str, clave: str | None = None) -> None: ...
    def resolver_alarma(self, clave: str) -> None: ...
    def latido(self, detalle: str) -> None: ...
    def precalentar_voz(self, textos: list[str]) -> dict | None: ...


class BackendLocal:
    """El Núcleo en el mismo proceso: así corre la simulación con las mismas reglas que en producción."""

    def __init__(self, p: NucleoPersonaje, cerebro=None, voz=None):
        self.p = p
        self.cerebro = cerebro                  # un perfil distinto al que está en uso (para probar el otro LLM)
        self.voz = voz                          # el servicio de voz de este proceso, si lo hay (simulación con --voz)

    def config(self) -> dict:
        return (self.cerebro or self.p.paquete.cerebro).model_dump(mode="json")

    def contexto(self) -> dict:
        return cerebro.contexto(self.p)

    def proponer(self, **cuerpo) -> int | None:
        return cerebro.proponer(self.p, **cuerpo) or None

    def respuesta_texto(self, *, texto: str, clave: str, atiende: list[int]) -> list[int]:
        return cerebro.responder_por_texto(self.p, texto=texto, clave=clave, atiende=atiende)

    def redacciones(self, espera_ms: int = 0) -> list[dict]:
        return redacciones.esperar(self.p, espera_ms) if espera_ms else redacciones.pendientes(self.p)

    def redactar(self, redaccion_id: int, texto: str, intento: int) -> dict:
        return redacciones.cumplir(self.p, redaccion_id, texto=texto, intento=intento)

    def presupuesto(self, estimado_microusd: int) -> dict:
        return consumo.estado(self.p, max(estimado_microusd, 0))

    def consumo(self, **fila) -> dict:
        return consumo.registrar(self.p, **fila)

    def alarma(self, severidad: str, mensaje: str, clave: str | None = None) -> None:
        self.p.salud.alarma("cerebro", severidad, consumo.LLAVE.sub("«key»", mensaje),
                            clave=f"cerebro-{clave}" if clave else None)

    def resolver_alarma(self, clave: str) -> None:
        self.p.salud.resolver(f"cerebro-{clave}")

    def latido(self, detalle: str) -> None:
        self.p.salud.latido("cerebro", detalle)

    def precalentar_voz(self, textos: list[str]) -> dict | None:
        """None = aquí no hay voz que precalentar (la simulación sin `--voz`)."""
        if self.voz is None:
            return None
        return {"sintetizadas": self.voz.precalentar([(t, None, None) for t in textos]), "omitidas": 0}


class BackendHttp:
    """La API del Núcleo, con el token del cliente «cerebro». Es lo único que el servicio real sabe del show."""

    def __init__(self, base_url: str, slug: str, token: str, *, http: httpx.Client | None = None,
                 espera_s: float = 30.0):
        self.http = http or httpx.Client(base_url=base_url, timeout=espera_s)
        self.http.headers["Authorization"] = f"Bearer {token}"
        self._prefijo = f"/v1/personajes/{slug}"

    def _llamar(self, metodo: str, ruta: str, **kw):
        r = self.http.request(metodo, self._prefijo + ruta, **kw)
        if r.status_code >= 400:
            datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            clase = _ERRORES.get(r.status_code, ErrorVtshow)
            raise clase(datos.get("codigo", f"http_{r.status_code}"), datos.get("detalle", ""))
        return r.json() if r.content else None

    def config(self) -> dict:
        return self._llamar("GET", "/cerebro/config")

    def contexto(self) -> dict:
        return self._llamar("GET", "/contexto")

    def proponer(self, **cuerpo) -> int | None:
        return self._llamar("POST", "/propuestas", json=cuerpo)["tarea_id"]

    def respuesta_texto(self, *, texto: str, clave: str, atiende: list[int]) -> list[int]:
        return self._llamar("POST", "/respuestas_texto", json={"texto": texto, "clave": clave, "atiende": atiende})["mensajes"]

    def redacciones(self, espera_ms: int = 0) -> list[dict]:
        return self._llamar("GET", "/redacciones", params={"espera_ms": espera_ms})

    def redactar(self, redaccion_id: int, texto: str, intento: int) -> dict:
        return self._llamar("POST", f"/redacciones/{redaccion_id}", json={"texto": texto, "intento": intento})

    def presupuesto(self, estimado_microusd: int) -> dict:
        return self._llamar("GET", "/presupuesto", params={"estimado_microusd": max(estimado_microusd, 0)})

    def consumo(self, **fila) -> dict:
        return self._llamar("POST", "/consumo", json={
            "proposito": fila["proposito"], "modelo": fila["modelo"], "resultado": fila["resultado"],
            "http_estado": fila.get("http_estado"), "entrada_tokens": fila.get("entrada", 0),
            "cacheados_tokens": fila.get("cacheados", 0), "escritos_tokens": fila.get("escritos", 0),
            "salida_tokens": fila.get("salida", 0),
            "detalle": fila.get("detalle")})

    def alarma(self, severidad: str, mensaje: str, clave: str | None = None) -> None:
        self._llamar("POST", "/cerebro/alarmas", json={"severidad": severidad, "mensaje": mensaje[:500], "clave": clave})

    def resolver_alarma(self, clave: str) -> None:
        self._llamar("POST", "/cerebro/alarmas/resolver", json={"clave": clave})

    def latido(self, detalle: str) -> None:
        self._llamar("POST", "/latido", json={"componente": "cerebro", "detalle": detalle[:200]})

    def precalentar_voz(self, textos: list[str]) -> dict | None:
        """Le pide a la voz del Núcleo que deje listo el audio de estas líneas (sin filtro: lo que cuesta es la voz
        limpia; el filtro se aplica después, gratis). Regresa {"sintetizadas": n, "omitidas": n}."""
        return self._llamar("POST", "/voz/precalentar", json={"lineas": [{"texto": t} for t in textos]})


__all__ = ["Backend", "BackendLocal", "BackendHttp", "Rechazado"]
