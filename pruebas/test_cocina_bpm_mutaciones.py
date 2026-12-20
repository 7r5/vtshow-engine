"""Cada regla de la octava del BPM (#57) se rompe a propósito para ver que su prueba lo nota."""
import pytest

from vtshow.cocina import bpm as bpm_mod

import test_cocina_bpm as t

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion):
    verificacion()
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):
            verificacion()


def test_sin_correccion_de_octava_el_error_de_la_mitad_pasa():
    """Mutación: `evaluar` se queda siempre con el medido → la corrección a la otra octava no se nota."""
    def parche(mp):
        mp.setattr(bpm_mod, "evaluar", lambda medido, envolvente: bpm_mod.Evaluacion(float(medido)))
    detecta(parche, lambda: t.test_corrige_la_mitad_cuando_la_voz_va_al_doble())


def test_sin_la_guarda_de_rango_se_corrigen_bpm_buenos():
    """Mutación: la otra octava se acepta siempre → vuelven los 86→43 y 100→200 de la revisión."""
    def parche(mp):
        mp.setattr(bpm_mod, "_correccion_permitida", lambda medido, candidato: True)
    detecta(parche, lambda: t.test_no_corrige_un_medido_en_rango_aunque_la_voz_apunte_a_otra_octava())


def test_sin_pliegue_el_dudoso_balancea_al_valor_crudo():
    """Mutación: `plegar` no pliega → el dudoso fuera de rango ya no usa el valor conservador."""
    def parche(mp):
        mp.setattr(bpm_mod, "plegar", lambda b: b)
    detecta(parche, lambda: t.test_sin_confirmacion_fuera_del_rango_es_dudoso_y_usa_el_conservador())


def test_sin_reestimacion_nada_se_confirma_ni_se_corrige():
    """Mutación: `estimar` no encuentra tempo nunca → la confirmación por la envolvente no se nota."""
    def parche(mp):
        mp.setattr(bpm_mod, "estimar", lambda niveles, paso_ms: None)
    detecta(parche, lambda: t.test_la_envolvente_confirma_el_bpm_medido())
