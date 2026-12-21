"""Cómo habla el Conductor con el Núcleo: en proceso (pruebas) o por HTTP (pod)."""
from __future__ import annotations

from typing import Protocol

import httpx

from ..errores import ErrorVtshow, InvarianteRota, NoAutenticado, NoEncontrado, Rechazado, SinPermiso


class ClienteNucleo(Protocol):
    def tomar(self, dueno: str, espera_ms: int = 0) -> dict | None: ...
    def latido(self, tarea_id: int, dueno: str) -> dict: ...
    def sonando(self, tarea_id: int, dueno: str) -> None: ...
    def paso_empezar(self, tarea_id: int, n: int, dueno: str) -> dict: ...
    def paso_verificar(self, tarea_id: int, n: int, dueno: str, evidencia: dict) -> dict: ...
    def paso_saltar(self, tarea_id: int, n: int, dueno: str, motivo: str) -> dict: ...
    def paso_fallar(self, tarea_id: int, n: int, dueno: str, error: str) -> dict: ...
    def terminar(self, tarea_id: int, dueno: str) -> dict: ...
    def fallar(self, tarea_id: int, dueno: str, error: str) -> dict: ...
    def reportar(self, severidad: str, mensaje: str) -> None: ...
    def reportar_pod(self, reporte: dict) -> dict: ...


class ClienteLocal:
    """Llama directo a la fila del personaje (simulaciones y pruebas)."""

    def __init__(self, personaje):
        self.p = personaje

    def tomar(self, dueno, espera_ms=0):
        if espera_ms:
            return self.p.fila.tomar_esperando(dueno, espera_ms)
        return self.p.fila.tomar(dueno)

    def latido(self, tarea_id, dueno):
        return self.p.fila.latido(tarea_id, dueno)

    def sonando(self, tarea_id, dueno):
        self.p.fila.marcar_sonando(tarea_id, dueno)

    def paso_empezar(self, tarea_id, n, dueno):
        return self.p.fila.paso_empezar(tarea_id, n, dueno)

    def paso_verificar(self, tarea_id, n, dueno, evidencia):
        return self.p.fila.paso_verificar(tarea_id, n, dueno, evidencia)

    def paso_saltar(self, tarea_id, n, dueno, motivo):
        return self.p.fila.paso_saltar(tarea_id, n, dueno, motivo)

    def paso_fallar(self, tarea_id, n, dueno, error):
        return self.p.fila.paso_fallar(tarea_id, n, dueno, error)

    def terminar(self, tarea_id, dueno):
        return self.p.fila.terminar(tarea_id, dueno)

    def fallar(self, tarea_id, dueno, error):
        return self.p.fila.fallar(tarea_id, dueno, error)

    def reportar(self, severidad, mensaje):
        self.p.salud.alarma("conductor", severidad, mensaje)

    def reportar_pod(self, reporte):
        self.p.salud.reportar_pod(reporte)
        s = self.p.fila.sesion_activa()
        return {"sesion": s["estado"] if s else None}


_ERRORES = {401: NoAutenticado, 403: SinPermiso, 404: NoEncontrado, 409: InvarianteRota, 422: Rechazado}


class ErrorServidor(ErrorVtshow):
    """El Núcleo respondió 5xx: es un tropiezo suyo (o de la red interna), no un rechazo a esta
    petición. Reintentar tras una espera tiene sentido; el Conductor lo trata como transitorio."""
    estado_http = 502


class ClienteHttp:
    """Cliente HTTP del Conductor contra la API del Núcleo."""

    def __init__(self, base_url: str, slug: str, token: str, cliente: httpx.Client | None = None,
                 timeout_s: float = 30.0):
        self.slug = slug
        self.http = cliente or httpx.Client(base_url=base_url, timeout=timeout_s)
        self.http.headers["Authorization"] = f"Bearer {token}"
        self._prefijo = f"/v1/personajes/{slug}"

    def _post(self, ruta: str, cuerpo: dict | None = None) -> dict | None:
        r = self.http.post(self._prefijo + ruta, json=cuerpo or {})
        if r.status_code == 204:
            return None
        if r.status_code >= 400:
            datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            clase = _ERRORES.get(r.status_code) or (ErrorServidor if r.status_code >= 500 else ErrorVtshow)
            raise clase(datos.get("codigo", f"http_{r.status_code}"), datos.get("detalle", r.text))
        return r.json()

    def tomar(self, dueno, espera_ms=0):
        return self._post("/fila/tomar", {"dueno": dueno, "espera_ms": espera_ms})

    def latido(self, tarea_id, dueno):
        return self._post(f"/tareas/{tarea_id}/latido", {"dueno": dueno})

    def sonando(self, tarea_id, dueno):
        self._post(f"/tareas/{tarea_id}/sonando", {"dueno": dueno})

    def paso_empezar(self, tarea_id, n, dueno):
        return self._post(f"/tareas/{tarea_id}/pasos/{n}/empezar", {"dueno": dueno})

    def paso_verificar(self, tarea_id, n, dueno, evidencia):
        return self._post(f"/tareas/{tarea_id}/pasos/{n}/verificar", {"dueno": dueno, "evidencia": evidencia})

    def paso_saltar(self, tarea_id, n, dueno, motivo):
        return self._post(f"/tareas/{tarea_id}/pasos/{n}/saltar", {"dueno": dueno, "motivo": motivo})

    def paso_fallar(self, tarea_id, n, dueno, error):
        return self._post(f"/tareas/{tarea_id}/pasos/{n}/fallar", {"dueno": dueno, "error": error})

    def terminar(self, tarea_id, dueno):
        return self._post(f"/tareas/{tarea_id}/terminar", {"dueno": dueno})

    def fallar(self, tarea_id, dueno, error):
        return self._post(f"/tareas/{tarea_id}/fallar", {"dueno": dueno, "error": error})

    def reportar(self, severidad, mensaje):
        self._post("/alarmas", {"severidad": severidad, "mensaje": mensaje})

    def reportar_pod(self, reporte):
        # Endpoint propio (`POST …/pod`), no el latido: reportar el estado del pod no debe
        # refrescar el latido del Conductor (un bucle principal colgado seguiría «vivo»).
        # La respuesta trae el estado de la sesión según el Núcleo (`{"sesion": …}`).
        return self._post("/pod", reporte)
