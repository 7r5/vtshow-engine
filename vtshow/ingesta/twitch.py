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
Núcleo se publica **a lo más una vez**: el id queda marcado «en vuelo» en el
registro en disco (`RegistroEnviados`, escritura atómica) ANTES de llamar a
Helix, y como enviado en el mismo registro tras publicar, ANTES de avisar
`enviado`; así que si la respuesta de Helix se pierde o el adaptador se cae
(o el proceso se reinicia) entre publicar y avisar, al volver no lo
republica: avisa `enviado` directamente.

Los susurros (DM) nunca son chat: este adaptador no se suscribe a
`user.whisper.message` y, si una notificación de ese tipo llegara, se
descarta. Los emotes no son texto: un mensaje hecho solo de emotes llega al
Núcleo con `es_emote`, igual que lo espera `vtshow/nucleo/eventos.py`.
"""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

import httpx

from . import secretos
from .cliente import ClienteIngesta, ErrorRed
from .secretos import Credenciales, ErrorIrreparable, ErrorTwitch

log = logging.getLogger("vtshow.ingesta.twitch")


class ConexionCerrada(Exception):
    """El WebSocket de EventSub se cerró (o murió): toca reconectar en fresco y volver a suscribir."""


class EnvioInseguro(ErrorTwitch):
    """La llamada a Helix no tuvo respuesta (tiempo agotado, red caída): el mensaje pudo salir o no."""

RED = "twitch"
URL_EVENTSUB = "wss://eventsub.wss.twitch.tv/ws"
URL_HELIX = "https://api.twitch.tv/helix"
TIPO_CHAT = "channel.chat.message"
TIPO_SUSURRO = "user.whisper.message"
TIPO_FOLLOW = "channel.follow"
TIPO_SUB = "channel.subscribe"
TIPO_SUB_REGALO = "channel.subscription.gift"
TIPO_SUB_MENSAJE = "channel.subscription.message"
TIPO_BITS = "channel.cheer"
TIPO_RAID = "channel.raid"
TIPO_CANJE = "channel.channel_points_custom_reward_redemption.add"
TIPO_AUTOMOD = "automod.message.hold"
# Ritmo de salida de Twitch para mandar chat: 20 mensajes cada 30 s (cuenta
# normal). Si el bot es moderador del canal, Twitch permite 100; el tope de
# aquí es el seguro, el que vale para cualquier cuenta.
RITMO_MAX = 20
RITMO_VENTANA_S = 30.0
VISTOS_MAX = 5000
# El silencio máximo de una conexión es el keepalive que anuncia la sesión más este margen:
# con un timeout fijo de 60 s, un socket muerto tardaba hasta un minuto en notarse.
MARGEN_KEEPALIVE_S = 10.0
# La reconexión de la entrada espera con retroceso exponencial y jitter
# (#35): tras una caída general, miles de clientes no deben reconectar a la
# vez, y un servidor que acepta y cierra no debe recibir una conexión por
# microsegundo. La espera se reinicia tras un welcome con suscripción buena.
ESPERA_RECONEXION_MAX_S = 60.0


def espera_con_jitter(espera: float, aleatorio: float) -> float:
    """La espera de reconexión con jitter: entre la mitad y la espera entera.

    `aleatorio` es un número en [0, 1) ya sorteado (inyectable en pruebas).
    """
    return espera / 2 + aleatorio * espera / 2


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


def _base(ev: dict, *, tipo_nucleo: str, mensaje_id: str, prefijo_usuario: str = "user",
          texto: str | None = None, ocurrio: str | None = None, datos: dict | None = None) -> dict:
    if ev.get("is_anonymous"):
        # Un cheer o regalo anónimo trae los campos de usuario en null: sin esto
        # el Núcleo revienta (CHECK de nombre_publico) y el evento se pierde.
        # Todos los anónimos comparten UNA identidad fija, «Anónimo».
        return {"red": RED, "tipo": tipo_nucleo, "mensaje_id": str(mensaje_id),
                "usuario_id": "anonimo", "usuario": "anonimo", "nombre": "Anónimo",
                "texto": texto, "ocurrio_en": _ms_de_iso(ocurrio), "datos": datos or {}}
    return {"red": RED, "tipo": tipo_nucleo, "mensaje_id": str(mensaje_id),
            "usuario_id": str(ev.get(f"{prefijo_usuario}_id") or ""),
            "usuario": ev.get(f"{prefijo_usuario}_login") or "",
            "nombre": ev.get(f"{prefijo_usuario}_name"),
            "texto": texto, "ocurrio_en": _ms_de_iso(ocurrio),
            "datos": datos or {}}


def evento_desde_notificacion(notificacion: dict, mensaje_id_meta: str | None = None) -> dict | None:
    """Una notificación de EventSub → el `EventoIn` del Núcleo, o None si no se convierte.

    Se convierten el chat y los eventos de comunidad/dinero del #33: follows,
    subs (nuevas, de regalo y con mensaje), bits, raids, canjes de puntos y
    mensajes retenidos por AutoMod. Un susurro (`user.whisper.message`) es un
    DM: nunca se convierte, aunque trajera la misma forma.

    Idempotencia: el `mensaje_id` del Núcleo es, por orden, el id propio del
    evento cuando lo trae (el `message_id` del chat y del retenido, el `id`
    del canje) o el `message_id` de la metadata de EventSub (una reentrega
    trae el mismo, así que el registro de vistos y el Núcleo deduplican).
    Sin ninguno de los dos, el evento no se puede deduplicar: no se convierte.
    """
    suscripcion = notificacion.get("subscription") or {}
    tipo = suscripcion.get("type")
    if tipo == TIPO_SUSURRO:
        return None
    ev = notificacion.get("event") or {}
    if tipo == TIPO_CHAT:
        mensaje_id = ev.get("message_id")
        if not mensaje_id:
            return None
        mensaje = ev.get("message") or {}
        return _base(ev, tipo_nucleo="chat", mensaje_id=mensaje_id, prefijo_usuario="chatter_user",
                     texto=mensaje.get("text") or ev.get("message_text") or "",
                     ocurrio=ev.get("timestamp"),
                     datos={"es_emote": es_solo_emotes(ev), "message_type": ev.get("message_type"),
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_AUTOMOD:
        mensaje_id = ev.get("message_id")
        if not mensaje_id:
            return None
        mensaje = ev.get("message") or {}
        # En la v2 la categoría vive dentro de `automod` y el motivo en `reason`;
        # en la v1 la categoría va suelta. Se leen las dos formas.
        automod = ev.get("automod") or {}
        # Prefijo `automod:`: si un mod aprueba el retenido, el chat aprobado puede
        # traer el MISMO message_id; sin prefijo se descartaría como duplicado.
        return _base(ev, tipo_nucleo="automod_retenido", mensaje_id=f"automod:{mensaje_id}",
                     texto=mensaje.get("text") or "", ocurrio=ev.get("held_at"),
                     datos={"categoria": ev.get("category") or automod.get("category"),
                            "motivo": ev.get("reason"),
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_CANJE:
        canje_id = ev.get("id")
        if not canje_id:
            return None
        recompensa = ev.get("reward") or {}
        return _base(ev, tipo_nucleo="canje", mensaje_id=canje_id,
                     texto=ev.get("user_input") or None, ocurrio=ev.get("redeemed_at"),
                     datos={"recompensa": recompensa.get("title"), "recompensa_id": recompensa.get("id"),
                            "cantidad": recompensa.get("cost"), "estado": ev.get("status"),
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    # El resto no trae id propio: manda el de la metadata de la notificación.
    if not mensaje_id_meta:
        return None
    if tipo == TIPO_FOLLOW:
        return _base(ev, tipo_nucleo="follow", mensaje_id=mensaje_id_meta,
                     ocurrio=ev.get("followed_at"),
                     datos={"broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_SUB:
        if ev.get("is_gift"):
            # Twitch manda un channel.subscribe con is_gift=true POR CADA receptor
            # del regalo: convertirlos daría una alerta por receptor. El agradecimiento
            # es el del evento de regalo (channel.subscription.gift), con su cantidad.
            return None
        return _base(ev, tipo_nucleo="sub", mensaje_id=mensaje_id_meta,
                     datos={"tier": ev.get("tier"), "es_regalo": False,
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_SUB_REGALO:
        return _base(ev, tipo_nucleo="sub", mensaje_id=mensaje_id_meta,
                     datos={"tier": ev.get("tier"), "es_regalo": True, "cantidad": ev.get("total"),
                            "total_acumulado": ev.get("cumulative_total"),
                            "anonimo": bool(ev.get("is_anonymous")),
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_SUB_MENSAJE:
        mensaje = ev.get("message") or {}
        return _base(ev, tipo_nucleo="sub", mensaje_id=mensaje_id_meta,
                     texto=mensaje.get("text") or None,
                     datos={"tier": ev.get("tier"), "es_regalo": False,
                            "meses": ev.get("cumulative_months"), "racha_meses": ev.get("streak_months"),
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_BITS:
        return _base(ev, tipo_nucleo="bits", mensaje_id=mensaje_id_meta,
                     texto=ev.get("message") or None,
                     datos={"cantidad": ev.get("bits"), "anonimo": bool(ev.get("is_anonymous")),
                            "broadcaster_id": ev.get("broadcaster_user_id")})
    if tipo == TIPO_RAID:
        return _base(ev, tipo_nucleo="raid", mensaje_id=mensaje_id_meta, prefijo_usuario="from_broadcaster_user",
                     datos={"cantidad": ev.get("viewers"),
                            "broadcaster_id": ev.get("to_broadcaster_user_id")})
    return None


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

    Los ids «en vuelo» (intentados sin respuesta segura) viven en el MISMO
    archivo JSON, con escritura atómica, y se guardan ANTES de llamar a
    Helix: si el proceso se reinicia tras perder la respuesta, o cae entre
    `mandar_chat` y `marcar`, el registro nuevo sobre el mismo archivo sigue
    viendo el id en vuelo y no lo republica. El formato en disco es
    `{"enviados": [...], "en_vuelo": [...]}`; se sigue leyendo el formato
    viejo (una lista suelta de ids enviados) para no perder el registro de
    un despliegue anterior.
    """

    def __init__(self, ruta: Path):
        self.ruta = Path(ruta)
        self._ids: set[int] = set()
        self._en_vuelo: set[int] = set()
        self._candado = threading.Lock()
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            datos = None
        try:
            if isinstance(datos, dict):
                self._ids = {int(x) for x in datos.get("enviados") or []}
                self._en_vuelo = {int(x) for x in datos.get("en_vuelo") or []} - self._ids
            elif isinstance(datos, list):
                self._ids = {int(x) for x in datos}
        except (ValueError, TypeError):
            self._ids, self._en_vuelo = set(), set()

    def _guardar(self) -> None:
        """Escribe ambos conjuntos al JSON, atómico (tmp + replace). Se llama con el candado tomado."""
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enviados": sorted(self._ids),
                                   "en_vuelo": sorted(self._en_vuelo)}), encoding="utf-8")
        tmp.replace(self.ruta)

    def ya(self, mensaje_id: int) -> bool:
        with self._candado:
            return mensaje_id in self._ids

    def en_vuelo(self, mensaje_id: int) -> bool:
        """¿Ya se intentó publicar este id y la respuesta se perdió? Pudo salir: no se reenvía."""
        with self._candado:
            return mensaje_id in self._en_vuelo

    def marcar_en_vuelo(self, mensaje_id: int) -> None:
        """Se marca Y SE GUARDA EN DISCO antes de llamar a Helix: si la respuesta se
        pierde y el proceso se reinicia, el id ya consta como intentado en el archivo."""
        with self._candado:
            self._en_vuelo.add(mensaje_id)
            self._guardar()

    def olvidar_en_vuelo(self, mensaje_id: int) -> None:
        """Twitch rechazó el mensaje con respuesta clara (no salió): un reintento sí puede reenviar.
        El olvido también se guarda: si no, tras un reinicio el id seguiría en vuelo en disco."""
        with self._candado:
            self._en_vuelo.discard(mensaje_id)
            self._guardar()

    def marcar(self, mensaje_id: int) -> None:
        with self._candado:
            self._ids.add(mensaje_id)
            self._en_vuelo.discard(mensaje_id)
            self._guardar()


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
        self._candado_refresco = threading.Lock()

    def _pedir(self, metodo: str, ruta: str, *, canal: bool = False, aviso_429: str = "el mensaje no se mandó", **kw) -> httpx.Response:
        """Una llamada a Helix con el token que le toca: el del bot por defecto, el
        del canal con `canal=True` (subs, bits y canjes lo exigen; ver la tabla)."""
        for intento in (1, 2):
            cred_usada = self.cred
            encabezados = cred_usada.encabezados_canal() if canal else cred_usada.encabezados()
            try:
                r = self.http.request(metodo, self.base_url + ruta, headers=encabezados, **kw)
            except httpx.HTTPError as e:
                raise EnvioInseguro(secretos.ocultar(
                    f"sin red hacia Twitch ({type(e).__name__})", self.cred)) from None
            if r.status_code == 401 and intento == 1:      # token vencido: refrescar una vez y reintentar
                # Helix lo comparten el hilo de entrada y el de salida, y el refresh_token es
                # rotativo: dos refrescos a la vez con el mismo token viejo quemarían el par.
                # Con candado y doble chequeo: si otro hilo ya refrescó, se reintenta con el nuevo.
                with self._candado_refresco:
                    if self.cred is cred_usada:
                        self.cred = secretos.refrescar(self.cred, self.ruta_secretos, cliente=self.http,
                                                       url_token=self.url_token, para_canal=canal)
                continue
            if r.status_code == 429:
                raise ErrorTwitch(f"Twitch frenó el ritmo (HTTP 429); {aviso_429}")
            if r.status_code >= 400:
                raise ErrorTwitch(secretos.ocultar(
                    f"Twitch respondió HTTP {r.status_code} en {ruta}", self.cred))
            return r
        raise ErrorTwitch("Twitch rechazó el token dos veces seguidas (HTTP 401)")

    def _suscribir(self, session_id: str, tipo: str, version: str, condicion: dict,
                   *, canal: bool = False) -> dict:
        r = self._pedir("POST", "/eventsub/subscriptions", canal=canal, aviso_429="la suscripción no se creó", json={
            "type": tipo, "version": version, "condition": condicion,
            "transport": {"method": "websocket", "session_id": session_id}})
        return r.json()

    def suscribir_chat(self, session_id: str) -> dict:
        return self._suscribir(session_id, TIPO_CHAT, "1",
                               {"broadcaster_user_id": self.cred.broadcaster_id,
                                "user_id": self.cred.bot_id})

    def suscripciones_de_la_sesion(self) -> list[tuple[str, str, dict, bool]]:
        """Todas las suscripciones de la sesión: (tipo, versión, condición, usa_token_del_canal).

        La tabla verificada contra la documentación oficial de EventSub
        (2026-12-20) vive en `docs/decisiones.md` («Ingesta de Twitch:
        eventos del #33»). El token importa (review del #106):
        `channel.subscribe`, `subscription.gift`, `subscription.message`,
        `cheer` y los canjes exigen el token **del canal**; `channel.follow`
        y `automod.message.hold` exigen que el usuario del token sea el
        `moderator_user_id`, y aquí ese es el **bot** (moderador del canal),
        no el propio canal. `channel.raid` se condiciona por el canal que
        RECIBE la raid y no pide scope: va con el token del bot.
        """
        canal, bot = self.cred.broadcaster_id, self.cred.bot_id
        return [
            (TIPO_CHAT, "1", {"broadcaster_user_id": canal, "user_id": bot}, False),
            (TIPO_FOLLOW, "2", {"broadcaster_user_id": canal, "moderator_user_id": bot}, False),
            (TIPO_SUB, "1", {"broadcaster_user_id": canal}, True),
            (TIPO_SUB_REGALO, "1", {"broadcaster_user_id": canal}, True),
            (TIPO_SUB_MENSAJE, "1", {"broadcaster_user_id": canal}, True),
            (TIPO_BITS, "1", {"broadcaster_user_id": canal}, True),
            (TIPO_RAID, "1", {"to_broadcaster_user_id": canal}, False),
            (TIPO_CANJE, "1", {"broadcaster_user_id": canal}, True),
            (TIPO_AUTOMOD, "2", {"broadcaster_user_id": canal, "moderator_user_id": bot}, False),
        ]

    def suscribir_todo(self, session_id: str) -> list[dict]:
        """Crea todas las suscripciones de la sesión sobre el mismo WebSocket, UNA POR UNA.

        Un tipo que falla (403, scope faltante, 409, o el OAuth del canal aún
        sin proveer) NO tumba la sesión: se registra, se devuelve en la lista
        de fallos para alarmarlo y se sigue con el resto, chat incluido. Sin
        esto, un solo 403 cerraba el socket y la reconexión repetía el bucle
        con cero mensajes de chat.

        Dos excepciones a ese aislamiento (re-review del #106):

        - `ErrorIrreparable` (el refresco rotó el token y no se pudo guardar)
          NO es un fallo de suscripción: sube tal cual para que el servicio
          pare, porque seguir sería operar con credenciales muertas.
        - El fallo del CHAT (`channel.chat.message`) sigue siendo fatal para
          la sesión, como antes del aislamiento: sin chat la sesión no sirve
          y Twitch no cierra el socket mientras otra suscripción viva, así
          que la sesión quedaría zombi. Al subir, el bucle de entrada la da
          por caída y reconecta en fresco.
        """
        fallos: list[dict] = []
        for tipo, version, condicion, usa_canal in self.suscripciones_de_la_sesion():
            try:
                self._suscribir(session_id, tipo, version, condicion, canal=usa_canal)
            except ErrorIrreparable:
                raise
            except Exception as e:
                if tipo == TIPO_CHAT:
                    raise
                motivo = secretos.ocultar(str(e), self.cred)
                log.error("no se pudo suscribir %s: %s (la sesión sigue viva sin ese tipo)",
                          tipo, motivo)
                fallos.append({"tipo": tipo, "error": motivo})
        return fallos

    def espectadores(self) -> int | None:
        """Espectadores del stream del canal ahora mismo (Helix `GET /streams`).

        Sin stream en vivo regresa None: no hay audiencia que reportar y el
        servicio simplemente no manda nada ese minuto.
        """
        r = self._pedir("GET", "/streams", aviso_429="la lectura de la audiencia no se completó",
                        params={"user_id": self.cred.broadcaster_id})
        try:
            datos = r.json().get("data") or []
        except ValueError:
            datos = []
        if not datos:
            return None
        conteo = datos[0].get("viewer_count")
        return int(conteo) if conteo is not None else None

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
        # El silencio máximo antes de dar la conexión por muerta: el adaptador lo pone al
        # llegar el welcome (keepalive anunciado + margen). Sin welcome, el de la librería.
        self.espera_s: float | None = None

    def recibir(self) -> str | None:
        from websockets.exceptions import ConnectionClosed
        try:
            return self.ws.recv(timeout=self.espera_s if self.espera_s is not None else 60)
        except TimeoutError:
            return None
        except ConnectionClosed:
            raise ConexionCerrada("Twitch cerró el WebSocket de EventSub") from None

    def cerrar(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class SesionEventSub:
    """Una sesión de EventSub: saluda, se suscribe y despacha notificaciones.

    En una reconexión pedida por Twitch (`session_reconnect`) las
    suscripciones migran solas a la sesión nueva: NO se vuelve a suscribir.
    En cualquier OTRA conexión nueva (corte por silencio, red caída, socket
    cerrado) las suscripciones de la sesión vieja mueren con ella: al llegar
    el welcome hay que suscribir otra vez, o el chat se queda mudo sin error.
    El registro de vistos vive en el adaptador, así que una reentrega tras la
    reconexión no duplica el evento en el Núcleo.
    """

    def __init__(self, helix: Helix, entregar: Callable[[dict], None], vistos: RegistroVistos):
        self.helix, self.entregar, self.vistos = helix, entregar, vistos
        self.session_id: str | None = None
        self.keepalive_s: int | None = None
        self.fallos_suscripcion: list[dict] = []
        self._suscrito = False
        # ¿La suscripción de chat está viva de verdad? Solo es True tras un
        # welcome cuya suscripción salió bien (o una migración que la traía
        # viva); el adaptador lo usa para decidir qué cuenta como actividad.
        self.suscripcion_activa = False
        self.url_reconexion: str | None = None

    def al_conectar(self, desde_reconexion: bool) -> None:
        """Se abre una conexión. Si NO viene de un `session_reconnect`, es una sesión nueva:
        la suscripción anterior no migra y el welcome tiene que volver a suscribir."""
        if not desde_reconexion:
            self._suscrito = False
            self.suscripcion_activa = False
        self.url_reconexion = None

    def procesar(self, crudo: str) -> str:
        """Procesa un mensaje del WebSocket. Regresa qué pasó: welcome, keepalive, evento, reconectar, revocacion, otro."""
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
                self.fallos_suscripcion = self.helix.suscribir_todo(self.session_id)
                if self.fallos_suscripcion:
                    log.error("suscripciones de EventSub con fallo (la sesión sigue): %s",
                              ", ".join(f["tipo"] for f in self.fallos_suscripcion))
                self._suscrito = True
                self.suscripcion_activa = True
            return "welcome"
        if tipo == "session_keepalive":
            return "keepalive"
        if tipo == "session_reconnect":
            self.url_reconexion = (payload.get("session") or {}).get("reconnect_url")
            return "reconectar"
        if tipo == "revocation":
            sub = payload.get("subscription") or {}
            log.error("EventSub revocó la suscripción %s (%s)", sub.get("type"), sub.get("status"))
            if sub.get("type") != TIPO_CHAT:
                # Solo la del chat apaga la actividad: revocar otro tipo
                # (p. ej. `channel.subscribe` al revocarse el OAuth del
                # canal) no mata el chat, que sigue vivo en el mismo
                # socket. Ese tipo queda registrado como fallo de
                # suscripción y en el log, sin tocar `suscripcion_activa`
                # ni la actividad (re-review del #106, 19:32).
                self.fallos_suscripcion.append(
                    {"tipo": sub.get("type"), "error": f"revocada ({sub.get('status')})"})
                return "otro"
            self._suscrito = False
            self.suscripcion_activa = False
            return "revocacion"
        if tipo == "notification":
            evento = evento_desde_notificacion(payload, metadata.get("message_id"))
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
                 enviados: RegistroEnviados | None = None, espera_salida_ms: int = 20_000,
                 entrega_intentos: int = 4, entrega_espera_s: float = 0.5,
                 dormir: Callable[[float], None] = time.sleep,
                 ahora: Callable[[], float] = time.monotonic,
                 espera_reconexion_s: float = 1.0,
                 aleatorio: Callable[[], float] = random.random):
        self.cliente, self.helix, self.dueno = cliente, helix, dueno
        self.transporte = transporte or TransporteWebsockets()
        self.url_eventsub = url_eventsub
        self.ritmo = ritmo or LimitadorRitmo()
        self.vistos = vistos or RegistroVistos()
        self.enviados = enviados
        self.espera_salida_ms = espera_salida_ms
        self.entrega_intentos, self.entrega_espera_s, self.dormir = entrega_intentos, entrega_espera_s, dormir
        self.sesion = SesionEventSub(helix, self._entregar, self.vistos)
        self.parar = threading.Event()
        self.ahora = ahora
        self.ultima_actividad: float | None = None
        self.espera_reconexion_s = espera_reconexion_s
        self._espera_reconexion = espera_reconexion_s
        self.aleatorio = aleatorio

    def _actividad(self) -> None:
        """Marca trabajo real de la entrada: un welcome cuya suscripción salió
        bien, un keepalive o una notificación.

        Conectar NO es actividad (#35): un socket que conecta pero cuya
        suscripción siempre falla (403 por scope, 429, 5xx) no está trayendo
        chat, y si contara como actividad el servicio daría vueltas en su
        backoff refrescándola en cada intento y el latido nunca pararía con
        la ingesta muerta. El latido del servicio va atado a esto: si la
        actividad se enfría, el latido se detiene y el Núcleo alarma en
        menos de 2 min, en vez de un latido de hilo que late igual.
        """
        self.ultima_actividad = self.ahora()

    def borrar_actividad(self) -> None:
        """La suscripción DEL CHAT se revocó: el chat está muerto aunque el
        socket siga abierto y lleguen keepalives; la actividad se borra para
        que el latido se detenga y la alarma salga. Solo llega aquí la
        revocación de `channel.chat.message`: `SesionEventSub.procesar`
        devuelve «revocacion» únicamente para ese tipo; la de cualquier
        otro tipo se registra como fallo de suscripción sin tocar la
        actividad (re-review del #106, 19:32)."""
        self.ultima_actividad = None

    def _esperar_reconexion(self) -> bool:
        """La espera con jitter antes de reconectar; True si se pidió parar.

        Vale para TODAS las reconexiones del bucle (socket cerrado, silencio
        de keepalive, reconexión pedida por Twitch): sin ella, un servidor
        que acepta y cierra recibía conexiones sin pausa alguna. La espera
        se dobla hasta el tope y se reinicia tras un welcome cuya
        suscripción salió bien.
        """
        espera = espera_con_jitter(self._espera_reconexion, self.aleatorio())
        self._espera_reconexion = min(self._espera_reconexion * 2, ESPERA_RECONEXION_MAX_S)
        return self.parar.wait(espera)

    def actividad_reciente(self, maximo_s: float) -> bool:
        return (self.ultima_actividad is not None
                and self.ahora() - self.ultima_actividad <= maximo_s)

    # entrada ──────────────────────────────────────────────────────

    def _entregar(self, evento: dict) -> None:
        """Entrega el evento al Núcleo reintentando aquí mismo, con espera creciente y acotada.

        EventSub por WebSocket NO reentrega a una sesión nueva lo que no se
        entregó: soltar el socket ante un tropiezo del Núcleo perdería el
        mensaje. La entrega es idempotente (el Núcleo deduplica por
        `mensaje_id`), así que reintentar no duplica.
        """
        espera = self.entrega_espera_s
        for intento in range(1, self.entrega_intentos + 1):
            try:
                self.cliente.evento(evento)
                return
            except ErrorRed:
                if intento >= self.entrega_intentos:
                    raise
                log.warning("el Núcleo no recibió el evento %s (intento %d de %d); reintento en %.1f s",
                            evento.get("mensaje_id"), intento, self.entrega_intentos, espera)
                self.dormir(espera)
                espera *= 2

    def bucle_entrada(self, max_mensajes: int | None = None) -> int:
        """Conecta, procesa mensajes y reconecta cuando Twitch lo pide. Regresa los mensajes procesados.

        Solo la reconexión pedida por Twitch conserva las suscripciones (y la
        conexión vieja se cierra tras el welcome de la nueva, como pide
        EventSub); cualquier otra conexión es fresca y vuelve a suscribir.
        """
        procesados, url, es_reconexion = 0, self.url_eventsub, False
        conexion: ConexionWS | None = None
        vieja: ConexionWS | None = None   # la anterior en una reconexión pedida: vive hasta el welcome nuevo
        primera = True
        try:
            while not self.parar.is_set():
                if primera:
                    primera = False
                elif self._esperar_reconexion():
                    break                   # se pidió parar durante la espera
                nueva = self.transporte.conectar(url)
                self.sesion.al_conectar(es_reconexion)
                if es_reconexion:
                    vieja, conexion = conexion, nueva
                else:
                    if conexion is not None:
                        conexion.cerrar()
                    conexion = nueva
                url, es_reconexion = self.url_eventsub, False
                while not self.parar.is_set():
                    try:
                        crudo = conexion.recibir()
                    except ConexionCerrada:
                        break                       # socket muerto: reconexión fresca (y a suscribir)
                    if crudo is None:               # silencio: keepalive vencido, se reconecta abajo
                        if self.sesion.keepalive_s is not None:
                            break
                        continue
                    resultado = self.sesion.procesar(crudo)
                    procesados += 1
                    if resultado == "welcome":
                        # Solo un welcome con la suscripción viva es actividad:
                        # si suscribir falló, procesar ya lanzó y no llegamos aquí.
                        if self.sesion.suscripcion_activa:
                            self._actividad()
                            self._espera_reconexion = self.espera_reconexion_s
                        if self.sesion.keepalive_s is not None:
                            conexion.espera_s = self.sesion.keepalive_s + MARGEN_KEEPALIVE_S
                        if vieja is not None:
                            vieja.cerrar()
                            vieja = None
                    elif resultado in ("keepalive", "evento"):
                        # Solo con la suscripción viva: tras una revocación el
                        # socket sigue abierto y los keepalives llegan igual,
                        # pero el chat está muerto y no deben fingir actividad.
                        if self.sesion.suscripcion_activa:
                            self._actividad()
                    elif resultado == "revocacion":
                        self.borrar_actividad()
                    if resultado == "reconectar":
                        url = self.sesion.url_reconexion or self.url_eventsub
                        es_reconexion = self.sesion.url_reconexion is not None
                        break
                    if max_mensajes is not None and procesados >= max_mensajes:
                        return procesados
            return procesados
        finally:
            if conexion is not None:
                conexion.cerrar()
            if vieja is not None:
                vieja.cerrar()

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
        if self.enviados is not None and self.enviados.en_vuelo(mid):
            # Ya se intentó publicar y la respuesta se perdió: el mensaje pudo salir.
            # Republicarlo sería duplicarlo en el chat; se avisa enviado, como con el registro.
            self.cliente.chat_enviado(mid, self.dueno)
            return True
        self.ritmo.esperar()
        if self.enviados is not None:
            self.enviados.marcar_en_vuelo(mid)              # ANTES de Helix: si la respuesta se pierde, consta
        try:
            self.helix.mandar_chat(mensaje["texto"])
        except ErrorIrreparable:
            raise                                           # el servicio debe parar, no avisar fallido
        except EnvioInseguro as e:
            # Sin respuesta: pudo salir. Queda en vuelo y el siguiente tomar lo avisa enviado.
            self.cliente.chat_fallido(mid, self.dueno, secretos.ocultar(str(e), self.helix.cred))
            return True
        except ErrorTwitch as e:
            if self.enviados is not None:
                self.enviados.olvidar_en_vuelo(mid)         # Twitch lo rechazó con respuesta: no salió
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
            except ErrorIrreparable:
                self.parar.set()
                raise                                       # sin vuelta atrás: que el servicio pare
            except Exception:                               # un fallo de red no tumba la salida; el lease decide
                log.exception("falló un paso de salida; sigo")
                self.parar.wait(1.0)
            pasos += 1
        return pasos
