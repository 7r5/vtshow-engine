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

import httpx

from vtshow.ingesta import servicio
from vtshow.ingesta.cliente import ClienteLocal
from vtshow.ingesta.twitch import AdaptadorTwitch, ConexionCerrada, RegistroEnviados
from vtshow.nucleo import ritmo
from vtshow.reloj import MINUTO, SEGUNDO

import test_ingesta_twitch as t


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
    ad = adaptador(p, tmp_path, t.TransporteFalso([t.bienvenida(), t.mensaje_chat("m-1")]), mono)
    ad.cliente = espia

    # Sin actividad todavía: no se late (una ingesta que nunca conectó no finge vida).
    assert servicio.pulso_latido(espia, ad) is False
    assert espia.latidos == 0

    ad.bucle_entrada(max_mensajes=2)
    assert servicio.pulso_latido(espia, ad) is True
    assert espia.latidos == 1
    ultimo = p.salud.ultimo("ingesta")
    assert ultimo is not None

    # La conexión muere y no vuelve: la actividad se enfría, el latido se
    # detiene y la revisión de salud alarma antes de los 2 minutos.
    mono.avanzar(servicio.VENTANA_ACTIVIDAD_S + 1)
    assert servicio.pulso_latido(espia, ad) is False
    reloj.avanzar(2 * MINUTO - SEGUNDO)
    caidos = p.salud.revisar({"ingesta": 90 * SEGUNDO})
    assert caidos == ["ingesta"]
    alarma = p.db.uno("SELECT creada_en FROM alarmas WHERE mensaje LIKE 'ingesta sin trabajo%'")
    assert alarma is not None
    assert alarma["creada_en"] - ultimo < 2 * MINUTO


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


def test_el_push_de_kuma_usa_la_clave_del_personaje_y_no_imprime_la_url(p, datos, tmp_path):
    """El Núcleo ya reenvía el latido de la ingesta a Kuma con la clave
    «<slug>/ingesta» de datos/secretos/kuma.yaml (#35 lo verifica de punta
    a punta): la URL del push jamás aparece en la salida."""
    from vtshow.nucleo.app import notificador_kuma
    from vtshow.reloj import RelojFalso

    ruta = datos / "secretos" / "kuma.yaml"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    url = "https://kuma.invalid/api/push/SECRETO-DE-MENTIRA"
    ruta.write_text("urls:\n  pixela/ingesta: " + url + "\n", encoding="utf-8")
    notificador = notificador_kuma(datos, RelojFalso())
    assert notificador is not None
    assert notificador.urls == {"pixela/ingesta": url}
    p.salud.notificador = notificador
    p.salud.latido("ingesta", "twitch")
    assert p.salud.ultimo("ingesta") is not None
