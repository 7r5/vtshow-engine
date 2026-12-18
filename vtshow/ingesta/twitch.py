"""El adaptador de Twitch: EventSub por WebSocket para leer y Helix para escribir.

Leer: EventSub (el protocolo oficial para chat nuevo) abre un WebSocket; la
sesión da un `session_id`, con él se crea la suscripción
`channel.chat.message` por Helix y cada notificación se convierte en un
evento `chat` del Núcleo con `mensaje_id` estable (el `message_id` de
Twitch): si EventSub lo reentrega tras una reconexión, el adaptador lo
reconoce en su registro y no lo vuelve a mandar, y si se le escapara, el
Núcleo deduplica por (`red`, `mensaje_id`).

Escribir: Helix `POST /helix/chat/messages`. Twitch limita el ritmo (20
mensajes cada 30 s para una cuenta normal; 100 si el bot es mod): el
`LimitadorRitmo` lo hace cumplir antes de cada envío. Y cada mensaje del
Núcleo se publica **a lo más una vez**: el id queda en un registro en disco
(`RegistroEnviados`) ANTES de avisar `enviado`, así que si el adaptador se
cae entre publicar y avisar, al volver no lo republica: avisa `enviado`
directamente.

Los susurros (DM) nunca son chat: este adaptador no se suscribe a
`user.whisper.message` y, si una notificación de ese tipo llegara, se
descarta. Los emotes no son texto: un mensaje hecho solo de emotes llega al
Núcleo con `es_emote`, igual que lo espera `vtshow/nucleo/eventos.py`.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

import httpx

from . import secretos
from .cliente import ClienteIngesta
from .secretos import Credenciales, ErrorTwitch

log = logging.getLogger("vtshow.ingesta.twitch")

RED = "twitch"
URL_EVENTSUB = "wss://eventsub.wss.twitch.tv/ws"
URL_HELIX = "https://api.twitch.tv/helix"
TIPO_CHAT = "channel.chat.message"
TIPO_SUSURRO = "user.whisper.message"
# Ritmo de salida de Twitch para mandar chat: 20 mensajes cada 30 s (cuenta
# normal). Si el bot es moderador del canal, Twitch permite 100; el tope de
# aquí es el seguro, el que vale para cualquier cuenta.
RITMO_MAX = 20
RITMO_VENTANA_S = 30.0
VISTOS_MAX = 5000


# ── conversión de notificaciones ──────────────────────────────────

def _ms_de_iso(texto: str | None) -> int | None:
    if not texto:
        return None
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def es_solo_emotes(evento_twitch: dict) -> bool:
    """¿El mensaje no trae texto, solo emotes? (los emotes no son texto)."""
    mensaje = evento_twitch.get("message") or {}
    fragmentos = mensaje.get("fragments") or []
    if fragmentos:
        return all(f.get("type") == "emote" for f in fragmentos)
    return not (mensaje.get("text") or evento_twitch.get("message_text") or "").strip()


def evento_desde_notificacion(notificacion: dict) -> dict | None:
    """Una notificación de EventSub → el `EventoIn` del Núcleo, o None si no es chat.

    Solo `channel.chat.message` es chat. Un susurro (`user.whisper.message`)
    es un DM: nunca se convierte, aunque trajera la misma forma.
    """
    suscripcion = notificacion.get("subscription") or {}
    tipo = suscripcion.get("type")
    if tipo == TIPO_SUSURRO:
        return None
    if tipo != TIPO_CHAT:
        return None
    ev = notificacion.get("event") or {}
    mensaje_id = ev.get("message_id")
    if not mensaje_id:
        return None
    mensaje = ev.get("message") or {}
    return {"red": RED, "tipo": "chat", "mensaje_id": str(mensaje_id),
            "usuario_id": str(ev.get("chatter_user_id") or ""), "usuario": ev.get("chatter_user_login") or "",
            "nombre": ev.get("chatter_user_name"), "texto": mensaje.get("text") or ev.get("message_text") or "",
            "ocurrio_en": _ms_de_iso(ev.get("timestamp")),
            "datos": {"es_emote": es_solo_emotes(ev), "message_type": ev.get("message_type"),
                      "broadcaster_id": ev.get("broadcaster_user_id")}}


# ── registros (deduplicar y no republicar) ────────────────────────

class RegistroVistos:
    """Los `mensaje_id` ya entregados al Núcleo en esta vida del proceso (acotado)."""

    def __init__(self, maximo: int = VISTOS_MAX):
        self.maximo = maximo
        self._vistos: OrderedDict[str, None] = OrderedDict()
        self._candado = threading.Lock()

    def registrar(self, mensaje_id: str) -> bool:
        """True si es nuevo (hay que entregarlo); False si ya se entregó."""
        with self._candado:
            if mensaje_id in self._vistos:
                return False
            self._vistos[mensaje_id] = None
            while len(self._vistos) > self.maximo:
                self._vistos.popitem(last=False)
            return True

    def olvidar(self, mensaje_id: str) -> None:
        """La entrega falló (red): no era visto; que la reentrega de Twitch lo traiga de nuevo."""
        with self._candado:
            self._vistos.pop(mensaje_id, None)


class RegistroEnviados:
    """Los ids de `mensajes_chat` ya publicados en Twitch, en disco: publicar es a lo más una vez.

    Se marca ANTES de avisar `enviado` al Núcleo. Si el proceso muere entre
    publicar y avisar, el lease del Núcleo vence y el mensaje vuelve a
    `tomar`: el adaptador ve el registro, no republica, y avisa `enviado`.
    """

    def __init__(self, ruta: Path):
        self.ruta = Path(ruta)
        self._ids: set[int] = set()
        self._candado = threading.Lock()
        try:
            self._ids = {int(x) for x in json.loads(self.ruta.read_text(encoding="utf-8"))}
        except (OSError, ValueError, TypeError):
            self._ids = set()

    def ya(self, mensaje_id: int) -> bool:
        with self._candado:
            return mensaje_id in self._ids

    def marcar(self, mensaje_id: int) -> None:
        with self._candado:
            self._ids.add(mensaje_id)
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.ruta.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(self._ids)), encoding="utf-8")
            tmp.replace(self.ruta)


# ── ritmo de salida ───────────────────────────────────────────────

class LimitadorRitmo:
    """Hace cumplir el ritmo de Twitch: a lo más `maximo` envíos por ventana, ni uno más."""

    def __init__(self, maximo: int = RITMO_MAX, ventana_s: float = RITMO_VENTANA_S,
                 reloj: Callable[[], float] = time.monotonic, dormir: Callable[[float], None] = time.sleep):
        self.maximo, self.ventana_s = maximo, ventana_s
        self._reloj, self._dormir = reloj, dormir
        self._envios: deque[float] = deque()
        self._candado = threading.Lock()

    def esperar(self) -> None:
        """Bloquea hasta que mandar un mensaje más no pase el ritmo; registra el envío."""
        with self._candado:
            while True:
                ahora = self._reloj()
                while self._envios and ahora - self._envios[0] >= self.ventana_s:
                    self._envios.popleft()
                if len(self._envios) < self.maximo:
                    self._envios.append(ahora)
                    return
                self._dormir(max(0.0, self.ventana_s - (ahora - self._envios[0])))


# ── Helix (suscribir y mandar) ────────────────────────────────────

class Helix:
    """Las dos llamadas a Helix que el adaptador necesita, con refresco de token ante un 401."""

    def __init__(self, cred: Credenciales, ruta_secretos: Path, *, cliente: httpx.Client | None = None,
                 base_url: str = URL_HELIX, url_token: str = secretos.URL_TOKEN):
        self.cred = cred
        self.ruta_secretos = Path(ruta_secretos)
        self.http = cliente or httpx.Client(timeout=30.0)
        self.base_url, self.url_token = base_url.rstrip("/"), url_token

    def _pedir(self, metodo: str, ruta: str, **kw) -> httpx.Response:
        for intento in (1, 2):
            try:
                r = self.http.request(metodo, self.base_url + ruta, headers=self.cred.encabezados(), **kw)
            except httpx.HTTPError as e:
                raise ErrorTwitch(secretos.ocultar(
                    f"sin red hacia Twitch ({type(e).__name__})", self.cred)) from None
            if r.status_code == 401 and intento == 1:      # token vencido: refrescar una vez y reintentar
                self.cred = secretos.refrescar(self.cred, self.ruta_secretos, cliente=self.http,
                                               url_token=self.url_token)
                continue
            if r.status_code == 429:
                raise ErrorTwitch("Twitch frenó el ritmo (HTTP 429); el mensaje no se mandó")
            if r.status_code >= 400:
                raise ErrorTwitch(secretos.ocultar(
                    f"Twitch respondió HTTP {r.status_code} en {ruta}", self.cred))
            return r
        raise ErrorTwitch("Twitch rechazó el token dos veces seguidas (HTTP 401)")

    def suscribir_chat(self, session_id: str) -> dict:
        r = self._pedir("POST", "/eventsub/subscriptions", json={
            "type": TIPO_CHAT, "version": "1",
            "condition": {"broadcaster_user_id": self.cred.broadcaster_id, "user_id": self.cred.bot_id},
            "transport": {"method": "websocket", "session_id": session_id}})
        return r.json()

    def mandar_chat(self, texto: str) -> dict:
        r = self._pedir("POST", "/chat/messages", json={
            "broadcaster_id": self.cred.broadcaster_id, "sender_id": self.cred.bot_id,
            "message": texto})
        try:
            datos = (r.json().get("data") or [{}])[0]
        except ValueError:
            datos = {}
        if datos.get("is_sent") is False:
            raise ErrorTwitch(f"Twitch no aceptó el mensaje ({datos.get('drop_reason', {}).get('code', 'sin código')})")
        return datos


# ── EventSub por WebSocket ────────────────────────────────────────

class ConexionWS(Protocol):
    def recibir(self) -> str | None: ...
    def cerrar(self) -> None: ...


class TransporteWS(Protocol):
    def conectar(self, url: str) -> ConexionWS: ...


class TransporteWebsockets:
    """El transporte de verdad, con la librería `websockets` (cliente síncrono)."""

    def conectar(self, url: str) -> ConexionWS:
        from websockets.sync.client import connect
        return _ConexionWebsockets(connect(url, open_timeout=30, close_timeout=5))


class _ConexionWebsockets:
    def __init__(self, ws):
        self.ws = ws

    def recibir(self) -> str | None:
        try:
            return self.ws.recv(timeout=60)
        except TimeoutError:
            return None

    def cerrar(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class SesionEventSub:
    """Una sesión de EventSub: saluda, se suscribe (solo la primera vez) y despacha notificaciones.

    En una reconexión pedida por Twitch (`session_reconnect`) las
    suscripciones migran solas a la sesión nueva: NO se vuelve a suscribir.
    El registro de vistos vive en el adaptador, así que una reentrega tras la
    reconexión no duplica el evento en el Núcleo.
    """

    def __init__(self, helix: Helix, entregar: Callable[[dict], None], vistos: RegistroVistos):
        self.helix, self.entregar, self.vistos = helix, entregar, vistos
        self.session_id: str | None = None
        self.keepalive_s: int | None = None
        self._suscrito = False
        self.url_reconexion: str | None = None

    def procesar(self, crudo: str) -> str:
        """Procesa un mensaje del WebSocket. Regresa qué pasó: welcome, keepalive, evento, reconectar, otro."""
        try:
            mensaje = json.loads(crudo)
        except ValueError:
            return "otro"
        metadata = mensaje.get("metadata") or {}
        payload = mensaje.get("payload") or {}
        tipo = metadata.get("message_type")
        if tipo == "session_welcome":
            sesion = payload.get("session") or {}
            self.session_id = sesion.get("id")
            self.keepalive_s = sesion.get("keepalive_timeout_seconds")
            if not self._suscrito:
                if not self.session_id:
                    raise ErrorTwitch("la sesión de EventSub llegó sin id; no puedo suscribir el chat")
                self.helix.suscribir_chat(self.session_id)
                self._suscrito = True
            return "welcome"
        if tipo == "session_keepalive":
            return "keepalive"
        if tipo == "session_reconnect":
            self.url_reconexion = (payload.get("session") or {}).get("reconnect_url")
            return "reconectar"
        if tipo == "revocation":
            sub = payload.get("subscription") or {}
            log.error("EventSub revocó la suscripción %s (%s)", sub.get("type"), sub.get("status"))
            return "otro"
        if tipo == "notification":
            evento = evento_desde_notificacion(payload)
            if evento is None:
                return "otro"
            if not self.vistos.registrar(evento["mensaje_id"]):
                log.debug("evento reentregado por Twitch (mensaje %s): no se duplica", evento["mensaje_id"])
                return "evento"
            try:
                self.entregar(evento)
            except Exception:
                self.vistos.olvidar(evento["mensaje_id"])
                raise
            return "evento"
        return "otro"


# ── el adaptador entero ───────────────────────────────────────────

class AdaptadorTwitch:
    """Lee el chat de Twitch hacia el Núcleo y publica lo que el Núcleo entrega, en dos bucles."""

    def __init__(self, cliente: ClienteIngesta, helix: Helix, *, dueno: str = "ingesta-twitch",
                 transporte: TransporteWS | None = None, url_eventsub: str = URL_EVENTSUB,
                 ritmo: LimitadorRitmo | None = None, vistos: RegistroVistos | None = None,
                 enviados: RegistroEnviados | None = None, espera_salida_ms: int = 20_000):
        self.cliente, self.helix, self.dueno = cliente, helix, dueno
        self.transporte = transporte or TransporteWebsockets()
        self.url_eventsub = url_eventsub
        self.ritmo = ritmo or LimitadorRitmo()
        self.vistos = vistos or RegistroVistos()
        self.enviados = enviados
        self.espera_salida_ms = espera_salida_ms
        self.sesion = SesionEventSub(helix, self._entregar, self.vistos)
        self.parar = threading.Event()

    # entrada ──────────────────────────────────────────────────────

    def _entregar(self, evento: dict) -> None:
        self.cliente.evento(evento)

    def bucle_entrada(self, max_mensajes: int | None = None) -> int:
        """Conecta, procesa mensajes y reconecta cuando Twitch lo pide. Regresa los mensajes procesados."""
        procesados, url = 0, self.url_eventsub
        while not self.parar.is_set():
            conexion = self.transporte.conectar(url)
            url = self.url_eventsub
            try:
                while not self.parar.is_set():
                    crudo = conexion.recibir()
                    if crudo is None:                       # silencio: keepalive vencido, se reconecta abajo
                        if self.sesion.keepalive_s is not None:
                            break
                        continue
                    resultado = self.sesion.procesar(crudo)
                    procesados += 1
                    if resultado == "reconectar":
                        url = self.sesion.url_reconexion or self.url_eventsub
                        break
                    if max_mensajes is not None and procesados >= max_mensajes:
                        return procesados
            finally:
                conexion.cerrar()
            if max_mensajes is not None and procesados >= max_mensajes:
                return procesados
        return procesados

    # salida ───────────────────────────────────────────────────────

    def paso_salida(self) -> bool:
        """Toma un mensaje del Núcleo (long-poll), lo publica a lo más una vez y avisa. True si tomó uno."""
        mensaje = self.cliente.chat_tomar(self.dueno, RED, self.espera_salida_ms)
        if not mensaje:
            return False
        mid = int(mensaje["id"])
        if self.enviados is not None and self.enviados.ya(mid):
            self.cliente.chat_enviado(mid, self.dueno)      # ya se publicó antes de una caída: no se repite
            return True
        self.ritmo.esperar()
        try:
            self.helix.mandar_chat(mensaje["texto"])
        except ErrorTwitch as e:
            self.cliente.chat_fallido(mid, self.dueno, secretos.ocultar(str(e), self.helix.cred))
            return True
        if self.enviados is not None:
            self.enviados.marcar(mid)                       # ANTES de avisar: si caemos aquí, no se republica
        self.cliente.chat_enviado(mid, self.dueno)
        return True

    def bucle_salida(self, max_pasos: int | None = None) -> int:
        pasos = 0
        while not self.parar.is_set() and (max_pasos is None or pasos < max_pasos):
            try:
                self.paso_salida()
            except Exception:                               # un fallo de red no tumba la salida; el lease decide
                log.exception("falló un paso de salida; sigo")
                self.parar.wait(1.0)
            pasos += 1
        return pasos
