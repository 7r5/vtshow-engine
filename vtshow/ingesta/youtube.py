"""El adaptador de YouTube: `liveChatMessages.list` para leer e `insert` para escribir.

Leer: la API de YouTube no tiene WebSocket de chat; se sondea
`liveChatMessages.list` con el `pageToken` y el `pollingIntervalMillis` que
la propia respuesta indica. Cada mensaje de texto se convierte en un evento
`chat` del Núcleo con `mensaje_id` estable (el `id` del mensaje de YouTube):
si una página se repite o el sondeo se solapa, el adaptador lo reconoce en
su registro de vistos y no lo vuelve a mandar, y si se le escapara, el
Núcleo deduplica por (`red`, `mensaje_id`). Los eventos de dinero y de
membresía que llegan en el mismo `list` (#98) también se convierten, a los
eventos que el Núcleo ya conoce: Super Chat y Super Sticker → `donacion`;
membresía nueva, hito de miembro y regalo de membresías → `sub` (el regalo,
con `es_regalo` y la cantidad total: una sola alerta, no una por membresía).
Un regalo recibido (`giftMembershipReceivedEvent`) no produce evento: solo
se cuenta, para no levantar una alerta por cada persona que lo recibe. Y
un tipo que no se conoce tampoco tumba la ingesta: se cuenta y se registra
su tipo, sin el contenido (`conteo_tipos` del adaptador).

Escribir: `liveChatMessages.insert`. Y cada mensaje del Núcleo se publica
**a lo más una vez**, con el mismo registro en disco de la base compartida
que usa Twitch: el id queda «en vuelo» ANTES de llamar a Google y como
enviado ANTES de avisar `enviado`.

La cuota: la API cobra por llamada (tabla oficial de Google, verificada el
2026-12-20: `list` 5 unidades, `insert` 20, `liveBroadcasts.list` 1; el
tope por defecto del proyecto es 10 000 unidades/día y se reinicia a
medianoche del Pacífico) y cobra también las llamadas que fallan y los
inserts cuya respuesta se pierde: el libro se anota ANTES de llamar, una
vez por llamada lógica. El adaptador lleva su propio libro,
`PresupuestoCuota` — separado del libro del Cerebro, que es de dinero, no
de unidades — guardado en disco para que un reinicio no lo olvide. Al 80 %
del día avisa al Núcleo con una alarma y desde ahí **espacia las lecturas**
para que la cuota que queda dure hasta el reinicio: el intervalo pasa a
ser max(`pollingIntervalMillis`, segundos hasta medianoche del Pacífico ÷
lecturas que quedan), dejando fuera del cálculo una reserva (el 10 % del
tope) para los inserts y la búsqueda de transmisión. Al llegar al tope
avisa crítico; cuando el día rueda, las alarmas del día anterior se
resuelven. Si Google responde `quotaExceeded` aunque el libro local no
hubiera llegado, el libro se marca agotado igual: manda el número de
Google, no el nuestro.

La identidad: el `usuario` de un evento es el `channelId` del autor
(`authorDetails.channelId`), que es único; el nombre visible va solo en
`nombre`. Un nombre se lo puede poner cualquiera: reconocer al manager o
ignorar a alguien por el nombre dejaría pasar a un impostor.

El chat que termina: si Google dice `liveChatEnded` o `liveChatNotFound`
(en un error), o la respuesta 200 de `list` trae `offlineAt` (no es un
motivo de error: es un campo de la página), el id guardado ya no sirve: se
borra y la transmisión activa se vuelve a buscar con cadencia lenta
(5 min), sin salir del servicio; el siguiente stream se toma solo cuando
aparezca.

Lo propio no se oye: los mensajes que el adaptador inserta regresan por
`list` como del canal dueño (`cred.canal_id`). El `id` que regresa
`insertar` se guarda en un registro en disco (`RegistroPropios`) en el
momento en que la llamada vuelve, y al leer se descarta por
`mensaje_id`: un reinicio a media transmisión ya no hace que el personaje
se oiga a sí mismo, y un mensaje manual del dueño (otro id, aunque repita
el texto) sí pasa. El id NO se borra al ver el primer eco: sale del
registro solo cuando lo desplazan los más nuevos (`PROPIOS_MAX`), porque
tras un reinicio el historial de `list` (sin `pageToken`) vuelve a traer
el mensaje propio y tiene que seguir descartándose. Y mientras el
`insert` está en vuelo todavía no hay id que anotar: el texto del mensaje
se guarda en memoria antes de llamar y el eco que llegue en esa ventana
—o el de un envío cuya respuesta se perdió (`EnvioInseguro`)— se descarta
también por texto pendiente, siempre que el autor sea `cred.canal_id`.

Sin chat no se gira: el hilo de salida, cuando aún no hay transmisión (o
el chat terminó), espera dormido —en tramos cortos, revisando si ya hay
chat o si le piden parar, hasta el intervalo de rebúsqueda— en vez de dar
vueltas sin dormir quemando un núcleo.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, time as hora_del_dia, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import httpx

from . import secretos_youtube as secretos
from .base import EnvioInseguro, RegistroEnviados, RegistroVistos, _ms_de_iso
from .cliente import ClienteIngesta, ErrorRed
from .secretos import ErrorIrreparable, ErrorTwitch

log = logging.getLogger("vtshow.ingesta.youtube")

RED = "youtube"
URL_API = "https://www.googleapis.com/youtube/v3"
# Costos de cuota por llamada (unidades), tabla oficial de Google verificada el 2026-12-20.
COSTO_LISTAR = 5
COSTO_INSERTAR = 20
COSTO_TRANSMISIONES = 1
TOPE_DIARIO_DEFECTO = 10_000
FRACCION_AVISO = 0.8
FRACCION_RESERVA = 0.10                          # del tope: para inserts y buscar transmisión, no para leer
ZONA_CUOTA = ZoneInfo("America/Los_Angeles")     # la cuota se reinicia a medianoche del Pacífico
INTERVALO_MINIMO_MS = 1_000                      # ni aunque Google pida menos: no quemar cuota en vacío
CADENCIA_REBUSQUEDA_S = 300.0                    # sin transmisión (o tras el fin del chat): rebuscar cada 5 min
PROPIOS_MAX = 200                                # ids enviados que se recuerdan para no oírse a sí mismo
# `offlineAt` NO va aquí: no es un motivo de error, es un campo de la respuesta 200
# de `list` y se revisa en `paso_entrada`.
RAZONES_CHAT_TERMINADO = ("liveChatEnded", "liveChatNotFound")


class ErrorCuota(ErrorTwitch):
    """Google dijo que la cuota del día se acabó (`quotaExceeded`): no es un fallo del mensaje."""


class ErrorChatTerminado(ErrorTwitch):
    """El chat ya no existe (`liveChatEnded`/`liveChatNotFound`): hay que rebuscar la transmisión."""


def _razones_error(respuesta: httpx.Response) -> list[str]:
    try:
        errores = respuesta.json().get("error", {}).get("errors") or []
        return [str(e.get("reason")) for e in errores if isinstance(e, dict)]
    except (ValueError, AttributeError):
        return []


# ── conversión de mensajes ────────────────────────────────────────

def _micros(valor) -> int | None:
    """`amountMicros` llega como texto («5000000»): a entero, o None si no viene."""
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def evento_desde_mensaje(item: dict) -> dict | None:
    """Un item de `liveChatMessages.list` → el `EventoIn` del Núcleo, o None si no se convierte.

    `textMessageEvent` es `chat`; los de dinero y membresía (#98) van a
    `donacion`/`sub` con la tabla de `docs/ingesta-youtube.md`. No se
    convierten (None): un regalo de membresía RECIBIDO (levantaría una
    alerta por cada persona que lo recibe; el regalo ya avisó una vez como
    `sub` de quien regala) y cualquier tipo desconocido. El adaptador
    cuenta esos tipos sin convertirlos (`_contar_no_convertido`).
    """
    snippet = item.get("snippet") or {}
    tipo_yt = snippet.get("type")
    if tipo_yt in ("giftMembershipReceivedEvent",):
        return None
    mensaje_id = item.get("id")
    if not mensaje_id:
        return None
    autor = item.get("authorDetails") or {}
    usuario_id = str(autor.get("channelId") or snippet.get("authorChannelId") or "")
    if not usuario_id:
        return None
    nombre = autor.get("displayName") or ""
    # `usuario` es el channelId, no el nombre visible: el nombre no es único y
    # cualquiera se lo puede poner (impostor del manager); el nombre va en `nombre`.
    base = {"red": RED, "mensaje_id": str(mensaje_id),
            "usuario_id": usuario_id, "usuario": usuario_id, "nombre": nombre or None,
            "ocurrio_en": _ms_de_iso(snippet.get("publishedAt"))}
    datos_base = {"es_emote": False, "es_dueno": bool(autor.get("isChatOwner")),
                  "es_moderador": bool(autor.get("isChatModerator")),
                  "es_miembro": bool(autor.get("isChatSponsor")),
                  "live_chat_id": snippet.get("liveChatId")}
    if tipo_yt == "textMessageEvent":
        detalle = snippet.get("textMessageDetails") or {}
        return {**base, "tipo": "chat",
                "texto": snippet.get("displayMessage") or detalle.get("messageText") or "",
                "datos": datos_base}
    if tipo_yt in ("superChatEvent", "superStickerEvent"):
        if tipo_yt == "superChatEvent":
            detalle = snippet.get("superChatDetails") or {}
            texto = detalle.get("userComment") or None
            clase = "super_chat"
        else:
            detalle = snippet.get("superStickerDetails") or {}
            texto = None                     # el sticker no trae texto del fan
            clase = "super_sticker"
        # La cantidad va como texto legible (`amountDisplayString`, para la
        # frase de la alerta) y en micros con su moneda: el Núcleo no
        # convierte monedas. El texto del Super Chat viaja como `texto` del
        # evento (queda registrado como interacción), pero la frase de
        # `donacion` solo usa {nombre} y {cantidad}: el texto no se lee en
        # la alerta, así que un texto que el filtro de salida rechazaría no
        # llega al aire y la alerta de dinero sí se da.
        return {**base, "tipo": "donacion", "texto": texto,
                "datos": {**datos_base, "clase": clase,
                          "cantidad": detalle.get("amountDisplayString") or "",
                          "cantidad_micros": _micros(detalle.get("amountMicros")),
                          "moneda": detalle.get("currency") or None}}
    if tipo_yt == "newSponsorEvent":
        detalle = snippet.get("newSponsorDetails") or {}
        return {**base, "tipo": "sub", "texto": None,
                "datos": {**datos_base, "clase": "membresia_nueva",
                          "nivel": detalle.get("memberLevelName") or None,
                          "es_mejora": bool(detalle.get("isUpgrade"))}}
    if tipo_yt == "memberMilestoneChatEvent":
        detalle = snippet.get("memberMilestoneChatDetails") or {}
        return {**base, "tipo": "sub", "texto": detalle.get("userComment") or None,
                "datos": {**datos_base, "clase": "membresia_hito",
                          "nivel": detalle.get("memberCurrentLevelName") or None,
                          "meses": detalle.get("memberTotalDurationMonths")}}
    if tipo_yt == "membershipGiftingEvent":
        detalle = snippet.get("membershipGiftingDetails") or {}
        # Un solo evento `sub` de regalo con el total: el Núcleo usa su
        # receta `sub_regalo` con {cantidad} = membresías regaladas. Una
        # alerta por persona que recibe sería spam (y esos recibos llegan
        # como `giftMembershipReceivedEvent`, que no se convierte).
        return {**base, "tipo": "sub", "texto": None,
                "datos": {**datos_base, "clase": "membresia_regalo", "es_regalo": True,
                          "cantidad": detalle.get("giftMembershipsCount"),
                          "nivel": detalle.get("giftMembershipsLevelName") or None}}
    return None


# ── el libro de la cuota ──────────────────────────────────────────

def _dia_cuota(ahora: datetime | None = None) -> str:
    return (ahora or datetime.now(ZONA_CUOTA)).astimezone(ZONA_CUOTA).date().isoformat()


class PresupuestoCuota:
    """El libro de unidades de cuota de YouTube del día (del Pacífico), guardado en disco.

    Separado del libro del Cerebro (`vtshow/nucleo/consumo.py`): aquel cuenta
    dinero del LLM en el Núcleo; este cuenta unidades de una API externa y
    vive en el adaptador, como el registro de enviados. `registrar` regresa
    los avisos que se cruzaron con esa llamada y no se habían avisado hoy
    («aviso» al 80 %, «tope» al 100 %): el adaptador los convierte en
    alarmas del Núcleo con clave por día, así que ni se duplican ni se
    pierden con un reinicio.
    """

    def __init__(self, ruta: Path, *, tope: int = TOPE_DIARIO_DEFECTO,
                 hoy: Callable[[], str] = _dia_cuota,
                 ahora: Callable[[], datetime] | None = None):
        self.ruta = Path(ruta)
        self.tope = int(tope)
        self._hoy = hoy
        self._ahora = ahora or (lambda: datetime.now(ZONA_CUOTA))
        self._candado = threading.RLock()     # `marcar_agotado` vuelve a entrar por `registrar`
        self.dia = self._hoy()
        self.gastado = 0
        self._avisado_80 = False
        self._avisado_tope = False
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            datos = None
        if isinstance(datos, dict) and datos.get("dia") == self.dia:
            try:
                self.gastado = int(datos.get("gastado") or 0)
                self._avisado_80 = bool(datos.get("avisado_80"))
                self._avisado_tope = bool(datos.get("avisado_tope"))
            except (ValueError, TypeError):
                self.gastado, self._avisado_80, self._avisado_tope = 0, False, False

    def _guardar(self) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps({"dia": self.dia, "gastado": self.gastado,
                                   "avisado_80": self._avisado_80,
                                   "avisado_tope": self._avisado_tope}), encoding="utf-8")
        tmp.replace(self.ruta)

    def _rolar_dia(self) -> None:
        hoy = self._hoy()
        if hoy != self.dia:
            self.dia, self.gastado = hoy, 0
            self._avisado_80 = self._avisado_tope = False

    def dia_actual(self) -> str:
        return self._hoy()

    def reserva(self) -> int:
        """Lo que las lecturas no se gastan: queda para inserts y para buscar la transmisión."""
        return int(self.tope * FRACCION_RESERVA)

    def segundos_hasta_reinicio(self) -> float:
        ahora = self._ahora().astimezone(ZONA_CUOTA)
        medianoche = datetime.combine(ahora.date() + timedelta(days=1), hora_del_dia.min,
                                      tzinfo=ZONA_CUOTA)
        return max((medianoche - ahora).total_seconds(), 0.0)

    def lecturas_restantes(self) -> int:
        """Las lecturas que caben hoy sin tocar la reserva de salida."""
        with self._candado:
            self._rolar_dia()
            return max((self.tope - self.gastado - self.reserva()) // COSTO_LISTAR, 0)

    def sin_lecturas(self) -> bool:
        """Desde el 80 %, si ya no quedan lecturas fuera de la reserva, no se lee: se espera al reinicio."""
        with self._candado:
            self._rolar_dia()
            return (self.gastado >= self.tope * FRACCION_AVISO
                    and self.lecturas_restantes() <= 0)

    def intervalo_lectura_ms(self, intervalo_api_ms: int) -> int:
        """El intervalo de sondeo: el de Google, pero desde el 80 % se estira para llegar al reinicio.

        intervalo = max(el que pide la API, segundos hasta el reinicio ÷ lecturas
        que quedan). Sin lecturas fuera de la reserva, el intervalo es lo que
        falta para el reinicio: el bucle duerme y al despertar el día ya rodó.
        """
        base = max(int(intervalo_api_ms or 0), INTERVALO_MINIMO_MS)
        with self._candado:
            self._rolar_dia()
            if self.gastado < self.tope * FRACCION_AVISO:
                return base
            segundos = self.segundos_hasta_reinicio()
            quedan = self.lecturas_restantes()
            if quedan <= 0:
                return max(base, int(segundos * 1000))
            return max(base, int(segundos / quedan * 1000))

    def permite(self, costo: int) -> bool:
        with self._candado:
            self._rolar_dia()
            return self.gastado + costo <= self.tope

    def agotado(self) -> bool:
        with self._candado:
            self._rolar_dia()
            return self.gastado >= self.tope

    def registrar(self, costo: int) -> list[str]:
        """Anota una llamada y regresa los avisos nuevos: «aviso» (80 %) y/o «tope» (100 %)."""
        with self._candado:
            self._rolar_dia()
            self.gastado += int(costo)
            avisos = []
            if not self._avisado_80 and self.gastado >= self.tope * FRACCION_AVISO:
                self._avisado_80 = True
                avisos.append("aviso")
            if not self._avisado_tope and self.gastado >= self.tope:
                self._avisado_tope = True
                avisos.append("tope")
            self._guardar()
            return avisos

    def marcar_agotado(self) -> list[str]:
        """Google dijo `quotaExceeded`: el libro local se pone al tope, mande quien mande."""
        with self._candado:
            self._rolar_dia()
            if self.gastado < self.tope:
                self.gastado = self.tope
            return self.registrar(0)


# ── la API de YouTube ─────────────────────────────────────────────

class ApiYouTube:
    """Las llamadas a la Data API v3 que el adaptador necesita, con refresco de token ante un 401."""

    def __init__(self, cred: secretos.CredencialesYT, ruta_secretos: Path, *,
                 cliente: httpx.Client | None = None, base_url: str = URL_API,
                 url_token: str = secretos.URL_TOKEN,
                 cobrar: Callable[[int], None] | None = None):
        self.cred = cred
        self.ruta_secretos = Path(ruta_secretos)
        self.http = cliente or httpx.Client(timeout=30.0)
        self.base_url, self.url_token = base_url.rstrip("/"), url_token
        # Quién anota la cuota de cada llamada (el libro del adaptador). Se cobra
        # ANTES de llamar, una vez por llamada lógica: Google cobra también los
        # fallos y los inserts cuya respuesta se pierde.
        self.cobrar = cobrar
        self._candado_refresco = threading.Lock()

    def _pedir(self, metodo: str, ruta: str, *, costo: int = 0, **kw) -> httpx.Response:
        if costo and self.cobrar is not None:
            self.cobrar(costo)
        for intento in (1, 2):
            cred_usada = self.cred
            try:
                r = self.http.request(metodo, self.base_url + ruta, headers=cred_usada.encabezados(), **kw)
            except httpx.HTTPError as e:
                raise EnvioInseguro(secretos.ocultar(
                    f"sin red hacia YouTube ({type(e).__name__})", self.cred)) from None
            if r.status_code == 401 and intento == 1:      # token vencido: refrescar una vez y reintentar
                # El refresco se comparte entre el hilo de entrada y el de salida: con candado
                # y doble chequeo, si otro hilo ya refrescó se reintenta con el token nuevo.
                with self._candado_refresco:
                    if self.cred is cred_usada:
                        self.cred = secretos.refrescar(self.cred, self.ruta_secretos, cliente=self.http,
                                                       url_token=self.url_token)
                continue
            if r.status_code == 403 and any(x in _razones_error(r) for x in ("quotaExceeded", "dailyLimitExceeded")):
                raise ErrorCuota("YouTube dijo que la cuota del día se acabó (quotaExceeded)")
            if r.status_code >= 400 and any(x in _razones_error(r) for x in RAZONES_CHAT_TERMINADO):
                raise ErrorChatTerminado(secretos.ocultar(
                    f"el chat en vivo terminó o ya no existe ({r.status_code} en {ruta})", self.cred))
            if r.status_code >= 400:
                raise ErrorTwitch(secretos.ocultar(
                    f"YouTube respondió HTTP {r.status_code} en {ruta}", self.cred))
            return r
        raise ErrorTwitch("Google rechazó el token dos veces seguidas (HTTP 401)")

    def listar(self, live_chat_id: str, page_token: str | None = None) -> dict:
        params = {"liveChatId": live_chat_id, "part": "snippet,authorDetails"}
        if page_token:
            params["pageToken"] = page_token
        return self._pedir("GET", "/liveChatMessages", params=params, costo=COSTO_LISTAR).json()

    def insertar(self, live_chat_id: str, texto: str) -> dict:
        r = self._pedir("POST", "/liveChatMessages", params={"part": "snippet"}, costo=COSTO_INSERTAR, json={
            "snippet": {"liveChatId": live_chat_id, "type": "textMessageEvent",
                        "textMessageDetails": {"messageText": texto}}})
        return r.json()

    def chat_en_vivo(self) -> str | None:
        """El `liveChatId` de la transmisión activa del canal, o None si no hay ninguna al aire."""
        r = self._pedir("GET", "/liveBroadcasts", costo=COSTO_TRANSMISIONES,
                        params={"part": "snippet", "broadcastStatus": "active", "broadcastType": "all"})
        items = r.json().get("items") or []
        if not items:
            return None
        return (items[0].get("snippet") or {}).get("liveChatId")


# ── el registro de mensajes propios ───────────────────────────────

class RegistroPropios:
    """Los `id` de YouTube de los mensajes que este adaptador insertó, en disco.

    Lo que `insertar` regresa se anota aquí en cuanto la llamada vuelve, y
    al leer se descarta por `mensaje_id` (ver `_es_propio`). En disco (JSON
    atómico, como el registro de enviados) para que un reinicio a media
    transmisión no pierda la lista: sin esto, el historial que trae `list`
    tras el reinicio entregaba lo publicado como chat nuevo. Acotado a
    `PROPIOS_MAX`: los ids más viejos salen primero. Sin `ruta`, vive solo
    en memoria (pruebas que no simulan reinicio).
    """

    def __init__(self, ruta: Path | None = None, *, maximo: int = PROPIOS_MAX):
        self.ruta = Path(ruta) if ruta is not None else None
        self.maximo = int(maximo)
        self._ids: deque[str] = deque(maxlen=self.maximo)
        self._candado = threading.Lock()
        if self.ruta is not None:
            try:
                datos = json.loads(self.ruta.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                datos = None
            if isinstance(datos, list):
                self._ids = deque((str(x) for x in datos if x), maxlen=self.maximo)

    def _guardar(self) -> None:
        """Escribe la lista al JSON, atómico (tmp + replace). Se llama con el candado tomado."""
        if self.ruta is None:
            return
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps(list(self._ids)), encoding="utf-8")
        tmp.replace(self.ruta)

    def registrar(self, mensaje_id: str) -> None:
        with self._candado:
            if mensaje_id not in self._ids:
                self._ids.append(str(mensaje_id))
            self._guardar()

    def descartar(self, mensaje_id: str) -> bool:
        """True si el id es de un mensaje propio. El id NO se borra al descartar.

        Borrarlo al primer eco dejaba pasar el mismo mensaje tras un
        reinicio: el historial que `list` trae sin `pageToken` lo vuelve a
        entregar y el registro de vistos vive solo en memoria. El id sale
        solo por antigüedad, cuando lo desplazan los más nuevos
        (`PROPIOS_MAX`, el `maxlen` de la cola).
        """
        with self._candado:
            return mensaje_id in self._ids

    def __contains__(self, mensaje_id: str) -> bool:
        with self._candado:
            return mensaje_id in self._ids


# ── el adaptador entero ───────────────────────────────────────────

class AdaptadorYouTube:
    """Lee el chat de YouTube hacia el Núcleo y publica lo que el Núcleo entrega, en dos bucles."""

    def __init__(self, cliente: ClienteIngesta, api: ApiYouTube, live_chat_id: str | None, *,
                 dueno: str = "ingesta-youtube", vistos: RegistroVistos | None = None,
                 enviados: RegistroEnviados | None = None, presupuesto: PresupuestoCuota | None = None,
                 propios: RegistroPropios | None = None,
                 espera_salida_ms: int = 20_000, entrega_intentos: int = 4,
                 entrega_espera_s: float = 0.5, dormir: Callable[[float], None] = time.sleep,
                 buscar_chat: Callable[[], str | None] | None = None,
                 cadencia_rebusqueda_s: float = CADENCIA_REBUSQUEDA_S,
                 espera_sin_chat_s: float | None = None,
                 reloj_mono: Callable[[], float] = time.monotonic):
        self.cliente, self.api, self.live_chat_id = cliente, api, live_chat_id
        self.dueno = dueno
        self.vistos = vistos or RegistroVistos()
        self.enviados = enviados
        self.presupuesto = presupuesto
        self.propios = propios or RegistroPropios()
        # Sin chat, la salida duerme hasta que haya chat (o le pidan parar),
        # como mucho este rato: por defecto, el intervalo de rebúsqueda.
        self.espera_sin_chat_s = (cadencia_rebusqueda_s if espera_sin_chat_s is None
                                  else float(espera_sin_chat_s))
        self.espera_salida_ms = espera_salida_ms
        self.entrega_intentos, self.entrega_espera_s, self.dormir = entrega_intentos, entrega_espera_s, dormir
        self.parar = threading.Event()
        self._page_token: str | None = None
        self.intervalo_ms = INTERVALO_MINIMO_MS
        # Sin transmisión al arrancar (o cuando el chat termina) no se sale: se
        # rebusca con cadencia lenta hasta que aparezca la siguiente.
        self.buscar_chat = buscar_chat or api.chat_en_vivo
        self.cadencia_rebusqueda_s = cadencia_rebusqueda_s
        self._reloj_mono = reloj_mono
        # Los textos de los inserts en vuelo (y de los que perdieron su
        # respuesta): aún no hay id que anotar en `RegistroPropios`, así que
        # el eco que llegue en esa ventana se descarta por texto pendiente.
        # Solo en memoria y acotado como el registro de ids.
        self._textos_en_vuelo: deque[str] = deque(maxlen=PROPIOS_MAX)
        self._candado_en_vuelo = threading.Lock()
        self._proxima_busqueda = 0.0
        # Los tipos que llegan y NO se convierten en evento (#98): regalos
        # recibidos y tipos desconocidos. Se cuentan por tipo, sin contenido,
        # para que una novedad de YouTube se vea sin tumbar la ingesta.
        self.conteo_tipos: dict[str, int] = {}
        self._dia_cuota_visto = presupuesto.dia if presupuesto is not None else None
        if presupuesto is not None:
            api.cobrar = self._anotar_cuota     # la API cobra cada llamada al libro, falle o no

    # cuota ────────────────────────────────────────────────────────

    def _anotar_cuota(self, costo: int) -> None:
        if self.presupuesto is None:
            return
        self._revisar_cambio_de_dia()
        self._avisar(self.presupuesto.registrar(costo))

    def _revisar_cambio_de_dia(self) -> None:
        """Al rodar el día de cuota, las alarmas del día anterior se resuelven: ya no aplican."""
        if self.presupuesto is None:
            return
        hoy = self.presupuesto.dia_actual()
        if self._dia_cuota_visto is None:
            self._dia_cuota_visto = hoy
            return
        if hoy == self._dia_cuota_visto:
            return
        viejo, self._dia_cuota_visto = self._dia_cuota_visto, hoy
        resolver = getattr(self.cliente, "resolver_alarma", None)
        if resolver is None:
            return
        for clave in (f"youtube-cuota-aviso-{viejo}", f"youtube-cuota-tope-{viejo}"):
            try:
                resolver(clave)
            except Exception:
                log.warning("no pude resolver la alarma de cuota de %s; sigo", viejo, exc_info=True)

    def _avisar(self, avisos: list[str]) -> None:
        if not avisos or self.presupuesto is None:
            return
        alarma = getattr(self.cliente, "alarma", None)
        for aviso in avisos:
            dia = self.presupuesto.dia
            if aviso == "aviso":
                texto = (f"la ingesta de YouTube lleva {self.presupuesto.gastado} de "
                         f"{self.presupuesto.tope} unidades de cuota del día ({dia}); desde aquí "
                         "las lecturas se espacian para que la cuota dure hasta medianoche del "
                         "Pacífico, con reserva para publicar")
                severidad, clave = "aviso", f"youtube-cuota-aviso-{dia}"
            else:
                texto = (f"la ingesta de YouTube llegó al tope de cuota del día ({dia}): "
                         f"{self.presupuesto.tope} unidades; las lecturas se espacian hasta "
                         "que la cuota se reinicie a medianoche del Pacífico")
                severidad, clave = "critica", f"youtube-cuota-tope-{dia}"
            log.warning("%s", texto)
            if alarma is not None:
                try:
                    alarma(severidad, texto, clave)
                except Exception:
                    log.warning("no pude avisar la cuota al Núcleo; sigo", exc_info=True)

    def _cuota_agotada_por_google(self) -> None:
        if self.presupuesto is not None:
            self._avisar(self.presupuesto.marcar_agotado())

    # entrada ──────────────────────────────────────────────────────

    def _entregar(self, evento: dict) -> None:
        """Entrega el evento al Núcleo reintentando aquí mismo, con espera creciente y acotada.

        La página ya se consumió de la API (y ya costó cuota): soltar el
        mensaje ante un tropiezo del Núcleo lo perdería. La entrega es
        idempotente (el Núcleo deduplica por `mensaje_id`), así que
        reintentar no duplica.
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

    def _contar_no_convertido(self, item: dict) -> None:
        """Cuenta un item que no se convierte (#98), una sola vez por `id`.

        Regalos recibidos y tipos desconocidos: se anota el TIPO en
        `conteo_tipos` y en el log, nunca el contenido. El `id` pasa por el
        registro de vistos para que una página repetida no lo cuente dos
        veces (mismo criterio que los eventos entregados).
        """
        mensaje_id = item.get("id")
        if mensaje_id and not self.vistos.registrar(str(mensaje_id)):
            return
        tipo = str((item.get("snippet") or {}).get("type") or "sin_tipo")
        self.conteo_tipos[tipo] = self.conteo_tipos.get(tipo, 0) + 1
        log.info("mensaje de YouTube de tipo %s: no se convierte en evento; contado (%d)",
                 tipo, self.conteo_tipos[tipo])

    def _es_propio(self, evento: dict) -> bool:
        """¿Es un mensaje que este adaptador insertó? Vuelve por `list` como del canal dueño.

        Se descarta por `mensaje_id`: el `id` que regresó `insertar` quedó
        guardado en el registro en disco (`RegistroPropios`), así que el
        descarte sobrevive a un reinicio. Un mensaje manual del dueño lleva
        otro id y sí pasa, aunque repita el texto de uno enviado. El id no
        se consume al descartar: tras un reinicio el historial vuelve a
        traer el mismo mensaje y tiene que seguir descartándose.

        Y si el eco llega antes de que `insertar` responda (o la respuesta
        se perdió, `EnvioInseguro`), aún no hay id anotado: se descarta
        por el texto que quedó pendiente en vuelo, solo cuando el autor es
        el canal dueño (`cred.canal_id`).
        """
        canal = getattr(self.api.cred, "canal_id", "")
        if not canal or evento.get("usuario_id") != canal:
            return False
        if self.propios.descartar(str(evento.get("mensaje_id") or "")):
            return True
        return self._descartar_texto_en_vuelo(str(evento.get("texto") or ""))

    def _anotar_propio(self, respuesta) -> None:
        """Guarda en el registro en disco el `id` que regresó `insertar`, en cuanto vuelve."""
        if isinstance(respuesta, dict) and respuesta.get("id"):
            self.propios.registrar(str(respuesta["id"]))

    # textos en vuelo: el hueco entre llamar a `insertar` y anotar su id ──

    def _anotar_texto_en_vuelo(self, texto: str) -> None:
        """Guarda el texto de un insert que sale, ANTES de llamar a Google."""
        with self._candado_en_vuelo:
            self._textos_en_vuelo.append(str(texto))

    def _descartar_texto_en_vuelo(self, texto: str) -> bool:
        """True si el texto era de un insert pendiente (y se consume esa anotación).

        Se consume una sola anotación por eco: si el dueño luego escribe a
        mano el mismo texto, ese mensaje sí pasa.
        """
        with self._candado_en_vuelo:
            if texto not in self._textos_en_vuelo:
                return False
            self._textos_en_vuelo.remove(texto)
            return True

    def _chat_terminado(self) -> None:
        log.warning("el chat en vivo de YouTube terminó o ya no existe; rebusco la "
                    "transmisión activa cada %.0f s", self.cadencia_rebusqueda_s)
        self.live_chat_id = None
        self._page_token = None
        self._proxima_busqueda = self._reloj_mono() + self.cadencia_rebusqueda_s
        self.intervalo_ms = int(self.cadencia_rebusqueda_s * 1000)

    def _rebuscar_chat(self) -> int:
        """Sin chat conocido: busca la transmisión activa con cadencia lenta, sin salir."""
        ahora_m = self._reloj_mono()
        if ahora_m < self._proxima_busqueda:
            self.intervalo_ms = max(int((self._proxima_busqueda - ahora_m) * 1000),
                                    INTERVALO_MINIMO_MS)
            return 0
        self._proxima_busqueda = ahora_m + self.cadencia_rebusqueda_s
        self.intervalo_ms = int(self.cadencia_rebusqueda_s * 1000)
        try:
            nuevo = self.buscar_chat()
        except ErrorChatTerminado:
            return 0
        except ErrorCuota:
            self._cuota_agotada_por_google()
            return 0
        except ErrorTwitch:
            log.warning("no pude buscar la transmisión activa de YouTube; reintento en %.0f s",
                        self.cadencia_rebusqueda_s, exc_info=True)
            return 0
        if nuevo:
            log.info("transmisión activa de YouTube encontrada: chat nuevo en marcha")
            self.live_chat_id = nuevo
            self._page_token = None
            self.intervalo_ms = INTERVALO_MINIMO_MS
        return 0

    def paso_entrada(self) -> int:
        """Una página de `liveChatMessages.list`. Regresa cuántos eventos nuevos entregó.

        Desde el 80 % de la cuota el intervalo se estira (ver
        `PresupuestoCuota.intervalo_lectura_ms`) para que las lecturas duren
        hasta el reinicio sin comerse la reserva de salida; solo cuando ya no
        quedan lecturas fuera de la reserva se espera al reinicio. Sin chat
        conocido (arranque sin transmisión o chat terminado) se rebusca la
        transmisión activa con cadencia lenta en vez de salir.
        """
        self._revisar_cambio_de_dia()
        if self.live_chat_id is None:
            return self._rebuscar_chat()
        if self.presupuesto is not None and self.presupuesto.sin_lecturas():
            self.intervalo_ms = self.presupuesto.intervalo_lectura_ms(self.intervalo_ms)
            return 0
        try:
            pagina = self.api.listar(self.live_chat_id, self._page_token)
        except ErrorChatTerminado:
            self._chat_terminado()
            return 0
        except ErrorCuota:
            self._cuota_agotada_por_google()
            self.intervalo_ms = (self.presupuesto.intervalo_lectura_ms(self.intervalo_ms)
                                 if self.presupuesto is not None else INTERVALO_MINIMO_MS)
            return 0
        if pagina.get("offlineAt"):
            # `offlineAt` viene en la respuesta 200 de `list` (no es un motivo
            # de error): la transmisión ya terminó, el chat guardado no sirve.
            self._chat_terminado()
            return 0
        self._page_token = pagina.get("nextPageToken") or self._page_token
        intervalo = pagina.get("pollingIntervalMillis") or INTERVALO_MINIMO_MS
        self.intervalo_ms = (self.presupuesto.intervalo_lectura_ms(intervalo)
                             if self.presupuesto is not None
                             else max(int(intervalo), INTERVALO_MINIMO_MS))
        entregados = 0
        for item in pagina.get("items") or []:
            evento = evento_desde_mensaje(item)
            if evento is None:
                self._contar_no_convertido(item)
                continue
            if not self.vistos.registrar(evento["mensaje_id"]):
                log.debug("mensaje reentregado por YouTube (%s): no se duplica", evento["mensaje_id"])
                continue
            if self._es_propio(evento):
                log.debug("mensaje propio (%s) devuelto por YouTube: no se contesta a sí mismo",
                          evento["mensaje_id"])
                continue
            try:
                self._entregar(evento)
            except Exception:
                self.vistos.olvidar(evento["mensaje_id"])
                raise
            entregados += 1
        return entregados

    def bucle_entrada(self, max_pasos: int | None = None) -> int:
        pasos = 0
        while not self.parar.is_set() and (max_pasos is None or pasos < max_pasos):
            self.paso_entrada()
            pasos += 1
            if max_pasos is None or pasos < max_pasos:
                self.dormir(self.intervalo_ms / 1000.0)
        return pasos

    # salida ───────────────────────────────────────────────────────

    def _esperar_chat(self) -> None:
        """Sin chat, duerme en vez de girar: en tramos cortos, hasta que haya chat o le pidan parar.

        Antes esto regresaba al instante y `bucle_salida` daba vueltas sin
        dormir (~0.8 s de CPU por segundo: un núcleo entero entre streams).
        La espera total es `espera_sin_chat_s` (por defecto, el intervalo de
        rebúsqueda); los tramos de ≤1 s hacen que un chat que aparece —el
        hilo de entrada lo encuentra— se tome sin esperar la vuelta entera.
        """
        restante = self.espera_sin_chat_s
        while self.live_chat_id is None and not self.parar.is_set() and restante > 0:
            tramo = min(restante, 1.0)
            if self.parar.wait(tramo):
                return
            restante -= tramo

    def paso_salida(self) -> bool:
        """Toma un mensaje del Núcleo (long-poll), lo publica a lo más una vez y avisa. True si tomó uno."""
        self._revisar_cambio_de_dia()
        if self.live_chat_id is None:
            self._esperar_chat()    # dormido, no girando: sin chat no se toma nada de la bandeja
            if self.live_chat_id is None:
                return False        # el mensaje espera en la bandeja del Núcleo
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
        if self.presupuesto is not None and not self.presupuesto.permite(COSTO_INSERTAR):
            self.cliente.chat_fallido(mid, self.dueno,
                                      "sin cuota de YouTube por hoy: el mensaje no se mandó")
            return True
        if self.enviados is not None:
            self.enviados.marcar_en_vuelo(mid)              # ANTES de Google: si la respuesta se pierde, consta
        # El texto queda pendiente en memoria ANTES de llamar: mientras el
        # insert está en vuelo no hay id que anotar, y el eco puede llegar
        # por `list` antes que la respuesta (la entrada corre en otro hilo).
        self._anotar_texto_en_vuelo(mensaje["texto"])
        try:
            respuesta = self.api.insertar(self.live_chat_id, mensaje["texto"])
            # El id que regresa `insertar` va al registro en disco YA: si vuelve
            # por `list` (incluso tras un reinicio) se descarta por mensaje_id.
            self._anotar_propio(respuesta)
            # Con el id ya anotado, el texto pendiente sobra: si el eco llegó
            # durante el vuelo ya lo consumió `_es_propio`, y si no, el id basta.
            self._descartar_texto_en_vuelo(str(mensaje["texto"]))
        except ErrorIrreparable:
            raise                                           # el servicio debe parar, no avisar fallido
        except ErrorCuota:
            self._cuota_agotada_por_google()
            self._descartar_texto_en_vuelo(str(mensaje["texto"]))   # rechazado con respuesta: no salió
            if self.enviados is not None:
                self.enviados.olvidar_en_vuelo(mid)         # Google lo rechazó con respuesta: no salió
            self.cliente.chat_fallido(mid, self.dueno,
                                      "YouTube dijo que la cuota del día se acabó: el mensaje no se mandó")
            return True
        except ErrorChatTerminado:
            self._chat_terminado()                          # el chat murió: la entrada lo rebuscará lento
            self._descartar_texto_en_vuelo(str(mensaje["texto"]))   # rechazado con respuesta: no salió
            if self.enviados is not None:
                self.enviados.olvidar_en_vuelo(mid)         # Google lo rechazó con respuesta: no salió
            self.cliente.chat_fallido(mid, self.dueno,
                                      "el chat en vivo de YouTube terminó: el mensaje no se mandó")
            return True
        except EnvioInseguro as e:
            # Sin respuesta: pudo salir y no hay id que anotar. El texto queda
            # pendiente en vuelo a propósito: su eco se descarta por texto.
            self.cliente.chat_fallido(mid, self.dueno, secretos.ocultar(str(e), self.api.cred))
            return True
        except ErrorTwitch as e:
            self._descartar_texto_en_vuelo(str(mensaje["texto"]))   # rechazado con respuesta: no salió
            if self.enviados is not None:
                self.enviados.olvidar_en_vuelo(mid)         # Google lo rechazó con respuesta: no salió
            self.cliente.chat_fallido(mid, self.dueno, secretos.ocultar(str(e), self.api.cred))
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
