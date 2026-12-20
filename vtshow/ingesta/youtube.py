"""El adaptador de YouTube: `liveChatMessages.list` para leer e `insert` para escribir.

Leer: la API de YouTube no tiene WebSocket de chat; se sondea
`liveChatMessages.list` con el `pageToken` y el `pollingIntervalMillis` que
la propia respuesta indica. Cada mensaje de texto se convierte en un evento
`chat` del Núcleo con `mensaje_id` estable (el `id` del mensaje de YouTube):
si una página se repite o el sondeo se solapa, el adaptador lo reconoce en
su registro de vistos y no lo vuelve a mandar, y si se le escapara, el
Núcleo deduplica por (`red`, `mensaje_id`). Los eventos que no son texto
(Super Chat, Super Sticker, membresías) NO son de este adaptador: son el
#98 y aquí se descartan.

Escribir: `liveChatMessages.insert`. Y cada mensaje del Núcleo se publica
**a lo más una vez**, con el mismo registro en disco de la base compartida
que usa Twitch: el id queda «en vuelo» ANTES de llamar a Google y como
enviado ANTES de avisar `enviado`.

La cuota: la API cobra por llamada (tabla oficial de Google, verificada el
2026-12-20: `list` 5 unidades, `insert` 20, `liveBroadcasts.list` 1; el
tope por defecto del proyecto es 10 000 unidades/día y se reinicia a
medianoche del Pacífico). El adaptador lleva su propio libro,
`PresupuestoCuota` — separado del libro del Cerebro, que es de dinero, no
de unidades — guardado en disco para que un reinicio no lo olvide. Al 80 %
del día avisa al Núcleo con una alarma; al llegar al tope avisa crítico y
la ingesta **sigue leyendo más lento** (multiplica el intervalo de sondeo)
en vez de caerse: el chat se lee con retraso, pero no se pierde el servicio
ni se quema cuota que no hay. Si Google responde `quotaExceeded` aunque el
libro local no hubiera llegado, el libro se marca agotado igual: manda el
número de Google, no el nuestro.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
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
ZONA_CUOTA = ZoneInfo("America/Los_Angeles")     # la cuota se reinicia a medianoche del Pacífico
INTERVALO_MINIMO_MS = 1_000                      # ni aunque Google pida menos: no quemar cuota en vacío
FACTOR_LENTO = 4                                 # sin cuota, el sondeo se multiplica por esto…
INTERVALO_MAXIMO_MS = 60_000                     # …y nunca pasa de un minuto


class ErrorCuota(ErrorTwitch):
    """Google dijo que la cuota del día se acabó (`quotaExceeded`): no es un fallo del mensaje."""


def _razones_error(respuesta: httpx.Response) -> list[str]:
    try:
        errores = respuesta.json().get("error", {}).get("errors") or []
        return [str(e.get("reason")) for e in errores if isinstance(e, dict)]
    except (ValueError, AttributeError):
        return []


# ── conversión de mensajes ────────────────────────────────────────

def evento_desde_mensaje(item: dict) -> dict | None:
    """Un item de `liveChatMessages.list` → el `EventoIn` del Núcleo, o None si no es texto.

    Solo `textMessageEvent` es chat de texto. Un Super Chat, un Super
    Sticker o una membresía son eventos de dinero/comunidad (#98), no chat:
    aquí no se convierten.
    """
    snippet = item.get("snippet") or {}
    if snippet.get("type") != "textMessageEvent":
        return None
    mensaje_id = item.get("id")
    if not mensaje_id:
        return None
    autor = item.get("authorDetails") or {}
    usuario_id = str(autor.get("channelId") or snippet.get("authorChannelId") or "")
    if not usuario_id:
        return None
    nombre = autor.get("displayName") or ""
    detalle = snippet.get("textMessageDetails") or {}
    return {"red": RED, "tipo": "chat", "mensaje_id": str(mensaje_id),
            "usuario_id": usuario_id, "usuario": nombre, "nombre": nombre or None,
            "texto": snippet.get("displayMessage") or detalle.get("messageText") or "",
            "ocurrio_en": _ms_de_iso(snippet.get("publishedAt")),
            "datos": {"es_emote": False, "es_dueno": bool(autor.get("isChatOwner")),
                      "es_moderador": bool(autor.get("isChatModerator")),
                      "es_miembro": bool(autor.get("isChatSponsor")),
                      "live_chat_id": snippet.get("liveChatId")}}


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
                 hoy: Callable[[], str] = _dia_cuota):
        self.ruta = Path(ruta)
        self.tope = int(tope)
        self._hoy = hoy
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
                 url_token: str = secretos.URL_TOKEN):
        self.cred = cred
        self.ruta_secretos = Path(ruta_secretos)
        self.http = cliente or httpx.Client(timeout=30.0)
        self.base_url, self.url_token = base_url.rstrip("/"), url_token
        self._candado_refresco = threading.Lock()

    def _pedir(self, metodo: str, ruta: str, **kw) -> httpx.Response:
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
            if r.status_code >= 400:
                raise ErrorTwitch(secretos.ocultar(
                    f"YouTube respondió HTTP {r.status_code} en {ruta}", self.cred))
            return r
        raise ErrorTwitch("Google rechazó el token dos veces seguidas (HTTP 401)")

    def listar(self, live_chat_id: str, page_token: str | None = None) -> dict:
        params = {"liveChatId": live_chat_id, "part": "snippet,authorDetails"}
        if page_token:
            params["pageToken"] = page_token
        return self._pedir("GET", "/liveChatMessages", params=params).json()

    def insertar(self, live_chat_id: str, texto: str) -> dict:
        r = self._pedir("POST", "/liveChatMessages", params={"part": "snippet"}, json={
            "snippet": {"liveChatId": live_chat_id, "type": "textMessageEvent",
                        "textMessageDetails": {"messageText": texto}}})
        return r.json()

    def chat_en_vivo(self) -> str | None:
        """El `liveChatId` de la transmisión activa del canal, o None si no hay ninguna al aire."""
        r = self._pedir("GET", "/liveBroadcasts",
                        params={"part": "snippet", "broadcastStatus": "active", "broadcastType": "all"})
        items = r.json().get("items") or []
        if not items:
            return None
        return (items[0].get("snippet") or {}).get("liveChatId")


# ── el adaptador entero ───────────────────────────────────────────

class AdaptadorYouTube:
    """Lee el chat de YouTube hacia el Núcleo y publica lo que el Núcleo entrega, en dos bucles."""

    def __init__(self, cliente: ClienteIngesta, api: ApiYouTube, live_chat_id: str, *,
                 dueno: str = "ingesta-youtube", vistos: RegistroVistos | None = None,
                 enviados: RegistroEnviados | None = None, presupuesto: PresupuestoCuota | None = None,
                 espera_salida_ms: int = 20_000, entrega_intentos: int = 4,
                 entrega_espera_s: float = 0.5, dormir: Callable[[float], None] = time.sleep):
        self.cliente, self.api, self.live_chat_id = cliente, api, live_chat_id
        self.dueno = dueno
        self.vistos = vistos or RegistroVistos()
        self.enviados = enviados
        self.presupuesto = presupuesto
        self.espera_salida_ms = espera_salida_ms
        self.entrega_intentos, self.entrega_espera_s, self.dormir = entrega_intentos, entrega_espera_s, dormir
        self.parar = threading.Event()
        self._page_token: str | None = None
        self.intervalo_ms = INTERVALO_MINIMO_MS

    # cuota ────────────────────────────────────────────────────────

    def _anotar_cuota(self, costo: int) -> None:
        if self.presupuesto is None:
            return
        self._avisar(self.presupuesto.registrar(costo))

    def _avisar(self, avisos: list[str]) -> None:
        if not avisos or self.presupuesto is None:
            return
        alarma = getattr(self.cliente, "alarma", None)
        for aviso in avisos:
            dia = self.presupuesto.dia
            if aviso == "aviso":
                texto = (f"la ingesta de YouTube lleva {self.presupuesto.gastado} de "
                         f"{self.presupuesto.tope} unidades de cuota del día ({dia}); al llegar "
                         "al tope seguirá leyendo más lento hasta medianoche del Pacífico")
                severidad, clave = "aviso", f"youtube-cuota-aviso-{dia}"
            else:
                texto = (f"la ingesta de YouTube llegó al tope de cuota del día ({dia}): "
                         f"{self.presupuesto.tope} unidades; sigue leyendo más lento, sin caerse, "
                         "hasta que la cuota se reinicie a medianoche del Pacífico")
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

    def paso_entrada(self) -> int:
        """Una página de `liveChatMessages.list`. Regresa cuántos eventos nuevos entregó.

        Sin cuota, no llama: deja el intervalo en modo lento y regresa 0. El
        bucle duerme ese intervalo y vuelve a mirar; cuando el día de cuota
        rueda (medianoche del Pacífico), el libro se reinicia solo.
        """
        if self.presupuesto is not None and not self.presupuesto.permite(COSTO_LISTAR):
            self.intervalo_ms = min(max(self.intervalo_ms, INTERVALO_MINIMO_MS) * FACTOR_LENTO,
                                    INTERVALO_MAXIMO_MS)
            return 0
        try:
            pagina = self.api.listar(self.live_chat_id, self._page_token)
        except ErrorCuota:
            self._cuota_agotada_por_google()
            self.intervalo_ms = INTERVALO_MAXIMO_MS
            return 0
        self._anotar_cuota(COSTO_LISTAR)
        self._page_token = pagina.get("nextPageToken") or self._page_token
        intervalo = pagina.get("pollingIntervalMillis") or INTERVALO_MINIMO_MS
        self.intervalo_ms = max(int(intervalo), INTERVALO_MINIMO_MS)
        entregados = 0
        for item in pagina.get("items") or []:
            evento = evento_desde_mensaje(item)
            if evento is None:
                continue
            if not self.vistos.registrar(evento["mensaje_id"]):
                log.debug("mensaje reentregado por YouTube (%s): no se duplica", evento["mensaje_id"])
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
        if self.presupuesto is not None and not self.presupuesto.permite(COSTO_INSERTAR):
            self.cliente.chat_fallido(mid, self.dueno,
                                      "sin cuota de YouTube por hoy: el mensaje no se mandó")
            return True
        if self.enviados is not None:
            self.enviados.marcar_en_vuelo(mid)              # ANTES de Google: si la respuesta se pierde, consta
        try:
            self.api.insertar(self.live_chat_id, mensaje["texto"])
        except ErrorIrreparable:
            raise                                           # el servicio debe parar, no avisar fallido
        except ErrorCuota:
            self._cuota_agotada_por_google()
            if self.enviados is not None:
                self.enviados.olvidar_en_vuelo(mid)         # Google lo rechazó con respuesta: no salió
            self.cliente.chat_fallido(mid, self.dueno,
                                      "YouTube dijo que la cuota del día se acabó: el mensaje no se mandó")
            return True
        except EnvioInseguro as e:
            # Sin respuesta: pudo salir. Queda en vuelo y el siguiente tomar lo avisa enviado.
            self.cliente.chat_fallido(mid, self.dueno, secretos.ocultar(str(e), self.api.cred))
            return True
        except ErrorTwitch as e:
            if self.enviados is not None:
                self.enviados.olvidar_en_vuelo(mid)         # Google lo rechazó con respuesta: no salió
            self.cliente.chat_fallido(mid, self.dueno, secretos.ocultar(str(e), self.api.cred))
            return True
        self._anotar_cuota(COSTO_INSERTAR)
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
