"""La vigilancia de la ingesta (#35): latido por actividad, audiencia y jitter.

El adaptador es el real, contra el Twitch de mentira de test_ingesta_twitch
y el Núcleo de verdad (`ClienteLocal`). Lo que se prueba:

- el latido solo sale si la entrada tuvo actividad real hace poco; si la
  conexión muere y no vuelve, el latido se detiene y la alarma del Núcleo
  sale en menos de 2 min desde el último trabajo;
- tras reconectar, la actividad (y el latido) vuelven y lo reentregado por
  Twitch no se duplica en el Núcleo;
- la audiencia se lee de Helix (`GET /streams`) y llega al ritmo del
  Núcleo; sin stream en vivo no se reporta nada;
- la espera de reconexión lleva jitter: entre la mitad y la espera entera.
"""
import json
import logging
import threading
import time

import httpx
import pytest

from vtshow.ingesta import secretos, servicio
from vtshow.ingesta.cliente import ClienteLocal
from vtshow.ingesta.twitch import AdaptadorTwitch, ConexionCerrada, Helix, RegistroEnviados
from vtshow.nucleo import ritmo
from vtshow.reloj import MINUTO, SEGUNDO

import test_ingesta_twitch as t


def keepalive() -> str:
    return json.dumps({"metadata": {"message_type": "session_keepalive"}, "payload": {}})


def revocacion() -> str:
    return json.dumps({"metadata": {"message_type": "revocation"},
                       "payload": {"subscription": {"type": "channel.chat.message",
                                                    "status": "authorization_revoked"}}})


def revocacion_de(tipo: str) -> str:
    return json.dumps({"metadata": {"message_type": "revocation"},
                       "payload": {"subscription": {"type": tipo,
                                                    "status": "authorization_revoked"}}})


class PararQueRegistra:
    """El `parar` de un adaptador de mentira: registra las esperas pedidas
    y no bloquea de verdad (un respiro de 1 ms para no girar en vacío)."""

    def __init__(self):
        self.esperas: list[float] = []
        self._puesto = False

    def is_set(self):
        return self._puesto

    def set(self):
        self._puesto = True

    def wait(self, timeout=None):
        self.esperas.append(timeout)
        time.sleep(0.001)
        return self._puesto


class RelojMonotono:
    """El `ahora` del adaptador, avanzable a mano."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def avanzar(self, s):
        self.t += s


class ClienteEspia:
    def __init__(self, real):
        self.real = real
        self.latidos = 0
        self.audiencias = []

    def latido(self, detalle=None):
        self.latidos += 1
        return self.real.latido(detalle)

    def audiencia(self, red, espectadores):
        self.audiencias.append((red, espectadores))
        return self.real.audiencia(red, espectadores)

    def __getattr__(self, nombre):
        return getattr(self.real, nombre)


def adaptador(p, tmp_path, transporte, reloj_mono):
    cred, ruta = t.credenciales(tmp_path)
    falso = t.HelixFalso()
    return AdaptadorTwitch(ClienteLocal(p), falso.helix(cred, ruta), transporte=transporte,
                           enviados=RegistroEnviados(tmp_path / "e.json"), ahora=reloj_mono)


# ── audiencia ─────────────────────────────────────────────────────

def test_espectadores_sale_de_helix_y_sin_stream_es_none(tmp_path):
    cred, ruta = t.credenciales(tmp_path)

    def manejar(request):
        if request.url.path.endswith("/streams"):
            return httpx.Response(200, json={"data": [{"viewer_count": 42}]})
        return httpx.Response(404, json={})

    helix = t.Helix(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))
    assert helix.espectadores() == 42

    def sin_stream(request):
        return httpx.Response(200, json={"data": []})

    helix2 = t.Helix(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(sin_stream)))
    assert helix2.espectadores() is None


def test_pulso_audiencia_reporta_al_nucleo_y_sin_vivo_no_reporta(p, tmp_path):
    class HelixEsp:
        def __init__(self, conteo):
            self.conteo = conteo

        def espectadores(self):
            return self.conteo

    espia = ClienteEspia(ClienteLocal(p))
    assert servicio.pulso_audiencia(espia, HelixEsp(17)) == 17
    assert espia.audiencias == [("twitch", 17)]
    assert ritmo.espectadores(p) == 17

    assert servicio.pulso_audiencia(espia, HelixEsp(None)) is None
    assert espia.audiencias == [("twitch", 17)], "sin stream en vivo no se reporta nada"


# ── jitter ────────────────────────────────────────────────────────

def test_la_espera_de_reconexion_lleva_jitter_acotado():
    assert servicio.espera_con_jitter(10.0, 0.0) == 5.0
    assert servicio.espera_con_jitter(10.0, 0.5) == 7.5
    for sorteo in (0.0, 0.25, 0.999):
        real = servicio.espera_con_jitter(60.0, sorteo)
        assert 30.0 <= real <= 60.0


# ── latido por actividad y alarma en menos de 2 min ───────────────

def test_el_latido_sigue_a_la_actividad_y_su_ausencia_alarma_en_menos_de_2_min(p, reloj, tmp_path):
    mono = RelojMonotono()
    espia = ClienteEspia(ClienteLocal(p))
    ad = adaptador(p, tmp_path, t.TransporteFalso(
        [t.bienvenida(), keepalive(), t.mensaje_chat("m-1")]), mono)
    ad.cliente = espia

    # Sin actividad todavía: no se late (una ingesta que nunca conectó no finge vida).
    assert servicio.pulso_latido(espia, ad) is False
    assert espia.latidos == 0

    ad.bucle_entrada(max_mensajes=3)
    # La muerte se mide desde el ÚLTIMO mensaje del WebSocket (en el reloj
    # del Núcleo), no desde el último latido: si se midiera desde el latido,
    # una ventana de actividad larga escondería el retraso y la alarma
    # saldría tarde sin que la prueba lo viera.
    muerte = reloj.ahora()
    assert servicio.pulso_latido(espia, ad) is True
    assert espia.latidos == 1

    # El hilo de latido chequea cada INTERVALO_LATIDO_S: se simula esa
    # cadencia (los dos relojes avanzan juntos) hasta que el latido se
    # detiene, y desde ahí la revisión de salud tiene que alarmar antes de
    # que se cumplan 2 min desde la muerte.
    while servicio.pulso_latido(espia, ad):
        mono.avanzar(servicio.INTERVALO_LATIDO_S)
        reloj.avanzar(int(servicio.INTERVALO_LATIDO_S) * SEGUNDO)
    ultimo = p.salud.ultimo("ingesta")
    assert ultimo is not None
    # La alarma sale en cuanto el último latido cumple el umbral de 90 s.
    reloj.avanzar(ultimo + 91 * SEGUNDO - reloj.ahora())
    caidos = p.salud.revisar({"ingesta": 90 * SEGUNDO})
    assert caidos == ["ingesta"]
    alarma = p.db.uno("SELECT creada_en FROM alarmas WHERE mensaje LIKE 'ingesta sin trabajo%'")
    assert alarma is not None
    assert alarma["creada_en"] - muerte < 2 * MINUTO


def test_conectar_sin_suscripcion_no_es_actividad(p, tmp_path):
    """Un socket que conecta pero cuya suscripción siempre falla (403 por
    scope faltante): conectar no late. Si contara como actividad, el bucle
    de backoff la refrescaría en cada intento y la alarma nunca saldría."""
    cred, ruta = t.credenciales(tmp_path)
    helix = Helix(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(403, json={}))))
    mono = RelojMonotono()
    ad = AdaptadorTwitch(ClienteLocal(p), helix, transporte=t.TransporteFalso([t.bienvenida()]),
                         enviados=RegistroEnviados(tmp_path / "e.json"), ahora=mono)
    with pytest.raises(secretos.ErrorTwitch):
        ad.bucle_entrada(max_mensajes=1)
    assert ad.actividad_reciente(servicio.VENTANA_ACTIVIDAD_S) is False
    espia = ClienteEspia(ClienteLocal(p))
    assert servicio.pulso_latido(espia, ad) is False
    assert espia.latidos == 0


def test_la_revocacion_borra_la_actividad_aunque_el_socket_siga(p, tmp_path):
    """Tras una revocación la conexión sigue abierta y los keepalives
    llegan igual (aquí llega uno DESPUÉS de la revocación), pero el chat
    está muerto: ese keepalive no cuenta como actividad, la actividad se
    borra y el latido se detiene en el acto."""
    mono = RelojMonotono()
    espia = ClienteEspia(ClienteLocal(p))
    ad = adaptador(p, tmp_path, t.TransporteFalso(
        [t.bienvenida(), t.mensaje_chat("m-1"), revocacion(), keepalive()]), mono)
    ad.cliente = espia
    ad.bucle_entrada(max_mensajes=4)
    assert ad.actividad_reciente(servicio.VENTANA_ACTIVIDAD_S) is False
    assert servicio.pulso_latido(espia, ad) is False
    assert espia.latidos == 0


def test_la_revocacion_de_otro_tipo_no_mata_la_actividad(p, tmp_path):
    """Re-review del #106 (19:32): revocar un tipo que NO es el chat (p. ej.
    `channel.subscribe`, como cae al revocarse el OAuth del canal) no apaga
    la actividad: el chat sigue vivo en el mismo socket, así que el mensaje
    y el keepalive que llegan después cuentan como actividad, el latido
    sigue y el tipo revocado queda en `fallos_suscripcion`."""
    mono = RelojMonotono()
    espia = ClienteEspia(ClienteLocal(p))
    ad = adaptador(p, tmp_path, t.TransporteFalso(
        [t.bienvenida(), revocacion_de("channel.subscribe"),
         t.mensaje_chat("m-1"), keepalive()]), mono)
    ad.cliente = espia
    ad.bucle_entrada(max_mensajes=4)
    assert ad.sesion.suscripcion_activa is True
    assert [f["tipo"] for f in ad.sesion.fallos_suscripcion] == ["channel.subscribe"]
    assert ad.actividad_reciente(servicio.VENTANA_ACTIVIDAD_S) is True
    assert servicio.pulso_latido(espia, ad) is True
    assert espia.latidos == 1


def test_toda_reconexion_espera_con_jitter_y_el_welcome_la_reinicia(p, tmp_path):
    """El backoff con jitter vive dentro del bucle de entrada: un socket
    cerrado y un silencio de keepalive esperan antes de reconectar (nada de
    reconexiones inmediatas en bucle), y un welcome con suscripción buena
    reinicia la espera en vez de dejarla doblada para siempre."""
    mono = RelojMonotono()
    transporte = t.TransporteFalso.__new__(t.TransporteFalso)
    transporte.conexiones = [
        t.ConexionQueSeCierra([t.bienvenida(), t.mensaje_chat("m-1")]),      # corte de socket
        t.ConexionFalsa([t.bienvenida("sesion-2"), t.mensaje_chat("m-2")]),  # luego silencio
        t.ConexionFalsa([t.bienvenida("sesion-3")]),
    ]
    transporte.urls = []
    cred, ruta = t.credenciales(tmp_path)
    falso = t.HelixFalso()
    ad = AdaptadorTwitch(ClienteLocal(p), falso.helix(cred, ruta), transporte=transporte,
                         enviados=RegistroEnviados(tmp_path / "e.json"), ahora=mono,
                         espera_reconexion_s=4.0, aleatorio=lambda: 0.0)
    parar = PararQueRegistra()
    ad.parar = parar
    ad.bucle_entrada(max_mensajes=5)
    # jitter(4, 0) = 2 en las dos reconexiones: si el welcome no reiniciara
    # la espera, la segunda sería jitter(8, 0) = 4.
    assert parar.esperas == [2.0, 2.0]


def test_tras_reconectar_la_actividad_vuelve_y_lo_reentregado_no_se_duplica(p, tmp_path):
    mono = RelojMonotono()

    class ConexionQueSeCae(t.ConexionFalsa):
        def recibir(self):
            if self.mensajes:
                return self.mensajes.pop(0)
            raise ConexionCerrada("se cayó")

    transporte = t.TransporteFalso.__new__(t.TransporteFalso)
    transporte.conexiones = [
        ConexionQueSeCae([t.bienvenida(), t.mensaje_chat("m-1", "hola")]),
        t.ConexionFalsa([t.bienvenida("sesion-2"), t.mensaje_chat("m-1", "hola")]),
    ]
    transporte.urls = []
    ad = adaptador(p, tmp_path, transporte, mono)

    # La primera conexión entrega m-1 y se cae; el bucle reconecta solo y la
    # reentrega del mismo mensaje no crea un segundo evento en el Núcleo.
    try:
        ad.bucle_entrada(max_mensajes=4)
    except ConexionCerrada:
        # TransporteFalso se queda sin conexiones al tercer intento: el bucle
        # ya había reconectado y procesado la reentrega para entonces.
        pass
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    assert textos == ["hola"], f"lo reentregado tras reconectar se duplicó: {textos}"
    assert ad.actividad_reciente(servicio.VENTANA_ACTIVIDAD_S) is True
    mono.avanzar(servicio.VENTANA_ACTIVIDAD_S + 1)
    assert ad.actividad_reciente(servicio.VENTANA_ACTIVIDAD_S) is False


def test_el_push_de_kuma_usa_la_clave_del_personaje_y_no_imprime_la_url(p, datos, monkeypatch, caplog):
    """El Núcleo ya reenvía el latido de la ingesta a Kuma con la clave
    «<slug>/ingesta» de datos/secretos/kuma.yaml (#35 lo verifica de punta
    a punta): el push se manda de verdad a esa URL y la URL jamás aparece
    en los logs."""
    from vtshow.nucleo.app import notificador_kuma
    from vtshow.reloj import RelojFalso

    ruta = datos / "secretos" / "kuma.yaml"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    url = "https://kuma.invalid/api/push/SECRETO-DE-MENTIRA"
    ruta.write_text("urls:\n  pixela/ingesta: " + url + "\n", encoding="utf-8")
    notificador = notificador_kuma(datos, RelojFalso())
    assert notificador is not None
    assert notificador.urls == {"pixela/ingesta": url}

    pushes = []

    def get_falso(u, params=None, timeout=None):
        pushes.append((u, params))
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "get", get_falso)
    p.salud.notificador = notificador
    with caplog.at_level(logging.DEBUG):
        p.salud.latido("ingesta", "twitch")
        for _ in range(200):                    # el push sale en un hilo
            if pushes:
                break
            time.sleep(0.01)
    assert p.salud.ultimo("ingesta") is not None
    assert pushes, "el latido no se reenvió a Kuma"
    assert pushes[0][0] == url
    assert pushes[0][1]["status"] == "up"
    assert url not in caplog.text
    assert "SECRETO-DE-MENTIRA" not in caplog.text


# ── el servicio entero, con todo lo de fuera falso ────────────────

class CredFalsa:
    broadcaster_id = "111"


class ClienteFalso:
    def latido(self, detalle=None):
        return {}

    def audiencia(self, red, espectadores):
        return {}


class HelixInerte:
    def espectadores(self):
        return None


class HelixQueRevienta:
    def espectadores(self):
        raise secretos.ErrorIrreparable("no pude guardar el par de tokens nuevo, hay que parar")


class AdaptadorQueSeCae:
    """La entrada se cae siempre; a la segunda caída pide parar."""

    def __init__(self, *a, **kw):
        self.parar = PararQueRegistra()
        self._caidas = 0

    def actividad_reciente(self, maximo_s):
        return False

    def bucle_entrada(self):
        self._caidas += 1
        if self._caidas >= 2:
            self.parar.set()
        raise RuntimeError("caída de mentira")

    def bucle_salida(self, max_pasos=1):
        time.sleep(0.01)


class AdaptadorQueSeRecuperaYVuelveACaer:
    """Primera caída sin actividad; en la segunda tuvo un welcome bueno
    (su `ultima_actividad` avanza) antes de caerse, y ahí pide parar."""

    def __init__(self, *a, **kw):
        self.parar = PararQueRegistra()
        self.ultima_actividad = None
        self._caidas = 0

    def actividad_reciente(self, maximo_s):
        return False

    def bucle_entrada(self):
        self._caidas += 1
        if self._caidas >= 2:
            self.ultima_actividad = 2000.0   # el welcome bueno de esta vuelta
            self.parar.set()
        raise RuntimeError("caída de mentira")

    def bucle_salida(self, max_pasos=1):
        time.sleep(0.01)


class AdaptadorBloqueado:
    """La entrada espera en silencio hasta que algo pone `parar`."""

    def __init__(self, *a, **kw):
        self.parar = threading.Event()

    def actividad_reciente(self, maximo_s):
        return False

    def bucle_entrada(self):
        self.parar.wait(30)

    def bucle_salida(self, max_pasos=1):
        time.sleep(0.01)


def correr_servir_falso(tmp_path, adaptador, helix, *, aleatorio=None, intervalo_audiencia=None):
    """Corre `servicio.servir` con Twitch, el Núcleo y los secretos falsos.

    Regresa (código de salida, adaptador). El sorteo de jitter se inyecta
    con `aleatorio`, para ver la espera que el hilo de entrada pide de
    verdad y no solo la función pura.
    """
    token = tmp_path / "token.txt"
    token.write_text("token-de-mentira", encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(servicio.secretos, "ruta_secretos", lambda datos: tmp_path / "twitch.yaml")
        mp.setattr(servicio.secretos, "cargar", lambda ruta: CredFalsa())
        mp.setattr(servicio.secretos, "avisos_de_permisos", lambda ruta: [])
        mp.setattr(servicio, "ClienteHttp", lambda *a, **kw: ClienteFalso())
        mp.setattr(servicio, "Helix", lambda cred, ruta, **kw: helix)
        mp.setattr(servicio, "AdaptadorTwitch", lambda *a, **kw: adaptador)
        if intervalo_audiencia is not None:
            mp.setattr(servicio, "INTERVALO_AUDIENCIA_S", intervalo_audiencia)
        kwargs = {"aleatorio": aleatorio} if aleatorio is not None else {}
        codigo = servicio.servir(datos=tmp_path, api="http://nucleo.invalid", slug="pixela",
                                 token_archivo=str(token), **kwargs)
    return codigo, adaptador


def test_el_backoff_del_servicio_se_reinicia_tras_un_welcome_bueno(tmp_path):
    """Caída, welcome bueno, caída: la segunda espera vuelve a ser la
    inicial en vez de la doblada. Sin el reinicio, tras unos incidentes
    cada caída esperaría 30-60 s aunque la entrada llevara horas sana."""
    codigo, ad = correr_servir_falso(tmp_path, AdaptadorQueSeRecuperaYVuelveACaer(),
                                     HelixInerte(), aleatorio=lambda: 0.0)
    assert codigo == 0
    reconexiones = [e for e in ad.parar.esperas
                    if e not in (servicio.INTERVALO_LATIDO_S, servicio.INTERVALO_AUDIENCIA_S)]
    # Con sorteo 0: jitter(1) = 0.5 las dos veces; sin reinicio la segunda
    # sería jitter(2) = 1.0.
    assert reconexiones == [0.5, 0.5], f"la segunda espera no volvió a la inicial: {ad.parar.esperas}"


def test_un_error_irreparable_en_la_audiencia_para_el_servicio(tmp_path):
    """El hilo de audiencia llama a Helix cada minuto: si el refresco no
    pudo guardar el par de tokens nuevo, es fatal también ahí (antes el
    `except Exception` se lo tragaba y el hilo seguía con un refresh token
    ya gastado). El servicio entero para y sale con código 1."""
    codigo, _ = correr_servir_falso(tmp_path, AdaptadorBloqueado(), HelixQueRevienta(),
                                    intervalo_audiencia=0.05)
    assert codigo == 1
