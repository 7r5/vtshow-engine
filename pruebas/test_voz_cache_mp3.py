"""La caché guarda el MP3 que entregó el proveedor (#128: el manager eligió MP3 el 22 dic).

Antes la caché guardaba todo como WAV decodificado a 44,1 kHz (~88 KB por segundo). Ahora un `limpio` que llegó como MP3
se guarda tal cual (~16 KB por segundo) y cada lectura lo decodifica con ffmpeg a las mismas muestras que se oyeron la
primera vez. Un `fx` (sale de un filtro, no es lo que mandó el proveedor) y la voz local siguen como WAV, y lo guardado
antes del cambio sigue sirviendo.
"""
import hashlib
import json

import numpy as np
import pytest

from vtshow.reloj import RelojFalso
from vtshow.voz import cache as cache_mod
from vtshow.voz import filtros
from vtshow.voz.audio import FRECUENCIA_ELEVENLABS, Audio, AudioInvalido, hay_ffmpeg
from vtshow.voz.cache import CacheVoz, clave
from vtshow.voz.servicio import ServicioVoz

from dobles_voz import VozDeTono, mp3_de, onda

pytestmark = pytest.mark.skipif(not hay_ffmpeg(), reason="sin ffmpeg no hay MP3 que guardar")


def un_mp3(ms: int = 2000, hz: float = 200.0) -> Audio:
    """Lo que `ElevenLabs.sintetizar` entrega: el MP3 de 44,1 kHz decodificado, con sus bytes originales a cuestas."""
    return Audio.desde_mp3(mp3_de(onda(ms, hz, frecuencia=FRECUENCIA_ELEVENLABS)))


class VozMp3(VozDeTono):
    """Como ElevenLabs: cada línea llega como MP3."""
    huella = "doble-mp3:1"

    def sintetizar(self, texto: str) -> Audio:
        self.textos.append(texto)
        return un_mp3(self.ms_por_letra * sum(c.isalnum() for c in texto), self.hz)


def _audios(carpeta, formato):
    return sorted(carpeta.rglob(f"*.{formato}"))


# ── el limpio de un proveedor MP3 se guarda como llegó ────────────

def verificar_el_limpio_se_guarda_como_el_mp3_que_llego(carpeta):
    c = CacheVoz(carpeta)
    a, k = un_mp3(), clave(texto="hola")
    assert a.mp3 is not None, "Audio.desde_mp3 se acuerda de los bytes que decodificó"
    ruta = c.guardar("limpio", k, a)
    assert ruta.suffix == ".mp3" and ruta.read_bytes() == a.mp3, "se guarda el MP3 tal cual llegó"
    assert not _audios(carpeta, "wav"), "y no el WAV decodificado"
    assert json.loads(ruta.with_suffix(".json").read_text())["formato"] == "mp3"
    assert ruta.stat().st_size * 4 < len(a.a_wav()), "pesa mucho menos que el WAV (unas 5 veces)"
    leido = c.leer("limpio", k)
    assert np.array_equal(leido.muestras, a.muestras), "suena exactamente lo mismo que la primera vez"
    assert leido.frecuencia == a.frecuencia and leido.mp3 == a.mp3
    e = c.estadisticas()
    assert e["audios"] == 1 and e["mp3"] == 1 and e["bytes"] == ruta.stat().st_size == c.bytes_totales()


def test_el_limpio_se_guarda_como_el_mp3_que_llego(tmp_path):
    verificar_el_limpio_se_guarda_como_el_mp3_que_llego(tmp_path)


def verificar_un_fx_y_lo_que_no_es_mp3_se_guardan_como_wav(carpeta):
    c = CacheVoz(carpeta)
    a = un_mp3()
    con_filtro = filtros.aplicar(a, "grave_eco")
    assert con_filtro.mp3 is None, "un audio calculado a partir del MP3 ya no es ese MP3"
    assert c.guardar("fx", clave(texto="a"), con_filtro).suffix == ".wav"
    assert c.guardar("fx", clave(texto="b"), a).suffix == ".wav", "un fx se guarda como WAV aunque traiga MP3"
    assert c.guardar("limpio", clave(texto="c"), onda(400)).suffix == ".wav", "la voz local nunca fue MP3"
    assert not _audios(carpeta, "mp3")
    assert np.array_equal(c.leer("fx", clave(texto="a")).muestras, con_filtro.muestras)


def test_un_fx_y_lo_que_no_es_mp3_se_guardan_como_wav(tmp_path):
    verificar_un_fx_y_lo_que_no_es_mp3_se_guardan_como_wav(tmp_path)


def test_el_servicio_guarda_el_limpio_en_mp3_y_el_fx_en_wav(tmp_path):
    voz = VozMp3(ms_por_letra=10)
    s = ServicioVoz(voz, tmp_path / "cache", reloj=RelojFalso())
    primero = s.audio("hola a todos")
    assert not primero.desde_cache and voz.textos == ["hola a todos"]
    segundo = s.audio("hola a todos")
    assert segundo.desde_cache and voz.textos == ["hola a todos"], "la segunda sale de la caché, sin pagar otra vez"
    assert np.array_equal(primero.audio.muestras, segundo.audio.muestras)
    assert len(_audios(tmp_path / "cache", "mp3")) == 1 and not _audios(tmp_path / "cache", "wav")
    s.audio("hola a todos", "grave_eco")
    assert len(_audios(tmp_path / "cache", "mp3")) == 1 and len(_audios(tmp_path / "cache", "wav")) == 1
    assert voz.textos == ["hola a todos"], "el filtro sale del limpio guardado, sin pedirle nada al proveedor"
    assert s.audio("hola a todos", "grave_eco").desde_cache
    assert s.estado()["cache"]["mp3"] == 1


# ── nunca se sirve un MP3 cortado ni alterado ─────────────────────

def verificar_un_mp3_danado_no_se_sirve(carpeta):
    c = CacheVoz(carpeta)
    a, k = un_mp3(), clave(texto="hola")
    ruta = c.guardar("limpio", k, a)
    entero = ruta.read_bytes()
    alterado = bytearray(entero)
    alterado[200] ^= 1
    for dano in (entero[:-500], entero[:-1], entero[:100], b"", bytes(alterado)):
        ruta.write_bytes(dano)
        assert c.leer("limpio", k) is None, "se descarta y se pide de nuevo"
        assert not ruta.exists() and not ruta.with_suffix(".json").exists(), "y no se queda ahí"
        c.guardar("limpio", k, a)
    assert c.corruptos == 5
    assert np.array_equal(c.leer("limpio", k).muestras, a.muestras)


def test_un_mp3_danado_no_se_sirve(tmp_path):
    verificar_un_mp3_danado_no_se_sirve(tmp_path)


def test_un_mp3_sin_su_json_es_una_escritura_a_medias_y_no_se_usa(tmp_path):
    c = CacheVoz(tmp_path)
    k = clave(texto="hola")
    ruta = c.guardar("limpio", k, un_mp3())
    ruta.with_suffix(".json").unlink()
    assert c.leer("limpio", k) is None and not ruta.exists()


# ── lo guardado antes del cambio sigue sirviendo ──────────────────

def verificar_lo_guardado_como_wav_antes_sigue_sirviendo(carpeta):
    c = CacheVoz(carpeta)
    a, k = onda(600), clave(texto="vieja")
    ruta = c.guardar("limpio", k, a)
    meta_ruta = ruta.with_suffix(".json")
    meta = json.loads(meta_ruta.read_text())
    del meta["formato"]                      # las entradas de antes no traían el formato
    meta_ruta.write_text(json.dumps(meta))
    leido = c.leer("limpio", k)
    assert leido is not None and np.array_equal(leido.muestras, a.muestras)
    assert c.corruptos == 0 and c.estadisticas()["mp3"] == 0


def test_lo_guardado_como_wav_antes_sigue_sirviendo(tmp_path):
    verificar_lo_guardado_como_wav_antes_sigue_sirviendo(tmp_path)


def test_un_mp3_nuevo_reemplaza_al_wav_viejo_de_la_misma_clave(tmp_path):
    c = CacheVoz(tmp_path)
    a, k = un_mp3(), clave(texto="hola")
    c.guardar("limpio", k, Audio(a.muestras, a.frecuencia))          # el mismo audio, guardado como WAV (de antes)
    assert len(_audios(tmp_path, "wav")) == 1
    c.bytes_totales()                                                # el peso ya está medido: ahora tiene que ir al día
    c.guardar("limpio", k, a)
    assert not _audios(tmp_path, "wav") and len(_audios(tmp_path, "mp3")) == 1, "queda uno solo, el que dice el .json"
    assert c.bytes_totales() == c.estadisticas()["bytes"] == _audios(tmp_path, "mp3")[0].stat().st_size
    assert c.ruta("limpio", k).suffix == ".mp3"
    # Y al revés: si la línea vuelve a guardarse sin MP3 (la voz local de respaldo), el MP3 viejo no se queda.
    c.guardar("limpio", k, Audio(a.muestras, a.frecuencia))
    assert not _audios(tmp_path, "mp3") and len(_audios(tmp_path, "wav")) == 1
    assert np.array_equal(c.leer("limpio", k).muestras, a.muestras)


# ── la poda y el peso cuentan los dos formatos ────────────────────

def verificar_la_poda_y_el_peso_cuentan_los_mp3(carpeta):
    c = CacheVoz(carpeta)
    for n in range(3):
        c.guardar("limpio", clave(texto=f"l{n}"), un_mp3(1000 + n))
    c.guardar("fx", clave(texto="x"), onda(1000))
    pesos = sum(a.stat().st_size for a in carpeta.rglob("*") if a.suffix in (".mp3", ".wav"))
    assert c.estadisticas()["audios"] == 4 and c.bytes_totales() == pesos, "el peso cuenta los MP3"
    borrados = c.podar(0)
    assert borrados == 4 and not _audios(carpeta, "mp3") and not _audios(carpeta, "wav"), "la poda también los quita"
    assert not list(carpeta.rglob("*.json")), "y no deja sus .json"
    assert c.bytes_totales() == 0


def test_la_poda_y_el_peso_cuentan_los_mp3(tmp_path):
    verificar_la_poda_y_el_peso_cuentan_los_mp3(tmp_path)


def test_la_poda_se_lleva_primero_los_fx_y_deja_los_mp3_que_cuestan_creditos(tmp_path):
    c = CacheVoz(tmp_path)
    limpios = [clave(texto=f"l{n}") for n in range(2)]
    for k in limpios:
        c.guardar("limpio", k, un_mp3())
    c.guardar("fx", clave(texto="x"), onda(2000))
    solo_los_mp3 = sum(c.ruta("limpio", k).stat().st_size for k in limpios)
    assert c.podar(solo_los_mp3) == 1
    assert all(c.leer("limpio", k) is not None for k in limpios) and c.leer("fx", clave(texto="x")) is None


# ── un fallo del decodificador no tira un audio que costó créditos ─

def test_sin_ffmpeg_un_mp3_guardado_no_se_borra(tmp_path, monkeypatch):
    c = CacheVoz(tmp_path)
    a, k = un_mp3(), clave(texto="hola")
    ruta = c.guardar("limpio", k, a)
    monkeypatch.setattr(cache_mod, "hay_ffmpeg", lambda: False)
    assert c.leer("limpio", k) is None, "sin ffmpeg no se puede decodificar: se pide de nuevo"
    assert ruta.is_file() and ruta.with_suffix(".json").is_file(), "pero el MP3 no estaba dañado: no se borra"
    assert c.corruptos == 0
    monkeypatch.undo()
    assert np.array_equal(c.leer("limpio", k).muestras, a.muestras)


def verificar_un_decodificador_que_falla_no_borra_el_mp3(carpeta, fallo):
    c = CacheVoz(carpeta)
    a, k = un_mp3(), clave(texto="hola")
    ruta = c.guardar("limpio", k, a)

    def no_decodifica(datos, frecuencia=FRECUENCIA_ELEVENLABS):
        raise AudioInvalido("ffmpeg no pudo decodificar")

    def otra_duracion(datos, frecuencia=FRECUENCIA_ELEVENLABS):
        return onda(300, frecuencia=frecuencia)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Audio, "desde_mp3", staticmethod(no_decodifica if fallo == "no_decodifica" else otra_duracion))
        assert c.leer("limpio", k) is None and c.corruptos == 1
        assert ruta.is_file() and ruta.with_suffix(".json").is_file(), "los bytes cuadran con su SHA-256: no se tiran"
        assert hashlib.sha256(ruta.read_bytes()).hexdigest() == json.loads(ruta.with_suffix(".json").read_text())["sha256"]
    assert np.array_equal(c.leer("limpio", k).muestras, a.muestras)


@pytest.mark.parametrize("fallo", ["no_decodifica", "otra_duracion"])
def test_un_decodificador_que_falla_no_borra_el_mp3(tmp_path, fallo):
    verificar_un_decodificador_que_falla_no_borra_el_mp3(tmp_path, fallo)


def test_voz_estado_dice_cuantos_audios_son_mp3():
    from vtshow.voz.cli import _describir_cache
    texto = _describir_cache({"audios": 3, "mp3": 2, "bytes": 3_000_000, "tope_bytes": 2_000_000_000})
    assert "3 audios (2 en MP3)" in texto, texto
