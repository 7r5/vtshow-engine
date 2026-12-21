"""Cada regla de la ingesta de YouTube se rompe a propósito para ver que su prueba lo nota.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada regla se rompe
con un parche (la «mutación») y se vuelve a correr la verificación que la
cuida: con la regla rota tiene que fallar, y sin parche tiene que pasar.
"""
import pytest

from vtshow.ingesta import youtube
from vtshow.ingesta.base import RegistroVistos
from vtshow.ingesta.youtube import PresupuestoCuota

import test_ingesta_youtube as t

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion, *args):
    """La verificación pasa sola, y con la regla rota (el parche) falla."""
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):
            verificacion(*args)


def test_sin_registro_de_vistos_el_solape_de_paginas_duplica(p, tmp_path):
    """Mutación: `registrar` dice siempre «nuevo» → el solape entre páginas duplica en el Núcleo…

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
    from vtshow.ingesta.youtube import AdaptadorYouTube

    def verificar(p_, tmp_path_):
        entregas.clear()
        cred, ruta = t.credenciales(tmp_path_)
        falso = t.YouTubeFalso()
        ad = AdaptadorYouTube(ClienteEspia(ClienteLocal(p_)), falso.api(cred, ruta), t.CHAT,
                              dormir=lambda s: None)
        ad.paso_entrada()
        ad.paso_entrada()
        assert entregas == ["yt-1", "yt-2", "sc-1", "yt-3"], f"el adaptador entregó de más: {entregas}"

    detecta(lambda mp: mp.setattr(RegistroVistos, "registrar", lambda self, mid: True), verificar, p, tmp_path)


def test_sin_registro_de_enviados_se_republica(p, reloj, tmp_path):
    """Mutación: el registro de enviados no recuerda nada → el mismo mensaje sale dos veces a YouTube."""
    from vtshow.ingesta import base
    detecta(lambda mp: mp.setattr(base.RegistroEnviados, "ya", lambda self, mid: False),
            t.verificar_salida_a_lo_mas_una_vez, p, reloj, tmp_path)


def test_sin_aviso_de_cuota_el_nucleo_no_se_entera(p, tmp_path):
    """Mutación: el libro nunca avisa (ni al 80 % ni al tope) → las alarmas no llegan al Núcleo."""
    detecta(lambda mp: mp.setattr(PresupuestoCuota, "registrar", lambda self, costo: []),
            t.verificar_aviso_de_cuota_al_nucleo, p, tmp_path)


def test_si_el_refresco_no_guardara_el_token_nuevo_se_perderia(tmp_path):
    """Mutación: guardar tras refrescar no escribe → el access_token nuevo se pierde al reiniciar."""
    from vtshow.ingesta import secretos_youtube
    detecta(lambda mp: mp.setattr(secretos_youtube, "guardar", lambda ruta, cred: ruta),
            t.verificar_refresco_sin_fugas, tmp_path)


def test_si_el_usuario_fuera_el_nombre_visible_el_impostor_seria_manager(p):
    """Mutación: `usuario` = nombre visible → un canal ajeno con ese nombre recibe rol=manager."""
    original = t.evento_desde_mensaje

    def roto(item):
        ev = original(item)
        if ev is not None:
            ev["usuario"] = ev["nombre"]
        return ev

    detecta(lambda mp: mp.setattr(t, "evento_desde_mensaje", roto),
            t.verificar_el_manager_se_reconoce_por_id_de_canal, p)


def test_sin_descarte_de_propios_el_personaje_se_oye_a_si_mismo(p, tmp_path):
    """Mutación: `_es_propio` dice siempre que no → el eco del insert se entrega como chat nuevo."""
    detecta(lambda mp: mp.setattr(youtube.AdaptadorYouTube, "_es_propio", lambda self, ev: False),
            t.verificar_los_mensajes_propios_se_descartan, p, tmp_path)


def test_si_descartar_borrara_el_id_el_propio_volveria_tras_un_reinicio(p, tmp_path):
    """Mutación: `descartar` borra el id al primer eco (la conducta vieja) → tras un reinicio,
    el historial de `list` vuelve a traer el mensaje propio y entra como chat nuevo."""
    def descartar_roto(self, mensaje_id):
        with self._candado:
            if mensaje_id not in self._ids:
                return False
            self._ids.remove(mensaje_id)
            self._guardar()
            return True

    detecta(lambda mp: mp.setattr(youtube.RegistroPropios, "descartar", descartar_roto),
            t.verificar_el_propio_no_vuelve_tras_reinicio, p, tmp_path)


def test_sin_descarte_por_texto_en_vuelo_el_eco_temprano_se_entrega(p, reloj, tmp_path):
    """Mutación: el texto pendiente en vuelo nunca descarta → el eco que llega por `list`
    antes de que `insertar` responda (aún sin id anotado) se entrega como chat nuevo."""
    detecta(lambda mp: mp.setattr(youtube.AdaptadorYouTube, "_descartar_texto_en_vuelo",
                                  lambda self, texto: False),
            t.verificar_el_eco_en_vuelo_se_descarta_por_texto, p, reloj, tmp_path)


def test_sin_espaciado_la_cuota_se_acaba_a_media_tarde(tmp_path):
    """Mutación: el intervalo nunca se estira → desde el 80 % se sigue sondeando al ritmo de la API."""
    detecta(lambda mp: mp.setattr(PresupuestoCuota, "intervalo_lectura_ms",
                                  lambda self, ms: max(int(ms or 0), 1000)),
            t.verificar_el_espaciado_desde_el_80, tmp_path)


def test_sin_espera_sin_chat_el_bucle_de_salida_gira_y_quema_cpu(p, tmp_path):
    """Mutación: `_esperar_chat` no duerme → el bucle de salida da miles de vueltas en 0.55 s."""
    detecta(lambda mp: mp.setattr(youtube.AdaptadorYouTube, "_esperar_chat", lambda self: None),
            t.verificar_sin_chat_el_bucle_de_salida_duerme, p, tmp_path)


def test_si_offline_at_no_terminara_el_chat_el_id_muerto_se_quedaria(p, tmp_path):
    """Mutación: `_chat_terminado` no hace nada → tras `offlineAt` el id muerto sigue puesto."""
    detecta(lambda mp: mp.setattr(youtube.AdaptadorYouTube, "_chat_terminado", lambda self: None),
            t.verificar_offline_at_termina_el_chat, p, tmp_path)


def test_sin_resolver_al_rodar_la_alarma_de_cuota_queda_abierta(p, tmp_path):
    """Mutación: nadie resuelve al cambiar el día → la alarma crítica del día anterior nunca se cierra."""
    from vtshow.ingesta.cliente import ClienteLocal
    detecta(lambda mp: mp.setattr(ClienteLocal, "resolver_alarma", lambda self, clave: {"ok": True}),
            t.verificar_la_alarma_se_resuelve_al_rodar_el_dia, p, tmp_path)
