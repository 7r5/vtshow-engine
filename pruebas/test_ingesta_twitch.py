"""La ingesta de Twitch (#32) contra un Twitch de mentira: EventSub falso y Helix falso.

Nada sale a la red: el WebSocket es un transporte de mentira con mensajes
guionados y Helix es un `httpx.MockTransport`. El Núcleo sí es el de verdad
(`ClienteLocal`): lo que el adaptador entrega tiene que registrarse ahí, una
sola vez, y lo que el adaptador publica tiene que salir de su bandeja.
"""
import json
import os

import httpx
import pytest
import yaml

from vtshow.ingesta import secretos
from vtshow.ingesta.cliente import ClienteLocal, ErrorRed
from vtshow.ingesta.twitch import (AdaptadorTwitch, ConexionCerrada, Helix, LimitadorRitmo,
                                   RegistroEnviados, RegistroVistos, SesionEventSub,
                                   evento_desde_notificacion)
from vtshow.nucleo import chat as chat_nucleo

from conftest import en_vivo

CLIENT_ID = "cid-de-mentira"
SECRETO = "secreto-de-mentira"
ACCESO = "token-de-acceso-viejo"
REFRESCO = "token-de-refresco-viejo"


# ── el Twitch de mentira ──────────────────────────────────────────

def credenciales(tmp_path, **cambios):
    datos = {"client_id": CLIENT_ID, "client_secret": SECRETO, "access_token": ACCESO,
             "refresh_token": REFRESCO, "broadcaster_id": "111", "bot_id": "222",
             "canal_access_token": "token-del-canal", "canal_refresh_token": "refresco-del-canal"}
    datos.update(cambios)
    ruta = tmp_path / "secretos" / "twitch.yaml"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(yaml.safe_dump(datos), encoding="utf-8")
    ruta.chmod(0o600)
    return secretos.cargar(ruta), ruta


class HelixFalso:
    """Helix + el servidor de tokens, detrás de un MockTransport. Registra cada petición."""

    def __init__(self, *, token_vencido: bool = False):
        self.peticiones: list[httpx.Request] = []
        self.enviados: list[dict] = []
        self.suscripciones: list[dict] = []
        self._token_vencido = token_vencido

        def manejar(request: httpx.Request) -> httpx.Response:
            self.peticiones.append(request)
            try:
                cuerpo = json.loads(request.content or b"{}") if request.content else {}
            except ValueError:
                cuerpo = {}
            if request.url.host == "id.twitch.tv":
                return httpx.Response(200, json={"access_token": "token-de-acceso-nuevo",
                                                 "refresh_token": "token-de-refresco-nuevo",
                                                 "expires_in": 3600})
            if request.url.path.endswith("/eventsub/subscriptions"):
                self.suscripciones.append(cuerpo)
                return httpx.Response(202, json={"data": [{"id": "sub-1", "status": "enabled"}]})
            if request.url.path.endswith("/chat/messages"):
                if self._token_vencido:
                    self._token_vencido = False
                    return httpx.Response(401, json={"message": "Invalid OAuth token"})
                self.enviados.append(cuerpo)
                return httpx.Response(200, json={"data": [{"is_sent": True, "message_id": "saliente-1"}]})
            return httpx.Response(404, json={})

        self.http = httpx.Client(transport=httpx.MockTransport(manejar))

    def helix(self, cred, ruta) -> Helix:
        return Helix(cred, ruta, cliente=self.http)


def _notificacion(tipo: str, evento: dict) -> str:
    return json.dumps({"metadata": {"message_type": "notification"},
                       "payload": {"subscription": {"type": tipo}, "event": evento}})


def mensaje_chat(mensaje_id: str, texto: str = "hola", *, fragmentos=None, tipo_mensaje: str = "text") -> str:
    fragmentos = fragmentos if fragmentos is not None else [{"type": "text", "text": texto}]
    return _notificacion("channel.chat.message", {
        "broadcaster_user_id": "111", "chatter_user_id": "999", "chatter_user_login": "ana",
        "chatter_user_name": "Ana", "message_id": mensaje_id, "message_type": tipo_mensaje,
        "timestamp": "2026-12-18T14:00:00.000Z", "message": {"text": texto, "fragments": fragmentos}})


def bienvenida(session_id: str = "sesion-1") -> str:
    return json.dumps({"metadata": {"message_type": "session_welcome"},
                       "payload": {"session": {"id": session_id, "keepalive_timeout_seconds": 10}}})


def reconexion(url: str = "wss://mentira/reconectar") -> str:
    return json.dumps({"metadata": {"message_type": "session_reconnect"},
                       "payload": {"session": {"id": "sesion-1", "reconnect_url": url}}})


class ConexionFalsa:
    def __init__(self, mensajes: list[str]):
        self.mensajes = list(mensajes)

    def recibir(self):
        return self.mensajes.pop(0) if self.mensajes else None

    def cerrar(self):
        pass


class TransporteFalso:
    def __init__(self, *conexiones: list[str]):
        self.conexiones = [ConexionFalsa(c) for c in conexiones]
        self.urls: list[str] = []

    def conectar(self, url: str):
        self.urls.append(url)
        return self.conexiones.pop(0)


def adaptador(p, tmp_path, helix_falso=None, **kw):
    cred, ruta = credenciales(tmp_path)
    falso = helix_falso or HelixFalso()
    return AdaptadorTwitch(ClienteLocal(p), falso.helix(cred, ruta),
                           transporte=kw.pop("transporte", TransporteFalso([])),
                           enviados=RegistroEnviados(tmp_path / "enviados.json"), **kw), falso


# ── conversión ────────────────────────────────────────────────────

def test_un_mensaje_de_chat_se_convierte_en_evento_del_nucleo():
    ev = evento_desde_notificacion(json.loads(mensaje_chat("m-1", "¡hola a todos!"))["payload"])
    assert ev["red"] == "twitch" and ev["tipo"] == "chat" and ev["mensaje_id"] == "m-1"
    assert ev["usuario"] == "ana" and ev["usuario_id"] == "999" and ev["texto"] == "¡hola a todos!"
    assert ev["ocurrio_en"] == 1797602400000
    assert ev["datos"]["es_emote"] is False


def test_un_mensaje_de_solo_emotes_no_es_texto():
    ev = evento_desde_notificacion(json.loads(mensaje_chat(
        "m-2", "", fragmentos=[{"type": "emote", "text": "Kappa", "emote": {"id": "25"}},
                               {"type": "emote", "text": "Kappa", "emote": {"id": "25"}}]))["payload"])
    assert ev["datos"]["es_emote"] is True


def test_un_susurro_nunca_es_chat():
    susurro = _notificacion("user.whisper.message", {
        "from_user_id": "999", "from_user_login": "ana", "to_user_id": "222",
        "message_id": "w-1", "whisper": {"text": "esto es un DM"}})
    assert evento_desde_notificacion(json.loads(susurro)["payload"]) is None


# ── entrada: registro, duplicados y reconexión ────────────────────

def verificar_entrada_sin_duplicados(p, tmp_path):
    """Tras una reconexión, Twitch reentrega el último mensaje: al Núcleo llega una sola vez."""
    transporte = TransporteFalso(
        [bienvenida(), mensaje_chat("m-1", "hola"), reconexion()],
        [bienvenida("sesion-2"), mensaje_chat("m-1", "hola"), mensaje_chat("m-2", "¿qué cantas?")])
    ad, falso = adaptador(p, tmp_path, transporte=transporte)
    ad.bucle_entrada(max_mensajes=6)
    assert len(falso.suscripciones) == 9                      # en la sesión migrada NO se vuelve a suscribir
    assert transporte.urls[1] == "wss://mentira/reconectar"
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    assert textos == ["hola", "¿qué cantas?"]


def test_la_entrada_registra_sin_duplicar_tras_reconectar(p, tmp_path):
    verificar_entrada_sin_duplicados(p, tmp_path)


def test_tras_el_silencio_de_keepalive_se_vuelve_a_suscribir(p, tmp_path):
    """La reconexión que NO viene de session_reconnect abre una sesión nueva: las
    suscripciones de la vieja no migran y el welcome tiene que volver a suscribir.
    Sin esto, el chat se quedaba mudo sin error tras el primer corte."""
    transporte = TransporteFalso([bienvenida()], [bienvenida("sesion-2")])
    ad, falso = adaptador(p, tmp_path, transporte=transporte)
    ad.bucle_entrada(max_mensajes=2)
    assert len(falso.suscripciones) == 18               # 9 por sesión: la nueva vuelve a suscribir todo
    assert transporte.urls[1] == transporte.urls[0]     # la URL base, no una de reconexión


class ConexionQueSeCierra:
    def __init__(self, mensajes):
        self.mensajes = list(mensajes)

    def recibir(self):
        if self.mensajes:
            return self.mensajes.pop(0)
        raise ConexionCerrada("cerrada de mentira")

    def cerrar(self):
        pass


def test_si_el_socket_se_cierra_se_reconecta_en_fresco_y_se_resuscribe(p, tmp_path):
    class TransporteQueSeCierra:
        def __init__(self):
            self.urls = []
            self._n = 0

        def conectar(self, url):
            self.urls.append(url)
            self._n += 1
            return ConexionQueSeCierra([bienvenida(f"sesion-{self._n}")])

    ad, falso = adaptador(p, tmp_path, transporte=TransporteQueSeCierra())
    ad.bucle_entrada(max_mensajes=2)
    assert len(falso.suscripciones) == 18               # 9 por sesión nueva


def test_la_entrega_al_nucleo_se_reintenta_sin_soltar_el_socket(tmp_path):
    """EventSub no reentrega a una sesión nueva: si el Núcleo tropieza un momento,
    el adaptador reintenta la entrega con backoff en vez de tirar el WebSocket."""
    class ClienteQueFallaDosVeces:
        def __init__(self):
            self.llamadas = 0
            self.eventos = []

        def evento(self, evento):
            self.llamadas += 1
            if self.llamadas < 3:
                raise ErrorRed("la API no responde de mentira")
            self.eventos.append(evento)
            return {}

    cliente = ClienteQueFallaDosVeces()
    cred, ruta = credenciales(tmp_path)
    falso = HelixFalso()
    ad = AdaptadorTwitch(cliente, falso.helix(cred, ruta),
                         transporte=TransporteFalso([bienvenida(), mensaje_chat("m-9", "sigo aquí")]),
                         dormir=lambda s: None)
    ad.bucle_entrada(max_mensajes=2)
    assert cliente.llamadas == 3
    assert [e["mensaje_id"] for e in cliente.eventos] == ["m-9"]


def test_la_sesion_se_suscribe_al_chat_del_canal(tmp_path):
    falso = HelixFalso()
    cred, ruta = credenciales(tmp_path)
    vistos = RegistroVistos()
    sesion = SesionEventSub(falso.helix(cred, ruta), lambda ev: None, vistos)
    assert sesion.procesar(bienvenida()) == "welcome"
    sub = falso.suscripciones[0]
    assert sub["type"] == "channel.chat.message"
    assert sub["condition"] == {"broadcaster_user_id": "111", "user_id": "222"}
    assert sub["transport"] == {"method": "websocket", "session_id": "sesion-1"}
    assert len(falso.suscripciones) == 9                # chat + los eventos del #33


# ── salida: a lo más una vez y con ritmo ──────────────────────────

def _encolar(p, reloj, texto="¡Ya estamos en vivo!"):
    en_vivo(p, reloj)
    return chat_nucleo.encolar(p, texto=texto, origen="manager", clave="aviso-1")[0]


def verificar_salida_a_lo_mas_una_vez(p, reloj, tmp_path):
    """Si el adaptador cae tras publicar y el Núcleo vuelve a entregar el mensaje, no se republica."""
    mid = _encolar(p, reloj)
    ad, falso = adaptador(p, tmp_path)
    assert ad.paso_salida() is True
    assert len(falso.enviados) == 1
    # El mensaje quedó «enviado»; lo devolvemos a la bandeja a mano para simular
    # que el aviso se perdió (lease vencido tras una caída) y se vuelve a tomar.
    p.db.ejecutar("UPDATE mensajes_chat SET estado = 'pendiente', lease_dueno = NULL, lease_hasta = NULL "
                  "WHERE id = ?", (mid,))
    reloj.avanzar(2000)                                       # la pausa mínima entre mensajes del Núcleo
    assert ad.paso_salida() is True
    assert len(falso.enviados) == 1                           # no se republicó…
    fila = p.db.uno("SELECT estado FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "enviado"                        # …pero sí se avisó


def test_la_salida_es_a_lo_mas_una_vez(p, reloj, tmp_path):
    verificar_salida_a_lo_mas_una_vez(p, reloj, tmp_path)


def verificar_ritmo_de_twitch():
    """El limitador no deja pasar más de `maximo` envíos por ventana: el siguiente espera."""
    ahora = [1000.0]
    esperas = []

    def dormir(s):
        esperas.append(s)
        ahora[0] += s

    lim = LimitadorRitmo(maximo=3, ventana_s=30.0, reloj=lambda: ahora[0], dormir=dormir)
    for _ in range(3):
        lim.esperar()
    assert esperas == []
    lim.esperar()                                             # el cuarto ya no cabe en la ventana
    assert esperas and esperas[0] == 30.0


def test_el_ritmo_de_twitch_se_respeta():
    verificar_ritmo_de_twitch()


def test_un_fallo_de_twitch_se_avisa_como_fallido(p, reloj, tmp_path):
    mid = _encolar(p, reloj)

    def manejar_roto(request):
        return httpx.Response(500, json={})

    cred, ruta = credenciales(tmp_path)
    helix = Helix(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar_roto)))
    ad = AdaptadorTwitch(ClienteLocal(p), helix, transporte=TransporteFalso([]),
                         enviados=RegistroEnviados(tmp_path / "enviados.json"))
    assert ad.paso_salida() is True
    fila = p.db.uno("SELECT estado, intentos FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "pendiente" and fila["intentos"] == 1   # fallido con reintento del Núcleo


# ── secretos: refresco sin fugas ──────────────────────────────────

def verificar_refresco_sin_fugas(tmp_path):
    cred, ruta = credenciales(tmp_path)
    falso = HelixFalso(token_vencido=True)
    helix = falso.helix(cred, ruta)
    helix.mandar_chat("probando")
    assert len(falso.enviados) == 1                            # reintentó con el token nuevo y salió
    guardado = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    assert guardado["access_token"] == "token-de-acceso-nuevo"
    assert guardado["refresh_token"] == "token-de-refresco-nuevo"   # el par rotado quedó guardado
    assert (os.stat(ruta).st_mode & 0o777) == 0o600
    assert falso.peticiones[-1].headers["Authorization"] == "Bearer token-de-acceso-nuevo"


def test_el_refresco_guarda_el_par_nuevo_y_no_filtra(tmp_path):
    verificar_refresco_sin_fugas(tmp_path)


def test_los_secretos_no_salen_en_errores_ni_en_repr(tmp_path):
    cred, _ = credenciales(tmp_path)
    for valor in (SECRETO, ACCESO, REFRESCO):
        assert valor not in repr(cred)
    texto = secretos.ocultar(f"falló con Bearer {ACCESO} y secreto {SECRETO}", cred)
    assert ACCESO not in texto and SECRETO not in texto
    with pytest.raises(secretos.SinCredenciales):
        secretos.cargar(tmp_path / "secretos" / "no-existe.yaml")


def test_el_registro_de_enviados_sobrevive_al_proceso(tmp_path):
    ruta = tmp_path / "enviados.json"
    RegistroEnviados(ruta).marcar(7)
    assert RegistroEnviados(ruta).ya(7) is True
    assert RegistroEnviados(ruta).ya(8) is False


def test_el_registro_en_vuelo_sobrevive_al_proceso(tmp_path):
    """La marca «en vuelo» se guarda en el mismo JSON ANTES de llamar a Helix:
    un RegistroEnviados nuevo sobre el mismo archivo (un reinicio del proceso)
    sigue viendo el id en vuelo, así que no se republica tras la caída."""
    ruta = tmp_path / "enviados.json"
    RegistroEnviados(ruta).marcar_en_vuelo(9)
    nuevo = RegistroEnviados(ruta)
    assert nuevo.en_vuelo(9) is True
    assert nuevo.ya(9) is False
    # El olvido tras un rechazo claro también persiste: no resucita en vuelo.
    nuevo.olvidar_en_vuelo(9)
    assert RegistroEnviados(ruta).en_vuelo(9) is False
    # Y marcar como enviado saca el id de en vuelo en disco, no solo en memoria.
    RegistroEnviados(ruta).marcar_en_vuelo(10)
    RegistroEnviados(ruta).marcar(10)
    ultimo = RegistroEnviados(ruta)
    assert ultimo.ya(10) is True and ultimo.en_vuelo(10) is False


def test_un_envio_sin_respuesta_no_se_republica_tras_un_reinicio(p, reloj, tmp_path):
    """Como test_un_envio_sin_respuesta_no_se_republica, pero el segundo tomar lo
    hace un adaptador NUEVO con un registro NUEVO sobre el mismo archivo: la
    marca en vuelo tiene que venir del disco, no de la memoria del proceso."""
    mid = _encolar(p, reloj)
    intentos = []

    def manejar(request):
        if request.url.path.endswith("/chat/messages"):
            intentos.append(1)
            raise httpx.ConnectTimeout("se perdió la respuesta", request=request)
        return httpx.Response(404, json={})

    cred, ruta = credenciales(tmp_path)
    helix = Helix(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))
    registro = tmp_path / "enviados.json"
    ad = AdaptadorTwitch(ClienteLocal(p), helix, transporte=TransporteFalso([]),
                         enviados=RegistroEnviados(registro))
    assert ad.paso_salida() is True
    reloj.avanzar(2000)                                       # la pausa mínima entre mensajes del Núcleo
    ad2 = AdaptadorTwitch(ClienteLocal(p), helix, transporte=TransporteFalso([]),
                          enviados=RegistroEnviados(registro))   # «reinicio»: registro recreado del disco
    assert ad2.paso_salida() is True
    assert len(intentos) == 1                                 # ni un POST más tras el reinicio
    fila = p.db.uno("SELECT estado FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "enviado"


def test_un_envio_sin_respuesta_no_se_republica(p, reloj, tmp_path):
    """Helix acepta el mensaje pero la respuesta se pierde (timeout): al volver a
    tomarlo, el adaptador lo avisa enviado SIN mandar un segundo POST a Twitch."""
    mid = _encolar(p, reloj)
    intentos = []

    def manejar(request):
        if request.url.path.endswith("/chat/messages"):
            intentos.append(1)
            raise httpx.ConnectTimeout("se perdió la respuesta", request=request)
        return httpx.Response(404, json={})

    cred, ruta = credenciales(tmp_path)
    helix = Helix(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))
    ad = AdaptadorTwitch(ClienteLocal(p), helix, transporte=TransporteFalso([]),
                         enviados=RegistroEnviados(tmp_path / "enviados.json"))
    assert ad.paso_salida() is True
    reloj.avanzar(2000)                                       # la pausa mínima entre mensajes del Núcleo
    assert ad.paso_salida() is True
    assert len(intentos) == 1                                 # ni un POST más: pudo haber salido
    fila = p.db.uno("SELECT estado FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "enviado"


def test_si_guardar_el_par_nuevo_falla_es_irreparable(tmp_path, monkeypatch):
    """El refresh_token viejo ya no sirve cuando el nuevo no se pudo guardar:
    eso es un paro del servicio, no un reintento más."""
    cred, ruta = credenciales(tmp_path)
    falso = HelixFalso()

    def guardar_roto(ruta_, cred_):
        raise OSError("disco lleno de mentira")

    monkeypatch.setattr(secretos, "guardar", guardar_roto)
    with pytest.raises(secretos.ErrorIrreparable):
        secretos.refrescar(cred, ruta, cliente=falso.http)


def test_la_salida_irreparable_detiene_el_bucle():
    class ClienteStub:
        def chat_tomar(self, dueno, red, espera_ms):
            return {"id": 5, "texto": "hola"}

        def chat_enviado(self, mid, dueno):
            raise AssertionError("no debió avisar enviado")

        def chat_fallido(self, mid, dueno, motivo):
            raise AssertionError("un irreparable no se avisa como fallido")

    class HelixStub:
        cred = None

        def mandar_chat(self, texto):
            raise secretos.ErrorIrreparable("el par nuevo no se pudo guardar")

    ad = AdaptadorTwitch(ClienteStub(), HelixStub(), transporte=TransporteFalso([]), enviados=None)
    with pytest.raises(secretos.ErrorIrreparable):
        ad.bucle_salida(max_pasos=1)
    assert ad.parar.is_set()
