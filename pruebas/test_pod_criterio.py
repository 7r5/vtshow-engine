"""El veredicto del hito 2: los umbrales del documento al filo, cada condición que falta y que nunca se aprueba sin datos."""
import copy
from dataclasses import replace

import pytest

from vtshow.pod.criterio import (APROBADO, FALLA, NO_APROBADO, NO_CONCLUYENTE, OK, SIN_DATOS, Umbrales, evaluar)


def sano():
    """El resumen de una medición completa y buena (lo que arma `informe.resumir`)."""
    return {
        "duracion_s": 7200.0, "reinicios": 0, "motivos_reinicio": [],
        "cocina": {"activa_pct_tiempo": 100.0, "activa_pct_ventanas": 100.0, "cpu_media_pct": 40.0, "muestras": 720},
        "perfil_stream": {"problemas": [], "resumen": "1280×720 · 30 fps · clave cada 2.00 s", "esperado": "1280×720 · 30 fps · clave cada 2 s"},
        "cpu": {"peor_ventana_pct": 18.0, "peor_ventana_hilos": 2.9, "hilos_maquina": 16.0, "ventana_s": 300.0, "ventana_completa": True,
                "media_pct": 17.0},
        "fotogramas": {"total": 200000, "duplicados": 100, "descartados": 50, "perdidos_pct": 0.075},
        "desfase": {"final_ms": -20.0, "inicial_ms": -15.0, "maximo_abs_ms": 30.0, "motivo": ""},
        "memoria": {"crecimiento_pct_h": 0.5, "pendiente_mb_h": 5.0, "inicio_mb": 1500.0, "fin_mb": 1510.0, "max_mb": 1520.0},
        "pagina": {"muestras": 720, "con_salud": 720, "con_error": 0, "viva": 720, "no_viva_pct": 0.0,
                   "edad_sobre_max_s": 0.0, "edad_ms_max": 120.0, "edad_ms_ultima": 120.0, "ultima_error": None},
    }


def con(**cambios):
    r = sano()
    for clave, valor in cambios.items():
        if isinstance(valor, dict) and isinstance(r.get(clave), dict):
            r[clave].update(valor)
        else:
            r[clave] = valor
    return r


def prueba(v, nombre):
    return next(p for p in v.pruebas if p.nombre == nombre)


def test_una_medicion_completa_y_buena_se_aprueba():
    v = evaluar(sano())
    assert v.resultado == APROBADO
    assert all(p.estado == OK for p in v.pruebas), [(p.nombre, p.estado) for p in v.pruebas]
    assert {p.nombre for p in v.pruebas if p.clase == "medida"} == {"cpu_sostenida", "fotogramas_perdidos", "desfase_audio_video", "memoria_estable"}


# ── los cuatro umbrales del documento, al filo ───────────────────────

AL_FILO = [
    ({"cpu": {"peor_ventana_pct": 25.0}}, "cpu_sostenida", True),
    ({"cpu": {"peor_ventana_pct": 25.01}}, "cpu_sostenida", False),
    ({"fotogramas": {"perdidos_pct": 0.499}}, "fotogramas_perdidos", True),
    ({"fotogramas": {"perdidos_pct": 0.5}}, "fotogramas_perdidos", False),
    ({"desfase": {"final_ms": 99.0}}, "desfase_audio_video", True),
    ({"desfase": {"final_ms": 100.0}}, "desfase_audio_video", False),
    ({"desfase": {"final_ms": -99.0}}, "desfase_audio_video", True),
    ({"desfase": {"final_ms": -100.0}}, "desfase_audio_video", False),
    ({"memoria": {"crecimiento_pct_h": 5.0}}, "memoria_estable", True),
    ({"memoria": {"crecimiento_pct_h": 5.01}}, "memoria_estable", False),
    ({"memoria": {"crecimiento_pct_h": -30.0}}, "memoria_estable", True),             # que baje no es una fuga
]


def verificar_los_umbrales_al_filo():
    for cambios, nombre, pasa in AL_FILO:
        v = evaluar(con(**cambios))
        assert prueba(v, nombre).estado == (OK if pasa else FALLA), (cambios, nombre)
        assert v.resultado == (APROBADO if pasa else NO_APROBADO), (cambios, nombre)


@pytest.mark.parametrize("cambios, nombre, pasa", AL_FILO)
def test_los_umbrales_al_filo(cambios, nombre, pasa):
    v = evaluar(con(**cambios))
    assert prueba(v, nombre).estado == (OK if pasa else FALLA)
    assert v.resultado == (APROBADO if pasa else NO_APROBADO)


def test_los_umbrales_al_filo_todos_juntos():
    verificar_los_umbrales_al_filo()


def test_el_desfase_que_vale_es_el_del_final_aunque_antes_se_pasara():
    v = evaluar(con(desfase={"final_ms": 20.0, "maximo_abs_ms": 400.0}))
    assert v.resultado == APROBADO
    assert "400" in prueba(v, "desfase_audio_video").detalle                 # pero se dice


# ── la lectura final del desfase: ruidosa no puede ser el único respaldo ─────────────────────────

RUIDOSA = {"final_ms": -48.0, "inicial_ms": -17.0, "maximo_abs_ms": 48.0, "final_pares": 6, "final_min_ms": -66.0, "final_max_ms": 3.0,
           "final_dispersion_ms": 69.0, "respaldo_ms": -12.0, "respaldo_lecturas": 3, "motivo": ""}


def verificar_una_lectura_final_ruidosa_necesita_respaldo():
    """Corrida real del 17 dic: −48 ms con 69 ms de dispersión entre pares. Pasa porque las últimas lecturas la respaldan."""
    p = prueba(evaluar(con(desfase=RUIDOSA)), "desfase_audio_video")
    assert p.estado == OK and "ruidosa" in p.detalle and "-12" in p.detalle and "6 pares" in p.detalle, p.detalle
    # sin otras lecturas que la respalden no se aprueba ni se descarta
    v = evaluar(con(desfase={**RUIDOSA, "respaldo_lecturas": 1, "respaldo_ms": -48.0}))
    assert prueba(v, "desfase_audio_video").estado == SIN_DATOS and v.resultado == NO_CONCLUYENTE
    # si el respaldo no pasa, no se aprueba aunque la lectura final sola pase
    v = evaluar(con(desfase={**RUIDOSA, "respaldo_ms": 120.0}))
    assert prueba(v, "desfase_audio_video").estado == FALLA and v.resultado == NO_APROBADO
    # el respaldo nunca afloja: la lectura final sola ya tiene que pasar, sea ruidosa o no
    for dispersion in (69.0, 5.0):
        v = evaluar(con(desfase={**RUIDOSA, "final_ms": 100.0, "final_dispersion_ms": dispersion, "respaldo_ms": 0.0}))
        assert prueba(v, "desfase_audio_video").estado == FALLA and v.resultado == NO_APROBADO, dispersion


def verificar_la_dispersion_que_explica_la_resolucion_no_es_ruido():
    """40 ms (±20 ms de resolución) es lo que explica el instrumento: hasta ahí la lectura final vale sola."""
    sola = {**RUIDOSA, "respaldo_ms": 300.0}
    assert prueba(evaluar(con(desfase={**sola, "final_dispersion_ms": 40.0})), "desfase_audio_video").estado == OK
    assert prueba(evaluar(con(desfase={**sola, "final_dispersion_ms": 40.1})), "desfase_audio_video").estado == FALLA
    assert prueba(evaluar(con(desfase={**sola, "final_dispersion_ms": 3.0})), "desfase_audio_video").estado == OK


def test_una_lectura_final_ruidosa_necesita_respaldo():
    verificar_una_lectura_final_ruidosa_necesita_respaldo()


def test_la_dispersion_que_explica_la_resolucion_no_es_ruido():
    verificar_la_dispersion_que_explica_la_resolucion_no_es_ruido()


def test_un_resumen_viejo_sin_dispersion_se_evalua_como_siempre():
    v = evaluar(con(desfase={"final_ms": -48.0, "maximo_abs_ms": 48.0, "motivo": ""}))
    assert prueba(v, "desfase_audio_video").estado == OK


def test_los_umbrales_se_pueden_ajustar_sin_tocar_los_datos():
    r = con(cpu={"peor_ventana_pct": 30.0})
    assert evaluar(r).resultado == NO_APROBADO
    assert evaluar(r, replace(Umbrales(), cpu_max_pct=35.0)).resultado == APROBADO


# ── una medida que falla manda sobre todo lo demás ───────────────────

def verificar_una_medida_que_falla_manda():
    v = evaluar(con(cpu={"peor_ventana_pct": 40.0}, duracion_s=600.0, cocina=None, reinicios=3))
    assert v.resultado == NO_APROBADO
    assert any("cpu_sostenida" in r for r in v.razones)


def test_una_medida_que_falla_es_no_aprobado_aunque_falte_lo_demas():
    verificar_una_medida_que_falla_manda()


def test_cada_medida_que_falla_se_nombra_en_las_razones():
    v = evaluar(con(cpu={"peor_ventana_pct": 40.0}, fotogramas={"perdidos_pct": 2.0}, desfase={"final_ms": 300.0},
                    memoria={"crecimiento_pct_h": 20.0}))
    assert v.resultado == NO_APROBADO and len(v.razones) == 4


# ── las condiciones: sin ellas, ningún número vale ───────────────────

CONDICIONES = [
    ({"duracion_s": 3600.0}, "duracion"),
    ({"duracion_s": 7139.0}, "duracion"),                # un segundo por debajo de la tolerancia
    ({"duracion_s": None}, "duracion"),
    ({"reinicios": 1}, "sin_reinicios"),
    ({"reinicios": None}, "sin_reinicios"),
    ({"cocina": None}, "cocina_activa"),
    ({"cocina": {"activa_pct_ventanas": 20.0}}, "cocina_activa"),
    ({"cocina": {"activa_pct_ventanas": 49.9}}, "cocina_activa"),
    ({"perfil_stream": None}, "perfil_del_stream"),
    ({"perfil_stream": {"problemas": ["el tamaño no es 1280×720"]}}, "perfil_del_stream"),
]


def verificar_cada_condicion_que_falta_bloquea():
    for cambios, condicion in CONDICIONES:
        v = evaluar(con(**cambios))
        assert v.resultado == NO_CONCLUYENTE, (cambios, v.resultado, v.razones)
        assert prueba(v, condicion).estado in (FALLA, SIN_DATOS)
        assert prueba(v, condicion).clase == "condicion"


@pytest.mark.parametrize("cambios, condicion", CONDICIONES)
def test_si_falta_una_condicion_no_se_aprueba(cambios, condicion):
    v = evaluar(con(**cambios))
    assert v.resultado == NO_CONCLUYENTE, (v.resultado, v.razones)
    assert prueba(v, condicion).estado in (FALLA, SIN_DATOS)
    assert prueba(v, condicion).clase == "condicion"


@pytest.mark.parametrize("segundos", [7200.0, 7199.97, 7185.0, 7140.0])
def test_una_medicion_de_dos_horas_que_queda_unos_segundos_corta_cuenta_como_completa(segundos):
    """`medir --horas 2` toma la primera muestra unos milisegundos después de arrancar: apenas por debajo de 7200 s no es «prueba corta»."""
    v = evaluar(con(duracion_s=segundos))
    assert v.resultado == APROBADO, v.razones
    assert prueba(v, "duracion").estado == OK


def test_la_tolerancia_de_duracion_no_es_un_hueco_grande():
    v = evaluar(con(duracion_s=6900.0))                      # 115 min no son 2 h
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "duracion").estado == FALLA
    assert "115.0 min" in prueba(v, "duracion").detalle      # y dice cuánto: no «120 min» redondeado


def test_la_cocina_apenas_activa_basta():
    assert evaluar(con(cocina={"activa_pct_ventanas": 50.0})).resultado == APROBADO


def test_un_reinicio_dice_por_que():
    v = evaluar(con(reinicios=2, motivos_reinicio=["FFmpeg arrancó 3 veces"]))
    assert "FFmpeg arrancó 3 veces" in prueba(v, "sin_reinicios").detalle


# ── nunca se aprueba por falta de datos ──────────────────────────────

def verificar_una_medida_sin_datos_no_se_aprueba():
    for campo in ("cpu", "fotogramas", "desfase", "memoria"):
        v = evaluar(con(**{campo: None}))
        assert v.resultado == NO_CONCLUYENTE, campo
        assert SIN_DATOS in [p.estado for p in v.pruebas], campo


@pytest.mark.parametrize("campo", ["cpu", "fotogramas", "desfase", "memoria"])
def test_una_medida_sin_datos_no_se_aprueba(campo):
    v = evaluar(con(**{campo: None}))
    assert v.resultado == NO_CONCLUYENTE
    assert SIN_DATOS in [p.estado for p in v.pruebas]


def test_un_desfase_que_no_se_pudo_medir_al_final_no_se_aprueba():
    v = evaluar(con(desfase={"final_ms": None, "motivo": "no se oyó ningún pitido en el audio"}))
    assert v.resultado == NO_CONCLUYENTE
    assert "pitido" in prueba(v, "desfase_audio_video").detalle


def test_sin_nada_no_se_aprueba():
    v = evaluar({})
    assert v.resultado == NO_CONCLUYENTE
    assert not any(p.estado == OK and p.nombre in ("cpu_sostenida", "memoria_estable", "desfase_audio_video", "fotogramas_perdidos")
                   for p in v.pruebas)


def test_el_veredicto_se_puede_guardar_como_json():
    import json
    d = evaluar(sano()).a_dict()
    assert json.loads(json.dumps(d))["resultado"] == APROBADO


def test_el_resumen_de_entrada_no_se_modifica():
    r = sano()
    copia = copy.deepcopy(r)
    evaluar(r)
    assert r == copia


def test_la_duracion_que_cuenta_es_la_de_despues_del_calentamiento():
    assert evaluar(con(duracion_s=3 * 3600.0, evaluar_desde_s=3600.0)).resultado == APROBADO
    v = evaluar(con(duracion_s=3 * 3600.0))                  # sin calentamiento declarado son 3 h: también pasa
    assert prueba(v, "duracion").estado == OK
    v = evaluar(con(duracion_s=2.5 * 3600.0, evaluar_desde_s=3600.0))
    assert v.resultado == NO_CONCLUYENTE and "90.0 min" in prueba(v, "duracion").detalle


# ── la página viva es condición (#125) ───────────────────────────────

def verificar_una_pagina_congelada_no_se_aprueba():
    """Lo del 17 dic (#65): la página dejó de reportar a los ~57 min y la medición salió APROBADA.
    Con la página sin reportar en la mitad de las muestras, el veredicto es NO_CONCLUYENTE (no
    NO_APROBADO: la página es condición, no medida) y la razón lo dice."""
    v = evaluar(con(pagina={"viva": 360, "no_viva_pct": 50.0}))
    assert v.resultado == NO_CONCLUYENTE, v.razones
    p = prueba(v, "pagina_viva")
    assert p.estado == FALLA and p.clase == "condicion" and "50.0" in p.detalle
    assert any("pagina_viva" in r for r in v.razones)


def test_una_pagina_congelada_no_se_aprueba():
    verificar_una_pagina_congelada_no_se_aprueba()


def test_la_pagina_al_filo_del_porcentaje():
    assert prueba(evaluar(con(pagina={"no_viva_pct": 2.0})), "pagina_viva").estado == OK
    assert evaluar(con(pagina={"no_viva_pct": 2.0})).resultado == APROBADO
    v = evaluar(con(pagina={"no_viva_pct": 2.01}))
    assert prueba(v, "pagina_viva").estado == FALLA and v.resultado == NO_CONCLUYENTE


def test_una_ventana_de_edad_alta_invalida_aunque_el_porcentaje_pase():
    """La página responde pero su edad se queda alta 5 min: el % de muestras puede pasar y aun así no vale."""
    v = evaluar(con(pagina={"no_viva_pct": 0.5, "edad_sobre_max_s": 300.0}))
    assert prueba(v, "pagina_viva").estado == FALLA and v.resultado == NO_CONCLUYENTE
    assert "ventana" in prueba(v, "pagina_viva").detalle or "edad" in prueba(v, "pagina_viva").detalle
    assert prueba(evaluar(con(pagina={"edad_sobre_max_s": 299.0})), "pagina_viva").estado == OK


def test_sin_datos_de_la_pagina_no_se_aprueba():
    v = evaluar(con(pagina=None))
    assert v.resultado == NO_CONCLUYENTE
    assert prueba(v, "pagina_viva").estado == SIN_DATOS and prueba(v, "pagina_viva").clase == "condicion"


def test_un_resumen_anterior_a_125_sin_los_campos_nuevos_se_deriva():
    r = sano()
    r["pagina"] = {"muestras": 100, "con_salud": 100, "con_error": 0, "viva": 90,
                   "edad_ms_max": 120.0, "edad_ms_ultima": 120.0, "ultima_error": None}
    v = evaluar(r)
    assert prueba(v, "pagina_viva").estado == FALLA and v.resultado == NO_CONCLUYENTE   # 10 % sin reportar, derivado


def test_un_resumen_viejo_sin_ventanas_de_cocina_se_juzga_por_las_muestras():
    r = sano()
    r["cocina"] = {"activa_pct_tiempo": 40.0, "cpu_media_pct": 15.0, "muestras": 700}
    v = evaluar(r)
    assert prueba(v, "cocina_activa").estado == FALLA and "del tiempo" in prueba(v, "cocina_activa").detalle
    r["cocina"]["activa_pct_ventanas"] = 80.0
    assert prueba(evaluar(r), "cocina_activa").estado == OK and "ventanas de 10 min" in prueba(evaluar(r), "cocina_activa").detalle
