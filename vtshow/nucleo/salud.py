"""Salud por ACTIVIDAD: un componente está vivo si terminó trabajo real hace poco.

Cada latido se guarda en la base y, si hay un monitor push de Uptime Kuma
configurado para ese componente, se reenvía. Si el componente deja de
trabajar, Kuma deja de recibir pushes y alarma por su cuenta; además el
Núcleo levanta su propia alarma, visible en el panel y para Muse.
"""
from __future__ import annotations

import threading
from typing import Protocol

from pydantic import BaseModel, Field

from ..db import Base, a_json, de_json
from ..reloj import Reloj, SEGUNDO


class ReportePod(BaseModel):
    """El estado del pod, tipado: lo que el Conductor del pod mide y el preflight cree.

    Antes era un `dict` libre y un valor mal puesto (p. ej. un `audio_db` que no es número)
    reventaba dentro del preflight y trababa la sesión. Con el modelo, un reporte mal
    formado se rechaza al entrar (la API responde 422 y `reportar_pod` lanza ValueError)
    y nunca llega a la base; lo que sí es número queda como número. Todos los campos son
    opcionales: lo que el pod no pudo medir va en None, y cada chequeo decide qué hace
    con un «no sé».

    Sin `extra="forbid"`, como los demás modelos de entrada de la API: una clave ajena se
    ignora y el cuerpo llega al handler, que es quien revisa el permiso (403). Con forbid,
    un cuerpo con una clave de más respondía 422 antes del permiso y la ruta parecía
    alcanzable para clientes que no son el Conductor (lo caza test_mcp).
    """
    pagina_ms: int | None = Field(None, ge=0)
    escena: str | None = Field(None, max_length=100)
    audio_db: float | None = Field(None, ge=-200.0, le=100.0)
    mediamtx: bool | None = None
    ffmpeg: bool | None = None


class Notificador(Protocol):
    def latido(self, componente: str, detalle: str | None) -> None:
        ...


class SinNotificador:
    def latido(self, componente: str, detalle: str | None) -> None:
        return None


class KumaPush:
    """Reenvía latidos a monitores push de Uptime Kuma (uno por componente)."""

    def __init__(self, urls: dict[str, str], reloj: Reloj, minimo_entre_pushes_ms: int = 20 * SEGUNDO):
        self.urls = urls
        self.reloj = reloj
        self.minimo = minimo_entre_pushes_ms
        self._ultimo: dict[str, int] = {}
        self._candado = threading.Lock()

    def latido(self, componente: str, detalle: str | None) -> None:
        url = self.urls.get(componente)
        if not url:
            return
        ahora = self.reloj.ahora()
        with self._candado:
            if ahora - self._ultimo.get(componente, -10**15) < self.minimo:
                return
            self._ultimo[componente] = ahora
        threading.Thread(target=self._enviar, args=(url, detalle), daemon=True).start()

    @staticmethod
    def _enviar(url: str, detalle: str | None) -> None:
        import httpx
        try:
            httpx.get(url, params={"status": "up", "msg": (detalle or "ok")[:200]}, timeout=5)
        except httpx.HTTPError:
            pass  # Kuma alarmará por ausencia de pushes; no tumbamos al Núcleo por esto.


class Salud:
    MINIMO_ENTRE_ESCRITURAS_MS = 5 * SEGUNDO

    def __init__(self, db: Base, reloj: Reloj, notificador: Notificador | None = None, prefijo: str | None = None):
        self.db = db
        self.reloj = reloj
        self.notificador = notificador or SinNotificador()
        self.prefijo = prefijo
        self._ultimo_escrito: dict[str, int] = {}

    def latido(self, componente: str, detalle: str | None = None) -> None:
        ahora = self.reloj.ahora()
        # Un Conductor que sondea cada 250 ms no debe escribir 4 veces por segundo.
        if ahora - self._ultimo_escrito.get(componente, -10**15) < self.MINIMO_ENTRE_ESCRITURAS_MS:
            return
        self._ultimo_escrito[componente] = ahora
        self.db.ejecutar(
            "INSERT INTO latidos (componente, ultimo_trabajo_en, detalle) VALUES (?, ?, ?) "
            "ON CONFLICT (componente) DO UPDATE SET ultimo_trabajo_en = excluded.ultimo_trabajo_en, "
            "detalle = excluded.detalle",
            (componente, ahora, detalle))
        self.resolver(f"sin-latido-{componente}")
        nombre = f"{self.prefijo}/{componente}" if self.prefijo else componente
        self.notificador.latido(nombre, detalle)

    def ultimo(self, componente: str) -> int | None:
        return self.db.valor("SELECT ultimo_trabajo_en FROM latidos WHERE componente = ?", (componente,))

    # ── el reporte del pod ────────────────────────────────────────

    def reportar_pod(self, reporte: "ReportePod | dict") -> None:
        """El Conductor del pod reporta su estado (página, escena, audio, salida) por su propio
        canal (endpoint `POST …/pod`, no el latido del Conductor: reportar no lo mantiene vivo).

        Se valida contra `ReportePod` antes de guardar: un reporte mal formado lanza ValueError
        aquí y no llega a la base. Vive como el detalle (JSON) del latido «pod»: es otro
        componente en la misma tabla, así que el sondeo de la fila del Conductor no lo pisa.
        Sin throttle de escritura: reporta cada ~30 s.
        """
        datos = reporte if isinstance(reporte, ReportePod) else ReportePod.model_validate(reporte)
        ahora = self.reloj.ahora()
        self.db.ejecutar(
            "INSERT INTO latidos (componente, ultimo_trabajo_en, detalle) VALUES ('pod', ?, ?) "
            "ON CONFLICT (componente) DO UPDATE SET ultimo_trabajo_en = excluded.ultimo_trabajo_en, "
            "detalle = excluded.detalle",
            (ahora, a_json(datos.model_dump())))

    def reporte_pod(self) -> tuple[ReportePod | None, int | None]:
        """(el último reporte del pod, hace cuánto llegó en ms). (None, None) si nunca reportó
        o si lo guardado no valida contra `ReportePod` (no debería pasar: se valida al entrar)."""
        fila = self.db.uno("SELECT ultimo_trabajo_en, detalle FROM latidos WHERE componente = 'pod'")
        if fila is None or not fila["detalle"]:
            return None, None
        datos = de_json(fila["detalle"], None)
        if not isinstance(datos, dict):
            return None, None
        try:
            return ReportePod.model_validate(datos), self.reloj.ahora() - fila["ultimo_trabajo_en"]
        except ValueError:
            return None, None

    def alarma(self, fuente: str, severidad: str, mensaje: str, clave: str | None = None) -> int | None:
        """Levanta una alarma. Con clave, una falla abierta no se duplica."""
        cur = self.db.ejecutar(
            "INSERT INTO alarmas (fuente, severidad, mensaje, creada_en, clave) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (clave) WHERE clave IS NOT NULL DO NOTHING",
            (fuente, severidad, mensaje, self.reloj.ahora(), clave))
        return cur.lastrowid if cur.rowcount else None

    def alarma_abierta(self, clave: str) -> bool:
        """¿Hay una alarma abierta con esa clave? Para no resolver (UPDATE) en cada línea sana."""
        return self.db.valor(
            "SELECT 1 FROM alarmas WHERE clave = ? AND resuelta_en IS NULL", (clave,)) is not None

    def resolver(self, clave: str) -> None:
        """Cierra la alarma abierta con esa clave y libera la clave para la próxima falla."""
        self.db.ejecutar(
            "UPDATE alarmas SET resuelta_en = ?, clave = clave || ':' || id "
            "WHERE clave = ? AND resuelta_en IS NULL",
            (self.reloj.ahora(), clave))

    def revisar(self, umbrales: dict[str, int]) -> list[str]:
        """Alarma por cada componente sin trabajo real dentro de su umbral (ms)."""
        ahora = self.reloj.ahora()
        caidos = []
        for componente, umbral in umbrales.items():
            ultimo = self.ultimo(componente)
            if ultimo is None or ahora - ultimo > umbral:
                caidos.append(componente)
                edad = "nunca" if ultimo is None else f"hace {(ahora - ultimo) // SEGUNDO} s"
                self.alarma("salud", "critica", f"{componente} sin trabajo real ({edad})",
                            clave=f"sin-latido-{componente}")
        return caidos

    def alarmas_abiertas(self) -> list[dict]:
        filas = self.db.todos(
            "SELECT id, fuente, severidad, mensaje, creada_en, reconocida_en FROM alarmas "
            "WHERE resuelta_en IS NULL AND reconocida_en IS NULL ORDER BY creada_en DESC")
        return [dict(f) for f in filas]

    def reconocer(self, alarma_id: int) -> None:
        self.db.ejecutar("UPDATE alarmas SET reconocida_en = ? WHERE id = ?", (self.reloj.ahora(), alarma_id))
