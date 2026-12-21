"""El Cerebro precalienta la voz: cada línea que el Núcleo le acepta ya se está sintetizando cuando la voz llega a ella.

Lo que importa aquí no es que funcione cuando todo sale bien, sino que precalentar NUNCA le cueste nada al Cerebro (ni
tiempo, ni una línea, ni un reintento) y nunca gaste de más: topes propios, corta-circuito, un tope duro en el Núcleo y
un alcance de token que solo sirve para esa ruta. Y que lo que se precalienta sea EXACTAMENTE lo que luego se dice: si
no, se pagaría la voz dos veces.
"""
import threading
import time
from collections import Counter, deque

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from vtshow.adaptadores.openai_falso import OpenAIFalso
from vtshow.adaptadores.voz import ReproductorFalso, VozReal
from vtshow.api.app import crear_app
from vtshow.api.auth import ALCANCES_POR_CLIENTE, Tokens
from vtshow.cerebro.backend import BackendHttp, BackendLocal
from vtshow.cerebro.precalentar import CLAVE_ALARMA, CLAVE_SIN_PERMISO, Precalentador
from vtshow.cerebro.trabajador import Cerebro
from vtshow.errores import ErrorVtshow, Rechazado, SinPermiso, VozNoDisponible
from vtshow.nucleo import redacciones
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.personajes.paquete import PrecalentarVozYaml, cargar_cerebro
from vtshow.reloj import HORA, MINUTO, RelojFalso, SEGUNDO
from vtshow.simulacion import Escenario, Simulacion
from vtshow.voz.cliente import ClienteVoz
from vtshow.voz.proveedores import Murmullo
from vtshow.voz.servicio import ServicioVoz

from conftest import Mundo, chat, en_vivo, nuevo_nucleo
from dobles_voz import VozDeTono

P = "/v1/personajes/pixela"
SONIDERA = {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9}


def h(token):
    return {"Authorization": f"Bearer {token}"}


# ── un backend mínimo para probar al Precalentador solo ───────────

class BackendDeVoz:
    """Solo lo que usa el Precalentador: pedir la voz y avisar al manager."""

    def __init__(self):
        self.pedidas: list[list[str]] = []
        self.alarmas: list[tuple] = []
        self.resueltas: list[str] = []
        self.respuestas: deque = deque()        # una por petición: un dict, None (sin voz) o una excepción
        self.compuerta: threading.Event | None = None
        self.entro = threading.Event()
        self.alarma_falla = False

    def precalentar_voz(self, textos):
        self.pedidas.append(list(textos))
        self.entro.set()
        if self.compuerta is not None:
            self.compuerta.wait(5)
        r = self.respuestas.popleft() if self.respuestas else {"sintetizadas": 1, "omitidas": 0}
        if isinstance(r, Exception):
            raise r
        return r

    def alarma(self, severidad, mensaje, clave=None):
        if self.alarma_falla:
            raise httpx.ConnectError("el Núcleo no responde")
        self.alarmas.append((severidad, mensaje, clave))

    def resolver_alarma(self, clave):
        if self.alarma_falla:
            raise httpx.ConnectError("el Núcleo no responde")
        self.resueltas.append(clave)


@pytest.fixture
def backend() -> BackendDeVoz:
    return BackendDeVoz()


def precalentador(backend, reloj, **config) -> tuple[Precalentador, Counter]:
    metricas = Counter()
    return Precalentador(backend, reloj, config or None, metricas), metricas


# ── lo que se pide ────────────────────────────────────────────────

def test_se_pide_el_texto_tal_cual_se_dice_y_sin_filtro(backend, reloj):
    pre, m = precalentador(backend, reloj)
    assert pre.pedir("  Gracias por la sub,\n  Pedrito  ") == "hecha"
    assert backend.pedidas == [["Gracias por la sub, Pedrito"]]
    assert m["voz_hecha"] == 1 and m["voz_sintetizadas"] == 1


def test_apagado_no_se_pide_nada(backend, reloj):
    pre, m = precalentador(backend, reloj, activo=False)
    assert pre.pedir("Hola a todos") == "apagado" and backend.pedidas == [] and m["voz_apagado"] == 1


@pytest.mark.parametrize("texto", ["", "   ", "¡¡...!!", None, "x" * 2001])
def test_un_texto_que_la_voz_no_puede_decir_no_se_pide(backend, reloj, texto):
    pre, _ = precalentador(backend, reloj)
    assert pre.pedir(texto) == "texto" and backend.pedidas == []


def test_sin_voz_de_este_lado_no_es_una_falla_ni_cuenta_para_el_circuito(backend, reloj):
    pre, m = precalentador(backend, reloj)
    backend.respuestas.extend([None] * 10)
    assert [pre.pedir(f"línea número {n}") for n in range(10)] == ["sin_destino"] * 10
    assert backend.alarmas == [] and pre.circuito.fallas == 0 and m["voz_sin_destino"] == 10


def test_si_el_nucleo_omite_por_su_tope_se_anota_pero_no_es_falla(backend, reloj):
    pre, m = precalentador(backend, reloj)
    backend.respuestas.append({"sintetizadas": 0, "omitidas": 1})
    assert pre.pedir("Hola a todos") == "omitida" and m["voz_omitidas_por_el_nucleo"] == 1
    assert pre.circuito.fallas == 0 and backend.alarmas == []


# ── topes propios ─────────────────────────────────────────────────

def test_a_lo_mas_n_lineas_por_hora_y_la_ventana_corre(backend, reloj):
    pre, m = precalentador(backend, reloj, lineas_por_hora=3)
    assert [pre.pedir(f"línea número {n}") for n in range(5)] == ["hecha"] * 3 + ["tope"] * 2
    assert len(backend.pedidas) == 3 and m["voz_tope"] == 2
    reloj.avanzar(HORA - 1)
    assert pre.pedir("otra línea más") == "tope"
    reloj.avanzar(1)
    assert pre.pedir("otra línea más") == "hecha", "pasó la hora de la primera: vuelve a caber una"


def test_a_lo_mas_n_letras_por_hora(backend, reloj):
    pre, _ = precalentador(backend, reloj, caracteres_por_hora=30)
    assert pre.pedir("doce letras!") == "hecha" and pre.pedir("doce letras?") == "hecha"      # 24
    assert pre.pedir("doce letras.") == "tope", "36 no caben en 30"
    assert pre.pedir("seis y") == "hecha", "pero una corta que sí cabe, sí pasa"
    reloj.avanzar(HORA)
    assert pre.pedir("doce letras.") == "hecha"


def test_el_tope_cuenta_lo_pedido_aunque_la_voz_falle(backend, reloj):
    """Una petición que falló pudo haber gastado: cuenta contra el tope igual."""
    pre, _ = precalentador(backend, reloj, lineas_por_hora=2, fallas_seguidas=99)
    backend.respuestas.extend([VozNoDisponible("voz_proveedor_caido")] * 2)
    assert [pre.pedir(f"línea número {n}") for n in range(3)] == ["fallo", "fallo", "tope"]


# ── el corta-circuito ─────────────────────────────────────────────

def test_si_la_voz_falla_seguido_se_deja_de_insistir_con_alarma_y_se_retoma_al_recuperarse(backend, reloj):
    pre, m = precalentador(backend, reloj, fallas_seguidas=3, pausa_s=120)
    backend.respuestas.extend([VozNoDisponible("voz_proveedor_caido", "caído")] * 3)
    assert [pre.pedir(f"línea número {n}") for n in range(3)] == ["fallo"] * 3
    (severidad, mensaje, clave), = backend.alarmas
    assert severidad == "aviso" and clave == CLAVE_ALARMA and "voz_proveedor_caido" in mensaje
    assert "línea número" not in mensaje, "las frases (con nombres de fans) nunca van a una alarma"
    llamadas = len(backend.pedidas)
    assert [pre.pedir(f"otra línea {n}") for n in range(5)] == ["pausa"] * 5 and len(backend.pedidas) == llamadas
    reloj.avanzar(121 * SEGUNDO)
    assert pre.pedir("ya volvió la voz") == "hecha"
    assert backend.resueltas == [CLAVE_ALARMA], "al recuperarse se cierra la alarma"


def test_una_falla_aislada_no_abre_el_circuito(backend, reloj):
    pre, _ = precalentador(backend, reloj, fallas_seguidas=3)
    backend.respuestas.extend([VozNoDisponible("voz_proveedor_caido"), None, VozNoDisponible("x"), None])
    assert [pre.pedir(f"línea número {n}") for n in range(4)] == ["fallo", "sin_destino", "fallo", "sin_destino"]
    assert backend.alarmas == []


def test_la_pausa_se_alarga_si_sigue_cayendo(backend, reloj):
    pre, _ = precalentador(backend, reloj, fallas_seguidas=1, pausa_s=60, pausa_maxima_s=300)
    backend.respuestas.extend([VozNoDisponible("x")] * 3)
    assert pre.pedir("primera línea") == "fallo"
    reloj.avanzar(61 * SEGUNDO)
    assert pre.pedir("segunda línea") == "fallo"
    reloj.avanzar(61 * SEGUNDO)
    assert pre.pedir("tercera línea") == "pausa", "la segunda pausa es de 120 s, no de 60"
    reloj.avanzar(60 * SEGUNDO)
    assert pre.pedir("tercera línea") == "fallo"


@pytest.mark.parametrize("error", [httpx.ConnectError("sin red"), httpx.ReadTimeout("lento"), OSError("disco"),
                                   ErrorVtshow("http_500", "mal"), RuntimeError("un error mío"), ValueError("otro")])
def test_cualquier_falla_se_traduce_a_un_resultado_y_nunca_sale(backend, reloj, error):
    pre, m = precalentador(backend, reloj)
    backend.respuestas.append(error)
    assert pre.pedir("Hola a todos") == "fallo" and m["voz_fallo"] == 1


def test_un_error_dentro_del_propio_precalentador_tampoco_sale(backend, reloj):
    pre, m = precalentador(backend, reloj)
    pre.circuito = None                                  # algo roto por dentro
    assert pre.pedir("Hola a todos") == "error_interno" and m["voz_error_interno"] == 1


def test_si_ni_las_alarmas_llegan_no_se_cae(backend, reloj):
    pre, _ = precalentador(backend, reloj, fallas_seguidas=1)
    backend.alarma_falla = True
    backend.respuestas.extend([VozNoDisponible("x"), None])
    assert pre.pedir("primera línea") == "fallo"
    reloj.avanzar(HORA // 20)
    assert pre.pedir("segunda línea") == "sin_destino"


def test_una_linea_que_la_voz_rechaza_no_es_falla_del_servicio(backend, reloj):
    pre, m = precalentador(backend, reloj, fallas_seguidas=1)
    backend.respuestas.extend([Rechazado("voz_texto_invalido", "sin letras")] * 3)
    assert [pre.pedir(f"línea número {n}") for n in range(3)] == ["rechazada"] * 3
    assert backend.alarmas == [] and m["voz_rechazada"] == 3


# ── sin permiso ───────────────────────────────────────────────────

def test_sin_el_alcance_se_deja_de_intentar_y_se_avisa_una_sola_vez(backend, reloj):
    pre, m = precalentador(backend, reloj)
    backend.respuestas.append(SinPermiso("sin_permiso", "«cerebro» no tiene «voz_precalentar»"))
    assert pre.pedir("primera línea") == "sin_permiso"
    assert [pre.pedir(f"línea número {n}") for n in range(5)] == ["sin_permiso"] * 5
    assert len(backend.pedidas) == 1, "una sola petición: no se golpea la API cada línea"
    (severidad, mensaje, clave), = backend.alarmas
    assert severidad == "info" and clave == CLAVE_SIN_PERMISO and "voz_precalentar" in mensaje and "token nuevo" in mensaje
    reloj.avanzar(HORA)
    assert pre.pedir("pasó una hora") == "sin_permiso" and len(backend.pedidas) == 1


# ── sin bloquear ──────────────────────────────────────────────────

def test_con_hilo_pedir_no_espera_a_la_voz_y_lo_que_sobra_se_descarta(backend, reloj):
    backend.compuerta = threading.Event()
    pre, m = precalentador(backend, reloj, cola_max=2, lineas_por_hora=4)
    parar = threading.Event()
    pre.iniciar(parar)
    try:
        t0 = time.monotonic()
        assert pre.pedir("primera línea") == "en_cola"
        assert backend.entro.wait(2), "el hilo tomó la primera y se quedó esperando a la voz"
        assert [pre.pedir("segunda línea"), pre.pedir("tercera línea"), pre.pedir("cuarta línea")] == \
            ["en_cola", "en_cola", "llena"]
        assert time.monotonic() - t0 < 1.5, "ninguna espera a la voz"
        backend.compuerta.set()
        _esperar(lambda: len(backend.pedidas) == 3)
        assert [p[0] for p in backend.pedidas] == ["primera línea", "segunda línea", "tercera línea"]
        assert pre.pedir("cuarta línea") == "en_cola", "la descartada no gastó su lugar en el tope por hora"
        _esperar(lambda: len(backend.pedidas) == 4)
    finally:
        backend.compuerta.set()
        pre.detener()
    assert m["voz_llena"] == 1 and m["voz_hecha"] == 4 and not pre._hilo


def test_un_error_en_el_hilo_no_lo_mata(backend, reloj):
    pre, m = precalentador(backend, reloj, fallas_seguidas=99)
    backend.respuestas.extend([RuntimeError("uno"), RuntimeError("dos")])
    pre.iniciar(threading.Event())
    try:
        for n in range(3):
            pre.pedir(f"línea número {n}")
        _esperar(lambda: m["voz_hecha"] == 1)
        assert m["voz_fallo"] == 2
    finally:
        pre.detener()


def test_lo_que_esperaba_en_la_cola_no_se_pide_si_mientras_tanto_se_abrio_el_circuito(backend, reloj):
    backend.compuerta = threading.Event()
    pre, m = precalentador(backend, reloj, fallas_seguidas=1, cola_max=5)
    backend.respuestas.append(VozNoDisponible("voz_proveedor_caido"))
    pre.iniciar(threading.Event())
    try:
        assert pre.pedir("primera línea") == "en_cola"
        assert backend.entro.wait(2)
        assert pre.pedir("segunda línea") == pre.pedir("tercera línea") == "en_cola"
        backend.compuerta.set()
        _esperar(lambda: m["voz_fallo"] == 1 and m["voz_pausa"] == 2)
        assert len(backend.pedidas) == 1, "la primera falló y abrió el circuito: las otras dos ya no se piden"
        assert pre.pedir("cuarta línea") == "pausa", "y con el circuito abierto ni se encola lo nuevo"
    finally:
        backend.compuerta.set()
        pre.detener()


def _esperar(condicion, tope_s: float = 3.0):
    fin = time.monotonic() + tope_s
    while not condicion():
        assert time.monotonic() < fin, "no pasó lo esperado a tiempo"
        time.sleep(0.01)


# ── en el Cerebro: lo que se precalienta es lo que se dice ────────

@pytest.fixture
def voz(tmp_path) -> ServicioVoz:
    return ServicioVoz(VozDeTono(), tmp_path / "voz")


@pytest.fixture
def srv() -> OpenAIFalso:
    return OpenAIFalso()


@pytest.fixture
def cere(p, srv, reloj, voz) -> Cerebro:
    en_vivo(p, reloj)
    return Cerebro(BackendLocal(p, voz=voz), srv.cliente(), reloj, slug="pixela")


def hola(p, usuario="Pedrito", texto="hola Pixela, ¿cómo estás hoy?") -> int:
    return chat(p, usuario, texto)["interaccion_id"]


def dichas_por_el_cerebro(p) -> list[str]:
    return [t["texto"] for t in p.db.todos("SELECT texto FROM tareas WHERE origen = 'cerebro' ORDER BY id")]


def test_una_redaccion_aceptada_se_precalienta_y_el_conductor_la_encuentra_lista(p, reloj, cere, voz):
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    assert cere.redactar_pendientes() == 2
    sintetizadas = list(voz.sintetizador.textos)
    assert len(sintetizadas) == 2 and all("Pedrito" in t for t in sintetizadas)
    assert cere.metricas["voz_hecha"] == 2 and voz.llamadas_al_proveedor == 2
    m = Mundo(p, reloj)
    m.voz = VozReal(voz, ReproductorFalso(reloj), reloj)
    m.vaciar()
    dichas = [d for d in m.voz.registro if "Pedrito" in d.texto]
    assert len(dichas) >= 2 and all(d.dicho.desde_cache for d in dichas), "sonaron desde la caché"
    assert voz.sintetizador.textos == sintetizadas, "al decirlas no se sintetizó nada más"


def test_el_filtro_de_voz_se_aplica_despues_sobre_la_voz_ya_precalentada(p, cere, voz):
    hola(p)
    assert cere.turno() == "hablo"
    (texto,) = dichas_por_el_cerebro(p)
    antes = voz.llamadas_al_proveedor
    con_filtro = voz.audio(texto, "grave_eco", SONIDERA)
    assert con_filtro.desde_cache and voz.llamadas_al_proveedor == antes, "el filtro no vuelve a pagar la voz"


def test_una_linea_de_turno_aceptada_se_precalienta_con_el_mismo_texto_que_se_dira(p, cere, voz):
    hola(p)
    assert cere.turno() == "hablo"
    (texto,) = dichas_por_el_cerebro(p)
    assert voz.sintetizador.textos == [" ".join(texto.split())] and cere.metricas["voz_hecha"] == 1


def test_lo_que_el_nucleo_rechaza_no_se_precalienta(p, srv, cere, voz):
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    srv.redaccion_fija = "gracias por la sub, eres lo máximo"           # sin el nombre que se pide: no se acepta
    assert cere.redactar_pendientes() == 0
    hola(p)
    srv.texto_fijo = "ja " * 120                                          # más largo que el máximo de una línea
    assert cere.turno() == "ignorados"
    assert voz.sintetizador.textos == [] and cere.metricas["voz_hecha"] == 0, "ni una de las rechazadas"
    hola(p, "Lupita", "hola otra vez Pixela, ¿qué hay?")
    srv.texto_fijo = None
    assert cere.turno() == "hablo"
    assert len(voz.sintetizador.textos) == 1, "solo la que sí se aceptó"


def test_si_el_modelo_se_calla_no_hay_nada_que_precalentar(p, srv, cere, voz):
    hola(p)
    srv.siempre_callar = True
    assert cere.turno() == "callo" and voz.sintetizador.textos == [] and cere.metricas["voz_hecha"] == 0


def test_la_respuesta_por_texto_mientras_canta_no_se_precalienta(p, srv, cere, reloj, voz):
    from conftest import cancion_en_fila, pasar_gracia
    cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    mundo = Mundo(p, reloj)
    visto = {}
    original = mundo.escena.canto_estado

    def estado(clave):
        e = original(clave)
        if e.get("cursor_ms", 0) > 30 * SEGUNDO and "r" not in visto:
            hola(p, "ana", "qué bonita canción!!")
            visto["r"] = cere.turno()
        return e

    mundo.escena.canto_estado = estado
    mundo.vaciar()
    assert visto["r"] == "texto"
    respuesta = p.db.valor("SELECT texto FROM mensajes_chat WHERE origen = 'cerebro' ORDER BY id LIMIT 1")
    assert respuesta and respuesta not in voz.sintetizador.textos, "es un mensaje al chat, no una línea de voz"


def test_si_la_voz_falla_el_cerebro_entrega_igual_y_no_pierde_ni_una_linea(p, srv, reloj, tmp_path):
    en_vivo(p, reloj)
    voz = ServicioVoz(VozDeTono(fallas=99), tmp_path / "voz")
    c = Cerebro(BackendLocal(p, voz=voz), srv.cliente(), reloj, slug="pixela")
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    assert c.redactar_pendientes() == 2, "las dos redacciones se entregaron aunque la voz esté caída"
    hola(p)
    assert c.turno() == "hablo" and dichas_por_el_cerebro(p), "y el turno también"
    assert c.metricas["voz_fallo"] == 3 and c.metricas["redacciones_escritas"] == 2
    alarma = p.db.valor("SELECT mensaje FROM alarmas WHERE clave = ?", (f"cerebro-{CLAVE_ALARMA}",))
    assert alarma and "voz_proveedor_caido" in alarma, "a la tercera falla seguida el manager se entera"


def test_apagado_en_cerebro_yaml_el_cerebro_no_toca_la_voz(p, srv, reloj, voz):
    en_vivo(p, reloj)
    p.paquete.cerebro.voz.activo = False
    c = Cerebro(BackendLocal(p, voz=voz), srv.cliente(), reloj, slug="pixela")
    hola(p)
    assert c.turno() == "hablo" and voz.sintetizador.textos == [] and c.metricas["voz_apagado"] == 1


def test_sin_voz_de_este_lado_el_cerebro_sigue_igual(p, srv, reloj):
    en_vivo(p, reloj)
    c = Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")
    hola(p)
    assert c.turno() == "hablo" and c.metricas["voz_sin_destino"] == 1 and c.metricas["voz_fallo"] == 0


def test_el_servicio_real_precalienta_por_un_hilo_y_ninguna_entrega_espera_a_la_voz(p, srv, reloj):
    en_vivo(p, reloj)
    compuerta = threading.Event()
    entro = threading.Event()

    class VozLenta:
        def precalentar(self, lineas):
            entro.set()
            compuerta.wait(5)
            return 1

    c = Cerebro(BackendLocal(p, voz=VozLenta()), srv.cliente(), reloj, slug="pixela")
    c.backend.redacciones = lambda espera_ms=0: []           # el hilo de redacciones del servicio no busca nada
    parar = threading.Event()
    servicio = threading.Thread(target=c.correr, args=(parar,), daemon=True)
    servicio.start()
    try:
        time.sleep(0.2)
        procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
        t0 = time.monotonic()
        assert c.redactar_pendientes(redacciones.pendientes(p)) == 2, "las dos se entregaron..."
        assert time.monotonic() - t0 < 2.5, "...sin esperar a la voz, que sigue ocupada"
        assert entro.wait(2)
    finally:
        compuerta.set()
        parar.set()
        servicio.join(5)
    assert not servicio.is_alive() and c.precalentador._hilo is None, "al parar, el hilo de la voz también para"


# ── por la API: el alcance, el tope duro y el camino completo ─────

@pytest.fixture
def api(nucleo):
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"]}
    t["cerebro_otra"] = tokens.nuevo("cerebro", ["otra"])
    t["cerebro_viejo"] = tokens.nuevo("cerebro", ["pixela"])
    tokens.entradas[-1]["alcances"] = ["cerebro"]        # un token de antes de que existiera el alcance
    app = crear_app(nucleo, tokens, programar_cada_s=None)
    return TestClient(app), t, app


def precalentar(cliente, token, *textos):
    return cliente.post(f"{P}/voz/precalentar", headers=h(token), json={"lineas": [{"texto": x} for x in textos]})


def test_el_cerebro_tiene_el_alcance_de_precalentar_y_nada_mas_de_la_voz():
    assert ALCANCES_POR_CLIENTE["cerebro"] == {"cerebro", "voz_precalentar"}
    assert "voz_precalentar" not in ALCANCES_POR_CLIENTE["conductor"] | ALCANCES_POR_CLIENTE["panel"]


def test_precalentar_lo_pueden_el_conductor_y_el_cerebro_y_nadie_mas(api):
    cliente, t, app = api
    app.state.voces["pixela"] = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    assert cliente.post(f"{P}/voz/precalentar", json={"lineas": [{"texto": "Hola"}]}).status_code == 401
    for quien in ("conductor", "cerebro"):
        assert precalentar(cliente, t[quien], f"Hola a todos, dice {quien}").status_code == 200, quien
    for quien in ("ingesta", "cocina", "muse", "panel", "cerebro_otra", "cerebro_viejo"):
        assert precalentar(cliente, t[quien], "Hola a todos").status_code == 403, quien


def test_el_token_del_cerebro_no_pide_audio_ni_ve_el_estado_de_la_voz(api):
    cliente, t, app = api
    app.state.voces["pixela"] = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    r = cliente.post(f"{P}/voz/audio", headers=h(t["cerebro"]), json={"texto": "Hola a todos"})
    assert r.status_code == 403 and cliente.get(f"{P}/voz/estado", headers=h(t["cerebro"])).status_code == 403


def test_por_la_api_el_cerebro_precalienta_y_el_conductor_recibe_el_audio_de_la_cache(p, srv, reloj, api):
    cliente, t, app = api
    voz = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    app.state.voces["pixela"] = voz
    en_vivo(p, reloj)
    c = Cerebro(BackendHttp("http://testserver", "pixela", t["cerebro"], http=cliente), srv.cliente(), reloj, slug="pixela")
    hola(p)
    assert c.turno() == "hablo" and c.metricas["voz_hecha"] == 1
    (texto,) = dichas_por_el_cerebro(p)
    dicho = ClienteVoz("http://testserver", "pixela", t["conductor"], cliente).audio(texto, "grave_eco", SONIDERA)
    assert dicho.desde_cache and voz.llamadas_al_proveedor == 1


def test_un_token_del_cerebro_de_antes_recibe_403_y_el_cerebro_deja_de_intentar_con_aviso(p, srv, reloj, api):
    cliente, t, app = api
    voz = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    app.state.voces["pixela"] = voz
    en_vivo(p, reloj)
    c = Cerebro(BackendHttp("http://testserver", "pixela", t["cerebro_viejo"], http=cliente), srv.cliente(), reloj,
                slug="pixela")
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    assert c.redactar_pendientes() == 2, "el resto del Cerebro funciona igual con ese token"
    hola(p)
    assert c.turno() == "hablo"
    assert voz.sintetizador.textos == [] and c.metricas["voz_sin_permiso"] == 3
    alarma = p.db.valor("SELECT mensaje FROM alarmas WHERE clave = ?", (f"cerebro-{CLAVE_SIN_PERMISO}",))
    assert alarma and "voz_precalentar" in alarma


def test_el_nucleo_tiene_su_propio_tope_duro_para_quien_no_es_el_conductor(p, reloj, api):
    cliente, t, app = api
    voz = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    app.state.voces["pixela"] = voz
    p.paquete.personaje.voz.precalentar_max_caracteres_hora = 30
    assert precalentar(cliente, t["cerebro"], "doce letras!", "doce letras?").json() == {"sintetizadas": 2, "omitidas": 0}
    r = precalentar(cliente, t["cerebro"], "doce letras.", "seis y")
    assert r.status_code == 200 and r.json() == {"sintetizadas": 0, "omitidas": 2}, \
        "se detiene en la primera que no cabe: lo omitido es lo más nuevo"
    assert len(voz.sintetizador.textos) == 2
    aviso = p.db.valor("SELECT severidad FROM alarmas WHERE clave = 'voz_tope_precalentar'")
    assert aviso == "aviso"
    # El Conductor no tiene ese tope: es la voz que de todos modos va a sonar.
    assert precalentar(cliente, t["conductor"], "doce letras.", "otras doce!!", "y doce más!!").json()["omitidas"] == 0
    reloj.avanzar(HORA)
    assert precalentar(cliente, t["cerebro"], "doce letras;").json() == {"sintetizadas": 1, "omitidas": 0}


def test_las_lineas_omitidas_por_el_tope_duro_se_dicen_igual_sintetizadas_al_decirlas(p, reloj, api):
    cliente, t, app = api
    voz = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    app.state.voces["pixela"] = voz
    p.paquete.personaje.voz.precalentar_max_caracteres_hora = 5
    assert precalentar(cliente, t["cerebro"], "una frase larga").json()["omitidas"] == 1
    dicho = ClienteVoz("http://testserver", "pixela", t["conductor"], cliente).audio("una frase larga")
    assert not dicho.desde_cache and dicho.duracion_ms > 0


def test_precalentar_con_la_voz_caida_responde_502_y_no_deja_nada_a_medias(p, api):
    cliente, t, app = api
    app.state.voces["pixela"] = ServicioVoz(VozDeTono(fallas=9), app.state.nucleo.datos / "voz" / "pixela")
    r = precalentar(cliente, t["cerebro"], "Hola a todos")
    assert r.status_code == 502 and r.json()["codigo"] == "voz_proveedor_caido"


# ── la configuración ──────────────────────────────────────────────

def test_precalentar_viene_encendido_con_topes_y_el_paquete_de_ejemplo_lo_documenta(personajes_dir):
    voz = cargar_cerebro(personajes_dir / "pixela").voz
    assert voz.activo and voz.lineas_por_hora <= 200 and voz.caracteres_por_hora <= 20_000
    assert voz == PrecalentarVozYaml()


@pytest.mark.parametrize("cambio", [{"lineas_por_hora": 0}, {"caracteres_por_hora": 0}, {"cola_max": 0},
                                    {"fallas_seguidas": 0}, {"pausa_s": 600, "pausa_maxima_s": 60}])
def test_los_topes_de_precalentar_no_pueden_ser_cero_ni_incoherentes(cambio):
    with pytest.raises(ValidationError):
        PrecalentarVozYaml(**cambio)


def test_un_nucleo_sin_la_seccion_voz_deja_los_valores_por_defecto(backend, reloj):
    pre = Precalentador(backend, reloj, None, Counter())
    assert pre.cfg == PrecalentarVozYaml().model_dump()


# ── el show completo, con la voz de verdad ────────────────────────

@pytest.fixture
def mundo_sim(datos, personajes_dir):
    n = nuevo_nucleo(datos, personajes_dir, RelojFalso())
    n.alta_personaje("pixela")
    return n


def sim_con_voz(mundo_sim, tmp_path, **kw):
    reloj = mundo_sim.reloj
    voz = VozReal(ServicioVoz(Murmullo(), tmp_path / "voz", reloj=reloj, motivo="simulación"), ReproductorFalso(reloj), reloj)
    base = dict(duracion_ms=40 * MINUTO, mensajes=120, personas=20, canciones=1, cerebro="openai-falso",
                saludos_sonidero=1)
    return Simulacion(mundo_sim, "pixela", Escenario(**{**base, **kw}), voz=voz), voz


def test_en_un_show_cada_linea_precalentada_suena_desde_la_cache_y_ninguna_se_paga_dos_veces(mundo_sim, tmp_path):
    sim, voz = sim_con_voz(mundo_sim, tmp_path)
    r = sim.correr()
    assert r.ok, r.problemas
    m = sim.cerebro_real.metricas
    assert m["voz_hecha"] > 20 and m["voz_fallo"] == 0 and r.metricas["voz"]["precalentadas"] > 20
    pedidas = {" ".join(t.split()) for t in sim.precalentadas.textos}
    dichas = [d for d in voz.registro if " ".join(d.texto.split()) in pedidas]
    assert len(dichas) > 20 and all(d.dicho.desde_cache for d in dichas)


def test_la_simulacion_se_da_cuenta_si_una_linea_precalentada_se_sintetiza_otra_vez(mundo_sim, tmp_path, monkeypatch):
    monkeypatch.setattr(ServicioVoz, "precalentar", lambda self, lineas: 0)      # «precalienta» sin hacer nada
    sim, _ = sim_con_voz(mundo_sim, tmp_path)
    r = sim.correr()
    assert not r.ok and any("se sintetizaron otra vez al decirlas" in x for x in r.problemas), r.problemas


def test_la_simulacion_se_da_cuenta_si_el_cerebro_nunca_precalienta(mundo_sim, tmp_path, monkeypatch):
    monkeypatch.setattr(Precalentador, "pedir", lambda self, texto: "apagado")
    sim, _ = sim_con_voz(mundo_sim, tmp_path)
    r = sim.correr()
    assert not r.ok and any("ninguna se precalentó" in x for x in r.problemas), r.problemas
