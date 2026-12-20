"""La octava del BPM (#57): la envolvente confirma el medido, corrige su octava o lo deja dudoso.

Los pulsos sintéticos son trenes de inicios de voz exactos a un tempo: lo que la envolvente de una
canción cantada a pulso le daría a `estimar`. Los casos de corrección son los patrones de #56:
172 medido con la voz a 86, y 63 medido con la voz a ~126 (el error a la mitad confirmado).
"""
import pytest

from vtshow.cocina import bpm as bpm_mod
from vtshow.nucleo import boca

from test_cocina_adaptador import cliente, raiz  # noqa: F401  (fixtures)


def envolvente_pulsos(tempo: float, duracion_s: float = 60.0) -> dict:
    paso = boca.PASO_MS
    n = round(duracion_s * 1000 / paso)
    niveles = bytearray(n)
    k = 0
    while (t_ms := k * 60_000 / tempo) < duracion_s * 1000:
        i = round(t_ms / paso)
        for j in range(i, min(n, i + 3)):
            niveles[j] = 255
        k += 1
    return boca.codificar(bytes(niveles), paso)


def envolvente_rafagas() -> dict:
    """Tres ráfagas largas (como la guía falsa): voz hay, señal de tempo no."""
    paso = boca.PASO_MS
    niveles = bytearray(round(180 * 1000 / paso))
    for desde_s, hasta_s in [(2.0, 3.5), (10.0, 10.6), (60.0, 62.0)]:
        for i in range(round(desde_s * 1000 / paso), round(hasta_s * 1000 / paso)):
            niveles[i] = 200
    return boca.codificar(bytes(niveles), paso)


@pytest.mark.parametrize("tempo", [86, 120, 172])
def test_estimar_recupera_el_tempo_de_pulsos_sinteticos(tempo):
    est = bpm_mod.estimar(boca.decodificar(envolvente_pulsos(tempo)), boca.PASO_MS)
    assert est is not None and abs(est[0] - tempo) <= 0.06 * tempo and est[1] >= bpm_mod.CLARIDAD_MIN


def test_estimar_sin_senal_de_tempo_no_inventa():
    assert bpm_mod.estimar(boca.decodificar(envolvente_rafagas()), boca.PASO_MS) is None
    assert bpm_mod.estimar(bytes(9000), boca.PASO_MS) is None


def test_la_envolvente_confirma_el_bpm_medido():
    ev = bpm_mod.evaluar(172.0, envolvente_pulsos(172))
    assert ev.bpm == 172.0 and not ev.dudoso and not ev.corregido and ev.aviso is None
    ev = bpm_mod.evaluar(86.0, envolvente_pulsos(86))
    assert ev.bpm == 86.0 and not ev.dudoso and not ev.corregido


def test_corrige_el_doble_cuando_la_voz_va_a_la_mitad():
    ev = bpm_mod.evaluar(172.0, envolvente_pulsos(86))
    assert ev.bpm == 86.0 and ev.corregido and "corregido" in ev.aviso


def test_corrige_la_mitad_cuando_la_voz_va_al_doble():
    ev = bpm_mod.evaluar(63.0, envolvente_pulsos(126))
    assert ev.bpm == 126.0 and ev.corregido and "corregido" in ev.aviso


def test_sin_confirmacion_fuera_del_rango_es_dudoso_y_usa_el_conservador():
    ev = bpm_mod.evaluar(172.0, envolvente_rafagas())
    assert ev.bpm == 86.0 and ev.dudoso and not ev.corregido and "dudoso" in ev.aviso
    ev = bpm_mod.evaluar(180.0, None)
    assert ev.bpm == 90.0 and ev.dudoso and "dudoso" in ev.aviso


def test_sin_confirmacion_dentro_del_rango_el_conservador_es_el_medido():
    ev = bpm_mod.evaluar(96.5, envolvente_rafagas())
    assert ev.bpm == 96.5 and ev.dudoso and ev.aviso is None


@pytest.mark.parametrize("medido,esperado", [(172.0, 86.0), (63.0, 126.0), (200.0, 100.0),
                                             (50.0, 100.0), (96.5, 96.5), (140.0, 140.0), (70.0, 70.0)])
def test_plegar_al_rango_conservador(medido, esperado):
    assert bpm_mod.plegar(medido) == esperado


# ── de punta a punta: la entrega guarda el corregido y el plan balancea a ese ──

def test_el_balanceo_del_plan_usa_el_bpm_corregido(nucleo, p, raiz, cliente, monkeypatch):
    from cocina_comun import adaptador, pedir
    from test_cocina_adaptador import alarmas, cancion  # noqa: F401  (fixtures en el import de arriba)
    monkeypatch.setenv("COCINA_FALSA", "bpm-mitad")
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    c = cancion(p, cid)
    assert c["estado"] == "lista" and c["bpm"] == 172.0
    from vtshow.nucleo import canto
    assert canto.plan(p, cid)["balanceo"]["bpm"] == 172.0
    assert any("BPM corregido" in a for a in alarmas(p))
