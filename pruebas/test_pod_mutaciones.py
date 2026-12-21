"""Cada regla del pod se rompe a propósito para ver que su prueba lo nota.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada regla se rompe con un parche (la «mutación») y se
vuelve a correr la verificación que la cuida: sin parche pasa y con la regla rota tiene que fallar. Si una
mutación sobrevive, la prueba no cuidaba nada. Corre aparte: `pytest -m mutacion pruebas/test_pod_mutaciones.py`.
"""
import dataclasses
import os
from pathlib import Path
import shutil
import signal
import time

import pytest

import test_pod_arranque as arr
import test_pod_comandos as comandos
import test_pod_config as conf
import test_pod_criterio as crit
import test_pod_despliegue as desp
import test_pod_desfase as des
import test_pod_informe as inf
import test_pod_medir as med
import test_pod_sin_thp as sinthp
from pod_comun import posix
from vtshow.pod import arranque, config, criterio, desfase, informe
from vtshow.pod import comandos as cmd
from vtshow.pod import medir, sin_thp
from vtshow.pod.arranque import Pod, Servicio

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion, *args):
    """La verificación pasa sola, y con la regla rota (el parche) falla."""
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((AssertionError, pytest.fail.Exception)):    # falla la comprobación, no el parche
            verificacion(*args)


def detecta_en_carpetas(parche, verificacion, tmp_path, *args):
    """Lo mismo, para verificaciones que escriben en una carpeta: cada corrida usa la suya."""
    detecta_con(parche, verificacion, tmp_path / "limpio", tmp_path / "roto", *args)


def detecta_con(parche, verificacion, limpio, roto, *args):
    limpio.mkdir(parents=True, exist_ok=True)
    roto.mkdir(parents=True, exist_ok=True)
    verificacion(limpio, *args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((AssertionError, pytest.fail.Exception)):
            verificacion(roto, *args)


# ── el destino: nunca Twitch ─────────────────────────────────────────

def test_se_nota_que_cualquier_destino_valga():
    detecta(lambda mp: mp.setattr(config, "es_destino_local", lambda url: True), conf.verificar_destino_local_o_nunca)


def test_se_nota_que_rtmps_o_cualquier_esquema_valga():
    original = config.es_destino_local
    detecta(lambda mp: mp.setattr(config, "es_destino_local", lambda url: original(url.replace("rtmps://", "rtmp://").replace("http://", "rtmp://"))),
            conf.verificar_destino_local_o_nunca)


def test_se_nota_que_un_nombre_con_puntos_valga_como_servicio_local():
    def solo_esquema(url):
        return config.urlsplit(url).scheme == "rtmp"
    detecta(lambda mp: mp.setattr(config, "es_destino_local", solo_esquema), conf.verificar_destino_local_o_nunca)


def test_se_nota_que_la_clave_de_transmision_salga_en_el_error():
    detecta(lambda mp: mp.setattr(config, "_sin_clave", lambda url: url), conf.verificar_el_error_no_filtra_la_clave)


@posix
def test_se_nota_que_la_clave_quede_en_el_estado_del_pod(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(arranque, "_sin_clave", lambda url: url), arr.verificar_el_estado_no_guarda_la_clave, tmp_path)


# ── el perfil de codificación y de captura ───────────────────────────

def _sin_opcion(*nombres):
    """Una versión de `argv_ffmpeg` a la que le falta (con su valor) cada opción de `nombres`."""
    original = cmd.argv_ffmpeg

    def argv(c):
        a, salida, i = original(c), [], 0
        while i < len(a):
            if a[i] in nombres:
                i += 2
                continue
            salida.append(a[i]); i += 1
        return salida
    return argv


@pytest.mark.parametrize("opcion", ["-g", "-keyint_min", "-sc_threshold", "-minrate", "-maxrate", "-bufsize", "-fps_mode", "-x264-params", "-preset", "-ar"])
def test_se_nota_que_falte_una_opcion_del_perfil(opcion):
    detecta(lambda mp: mp.setattr(cmd, "argv_ffmpeg", _sin_opcion(opcion)), comandos.verificar_perfil_de_codificacion)


def test_se_nota_que_se_codifique_con_otro_bitrate():
    original = cmd.argv_ffmpeg
    detecta(lambda mp: mp.setattr(cmd, "argv_ffmpeg", lambda c: [x.replace("3000k", "6000k") if x == "3000k" else x for x in original(c)]),
            comandos.verificar_perfil_de_codificacion)


def test_se_nota_que_se_grabe_un_microfono_en_vez_del_monitor():
    original = cmd.argv_ffmpeg
    detecta(lambda mp: mp.setattr(cmd, "argv_ffmpeg", lambda c: ["default" if x == "escena.monitor" else x for x in original(c)]),
            comandos.verificar_captura_de_pantalla_y_sumidero)


def test_se_nota_que_el_raton_salga_en_el_stream():
    original = cmd.argv_ffmpeg
    detecta(lambda mp: mp.setattr(cmd, "argv_ffmpeg", lambda c: ["1" if x == "0" and a == "-draw_mouse" else x
                                                                  for a, x in zip(["", *original(c)], original(c))]),
            comandos.verificar_captura_de_pantalla_y_sumidero)


def test_se_nota_que_falte_el_progreso_para_el_supervisor():
    detecta(lambda mp: mp.setattr(cmd, "argv_ffmpeg", _sin_opcion("-progress")), comandos.verificar_captura_de_pantalla_y_sumidero)


@pytest.mark.parametrize("bandera", ["--autoplay-policy=no-user-gesture-required", "--kiosk", "--lang=es-MX", "--no-sandbox"])
def test_se_nota_que_falte_una_bandera_de_chromium(bandera):
    original = cmd.argv_chromium
    detecta(lambda mp: mp.setattr(cmd, "argv_chromium", lambda c: [x for x in original(c) if x != bandera]),
            comandos.verificar_chromium_suena_solo_y_sin_navegador)


def test_se_nota_que_chromium_arranque_silenciado():
    original = cmd.argv_chromium
    detecta(lambda mp: mp.setattr(cmd, "argv_chromium", lambda c: [*original(c), "--mute-audio=false"]),
            comandos.verificar_chromium_suena_solo_y_sin_navegador)


def test_se_nota_que_se_pueda_traducir_la_pagina():
    original = cmd.argv_chromium
    detecta(lambda mp: mp.setattr(cmd, "argv_chromium", lambda c: [x for x in original(c) if not x.startswith("--disable-features=")]),
            comandos.verificar_chromium_suena_solo_y_sin_navegador)


# ── el supervisor ────────────────────────────────────────────────────

@posix
def test_se_nota_que_una_pieza_arranque_sin_esperar_a_la_anterior(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(Servicio, "esperar_listo", lambda self, *a, **k: None),
                        arr.verificar_arranca_en_orden_y_espera_a_cada_pieza, tmp_path)


@posix
def test_se_nota_que_no_haya_reposo_antes_de_ffmpeg(tmp_path):
    def sin_reposo(self):
        for s in self.servicios:
            s.iniciar()
            s.esperar_listo(self.dormir, self.ahora)
            if s.preparar:
                s.preparar()
            self.escribir_estado()
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "arrancar", sin_reposo), arr.verificar_el_reposo_entre_chromium_y_ffmpeg, tmp_path)


@posix
def test_se_nota_que_el_pod_siga_vivo_con_una_pieza_muerta(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "_caida", lambda self: None), arr.verificar_si_una_pieza_cae_cae_todo, tmp_path)


@posix
def test_se_nota_que_se_ignore_a_ffmpeg_congelado(tmp_path):
    def solo_muertes(self):
        for s in self.servicios:
            if not s.vivo():
                return f"{s.nombre} se cerró"
        return None
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "_caida", solo_muertes), arr.verificar_ffmpeg_que_no_avanza_tira_el_pod, tmp_path)


@posix
def test_se_nota_que_la_caida_se_declare_sin_apagar_el_resto(tmp_path):
    def sin_apagar(self):
        self.fase = "detenido" if self.fase != "caido" else "caido"
        self.escribir_estado()
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "detener", sin_apagar), arr.verificar_si_una_pieza_cae_cae_todo, tmp_path)


@posix
def test_se_nota_que_ffmpeg_reciba_sigterm_en_vez_de_sigint(tmp_path):
    original = Servicio._senal
    detecta_en_carpetas(lambda mp: mp.setattr(Servicio, "_senal", lambda self, s: original(self, signal.SIGTERM if s == signal.SIGINT else s)),
                        arr.verificar_cierre_ordenado_con_sigint_para_ffmpeg, tmp_path)


@posix
def test_se_nota_que_se_cierre_en_el_orden_en_que_se_arranco(tmp_path):
    def al_derecho(self):
        if self.fase != "caido":
            self.fase = "parando"
        for s in self.servicios:
            s.detener(self.dormir, self.ahora)
        if self.fase == "parando":
            self.fase = "detenido"
        self.escribir_estado()
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "detener", al_derecho), arr.verificar_cierre_ordenado_con_sigint_para_ffmpeg, tmp_path)


@posix
def test_se_nota_que_solo_se_mate_al_proceso_principal(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(Servicio, "_senal", lambda self, s: os.kill(self.proc.pid, s) if self.proc.poll() is None else None),
                        arr.verificar_el_cierre_mata_a_los_nietos, tmp_path)


@posix
def test_se_nota_que_un_fallo_al_arrancar_deje_lo_arrancado_vivo(tmp_path):
    original = Pod.correr

    def correr_sin_apagar(self):
        try:
            self.arrancar()
        except arranque.ErrorArranque as e:
            self.fase, self.motivo = "caido", str(e)
            self.escribir_estado()
            return arranque.SALIDA_NO_ARRANCO
        return arranque.SALIDA_OK
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "correr", correr_sin_apagar), arr.verificar_una_falla_al_arrancar_apaga_lo_arrancado, tmp_path)


@posix
def test_se_nota_que_chromium_ofrezca_traducir_la_pagina(tmp_path):
    original = cmd.preferencias_chromium
    detecta_en_carpetas(lambda mp: mp.setattr(cmd, "preferencias_chromium", lambda c: {**original(c), "translate": {"enabled": True}}),
                        arr.verificar_chromium_arranca_sin_traduccion, tmp_path)


@posix
def test_se_nota_que_el_perfil_no_se_escriba_antes_de_abrir_chromium(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(arranque, "escribir_perfil_chromium", lambda c: None),
                        arr.verificar_chromium_arranca_sin_traduccion, tmp_path)


@posix
def test_se_nota_que_un_candado_viejo_de_chromium_se_quede(tmp_path):
    original = arranque.escribir_perfil_chromium

    def sin_candados(c):
        original(c)
        (Path(c.ejecucion) / "chromium" / "SingletonLock").write_text("x")
    detecta_en_carpetas(lambda mp: mp.setattr(arranque, "escribir_perfil_chromium", sin_candados),
                        arr.verificar_chromium_arranca_sin_traduccion, tmp_path)


@posix
def test_se_nota_que_ffmpeg_arranque_sin_esperar_al_destino(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(arranque, "esperar_destino", lambda *a, **k: None),
                        arr.verificar_ffmpeg_no_arranca_si_el_destino_no_responde, tmp_path)


@posix
def test_se_nota_que_la_salud_ignore_la_frescura(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(arranque.salud, "__defaults__", (time.time, 1e12)), arr.verificar_la_salud_exige_que_ffmpeg_avance, tmp_path)


# ── la página viva como condición y su vigilancia (#125) ─────────────

def test_se_nota_que_una_pagina_congelada_se_apruebe():
    sin_tope = (criterio.Umbrales(pagina_no_viva_max_pct=100.0),)
    detecta(lambda mp: mp.setattr(criterio.evaluar, "__defaults__", sin_tope), crit.verificar_una_pagina_congelada_no_se_aprueba)


def test_se_nota_que_el_supervisor_no_alarme_con_la_pagina_congelada(tmp_path):
    sin_alarma = {**Pod.__init__.__kwdefaults__, "pagina_alarma_s": 1e12}
    detecta_en_carpetas(lambda mp: mp.setattr(Pod.__init__, "__kwdefaults__", sin_alarma),
                        arr.verificar_el_supervisor_alarma_con_la_pagina_congelada, tmp_path)


def test_se_nota_que_la_sonda_no_castigue_a_una_pagina_congelada(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(arranque.salud, "__kwdefaults__", {"pagina_max_s": 1e12}),
                        arr.verificar_la_salud_castiga_una_pagina_congelada, tmp_path)


def test_se_nota_que_una_pagina_sin_salud_se_vigile(tmp_path):
    original = Pod._vigilar_pagina

    def sin_el_404(self):
        lector = self.leer_pagina
        self.leer_pagina = lambda: {k: v for k, v in lector().items() if k != "http"}
        try:
            return original(self)
        finally:
            self.leer_pagina = lector
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "_vigilar_pagina", sin_el_404),
                        arr.verificar_una_pagina_sin_salud_no_se_vigila, tmp_path)


def test_se_nota_que_vigilar_la_pagina_retrase_el_corte(tmp_path):
    escribir = Pod.escribir_estado

    def vigilando_en_el_bucle(self):        # como estaba en el primer #137: dentro de la vuelta del supervisor
        self._vigilar_pagina()
        return escribir(self)
    detecta_en_carpetas(lambda mp: mp.setattr(Pod, "escribir_estado", vigilando_en_el_bucle),
                        arr.verificar_vigilar_la_pagina_no_retrasa_el_corte, tmp_path)


# ── lo que se lee del sistema ────────────────────────────────────────

def test_se_nota_que_la_cache_inactiva_cuente_como_memoria_del_pod(tmp_path):
    original = medir._clave
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "_clave", lambda ruta, clave: None if "inactive" in clave else original(ruta, clave)),
                        med.verificar_la_memoria_no_cuenta_la_cache_inactiva, tmp_path)


@posix
def test_se_nota_que_la_medicion_se_cuente_como_parte_del_pod(tmp_path):
    original = medir.leer_procesos
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "leer_procesos", lambda proc="/proc", excluir_desde=None: original(proc, None)),
                        med.verificar_la_medicion_no_cuenta_como_pod, tmp_path)


# ── el desfase ───────────────────────────────────────────────────────

@pytest.mark.parametrize("ms", [+150, -150])
def test_se_nota_que_el_signo_del_desfase_se_invierta(ms):
    original = desfase.emparejar
    detecta(lambda mp: mp.setattr(desfase, "emparejar", lambda v, a, pulso_s: [-x for x in original(v, a, pulso_s)]), des.verificar_signo_y_tamano, ms)


def test_se_nota_que_el_audio_se_mida_desde_el_principio_de_la_ventana():
    """Sin el medio-fotograma y la media-ventana del cálculo, todas las medidas salen sesgadas igual."""
    original = desfase.inicios_de_video
    detecta(lambda mp: mp.setattr(desfase, "inicios_de_video", lambda m: [t + 0.1 for t in original(m)]), des.verificar_signo_y_tamano, 0)


def test_se_nota_que_cualquier_pitido_valga_para_cualquier_destello():
    detecta(lambda mp: mp.setattr(desfase, "emparejar", lambda v, a, pulso_s: [(min(a, key=lambda x: abs(x - d)) - d) * 1000 for d in v]),
            lambda: des.test_un_pitido_a_mas_de_medio_pulso_no_es_el_de_ese_destello())


# ── el veredicto ─────────────────────────────────────────────────────

def _con_resumen(cambio):
    """Un `evaluar` que antes de evaluar cambia el resumen (así se rompe una regla de las condiciones)."""
    original = criterio.evaluar

    def evaluar(r, u=criterio.Umbrales()):
        r = {**r}
        cambio(r)
        return original(r, u)
    return evaluar


def test_se_nota_que_una_prueba_corta_cuente_como_completa(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "evaluar", _con_resumen(lambda r: r.update(duracion_s=7200.0))),
                        lambda d: inf.test_una_prueba_corta_no_es_la_medicion_del_hito(d), tmp_path)


def test_se_nota_que_se_apruebe_sin_saber_si_la_cocina_corria(tmp_path):
    activa = {"activa_pct_tiempo": 100.0, "cpu_media_pct": 40.0, "muestras": 1}
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "evaluar", _con_resumen(lambda r: r.update(cocina=activa))),
                        lambda d: inf.test_sin_el_registro_de_la_pc_no_se_sabe_si_la_cocina_corria(d), tmp_path)


def test_se_nota_que_un_reinicio_no_cuente(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_reinicios", lambda m: (0, [])),
                        lambda d: inf.test_un_reinicio_a_media_medicion_no_deja_aprobar(d), tmp_path)


def test_se_nota_que_cualquier_perfil_del_stream_valga(tmp_path):
    bueno = {"problemas": [], "resumen": "", "esperado": "", "sondas": 1, "buenas": 1}
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_perfil", lambda s, m, u: bueno),
                        lambda d: inf.test_un_stream_con_otro_perfil_no_se_aprueba(d), tmp_path)


def test_se_nota_que_la_falta_de_datos_cuente_como_aprobada(tmp_path):
    original = criterio._sin
    detecta_en_carpetas(lambda mp: mp.setattr(criterio, "_sin", lambda n, l, que, clase="medida": dataclasses.replace(original(n, l, que, clase), estado=criterio.OK)),
                        lambda d: inf.test_sin_desfase_al_final_no_se_aprueba(d), tmp_path)


def test_se_nota_que_la_cpu_se_ignore_en_el_veredicto(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "evaluar", _con_resumen(lambda r: r.update(cpu=None if not r.get("cpu") else {**r["cpu"], "peor_ventana_pct": 1.0}))),
                        lambda d: inf.test_un_pico_corto_no_es_cpu_sostenida_pero_uno_largo_si(d), tmp_path)


def test_se_nota_que_se_promedie_en_vez_de_mirar_la_peor_ventana(tmp_path):
    def media(intervalos, ventana_s):
        total = intervalos[-1][1] - intervalos[0][0]
        return sum(i[2] for i in intervalos) / 1e6 / total, total
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "peor_ventana", media),
                        lambda d: inf.test_la_media_de_dos_horas_no_esconde_un_tramo_malo(d), tmp_path)


def test_se_nota_que_la_cpu_de_la_medicion_se_le_cargue_al_pod(tmp_path):
    original = informe._cpu
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_cpu", lambda ms, t0, u, h: original([{**m, "propia_us": 0} for m in ms], t0, u, h)),
                        lambda d: inf.test_la_cpu_de_la_propia_medicion_no_se_le_carga_al_pod(d), tmp_path)


def test_se_nota_que_una_fuga_de_memoria_pase(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "pendiente", lambda xs, ys: 0.0),
                        lambda d: inf.test_una_fuga_de_memoria_no_se_aprueba(d), tmp_path)


def test_se_nota_que_el_calentamiento_se_cuente_como_fuga(tmp_path):
    original = informe._memoria
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_memoria", lambda m, t0, u: original(m, t0, dataclasses.replace(u, memoria_calentamiento_s=0.0))),
                        lambda d: inf.test_lo_que_crece_al_calentar_no_es_una_fuga(d), tmp_path)


def test_se_nota_que_los_fotogramas_perdidos_no_cuenten_los_descartados(tmp_path):
    original = informe._fotogramas

    def sin_descartados(m, t0, u):
        r = original(m, t0, u)
        if r:
            r["perdidos_pct"] = r["duplicados"] / r["total"] * 100
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_fotogramas", sin_descartados),
                        lambda d: inf.test_los_fotogramas_perdidos_al_filo(d), tmp_path)


def test_se_nota_que_el_desfase_que_vale_sea_el_del_principio(tmp_path):
    original = informe._desfase

    def del_principio(ds):
        r = original(ds)
        if r and r.get("inicial_ms") is not None:
            r["final_ms"] = r["inicial_ms"]
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_desfase", del_principio),
                        lambda d: inf.test_el_audio_que_se_va_atrasando_se_nota_al_final(d), tmp_path)


@pytest.mark.parametrize("umbral, flojo", [("cpu_max_pct", 26.0), ("perdidos_max_pct", 0.6), ("desfase_max_ms", 110.0),
                                            ("memoria_crecimiento_max_pct_h", 6.0)])
def test_se_nota_que_un_umbral_del_documento_se_afloje(umbral, flojo):
    original = crit.evaluar
    detecta(lambda mp: mp.setattr(crit, "evaluar", lambda r, u=criterio.Umbrales(): original(r, dataclasses.replace(u, **{umbral: flojo}))),
            crit.verificar_los_umbrales_al_filo)


def test_se_nota_que_una_condicion_que_falta_se_ignore():
    original = crit.evaluar

    def sin_condiciones(r, u=criterio.Umbrales()):
        v = original(r, u)
        if v.resultado == criterio.NO_CONCLUYENTE:
            v.resultado = criterio.APROBADO
        return v
    detecta(lambda mp: mp.setattr(crit, "evaluar", sin_condiciones), crit.verificar_cada_condicion_que_falta_bloquea)


def test_se_nota_que_la_falta_de_datos_se_apruebe():
    original = crit.evaluar

    def optimista(r, u=criterio.Umbrales()):
        v = original(r, u)
        if v.resultado == criterio.NO_CONCLUYENTE and not any(p.estado == criterio.FALLA for p in v.pruebas):
            v.resultado = criterio.APROBADO
        return v
    detecta(lambda mp: mp.setattr(crit, "evaluar", optimista), crit.verificar_una_medida_sin_datos_no_se_aprueba)


def test_se_nota_que_lo_que_falta_tape_a_una_medida_que_falla():
    original = crit.evaluar

    def cauto(r, u=criterio.Umbrales()):
        v = original(r, u)
        if v.resultado == criterio.NO_APROBADO and any(p.estado == criterio.SIN_DATOS or p.nombre == "duracion" and p.estado == criterio.FALLA
                                                        for p in v.pruebas):
            v.resultado = criterio.NO_CONCLUYENTE
        return v
    detecta(lambda mp: mp.setattr(crit, "evaluar", cauto), crit.verificar_una_medida_que_falla_manda)


# ── la duración, la forma de la memoria y la cocina por tramos (16 dic) ──

def test_se_nota_que_una_medicion_de_dos_horas_quede_corta_por_unos_milisegundos():
    original = crit.evaluar
    detecta(lambda mp: mp.setattr(crit, "evaluar", lambda r, u=criterio.Umbrales(): original(r, dataclasses.replace(u, duracion_tolerancia_s=0.0))),
            lambda: crit.test_una_medicion_de_dos_horas_que_queda_unos_segundos_corta_cuenta_como_completa(7199.97))


def test_se_nota_que_una_prueba_de_115_min_pase_por_la_tolerancia():
    original = crit.evaluar
    detecta(lambda mp: mp.setattr(crit, "evaluar", lambda r, u=criterio.Umbrales(): original(r, dataclasses.replace(u, duracion_tolerancia_s=3600.0))),
            crit.test_la_tolerancia_de_duracion_no_es_un_hueco_grande)


def test_se_nota_que_el_informe_no_use_la_tolerancia_de_duracion(tmp_path):
    original = informe.evaluar
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "evaluar", lambda r, u=criterio.Umbrales(): original(r, dataclasses.replace(u, duracion_tolerancia_s=0.0))),
                        lambda d: inf.test_una_medicion_de_dos_horas_con_la_primera_muestra_unos_milisegundos_tarde_cuenta_como_completa(d), tmp_path)


def test_se_nota_que_el_desglose_de_la_memoria_no_se_lea(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "_detalle_memoria", lambda ruta, nombres: {}),
                        lambda d: med.test_cgroup_v2(d), tmp_path)


def _memoria_con(cambio):
    original = informe._memoria

    def _memoria(m, t0, u):
        r = original(m, t0, u)
        if r:
            cambio(r)
        return r
    return _memoria


def test_se_nota_que_las_mitades_de_la_memoria_se_den_vuelta(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_memoria", _memoria_con(lambda r: r["crecimiento_pct_h_mitades"].reverse())),
                        lambda d: inf.test_un_calentamiento_lento_se_ve_en_las_mitades_pero_el_veredicto_sigue_la_regla(d), tmp_path)


def test_se_nota_que_el_informe_ablande_la_regla_con_la_segunda_mitad(tmp_path):
    """Que la segunda mitad se asiente se dice, pero el veredicto lo da la regla de siempre (5 %/h después de 10 min)."""
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_memoria", _memoria_con(lambda r: r.update(crecimiento_pct_h=r["crecimiento_pct_h_mitades"][1]))),
                        lambda d: inf.test_un_calentamiento_lento_se_ve_en_las_mitades_pero_el_veredicto_sigue_la_regla(d), tmp_path)


def test_se_nota_que_el_informe_diga_calentamiento_ante_una_fuga(tmp_path):
    original = informe._memoria_a_markdown
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_memoria_a_markdown", lambda m, u: original(m, dataclasses.replace(u, memoria_crecimiento_max_pct_h=1e9))),
                        lambda d: inf.test_una_fuga_constante_crece_igual_en_las_dos_mitades(d), tmp_path)


def test_se_nota_que_el_informe_no_diga_que_componente_crece(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_memoria", _memoria_con(lambda r: r.update(componentes_mb_h={}))),
                        lambda d: inf.test_el_informe_dice_que_programa_y_que_componente_crecen(d), tmp_path)


def test_se_nota_que_el_informe_no_diga_que_programa_crece(tmp_path):
    original = informe._por_programa

    def sin_pendiente(*a):
        r = original(*a)
        for d in r.values():
            d.pop("rss_pendiente_mb_h", None)
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_por_programa", sin_pendiente),
                        lambda d: inf.test_el_informe_dice_que_programa_y_que_componente_crecen(d), tmp_path)


def test_se_nota_que_la_cocina_por_tramos_no_diga_cuando_se_paro(tmp_path):
    original = informe._cocina

    def siempre_activa(*a):
        r = original(*a)
        if r:
            r["activa_pct_tramos"] = [100.0] * len(r["activa_pct_tramos"])
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_cocina", siempre_activa),
                        lambda d: inf.test_el_informe_muestra_cuando_estuvo_activa_la_cocina_y_cuando_no(d), tmp_path)


# ── la hora de calentamiento declarada al medir y la cocina por ventanas (17 dic) ──

def test_se_nota_que_el_calentamiento_declarado_no_quede_en_meta(tmp_path):
    original = medir.metadatos

    def sin_calentamiento(*a, **kw):
        m = original(*a, **kw)
        m["plan"]["calentamiento_s"] = 0
        return m
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "metadatos", sin_calentamiento),
                        lambda d: inf.test_el_escalon_de_memoria_en_la_primera_hora_no_cuenta_si_la_hora_se_declaro_de_calentamiento(d), tmp_path)


def test_se_nota_que_la_hora_de_calentamiento_no_cuente_para_la_memoria(tmp_path):
    original = informe._memoria
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_memoria", lambda m, t0, u: original(m, t0, dataclasses.replace(u, memoria_calentamiento_s=600.0))),
                        lambda d: inf.test_el_escalon_de_memoria_en_la_primera_hora_no_cuenta_si_la_hora_se_declaro_de_calentamiento(d), tmp_path)


def test_se_nota_que_la_hora_de_calentamiento_no_cuente_para_la_cpu(tmp_path):
    original = informe._cpu
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_cpu", lambda m, t0, u, h: original(m, t0, dataclasses.replace(u, cpu_calentamiento_s=120.0), h)),
                        lambda d: inf.test_un_pico_de_cpu_en_la_hora_de_calentamiento_no_cuenta_y_uno_despues_si(d), tmp_path)


def test_se_nota_que_el_calentamiento_se_cuente_como_parte_de_las_dos_horas(tmp_path):
    original = informe.evaluar
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "evaluar", lambda r, u=criterio.Umbrales(): original({**r, "evaluar_desde_s": 0.0}, u)),
                        lambda d: inf.test_las_dos_horas_que_cuentan_son_dos_horas_aunque_se_midieran_tres(d), tmp_path)


def test_se_nota_que_el_calentamiento_pedido_al_evaluar_se_ignore(tmp_path):
    original = informe.resumir
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "resumir", lambda carpeta, *, hilos_maquina=16.0, umbrales=criterio.Umbrales(), cocina_csv=None:
                                              original(carpeta, hilos_maquina=hilos_maquina, umbrales=dataclasses.replace(umbrales, evaluar_desde_s=None), cocina_csv=cocina_csv)),
                        lambda d: inf.test_el_calentamiento_se_declara_al_medir_y_queda_en_meta_pero_se_puede_pedir_otro_al_evaluar(d), tmp_path)


def test_se_nota_que_la_cocina_se_juzgue_por_muestras_sueltas(tmp_path):
    original = informe._cocina

    def por_muestras(*a, **kw):
        r = original(*a, **kw)
        r.pop("activa_pct_ventanas", None)
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_cocina", por_muestras),
                        lambda d: inf.test_la_cocina_que_baja_a_casi_cero_entre_etapas_sigue_activa_por_ventanas(d), tmp_path)


def test_se_nota_que_una_sola_ventana_gigante_tape_una_cocina_parada(tmp_path):
    original = informe._cocina
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_cocina", lambda f, t0, tf, u, d=0.0: original(f, t0, tf, dataclasses.replace(u, cocina_ventana_s=1e6), d)),
                        lambda d: inf.test_una_cocina_parada_media_medicion_no_pasa_por_ventanas(d), tmp_path)


def test_se_nota_que_un_archivo_vacio_que_ya_existia_se_quede_sin_encabezado(tmp_path):
    import test_pod_anfitrion as anf
    from vtshow.pod import anfitrion
    detecta_en_carpetas(lambda mp: mp.setattr(anfitrion, "hace_falta_encabezado", lambda ruta: not Path(ruta).exists()),
                        anf.verificar_un_archivo_que_ya_existia_vacio_recibe_el_encabezado, tmp_path)


def test_se_nota_que_el_registro_sin_encabezado_se_lea_como_si_lo_tuviera(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_es_numero", lambda texto: False),
                        inf.verificar_el_registro_sin_encabezado_o_con_bom_se_lee_igual, tmp_path)


def test_se_nota_que_el_registro_con_bom_se_lea_mal(tmp_path):
    import builtins

    def abrir_sin_bom(ruta, *a, **kw):
        kw["encoding"] = "utf-8"
        return builtins.open(ruta, *a, **kw)
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "open", abrir_sin_bom, raising=False),
                        inf.verificar_el_registro_sin_encabezado_o_con_bom_se_lee_igual, tmp_path)


def test_se_nota_que_un_registro_sin_encabezado_se_descarte_en_el_informe(tmp_path):
    original = informe.cargar_cocina

    def solo_con_encabezado(ruta):
        filas = original(ruta)
        return filas if ruta.read_text(encoding="utf-8-sig").startswith("epoch") else []
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "cargar_cocina", solo_con_encabezado),
                        inf.verificar_un_registro_sin_encabezado_cuenta_como_registro_de_la_pc, tmp_path)


def test_se_nota_que_una_lectura_final_ruidosa_pase_sin_respaldo():
    original = crit.evaluar
    detecta(lambda mp: mp.setattr(crit, "evaluar", lambda r, u=criterio.Umbrales(): original(r, dataclasses.replace(u, desfase_dispersion_max_ms=1e9))),
            crit.verificar_una_lectura_final_ruidosa_necesita_respaldo)


@pytest.mark.parametrize("umbral", [20.0, 80.0])
def test_se_nota_que_el_limite_del_ruido_se_mueva(umbral):
    original = crit.evaluar
    detecta(lambda mp: mp.setattr(crit, "evaluar", lambda r, u=criterio.Umbrales(): original(r, dataclasses.replace(u, desfase_dispersion_max_ms=umbral))),
            crit.verificar_la_dispersion_que_explica_la_resolucion_no_es_ruido)


def test_se_nota_que_una_lectura_ruidosa_sin_respaldo_se_apruebe():
    original = crit.evaluar

    def sin_respaldo(r, u=criterio.Umbrales()):
        r = {**r, "desfase": {**r["desfase"], "respaldo_lecturas": 3, "respaldo_ms": r["desfase"].get("final_ms")}} if r.get("desfase") else r
        return original(r, u)
    detecta(lambda mp: mp.setattr(crit, "evaluar", sin_respaldo), crit.verificar_una_lectura_final_ruidosa_necesita_respaldo)


def test_se_nota_que_el_respaldo_afloje_la_lectura_final():
    """El respaldo solo puede exigir más: si la lectura final sola no pasa, no pasa por mucho que el respaldo sea bueno."""
    original = crit.evaluar

    def afloja(r, u=criterio.Umbrales()):
        v = original(r, u)
        d = (r.get("desfase") or {})
        if d.get("final_ms") is not None and abs(d["final_ms"]) >= u.desfase_max_ms and d.get("respaldo_ms") is not None and abs(d["respaldo_ms"]) < u.desfase_max_ms:
            for p in v.pruebas:
                if p.nombre == "desfase_audio_video":
                    p.estado = criterio.OK
            v.resultado = criterio.APROBADO
        return v
    detecta(lambda mp: mp.setattr(crit, "evaluar", afloja), crit.verificar_una_lectura_final_ruidosa_necesita_respaldo)


def test_se_nota_que_la_lectura_final_use_la_misma_ventana_corta(tmp_path):
    import test_pod_medir as medt
    original = medir.FuentesReales.desfase
    detecta(lambda mp: mp.setattr(medir.FuentesReales, "desfase", lambda self, final=False: original(self, False)),
            medt.verificar_la_fuente_real_lee_mas_tiempo_para_la_lectura_final)


def test_se_nota_que_la_lectura_final_no_se_marque(tmp_path):
    import test_pod_medir as medt
    original = medt.FuentesFalsas.desfase
    detecta_en_carpetas(lambda mp: mp.setattr(medt.FuentesFalsas, "desfase", lambda self, final=False: {k: v for k, v in original(self, False).items()}),
                        medt.verificar_solo_la_lectura_final_va_marcada_y_con_mas_pares, tmp_path)


def test_se_nota_que_el_informe_ignore_las_ultimas_lecturas_o_su_ruido(tmp_path):
    original = informe._desfase

    def sin_respaldo(desfases):
        d = original(desfases)
        if d:
            d["respaldo_ms"], d["respaldo_lecturas"] = d["final_ms"], 3
        return d
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_desfase", sin_respaldo),
                        lambda d: inf.verificar_la_lectura_final_ruidosa_se_dice_y_se_respalda_con_las_ultimas(d), tmp_path)


# ── el despliegue ────────────────────────────────────────────────────

@pytest.mark.parametrize("limite, valor", [("cpus", 2.0), ("mem_limit", "2g"), ("cpu_shares", 512)])
def test_se_nota_que_se_le_ponga_un_tope_al_pod(limite, valor):
    detecta(lambda mp: mp.setitem(desp.COMPOSE["services"]["pod"], limite, valor), desp.verificar_el_pod_no_tiene_limites_que_falseen_la_medicion)


def test_se_nota_que_una_burbuja_del_navegador_pase_por_pantalla_limpia(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("falta ffmpeg")
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "ESQUINAS", {}),
                        lambda d: med.test_una_burbuja_del_navegador_se_ve_en_su_esquina(d, (1100, 20, 150, 90), "arriba a la derecha"), tmp_path)


# ── las escenas y el avatar dentro del pod (hito 3) ──────────────────

def test_se_nota_que_el_arte_o_los_personajes_entren_con_permiso_de_escritura():
    for montaje in desp.ESCENAS["services"]["pod"]["volumes"]:
        if montaje["target"].endswith("/voz"):
            continue        # la voz del Conductor es de escritura a propósito: la cuida la siguiente mutación
        detecta(lambda mp, m=montaje: mp.setitem(m, "read_only", False), desp.verificar_personajes_y_arte_entran_solo_de_lectura_y_deben_existir)


def test_se_nota_que_una_ruta_que_falta_se_cree_vacia_en_vez_de_fallar():
    for montaje in desp.ESCENAS["services"]["pod"]["volumes"]:
        if montaje["target"].endswith("/voz"):
            continue        # la carpeta de la voz sí nace vacía a propósito: es una salida del Conductor
        detecta(lambda mp, m=montaje: mp.setitem(m["bind"], "create_host_path", True), desp.verificar_personajes_y_arte_entran_solo_de_lectura_y_deben_existir)


def test_se_nota_que_la_voz_del_conductor_sea_solo_lectura_o_no_nazca():
    voz = next(m for m in desp.ESCENAS["services"]["pod"]["volumes"] if m["target"].endswith("/voz"))
    detecta(lambda mp: mp.setitem(voz, "read_only", True), desp.verificar_la_voz_del_conductor_entra_por_su_carpeta_y_es_de_escritura)
    detecta(lambda mp: mp.setitem(voz["bind"], "create_host_path", False), desp.verificar_la_voz_del_conductor_entra_por_su_carpeta_y_es_de_escritura)


def test_se_nota_que_se_monte_todo_datos_con_sus_secretos():
    def monta_datos(mp):
        mp.setitem(desp.ESCENAS["services"]["pod"]["volumes"][1], "target", "/datos")
    detecta(monta_datos, desp.verificar_del_disco_de_datos_solo_entra_el_arte_y_nunca_los_secretos)
    detecta(lambda mp: mp.setattr(desp, "TEXTO_ESCENAS", desp.TEXTO_ESCENAS + "\n      - ${VTSHOW_DATOS_HOST}/secretos/openai.yaml:/run/secretos/openai.yaml:ro"),
            desp.verificar_del_disco_de_datos_solo_entra_el_arte_y_nunca_los_secretos)


def test_se_nota_que_se_monte_mas_que_las_canciones_o_que_estas_sean_opcionales():
    canciones = desp.ESCENAS["services"]["pod"]["volumes"][2]
    detecta(lambda mp: mp.setitem(canciones, "target", "/datos/personajes/${VTSHOW_PERSONAJE}"),
            desp.verificar_las_canciones_entran_por_su_carpeta_y_solo_ella)
    detecta(lambda mp: mp.setitem(canciones, "target", "/datos"),
            desp.verificar_las_canciones_entran_por_su_carpeta_y_solo_ella)
    detecta(lambda mp: mp.setitem(canciones, "source", "${VTSHOW_CANCIONES_HOST:-../../personajes}"),
            desp.verificar_las_canciones_entran_por_su_carpeta_y_solo_ella)


def test_se_nota_que_la_pagina_apunte_a_un_puerto_que_nadie_sirve_o_pierda_la_marca_de_desfase():
    entorno = desp.ESCENAS["services"]["pod"]["environment"]
    original = entorno["VTSHOW_POD_ESCENA_URL"]
    detecta(lambda mp: mp.setitem(entorno, "VTSHOW_POD_ESCENA_URL", original.replace("8773", "8772")),
            desp.verificar_el_pod_transmite_la_pagina_que_sirve_el_motor_y_con_la_marca_de_desfase)
    detecta(lambda mp: mp.setitem(entorno, "VTSHOW_POD_ESCENA_URL", original.replace("?medir=1", "")),
            desp.verificar_el_pod_transmite_la_pagina_que_sirve_el_motor_y_con_la_marca_de_desfase)


@pytest.mark.parametrize("limite, valor", [("cpus", 2.0), ("mem_limit", "2g"), ("cpu_shares", 512)])
def test_se_nota_que_las_escenas_le_pongan_un_tope_al_pod(limite, valor):
    detecta(lambda mp: mp.setitem(desp.ESCENAS["services"]["pod"], limite, valor), desp.verificar_el_compose_de_las_escenas_no_pone_limites_que_falseen_la_medicion)


# ── el Conductor dentro del pod (issue 26) ───────────────────────────

@posix
def test_se_nota_que_el_conductor_no_se_reponga_si_cae(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(arranque.Pod, "_reintentar_muertos", lambda self: False),
                        arr.verificar_el_conductor_se_reinicia_si_cae, tmp_path)
    detecta_en_carpetas(lambda mp: mp.setattr(arranque, "salud", lambda *a, **kw: (True, "sano")),
                        arr.verificar_si_el_conductor_agota_sus_reinicios_el_pod_cae, tmp_path)


def test_se_nota_que_el_token_del_conductor_vaya_en_su_comando(tmp_path):
    import test_pod_conductor as cond
    original = arranque.argv_conductor

    def con_token(c):
        from pathlib import Path
        return [*original(c), Path(c.conductor_token_archivo).read_text("utf-8").strip()]

    detecta(lambda mp: mp.setattr(arranque, "argv_conductor", con_token),
            cond.verificar_el_conductor_del_pod_no_lleva_el_token_en_su_comando, tmp_path)


@posix
def test_se_nota_que_el_motivo_de_un_arranque_fallido_no_traiga_lo_que_dijo_la_pieza(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(Servicio, "_con_cola", lambda self: ""),
                        arr.verificar_el_motivo_de_una_escena_que_se_cierra_al_arrancar_trae_lo_ultimo_que_dijo, tmp_path)
    detecta_en_carpetas(lambda mp: mp.setattr(Servicio, "_con_cola", lambda self: ""),
                        arr.verificar_el_motivo_de_una_pieza_que_no_queda_lista_trae_lo_ultimo_que_dijo, tmp_path)


# ── páginas enormes (THP) y el escalón de FFmpeg (issue 15) ──────────

@posix
def test_se_nota_que_las_paginas_enormes_de_un_programa_no_se_lean_o_se_lean_en_kb(tmp_path):
    original = medir._paginas_enormes
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "_paginas_enormes", lambda ruta: None),
                        med.verificar_los_procesos_traen_la_memoria_que_esta_en_paginas_enormes, tmp_path)
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "_paginas_enormes", lambda ruta: None if original(ruta) is None else original(ruta) // 1024),
                        med.verificar_los_procesos_traen_la_memoria_que_esta_en_paginas_enormes, tmp_path)


def test_se_nota_que_el_cgroup_no_traiga_las_paginas_enormes_de_la_memoria(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "_DETALLE_V2", {k: v for k, v in medir._DETALLE_V2.items() if k != "anon_thp"}),
                        lambda d: med.test_cgroup_v2(d), tmp_path / "v2")
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "_DETALLE_V1", {k: v for k, v in medir._DETALLE_V1.items() if k != "anon_thp"}),
                        lambda d: med.test_cgroup_v1(d), tmp_path / "v1")


def test_se_nota_que_el_vmstat_confunda_lo_que_junta_khugepaged_con_lo_que_da_al_primer_uso(tmp_path):
    original = medir.leer_vmstat_thp

    def cruzado(ruta="/proc/vmstat"):
        r = original(ruta)
        return {**r, "colapsos": r.get("fallos", 0), "fallos": r.get("colapsos", 0)} if r else r
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "leer_vmstat_thp", cruzado),
                        med.verificar_el_vmstat_da_lo_que_hace_khugepaged, tmp_path)
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "leer_vmstat_thp", lambda ruta="/proc/vmstat": {}),
                        med.verificar_el_vmstat_da_lo_que_hace_khugepaged, tmp_path)


def test_se_nota_que_la_configuracion_de_paginas_enormes_no_diga_el_modo_elegido(tmp_path):
    original = medir.leer_thp

    def sin_elegir(raiz="/sys/kernel/mm/transparent_hugepage"):
        r = original(raiz)
        if "modo" in r:
            r["modo"] = (Path(raiz) / "enabled").read_text().strip()             # «always [madvise] never» entero
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "leer_thp", sin_elegir),
                        med.verificar_la_configuracion_de_paginas_enormes_dice_el_modo_elegido, tmp_path)


def _la_fuente_real_lee_el_vmstat():
    with pytest.MonkeyPatch.context() as mp:
        med.test_la_fuente_real_lee_el_vmstat_del_sistema(mp)


def test_se_nota_que_la_medicion_no_guarde_lo_de_las_paginas_enormes_en_cada_muestra(tmp_path):
    original = medir._Salida.escribir
    detecta_en_carpetas(lambda mp: mp.setattr(medir._Salida, "escribir", lambda self, d: original(self, {k: v for k, v in d.items() if k != "thp"})),
                        med.verificar_cada_muestra_guarda_lo_de_las_paginas_enormes_y_meta_la_configuracion, tmp_path)
    detecta_en_carpetas(lambda mp: mp.setattr(medir, "leer_thp", lambda *a: None),
                        med.verificar_cada_muestra_guarda_lo_de_las_paginas_enormes_y_meta_la_configuracion, tmp_path)
    detecta(lambda mp: mp.setattr(medir.FuentesReales, "thp", lambda self: {}),
            _la_fuente_real_lee_el_vmstat)


def test_se_nota_que_el_informe_no_diga_cuanto_del_salto_es_de_paginas_enormes(tmp_path):
    original = informe._thp

    def sin_thp(muestras, t0, meta):
        r = original(muestras, t0, meta)
        if r and r.get("salto_ffmpeg"):
            r["salto_ffmpeg"].pop("thp_mb", None)
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_thp", sin_thp),
                        inf.verificar_el_informe_dice_si_el_escalon_de_ffmpeg_es_de_paginas_enormes, tmp_path)


def test_se_nota_que_el_informe_cuente_una_subida_lenta_como_escalon(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "SALTO_VENTANA_S", 1e9),
                        inf.verificar_una_subida_lenta_no_es_un_escalon, tmp_path)


def test_se_nota_que_el_informe_no_encuentre_el_escalon_si_la_ventana_es_corta(tmp_path):
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "SALTO_VENTANA_S", 60.0),
                        inf.verificar_el_informe_dice_si_el_escalon_de_ffmpeg_es_de_paginas_enormes, tmp_path)


def test_se_nota_que_el_informe_ponga_la_seccion_aunque_no_haya_datos_de_paginas_enormes(tmp_path):
    original = informe._thp
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_thp", lambda muestras, t0, meta: {**(original(muestras, t0, meta) or {}), "ffmpeg_rss_mb": [1.0, 1.0]}),
                        inf.verificar_una_medicion_sin_datos_de_paginas_enormes_no_trae_la_seccion, tmp_path)


def test_se_nota_que_el_informe_diga_que_el_escalon_es_de_paginas_enormes_cuando_no_lo_es(tmp_path):
    original = informe._thp

    def siempre(muestras, t0, meta):
        r = original(muestras, t0, meta)
        if r and r.get("salto_ffmpeg"):
            r["salto_ffmpeg"]["thp_mb"] = r["salto_ffmpeg"]["mb"]
        return r
    detecta_en_carpetas(lambda mp: mp.setattr(informe, "_thp", siempre),
                        inf.verificar_un_escalon_que_no_es_de_paginas_enormes_se_dice_tambien, tmp_path)


# ── la salida a Twitch (issue #96): el relé y su clave ──────────────

import test_pod_twitch as tw
from vtshow.pod import twitch as twitch_mod


def _sin_reescritura_a_nivel_de_mensaje(mp):
    """La crítica de la review del #103: si los comandos AMF no se reescriben a nivel de mensaje
    (con los largos recalculados), el ingest parsea RTMP y la clave no llega como debe: o llega el
    marcador, o el mensaje sale mal formado. Aquí la reescritura se apaga del todo."""
    mp.setattr(twitch_mod, "reescribir_amf0", lambda payload, buscar, reemplazar: (payload, 0, ""))


def test_se_nota_si_no_se_reescribe_a_nivel_de_mensaje():
    detecta(_sin_reescritura_a_nivel_de_mensaje, tw.verificar_handshake)


def _timeout_heredado(mp):
    """La otra falla de #89: el socket remoto se queda con el timeout de la conexión (15 s)."""
    abrir = twitch_mod.ReleTwitch._abrir_remoto
    def abrir_roto(self):
        s = abrir(self)
        s.settimeout(15)
        return s
    mp.setattr(twitch_mod.ReleTwitch, "_abrir_remoto", abrir_roto)


def test_se_nota_el_timeout_heredado_del_rele():
    detecta(_timeout_heredado, tw.verificar_sin_timeout_heredado)


def _sin_revisar_autorizacion(mp):
    """El relé deja salir sin preguntar al Núcleo: cualquier conexión de FFmpeg llega al ingest."""
    original = twitch_mod.ReleTwitch.__init__
    def init_roto(self, *args, **kwargs):
        kwargs["autorizacion"] = lambda: True
        original(self, *args, **kwargs)
    mp.setattr(twitch_mod.ReleTwitch, "__init__", init_roto)


def test_se_nota_si_el_rele_no_revisa_la_autorizacion():
    detecta(_sin_revisar_autorizacion, tw.verificar_sin_autorizacion_no_sale)


def test_se_nota_que_el_reescritor_no_suelte_lo_retenido():
    """La casilla del #96 tras la re-review de las 16:30 del #103: las mutaciones viejas rompían
    el filtro de bytes que el relé ya no usa, así que no cuidaban nada. Esta rompe el `soltar`
    del reescritor real: si pierde lo retenido, el handshake que llegó a trozos nunca sale."""
    detecta(lambda mp: mp.setattr(twitch_mod.ReescritorRtmp, "soltar", lambda self: b""),
            tw.verificar_soltar_del_reescritor)


# ── el espejo a YouTube (issue #100): el reparto, su relé y su alarma ──

import test_pod_reparto as rep
import test_pod_youtube as yt
from vtshow.pod import reparto as reparto_mod
from vtshow.pod import youtube as youtube_mod


def test_se_nota_si_el_reparto_no_copia_al_espejo():
    """El equivalente a quitar el `onfail=ignore` al revés: si el repartidor solo alimentara al
    principal, el espejo no recibiría nada y la prueba de los dos destinos lo nota."""
    def solo_principal(self, m):
        with self.lock:
            if not self.preambulo_listo:
                self.preambulo.append(m)
        self.colas["twitch"].put(m)
    detecta(lambda mp: mp.setattr(reparto_mod._Sesion, "repartir", solo_principal),
            rep.verificar_los_dos_destinos_reciben)


def test_se_nota_si_el_preambulo_termina_en_el_primer_audio_o_video():
    """El preámbulo que se corta en la cabecera del video deja a YouTube reconectado sin la del audio."""
    def preambulo_corto(self, m):
        with self.lock:
            if not self.preambulo_listo:
                self.preambulo.append(m)
                if m.tipo in reparto_mod._TIPOS_AV:
                    self.preambulo_listo = True
        for cola in self.colas.values():
            cola.put(m)
    detecta(lambda mp: mp.setattr(reparto_mod._Sesion, "repartir", preambulo_corto),
            rep.verificar_youtube_reconectado_recibe_las_cabeceras_de_video_y_de_audio)


def test_se_nota_si_la_caida_del_espejo_tumba_la_fuente():
    """Si el vigilante cerrara la fuente por CUALQUIER destino caído (y no solo por el principal),
    Twitch dejaría de recibir al caer YouTube: la verificación lo nota."""
    def vigilante_de_todos(self, sesion):
        import time as _t
        limite = _t.monotonic() + self.espera_principal_s
        while not sesion.cerrar.wait(0.5):
            if all(self._destino_ok.values()):
                limite = _t.monotonic() + self.espera_principal_s
                continue
            if _t.monotonic() >= limite:
                sesion.cerrar.set()
                self._cerrar_cliente()
                return
    detecta(lambda mp: mp.setattr(reparto_mod.Repartidor, "_vigilar_principal", vigilante_de_todos),
            rep.verificar_youtube_caido_no_tumba_al_principal)


def test_se_nota_si_youtube_acepta_cualquier_destino():
    detecta(lambda mp: mp.setattr(youtube_mod, "es_destino_youtube", lambda url: True),
            yt.verificar_destino_youtube_oficial)


def test_se_nota_si_el_rele_de_youtube_no_sustituye_la_clave():
    detecta(_sin_reescritura_a_nivel_de_mensaje, yt.verificar_la_clave_de_youtube_llega)


def test_se_nota_si_el_rele_de_youtube_no_revisa_la_autorizacion():
    detecta(_sin_revisar_autorizacion, yt.verificar_sin_autorizacion_youtube_no_sale)


def test_se_nota_si_la_caida_de_youtube_no_levanta_alarma():
    detecta(lambda mp: mp.setattr(twitch_mod.ReleTwitch, "_avisar_perdida", lambda self, motivo: None),
            yt.verificar_alarma_al_caer_youtube)


def test_se_nota_si_el_cierre_del_destino_no_avisa_al_bucle_de_envio():
    """Si drenar no avisa del cierre, un destino que cierra con la fuente callada no se reconecta."""
    original = reparto_mod.Repartidor._drenar
    def sin_aviso(self, sesion, sock, devolver_a, perdido):
        import threading as _t
        return original(self, sesion, sock, devolver_a, _t.Event())      # un aviso que nadie escucha
    detecta(lambda mp: mp.setattr(reparto_mod.Repartidor, "_drenar", sin_aviso),
            rep.verificar_un_destino_que_cierra_con_la_fuente_callada_se_reconecta)


def test_se_nota_si_el_fin_de_la_fuente_levanta_la_alarma_de_youtube():
    """Si todo cierre contara como caída del destino, cada fin de stream dejaría una alarma abierta."""
    original = twitch_mod.Conexion.cerrar
    detecta(lambda mp: mp.setattr(twitch_mod.Conexion, "cerrar",
                                  lambda self, motivo="", por_remoto=False: original(self, motivo, True)),
            yt.verificar_el_fin_de_la_fuente_no_levanta_la_alarma)


def test_se_nota_si_la_caida_de_youtube_a_media_transmision_no_levanta_alarma():
    original = twitch_mod.Conexion.cerrar
    detecta(lambda mp: mp.setattr(twitch_mod.Conexion, "cerrar",
                                  lambda self, motivo="", por_remoto=False: original(self, motivo, False)),
            yt.verificar_la_caida_de_youtube_a_media_transmision_levanta_la_alarma)


def test_se_nota_que_el_estado_se_aplique_antes_del_chunk_entero():
    """Y esta aplica el delta de un fmt 1/2 al PARSEAR la cabecera, antes de saber si el chunk
    llegó entero — el bug de timestamps de la re-review anterior —: partido en dos trozos, el
    delta se suma dos veces y la verificación de marcas lo nota."""
    original = twitch_mod.ReescritorRtmp._un_chunk

    def prematuro(self):
        buf = self._buf
        if getattr(self, "_fase", 0) == 2 and buf:
            b0 = buf[0]
            fmt, csid = b0 >> 6, b0 & 0x3F
            if fmt in (1, 2) and csid >= 2:
                mh = {1: 7, 2: 3}[fmt]
                if len(buf) >= 4 and len(buf) < 1 + mh + 4:   # ya se leen los 3 bytes del delta, sin chunk entero
                    estado = self._estados.get(csid)
                    if estado is not None and estado.iniciado:
                        estado.marca += int.from_bytes(buf[1:4], "big")
        return original(self)
    detecta(lambda mp: mp.setattr(twitch_mod.ReescritorRtmp, "_un_chunk", prematuro),
            tw.verificar_estado_hasta_chunk_entero)


# ── FFmpeg sin páginas enormes (issue #15) ──────────────────────────

def test_se_nota_que_ffmpeg_arranque_con_paginas_enormes():
    detecta(lambda mp: mp.setattr(cmd, "argv_ffmpeg_pod", cmd.argv_ffmpeg), comandos.verificar_ffmpeg_sin_thp)


@pytest.mark.skipif(not __import__("sys").platform.startswith("linux"), reason="PR_SET_THP_DISABLE es de Linux")
@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_se_nota_que_el_lanzador_no_apague_las_paginas_enormes():
    detecta(lambda mp: mp.setattr(sin_thp, "apagar_thp", lambda: None), sinthp.verificar_apagar_thp_pone_la_marca)
