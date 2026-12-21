"""Cada regla de la ingesta de Twitch se rompe a propósito para ver que su prueba lo nota.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada regla se rompe
con un parche (la «mutación») y se vuelve a correr la verificación que la
cuida: con la regla rota tiene que fallar, y sin parche tiene que pasar.
"""
import pytest

from vtshow.ingesta import twitch
from vtshow.ingesta.twitch import RegistroVistos

import test_ingesta_twitch as t

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion, *args):
    """La verificación pasa sola, y con la regla rota (el parche) falla."""
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):
            verificacion(*args)


def test_sin_registro_de_vistos_los_duplicados_de_la_reconexion_pasan(p, tmp_path):
    """Mutación: `registrar` dice siempre «nuevo» → la reentrega tras reconectar duplica en el Núcleo…

    …salvo que el Núcleo también deduplica; por eso la verificación mira las
    ENTREGAS del adaptador (el cliente), no solo la base.
    """
    entregas = []

    class ClienteEspia:
        def __init__(self, real):
            self.real = real

        def evento(self, evento):
            entregas.append(evento["mensaje_id"])
            return self.real.evento(evento)

        def __getattr__(self, nombre):
            return getattr(self.real, nombre)

    from vtshow.ingesta.cliente import ClienteLocal
    from vtshow.ingesta.twitch import AdaptadorTwitch, RegistroEnviados

    def verificar(p_, tmp_path_):
        entregas.clear()
        transporte = t.TransporteFalso(
            [t.bienvenida(), t.mensaje_chat("m-1", "hola"), t.reconexion()],
            [t.bienvenida("sesion-2"), t.mensaje_chat("m-1", "hola")])
        cred, ruta = t.credenciales(tmp_path_)
        falso = t.HelixFalso()
        ad = AdaptadorTwitch(ClienteEspia(ClienteLocal(p_)), falso.helix(cred, ruta),
                             transporte=transporte, enviados=RegistroEnviados(tmp_path_ / "e.json"))
        ad.bucle_entrada(max_mensajes=5)
        assert entregas == ["m-1"], f"el adaptador entregó de más: {entregas}"

    detecta(lambda mp: mp.setattr(RegistroVistos, "registrar", lambda self, mid: True), verificar, p, tmp_path)


def test_sin_registro_de_enviados_se_republica(p, reloj, tmp_path):
    """Mutación: el registro de enviados no recuerda nada → el mismo mensaje sale dos veces a Twitch."""
    detecta(lambda mp: mp.setattr(twitch.RegistroEnviados, "ya", lambda self, mid: False),
            t.verificar_salida_a_lo_mas_una_vez, p, reloj, tmp_path)


def test_sin_limitador_el_ritmo_de_twitch_se_pasa():
    """Mutación: la ventana del ritmo es cero → nunca hay que esperar."""
    detecta(lambda mp: mp.setattr(twitch, "RITMO_VENTANA_S", 0.0), _verificar_ritmo_con_constantes)


def _verificar_ritmo_con_constantes():
    from vtshow.ingesta.twitch import LimitadorRitmo
    ahora = [1000.0]
    esperas = []

    def dormir(s):
        esperas.append(s)
        ahora[0] += s

    lim = LimitadorRitmo(maximo=3, ventana_s=twitch.RITMO_VENTANA_S, reloj=lambda: ahora[0], dormir=dormir)
    for _ in range(3):
        lim.esperar()
    lim.esperar()
    assert esperas, "el cuarto envío debió esperar: el ritmo de Twitch no se hizo cumplir"


def test_si_el_refresco_no_guardara_el_par_nuevo_se_perderia(tmp_path):
    """Mutación: guardar tras refrescar no escribe → el refresh_token nuevo se pierde y el viejo ya no sirve."""
    from vtshow.ingesta import secretos
    detecta(lambda mp: mp.setattr(secretos, "guardar", lambda ruta, cred: ruta),
            t.verificar_refresco_sin_fugas, tmp_path)


def test_sin_actividad_el_latido_no_sale_aunque_el_hilo_viva(p, tmp_path):
    """Mutación (#35): `actividad_reciente` dice siempre que sí → el latido
    late con la ingesta muerta y la alarma de los 2 min nunca sale."""
    from vtshow.ingesta import servicio
    from vtshow.ingesta.cliente import ClienteLocal
    from vtshow.ingesta.twitch import AdaptadorTwitch, RegistroEnviados

    import test_ingesta_vigilancia as v

    def verificar(p_, tmp_path_):
        mono = v.RelojMonotono()
        espia = v.ClienteEspia(ClienteLocal(p_))
        ad = v.adaptador(p_, tmp_path_, t.TransporteFalso([t.bienvenida()]), mono)
        ad.cliente = espia
        assert servicio.pulso_latido(espia, ad) is False, "latió sin actividad: la muerte no se notaría"
        assert espia.latidos == 0

    detecta(lambda mp: mp.setattr(AdaptadorTwitch, "actividad_reciente", lambda self, maximo_s: True),
            verificar, p, tmp_path)


def test_sin_jitter_la_espera_es_siempre_la_entera(tmp_path):
    """Mutación (#35): la espera de reconexión sin jitter → todas reconectan a la vez.

    La verificación no mira solo la función pura: inyecta el sorteo en
    `servir()` y revisa la espera que el hilo de entrada pide de verdad.
    Si la llamada real dejara de usar `espera_con_jitter` (usara la espera
    entera a pelo), la mutación sobreviviría a una prueba de la función
    sola; aquí no.
    """
    from vtshow.ingesta import servicio

    import test_ingesta_vigilancia as v

    def verificar(tmp_path_):
        ad = v.AdaptadorQueSeCae()
        codigo, _ = v.correr_servir_falso(tmp_path_, ad, v.HelixInerte(), aleatorio=lambda: 0.0)
        assert codigo == 0
        reconexiones = [e for e in ad.parar.esperas
                        if e not in (servicio.INTERVALO_LATIDO_S, servicio.INTERVALO_AUDIENCIA_S)]
        # Con sorteo 0: jitter(1) = 0.5 y, al doblar, jitter(2) = 1.0.
        assert reconexiones == [0.5, 1.0], f"la espera real no llevó el jitter inyectado: {ad.parar.esperas}"

    detecta(lambda mp: mp.setattr(servicio, "espera_con_jitter", lambda espera, aleatorio: espera),
            verificar, tmp_path)


# ── mutaciones del #33 ────────────────────────────────────────────

def _verificar_bits():
    import test_ingesta_eventos as e
    ev = e.convertir("channel.cheer", {"user_id": "999", "user_login": "ana", "bits": 250})
    assert ev is not None and ev["tipo"] == "bits" and ev["datos"]["cantidad"] == 250


def _verificar_retenido():
    import test_ingesta_eventos as e
    ev = e.convertir("automod.message.hold", {
        "user_id": "999", "user_login": "ana", "message_id": "r-1",
        "message": {"text": "x"}, "category": "harassment"})
    assert ev is not None and ev["tipo"] == "automod_retenido"


def test_si_el_tipo_de_bits_dejara_de_reconocerse_la_prueba_lo_nota():
    """Mutación: `channel.cheer` ya no se reconoce → los bits no llegan al Núcleo."""
    detecta(lambda mp: mp.setattr(twitch, "TIPO_BITS", "channel.cheer.roto"), _verificar_bits)


def test_si_el_retenido_dejara_de_reconocerse_la_prueba_lo_nota():
    """Mutación: `automod.message.hold` ya no se reconoce → el retenido no queda restringido."""
    detecta(lambda mp: mp.setattr(twitch, "TIPO_AUTOMOD", "automod.message.hold.roto"), _verificar_retenido)
