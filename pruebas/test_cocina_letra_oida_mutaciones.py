"""Cada regla de la segunda señal de la letra de internet (#59) se rompe a propósito para ver que su prueba lo nota."""
import dataclasses

import pytest

from vtshow.cocina import letra_internet as li
from vtshow.cocina import letra_oida as lo
from vtshow.cocina import medir_letra as ml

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

    def parche(mp):
        mp.setattr(li, "evaluar", lambda *a, **k: dataclasses.replace(real(*a, **k), rechazo=real(*a, **k).rechazo_voz))
    detecta(parche, t.test_si_el_texto_oido_desmiente_el_desfase_de_la_voz_la_letra_se_descarta_aunque_la_voz_la_aceptara)


def test_si_el_texto_pudiera_rescatar_una_letra_que_la_voz_rechaza_en_59_se_notaria():
    """Mutación: una letra que la voz rechaza pero el texto confirma se acepta (eso es #60, no #59)."""
    real = li.evaluar

    def rescata(*a, **k):
        ev = real(*a, **k)
        return dataclasses.replace(ev, rechazo=None) if ev.contraste and ev.contraste.veredicto == lo.CONFIRMA else ev
    detecta(lambda mp: mp.setattr(li, "evaluar", rescata), t.test_lo_que_oyo_whisper_no_rescata_una_letra_que_la_voz_rechaza_en_59)


# ── la medición en la PC ─────────────────────────────────────────────

def test_si_la_medicion_cuenta_la_misma_cancion_cocinada_dos_veces_como_ajena_se_nota(tmp_path):
    """Mutación: ningún título se parece a otro → la 1001 y su repetida (1009) se cruzan como si fueran ajenas."""
    def parche(mp):
        mp.setattr(ml, "mismo_titulo", lambda a, b: False)
    detecta(parche, lambda: _con_pc(tmp_path / "x", tm.test_la_misma_cancion_cocinada_dos_veces_no_cuenta_como_ajena))


def test_si_los_criterios_aceptan_todo_las_ajenas_pasan_y_se_nota(tmp_path):
    """Mutación: todo criterio acepta toda letra → las ajenas «pasan»."""
    def parche(mp):
        mp.setattr(ml, "criterios", lambda ev: {k: True for k in ml.CRITERIOS})
    detecta(parche, lambda: _con_pc(tmp_path / "y", tm.test_cuenta_las_verdaderas_y_ninguna_ajena_pasa_y_no_sale_ningun_texto))


def _con_pc(carpeta, prueba):
    """Arma la carpeta de canciones como la fixture `pc` (que es una fixture: se llama su función original) y corre la prueba."""
    carpeta.mkdir(parents=True, exist_ok=True)
    prueba(tm.pc.__wrapped__(carpeta))
