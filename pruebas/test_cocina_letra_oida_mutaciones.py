"""Cada regla de la letra de internet (#59, #60) se rompe a propósito para ver que su prueba lo nota."""
import dataclasses
import sys

import pytest

from vtshow.cocina import letra_internet as li
from vtshow.cocina import letra_oida as lo
from vtshow.cocina import medir_letra as ml
from vtshow.cocina import partir as pt

import test_cocina_alineacion as ta
import test_cocina_letra_internet as ti
import test_cocina_letra_oida as t
import test_cocina_medir_letra as tm

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion):
    verificacion()
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):
            verificacion()


def test_sin_umbrales_cualquier_letra_ajena_se_confirma():
    """Mutación: nada exige coincidencia ni pico → una letra de otra canción también «se confirma»."""
    def parche(mp):
        mp.setattr(lo, "COINCIDE_MIN", 0.0)
        mp.setattr(lo, "PICO_TEXTO_MIN", -1e9)
    detecta(parche, lambda: t.test_una_letra_de_otra_cancion_nunca_se_confirma(0))


def test_sin_compararse_con_los_demas_desfases_las_palabras_comunes_confirman():
    """Mutación: solo vale la coincidencia, sin exigir que sobresalga → «que, como, para» confirman cualquier letra."""
    def parche(mp):
        mp.setattr(lo, "PICO_TEXTO_MIN", -1e9)
    detecta(parche, t.test_las_palabras_comunes_coinciden_con_cualquier_letra_y_eso_no_prueba_nada)


def test_sin_minimo_de_coincidencia_unas_pocas_palabras_confirman():
    """Mutación: con un pico claro basta, aunque sea el 20 % de lo oído."""
    def parche(mp):
        mp.setattr(lo, "COINCIDE_MIN", 0.0)
    detecta(parche, t.test_unas_pocas_palabras_que_caen_justo_no_bastan_aunque_sobresalgan)


def test_sin_ventaja_minima_cualquier_otro_desfase_un_poco_mejor_contradice():
    """Mutación: basta que otro desfase coincida un punto más para desmentir a la voz."""
    def parche(mp):
        mp.setattr(lo, "VENTAJA_CONTRADICE", 0.0)
    detecta(parche, t.test_si_el_otro_desfase_coincide_apenas_un_poco_mas_no_se_contradice)


def test_si_nunca_se_contradice_el_desfase_equivocado_pasa():
    """Mutación: la ventaja exigida es imposible → el texto nunca desmiente."""
    def parche(mp):
        mp.setattr(lo, "VENTAJA_CONTRADICE", 10.0)
    detecta(parche, lambda: t.test_si_el_texto_coincide_mucho_mejor_con_otro_desfase_la_letra_se_contradice(0))


def test_con_un_margen_enorme_todo_coincide_con_todo_y_nada_se_confirma():
    """Mutación: una palabra cuenta si hay la letra a 1000 s → la coincidencia es la misma con cualquier desfase."""
    def parche(mp):
        mp.setattr(lo, "MARGEN_S", 1000.0)
    detecta(parche, lambda: t.test_lo_que_whisper_oyo_confirma_la_letra_verdadera_con_el_desfase_de_la_voz(0, 2.2))


def test_sin_parecidos_whisper_tiene_que_acertar_letra_por_letra():
    """Mutación: las palabras solo coinciden si son idénticas."""
    def parche(mp):
        mp.setattr(lo, "_parecidas", lambda a, b: a == b)
    detecta(parche, t.test_dos_palabras_son_la_misma_si_whisper_las_oye_casi_igual_pero_las_cortas_deben_ser_exactas)


def test_con_cualquier_parecido_las_palabras_distintas_coinciden():
    """Mutación: todas las palabras se parecen."""
    def parche(mp):
        mp.setattr(lo, "_parecidas", lambda a, b: True)
    detecta(parche, t.test_dos_palabras_son_la_misma_si_whisper_las_oye_casi_igual_pero_las_cortas_deben_ser_exactas)


def test_un_bucle_de_whisper_sin_tope_infla_las_palabras():
    def parche(mp):
        mp.setattr(lo, "MAX_REPETIDA", 10 ** 6)
    detecta(parche, t.test_un_bucle_de_whisper_no_suma_palabras_mas_alla_de_unas_pocas_veces)


def test_sin_minimo_de_palabras_poco_oido_ya_opina():
    def parche(mp):
        mp.setattr(lo, "MIN_PALABRAS", 0)
    detecta(parche, t.test_con_poco_oido_no_se_dice_nada)


def test_si_las_palabras_cortas_cuentan_cualquier_letra_se_les_parece():
    def parche(mp):
        mp.setattr(lo, "MIN_LARGO", 1)
    detecta(parche, t.test_las_palabras_se_normalizan_sin_acentos_mayusculas_ni_signos_y_las_cortas_no_cuentan)


def test_si_todas_las_palabras_de_un_bloque_caen_al_inicio_la_hora_ya_no_es_repartida():
    def parche(mp):
        mp.setattr(lo, "_horas_de_las_palabras", lambda oidas: [(o.inicio_s, p) for o in oidas for p in lo.palabras(o.texto)])
    detecta(parche, t.test_cada_palabra_oida_tiene_su_hora_repartida_dentro_de_su_bloque)


def test_si_alinear_ignora_el_texto_la_letra_desmentida_se_acepta():
    """Mutación: `evaluar` decide solo con la voz."""
    real = li.evaluar

    def solo_voz(*a, **k):
        ev = real(*a, **k)
        return dataclasses.replace(ev, rechazo=ev.rechazo_voz, modo=li.VOZ)
    detecta(lambda mp: mp.setattr(li, "evaluar", solo_voz),
            t.test_si_el_texto_oido_desmiente_el_desfase_de_la_voz_los_tiempos_salen_de_lo_oido)


def test_si_lo_oido_nunca_basta_una_letra_que_la_voz_rechaza_ya_no_se_rescata():
    detecta(lambda mp: mp.setattr(lo, "APOYADAS_MIN", 10 ** 6),
            t.test_si_la_voz_la_rechaza_pero_lo_oido_esta_en_ella_se_usa_con_los_tiempos_de_lo_oido)


def test_sin_el_veto_una_letra_ajena_que_encaja_con_la_voz_pasa():
    detecta(lambda mp: mp.setattr(lo, "COBERTURA_AJENA", 0.0), t.test_aunque_la_voz_encaje_una_letra_de_otra_cancion_no_pasa)


def test_sin_minimos_cualquier_letra_es_esta():
    def parche(mp):
        mp.setattr(lo, "COBERTURA_MIN", 0.0)
        mp.setattr(lo, "APOYADAS_MIN", 0)
    detecta(parche, t.test_lo_oido_dentro_de_la_letra_dice_que_es_ella_y_lo_de_otra_cancion_que_es_otra)


def test_si_las_palabras_sueltas_cuentan_se_nota():
    detecta(lambda mp: mp.setattr(lo, "APOYO_HUECO", 100), t.test_una_palabra_suelta_que_coincide_no_cuenta)


def test_sin_minimo_para_juzgar_poco_oido_ya_dice_que_es_otra():
    detecta(lambda mp: mp.setattr(lo, "MIN_PALABRAS", 0), t.test_con_poco_oido_no_se_dice_que_sea_otra_letra)


def test_sin_tope_de_candidatas_se_prueban_todas():
    detecta(lambda mp: mp.setattr(li, "MAX_CANDIDATAS", 100), ti.test_de_cada_busqueda_se_prueban_pocas)


def test_sin_quitar_las_coletillas_no_se_encuentra():
    detecta(lambda mp: mp.setattr(li, "sin_coletillas", lambda x: x),
            ti.test_con_la_exacta_de_esta_edicion_la_primera_candidata_no_pide_nada_mas)


# ── la medición en la PC ─────────────────────────────────────────────

def test_si_la_medicion_cuenta_la_misma_cancion_cocinada_dos_veces_como_ajena_se_nota(tmp_path):
    """Mutación: ningún título se parece a otro → la 1001 y su repetida (1009) se cruzan como si fueran ajenas."""
    def parche(mp):
        mp.setattr(ml, "mismo_titulo", lambda a, b: False)
    detecta(parche, lambda: _con_pc(tmp_path / "x", tm.test_la_misma_cancion_cocinada_dos_veces_no_cuenta_como_ajena))


def test_si_la_medicion_acepta_todo_las_ajenas_pasan_y_se_nota(tmp_path):
    """Mutación: toda letra se usaría → las ajenas «pasan»."""
    def parche(mp):
        mp.setattr(ml, "_usar", lambda *a: li.Alineada(0.0, 0.0, 0.0, []))
    detecta(parche, lambda: _con_pc(tmp_path / "y", tm.test_cuenta_las_verdaderas_y_ninguna_ajena_pasa_y_no_sale_ningun_texto))


def _con_pc(carpeta, prueba):
    """Arma la carpeta de canciones como la fixture `pc` (que es una fixture: se llama su función original) y corre la prueba."""
    carpeta.mkdir(parents=True, exist_ok=True)
    prueba(tm.pc.__wrapped__(carpeta))


# ── los tiempos contra la voz original y las líneas largas (#60) ─────

@pytest.mark.parametrize("constante, valor", [("DURA_MIN_S", 0.0), ("HUECO_LINEA_S", -1e9), ("VOZ_BAJO_LINEA_MIN", -1.0),
                                              ("DISCREPA_MAX_S", 1e9)])
def test_sin_cualquiera_de_los_filtros_quedan_lineas_mal_puestas(constante, valor):
    def parche(mp):
        mp.setattr(li, constante, valor)
        if constante == "DURA_MIN_S":
            mp.setattr(li, "LETRAS_POR_S_MAX", 1e9)
    detecta(parche, ta.test_lo_amontonado_lo_que_no_tiene_voz_y_lo_lejos_de_donde_se_oyo_se_quita)


def test_sin_minimo_de_lineas_colocadas_se_entrega_una_letra_a_medias():
    def parche(mp):
        mp.setattr(li, "MIN_LINEAS_PUESTAS", 0)
        mp.setattr(li, "FRACCION_PUESTAS_MIN", 0.0)
    detecta(parche, ta.test_si_la_alineacion_no_logra_colocar_la_letra_se_descarta)


def test_sin_quitar_la_carpeta_del_trabajador_nuestro_token_tapa_al_de_python(tmp_path, monkeypatch):
    """Mutación: el trabajador no limpia `sys.path` → `import token` carga `vtshow/cocina/token.py`."""
    copia = tmp_path / "cocina" / "alinear_trabajador.py"
    copia.parent.mkdir()
    fuente = ta.alinear_voz.TRABAJADOR.read_text(encoding="utf-8")
    (copia.parent / "token.py").write_text("", encoding="utf-8")
    ta.bibliotecas_de_mentiras(tmp_path)
    (tmp_path / "vocals.wav").write_bytes(b"RIFF")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(ta.alinear_voz, "TRABAJADOR", copia)
    corre = lambda: ta.alinear_voz.Alineador(sys.executable)(tmp_path / "vocals.wav", ["uno dos"])
    copia.write_text(fuente, encoding="utf-8")
    assert corre()
    copia.write_text(fuente.replace("    del sys.path[0]", "    pass"), encoding="utf-8")
    with pytest.raises(ta.AlineacionFallida):
        corre()


def test_si_a_stable_ts_le_llega_la_ruta_en_vez_de_las_muestras_se_nota(tmp_path, monkeypatch):
    """Mutación: con una ruta, stable-ts llama a `ffmpeg` por su nombre y en la PC no está en el PATH."""
    copia = tmp_path / "trabajador.py"
    fuente = ta.alinear_voz.TRABAJADOR.read_text(encoding="utf-8")
    assert "r = modelo.align(audio," in fuente
    ta.bibliotecas_de_mentiras(tmp_path)
    (tmp_path / "vocals.wav").write_bytes(b"RIFF")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(ta.alinear_voz, "TRABAJADOR", copia)
    copia.write_text(fuente.replace("r = modelo.align(audio,", 'r = modelo.align(pedido["audio"],'), encoding="utf-8")
    with pytest.raises(ta.AlineacionFallida, match="AssertionError"):
        ta.alinear_voz.Alineador(sys.executable)(tmp_path / "vocals.wav", ["uno dos"])


def test_si_las_palabras_no_se_reparten_por_letras_se_nota():
    def parche(mp):
        mp.setattr(ta, "palabras_por_linea", lambda lineas, palabras: [[p] for p in palabras[:len(lineas)]])
    detecta(parche, ta.test_las_palabras_alineadas_se_reparten_entre_sus_lineas_sin_texto)


def test_sin_maximo_las_lineas_largas_no_se_cortan():
    detecta(lambda mp: mp.setattr(pt, "MAX_PEDAZO", 10 ** 6) or mp.setattr(pt.cortar, "__defaults__", (10 ** 6,)),
            ta.test_una_larga_se_corta_en_la_coma_en_pedazos_que_caben_y_sin_perder_nada)


def test_sin_palabras_que_no_cierran_un_pedazo_termina_en_un_articulo():
    detecta(lambda mp: mp.setattr(pt, "NO_CIERRAN", frozenset()) or mp.setattr(pt, "ABREN_FRASE", frozenset()),
            ta.test_entre_dos_cortes_posibles_prefiere_el_que_no_deja_colgando_un_articulo)
