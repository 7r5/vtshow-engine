"""El volumen de la voz: la capa de voz no toca el nivel que entrega el proveedor, y se puede medir lo mismo con lo mismo.

Un audio de una sola palabra sale con más RMS que una frase con respiros aunque sea la misma voz: por eso se
compara el «RMS de la voz» (sin pausas) y no el del archivo entero. Cada regla se rompe a propósito.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pytest

from vtshow.cli import main
from vtshow.voz import medida
from vtshow.voz.audio import FRECUENCIA, Audio
from vtshow.voz.medida import leer, medir
from vtshow.voz.proveedores import ElevenLabs
from vtshow.voz.servicio import ServicioVoz

from conftest import RAIZ
from dobles_voz import LLAVE, VOZ_ID, elevenlabs_falso, mp3_de, onda
from test_voz_mutaciones import detecta
from test_voz_receta import voz_de_pixela


def con_pausas(voz: Audio, antes_ms: int, despues_ms: int) -> Audio:
    hueco = lambda ms: np.zeros(round(ms * FRECUENCIA / 1000), dtype=np.int16)
    return Audio(np.concatenate([hueco(antes_ms), voz.muestras, hueco(despues_ms)]))


# ── la medida ─────────────────────────────────────────────────────

def test_una_onda_conocida_se_mide_con_sus_decibeles():
    t = np.arange(FRECUENCIA) / FRECUENCIA
    m = medir(Audio.desde_float((0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)))
    assert m.pico_dbfs == pytest.approx(-6.02, abs=0.05)
    assert m.rms_dbfs == pytest.approx(-9.03, abs=0.1) and m.voz_dbfs == pytest.approx(-9.03, abs=0.1)
    assert m.voz_pct == pytest.approx(100, abs=1) and m.recortadas_pct == 0


def verificar_el_rms_de_la_voz_no_depende_de_las_pausas():
    voz = onda(1500, nivel=0.2)
    solo, con_respiros = medir(voz), medir(con_pausas(voz, 2000, 3000))
    assert abs(solo.voz_dbfs - con_respiros.voz_dbfs) < 0.3, "la voz suena igual con o sin pausas alrededor"
    assert solo.rms_dbfs - con_respiros.rms_dbfs > 5, "el RMS del archivo entero sí baja con las pausas"
    assert con_respiros.voz_pct < 40


def test_el_rms_de_la_voz_no_depende_de_las_pausas():
    verificar_el_rms_de_la_voz_no_depende_de_las_pausas()


def test_el_silencio_y_lo_vacio_se_miden_sin_romperse():
    for audio in (Audio(np.zeros(5000, dtype=np.int16)), Audio(np.zeros(0, dtype=np.int16))):
        m = medir(audio)
        assert m.voz_pct == 0 and m.voz_dbfs == m.pico_dbfs == -120 and m.recortadas_pct == 0


def test_las_muestras_pegadas_al_tope_se_cuentan():
    x = np.full(1000, 12000, dtype=np.int16)
    x[:100] = 31000
    x[100:150] = -32768
    assert medir(Audio(x)).recortadas_pct == pytest.approx(15.0)


def test_el_ruido_de_fondo_no_cuenta_como_voz():
    voz = onda(1000, nivel=0.2).muestras
    ruido = (np.random.default_rng(1).normal(0, 4, 20000)).astype(np.int16)       # ≈ -78 dBFS
    m = medir(Audio(np.concatenate([ruido, voz, ruido])))
    assert m.voz_dbfs == pytest.approx(medir(Audio(voz)).voz_dbfs, abs=0.3)


def test_vtshow_voz_medir_dice_las_cifras_de_cada_archivo(tmp_path, capsys):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    a.write_bytes(onda(1500, nivel=0.2).a_wav())
    b.write_bytes(con_pausas(onda(1500, nivel=0.2), 2000, 2000).a_wav())
    assert main(["voz", "medir", str(a), str(b)]) == 0
    salida = capsys.readouterr().out
    assert "RMS de la voz" in salida and "RMS total" in salida and "compara el «RMS de la voz»" in salida
    cifra = lambda linea: float(linea.split("RMS de la voz ")[1].split(" dBFS")[0])
    lineas = [x for x in salida.splitlines() if x.startswith(str(tmp_path))]
    assert abs(cifra(lineas[0]) - cifra(lineas[1])) < 0.3


def test_vtshow_voz_medir_avisa_de_un_archivo_que_no_existe_o_no_es_audio(tmp_path, capsys):
    malo = tmp_path / "no-es-audio.wav"
    malo.write_bytes(b"esto no es un wav")
    assert main(["voz", "medir", str(tmp_path / "nada.wav"), str(malo)]) == 1
    assert capsys.readouterr().err.count("✗") == 2


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg no se lee un mp3")
def test_un_mp3_se_mide_por_ffmpeg(tmp_path):
    wav, mp3 = tmp_path / "x.wav", tmp_path / "x.mp3"
    wav.write_bytes(onda(1500, nivel=0.2).a_wav())
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-b:a", "128k", str(mp3)], check=True)
    assert medir(leer(mp3)).voz_dbfs == pytest.approx(medir(leer(wav)).voz_dbfs, abs=0.5)


# ── la voz limpia sale como la entrega ElevenLabs ─────────────────

def verificar_la_voz_limpia_sale_con_el_nivel_que_entrega_el_proveedor(carpeta):
    """«SIN pitch ni EQ encima. Nada de capas extra»: sin filtro, ni ganancia ni recorte ni nada."""
    for nivel in (0.05, 0.4):                      # una voz baja y una a todo volumen
        entregado = onda(1500, nivel=nivel, frecuencia=44_100)
        cliente, _ = elevenlabs_falso([mp3_de(entregado)])
        proveedor = ElevenLabs(LLAVE, VOZ_ID, "flash", "es-MX", cliente=cliente, ajustes=None)
        servicio = ServicioVoz(proveedor, Path(carpeta) / str(nivel), pronunciaciones=voz_de_pixela().pronunciaciones)
        dicho = servicio.audio("Hola, ya estamos en stream")
        # El MP3 es con pérdida: el nivel se compara en dB (como en `test_un_mp3_se_mide_por_ffmpeg`),
        # no muestra a muestra; lo que se cuida es que la capa de voz no agregue ganancia ni recorte.
        assert medir(dicho.audio).voz_dbfs == pytest.approx(medir(entregado).voz_dbfs, abs=1.0), f"nivel {nivel}: la voz limpia cambió"
        assert dicho.audio.pico == pytest.approx(entregado.pico, abs=entregado.pico * 0.08 + 200), f"nivel {nivel}: el pico cambió"
        assert np.array_equal(servicio.audio("Hola, ya estamos en stream").audio.muestras, dicho.audio.muestras), "de la caché también"


def test_la_voz_limpia_sale_con_el_nivel_que_entrega_el_proveedor():
    verificar_la_voz_limpia_sale_con_el_nivel_que_entrega_el_proveedor(tempfile.mkdtemp())


def test_lo_que_se_oye_con_el_filtro_sonidero_es_la_ganancia_aprobada_sobre_ese_nivel(tmp_path):
    """La voz sonidera es la limpia con tono grave, eco y ×1.9: unos +5.6 dB, nunca un nivel propio."""
    entregado = onda(2500, nivel=0.1, frecuencia=44_100)            # lejos del recorte para medir solo la ganancia
    cliente, _ = elevenlabs_falso([mp3_de(entregado)])
    servicio = ServicioVoz(ElevenLabs(LLAVE, VOZ_ID, "flash", "es-MX", cliente=cliente), tmp_path)
    limpia = medir(entregado)
    sonidera = medir(servicio.audio("Hola a todos", "grave_eco", {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9}).audio)
    assert sonidera.voz_dbfs - limpia.voz_dbfs == pytest.approx(20 * np.log10(1.9), abs=1.5)


# ── cada regla, rota a propósito ──────────────────────────────────

def _ventanas_con_todo(db):
    return np.ones(len(db), dtype=bool)


def _con_ganancia_oculta(mp):
    real = ServicioVoz._limpio

    def a_media_voz(self, k, hablado):
        audio, de_cache = real(self, k, hablado)
        return Audio((audio.muestras // 2).astype(np.int16), audio.frecuencia), de_cache
    mp.setattr(ServicioVoz, "_limpio", a_media_voz)


MUTACIONES = {
    "el RMS de la voz cuenta las pausas": (verificar_el_rms_de_la_voz_no_depende_de_las_pausas,
                                           lambda mp: mp.setattr(medida, "_ventanas_con_voz", _ventanas_con_todo)),
    "la voz limpia sale con otro nivel": (
        lambda: verificar_la_voz_limpia_sale_con_el_nivel_que_entrega_el_proveedor(tempfile.mkdtemp()),
        _con_ganancia_oculta),
}


@pytest.mark.parametrize("nombre", MUTACIONES)
def test_el_volumen_nota_que_se_le_rompa_una_regla(nombre):
    verificacion, parche = MUTACIONES[nombre]
    detecta(parche, verificacion)
