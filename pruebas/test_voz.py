"""La capa de voz: filtros, proveedores, caché y qué voz le toca al personaje. Sin red y sin keys reales."""
import hashlib
import json
import shutil
import socket
import threading
import time

import httpx
import numpy as np
import pytest
import yaml

from vtshow.errores import Rechazado, VozNoDisponible
from vtshow.personajes import cargar, validar
from vtshow.reloj import RelojFalso
from vtshow.voz import filtros
from vtshow.voz.audio import FRECUENCIA, Audio, AudioInvalido, silencio
from vtshow.voz.cache import CacheVoz, clave
from vtshow.voz.proveedores import ElevenLabs, EspeakLocal, Murmullo, crear_local
from vtshow.voz.servicio import ServicioVoz, crear_servicio, elegir_sintetizador

from conftest import RAIZ, poner_secretos
from dobles_voz import LLAVE, VOZ_ID, VozDeTono, elevenlabs_falso, frecuencia_dominante, mp3_de, onda

SONIDERA = {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9}


# ── audio ─────────────────────────────────────────────────────────

def test_un_wav_va_y_viene_igual():
    a = onda(500)
    b = Audio.desde_wav(a.a_wav())
    assert np.array_equal(a.muestras, b.muestras) and b.frecuencia == a.frecuencia and b.duracion_ms == 500


def test_un_wav_cortado_es_un_error_y_no_un_audio_mas_corto():
    wav = onda(500).a_wav()
    with pytest.raises(AudioInvalido, match="cortado"):
        Audio.desde_wav(wav[:-1000])
    with pytest.raises(AudioInvalido):
        Audio.desde_pcm(b"\x00\x01\x02")


def test_un_wav_de_tuberia_sin_largo_se_lee_completo():
    wav = bytearray(onda(300).a_wav())
    wav[40:44] = b"\xff\xff\xff\xff"           # espeak-ng a una tubería no sabe cuánto va a durar
    assert Audio.desde_wav(bytes(wav)).duracion_ms == 300


def test_solo_se_aceptan_wav_mono_de_16_bits():
    wav = bytearray(onda(100).a_wav())
    wav[22:24] = (2).to_bytes(2, "little")      # estéreo
    with pytest.raises(AudioInvalido, match="mono"):
        Audio.desde_wav(bytes(wav))


# ── filtros ───────────────────────────────────────────────────────

def verificar_tono_grave_a_velocidad_normal():
    x = onda(3000, hz=200)
    y = filtros.aplicar(x, "grave_eco", {"tono": 0.40})
    assert y.duracion_ms == x.duracion_ms, "a velocidad normal: dura lo mismo"
    assert abs(frecuencia_dominante(y) - 80.0) < 1.5, "el tono baja al 40 %"
    assert abs(np.sqrt(np.mean(y.a_float() ** 2)) / np.sqrt(np.mean(x.a_float() ** 2)) - 1) < 0.1, "y no pierde volumen"


def verificar_eco_con_su_cola():
    impulso = np.zeros(FRECUENCIA, np.float32)
    impulso[100] = 0.5
    y = filtros.aplicar(Audio.desde_float(impulso), "grave_eco", {"eco": [0.08, 0.03]})
    d1, d2 = 100 + round(0.25 * FRECUENCIA), 100 + round(0.5 * FRECUENCIA)
    assert len(y.muestras) == FRECUENCIA + round(0.5 * FRECUENCIA), "la cola del eco no se corta"
    pico = lambda i: y.muestras[i] / 32768
    assert abs(pico(100) - 0.5) < 1e-3 and abs(pico(d1) - 0.04) < 1e-3 and abs(pico(d2) - 0.015) < 1e-3


def verificar_ganancia_recortada():
    fuerte = Audio.desde_float(np.full(2000, 0.9, np.float32))
    y = filtros.aplicar(fuerte, "grave_eco", {"ganancia": 1.9})
    assert y.pico == 31_000, "se recorta a ±31000 y no da la vuelta"
    assert (y.muestras > 0).all(), "un recorte que da la vuelta cambia el signo"


def verificar_orden_tono_eco_ganancia():
    impulso = np.zeros(FRECUENCIA, np.float32)
    impulso[100] = 0.9
    y = filtros.aplicar(Audio.desde_float(impulso), "grave_eco", SONIDERA | {"tono": 1.0})
    d1 = 100 + round(0.25 * FRECUENCIA)
    assert abs(y.muestras[100] - 31_000) <= 1, "la voz sale recortada"
    assert abs(y.muestras[d1] / 32768 - 0.9 * 0.08 * 1.9) < 1e-3, "la ganancia se aplica después del eco"


VERIFICACIONES_DE_FILTRO = [verificar_tono_grave_a_velocidad_normal, verificar_eco_con_su_cola,
                            verificar_ganancia_recortada, verificar_orden_tono_eco_ganancia]


@pytest.mark.parametrize("verificar", VERIFICACIONES_DE_FILTRO, ids=lambda f: f.__name__)
def test_el_filtro_grave_eco(verificar):
    verificar()


def test_la_voz_sonidera_aprobada_viene_de_la_biblia_y_se_aplica_tal_cual():
    paquete = cargar(RAIZ / "personajes" / "pixela")
    f = paquete.biblia.filtro_de("sonidera")
    assert f.filtro == "grave_eco" and f.parametros == SONIDERA, "tono 0.40, eco 0.08/0.03, ganancia 1.9"
    completos = filtros.revisar(f.filtro, f.parametros)
    assert completos["tono"] == 0.40 and completos["eco"] == [0.08, 0.03] and completos["ganancia"] == 1.9
    x = onda(2000)
    y = filtros.aplicar(x, f.filtro, f.parametros)
    assert abs(frecuencia_dominante(y) - 80.0) < 1.5 and y.duracion_ms == 2000 + 500 and y.pico <= 31_000


def test_la_sorpresa_sube_el_tono_y_acelera():
    x = onda(2000)
    y = filtros.aplicar(x, "aguda", {})
    assert abs(frecuencia_dominante(y) / 200 - 1.16) < 0.02 and y.duracion_ms < x.duracion_ms


def test_el_robotico_cambia_la_voz_pero_no_su_duracion():
    x = onda(1000)
    y = filtros.aplicar(x, "robotico", {})
    assert y.duracion_ms == x.duracion_ms and not np.array_equal(x.muestras, y.muestras)


@pytest.mark.parametrize("filtro, parametros", [
    ("inexistente", {}),
    ("grave_eco", {"tonos": 0.4}),                      # un nombre mal escrito dejaría la voz sin su filtro
    ("grave_eco", {"tono": 0.1}),
    ("grave_eco", {"tono": "grave"}),
    ("grave_eco", {"ganancia": 9}),
    ("grave_eco", {"eco": [0.5] * 5}),
    ("grave_eco", {"eco": [1.5]}),
    ("grave_eco", {"eco": [0.1, 0.1], "eco_retardos_ms": [100]}),
    ("aguda", {"eco": [0.1]}),
    ("robotico", {"mezcla": 2}),
])
def test_un_filtro_mal_pedido_es_un_error_y_no_algo_que_se_ignora(filtro, parametros):
    with pytest.raises(Rechazado) as e:
        filtros.revisar(filtro, parametros)
    assert e.value.codigo == "voz_filtro_invalido"


def test_validar_detecta_un_filtro_de_voz_que_no_existe_o_mal_escrito(personajes_dir):
    ruta = personajes_dir / "pixela" / "biblia" / "emociones.yaml"
    original = ruta.read_text(encoding="utf-8")
    assert validar(personajes_dir / "pixela") == []
    for roto in (original.replace("filtro: grave_eco", "filtro: grave_con_eco"),
                 original.replace("tono: 0.40", "tonos: 0.40")):
        ruta.write_text(roto, encoding="utf-8")
        assert any("filtro de voz de «sonidera»" in x for x in validar(personajes_dir / "pixela")), roto


def test_pronunciaciones_y_proveedor_del_paquete_se_validan(personajes_dir):
    ruta = personajes_dir / "pixela" / "personaje.yaml"
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    datos["voz"]["proveedor"] = "elevenlabz"
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    assert any("proveedor" in x for x in validar(personajes_dir / "pixela"))


# ── ElevenLabs ────────────────────────────────────────────────────

def eleven(cliente, reloj=None, **kw):
    return ElevenLabs(LLAVE, VOZ_ID, "flash", "es-MX", cliente=cliente, reloj=reloj or RelojFalso(), **kw)


def verificar_se_pide_el_formato_aprobado():
    """La verificación que cuida la decisión del #22: también la usa la mutación."""
    cliente, recibidas = elevenlabs_falso()
    audio = eleven(cliente).sintetizar("Hola, qué tal")
    assert recibidas[0].url.params["output_format"] == "mp3_44100_128"
    assert audio.frecuencia == 44_100, "el MP3 se decodifica a PCM de 44.1 kHz, no se remuestrea a la baja"


def test_elevenlabs_pide_la_voz_como_la_documenta_su_api():
    cliente, recibidas = elevenlabs_falso()
    audio = eleven(cliente).sintetizar("Hola, qué tal")
    r = recibidas[0]
    assert r.method == "POST" and r.url.path == f"/v1/text-to-speech/{VOZ_ID}" and r.url.host == "api.elevenlabs.io"
    assert r.url.params["output_format"] == "mp3_44100_128"
    assert r.headers["xi-api-key"] == LLAVE
    assert json.loads(r.content) == {"text": "Hola, qué tal", "model_id": "eleven_flash_v2_5", "language_code": "es"}
    # El MP3 trae el relleno del codificador (~25 ms al inicio y ~20 ms al final, ~45 ms en total): la duración se acerca, no es exacta.
    assert audio.frecuencia == 44_100 and 65 * 10 - 30 <= audio.duracion_ms <= 65 * 10 + 60


def test_desde_mp3_envuelve_los_fallos_de_ffmpeg_en_audio_invalido(monkeypatch):
    """Review del #92 (punto 3): un OSError o un SubprocessError de ffmpeg no salen crudos."""
    import subprocess as sp
    from vtshow.voz import audio as modulo_audio
    monkeypatch.setattr(modulo_audio.shutil, "which", lambda nombre: "/usr/bin/ffmpeg")
    for fallo in (OSError("no existe"), sp.TimeoutExpired(cmd="ffmpeg", timeout=30)):
        def explota(*a, _f=fallo, **k):
            raise _f
        monkeypatch.setattr(modulo_audio.subprocess, "run", explota)
        with pytest.raises(AudioInvalido):
            Audio.desde_mp3(b"mp3 de mentiras")


def test_sin_ffmpeg_elevenlabs_falla_sin_pedir_ni_reintentar(monkeypatch):
    """Review del #92 (punto 2): sin ffmpeg no se paga ninguna petición y el error lo dice."""
    from vtshow.voz import proveedores as modulo_proveedores
    monkeypatch.setattr(modulo_proveedores, "hay_ffmpeg", lambda: False)
    cliente, recibidas = elevenlabs_falso()
    with pytest.raises(VozNoDisponible) as e:
        eleven(cliente).sintetizar("Hola mundo")
    assert e.value.codigo == "voz_sin_ffmpeg" and "falta ffmpeg" in e.value.detalle and len(recibidas) == 0


def test_sin_ffmpeg_no_se_elige_elevenlabs_aunque_haya_key(config, datos, monkeypatch):
    """Review del #92 (punto 2): la elección también lo revisa, antes de gastar."""
    from vtshow.voz import servicio as modulo_servicio
    monkeypatch.setattr(modulo_servicio, "hay_ffmpeg", lambda: False)
    s, motivo = elegir(config, datos, {"elevenlabs_voz_id": VOZ_ID}, {"ELEVENLABS_API_KEY": LLAVE})
    assert s.de_pruebas and s.nombre == "local" and "falta ffmpeg" in motivo


def test_el_modelo_multilingual_no_manda_idioma():
    cliente, recibidas = elevenlabs_falso()
    ElevenLabs(LLAVE, VOZ_ID, "multilingual", "es-MX", cliente=cliente).sintetizar("Hola")
    assert json.loads(recibidas[0].content) == {"text": "Hola", "model_id": "eleven_multilingual_v2"}


def test_una_key_rechazada_no_se_reintenta_ni_se_filtra():
    cliente, recibidas = elevenlabs_falso([401])
    with pytest.raises(VozNoDisponible) as e:
        eleven(cliente).sintetizar("Hola")
    assert e.value.codigo == "voz_key_rechazada" and len(recibidas) == 1
    assert LLAVE not in str(e.value) and VOZ_ID not in str(e.value)


def test_un_tropiezo_del_proveedor_se_reintenta_con_espera():
    reloj = RelojFalso()
    cliente, recibidas = elevenlabs_falso([429, 503])
    audio = eleven(cliente, reloj).sintetizar("Hola mundo")
    assert len(recibidas) == 3 and 65 * 9 - 30 <= audio.duracion_ms <= 65 * 9 + 60
    assert reloj.ahora() - RelojFalso().ahora() == 500 + 1500, "espera 0.5 s y luego 1.5 s"


def test_un_proveedor_caido_falla_la_linea_y_no_inventa_audio():
    cliente, recibidas = elevenlabs_falso([500, 500, 500])
    with pytest.raises(VozNoDisponible) as e:
        eleven(cliente).sintetizar("Hola mundo")
    assert e.value.codigo == "voz_proveedor_caido" and len(recibidas) == 3


def test_la_red_caida_tambien_se_reintenta():
    cliente, recibidas = elevenlabs_falso([httpx.ConnectError("sin red"), httpx.ReadTimeout("lento")])
    assert eleven(cliente).sintetizar("Hola").duracion_ms > 0 and len(recibidas) == 3


def _mp3_completo() -> bytes:
    return mp3_de(onda(65 * 20, frecuencia=44_100))


CORTADOS = {
    "a_la_mitad": lambda: _mp3_completo()[: len(_mp3_completo()) // 3],
    "con_la_cola_cortada": lambda: _mp3_completo()[: int(len(_mp3_completo()) * 0.35)],
    "en_silencio": lambda: mp3_de(silencio(65 * 20, 44_100)),
    "vacio": lambda: b"",
}


def verificar_un_audio_cortado_o_mudo_no_se_acepta(como):
    cliente, recibidas = elevenlabs_falso([CORTADOS[como](), CORTADOS[como](), CORTADOS[como]()])
    with pytest.raises(VozNoDisponible):
        eleven(cliente).sintetizar("a" * 20)
    assert len(recibidas) == 3


@pytest.mark.parametrize("como", CORTADOS)
def test_un_audio_cortado_o_mudo_no_se_acepta_nunca(como):
    """«Ninguna frase se corta»: si llega a medias, se pide otra vez; si sigue así, la línea falla."""
    verificar_un_audio_cortado_o_mudo_no_se_acepta(como)


def test_un_audio_cortado_una_vez_se_recupera_con_el_reintento():
    cliente, recibidas = elevenlabs_falso([CORTADOS["a_la_mitad"]()])
    audio = eleven(cliente).sintetizar("a" * 20)
    assert 65 * 20 - 30 <= audio.duracion_ms <= 65 * 20 + 60 and len(recibidas) == 2


def test_la_key_no_sale_en_el_repr_ni_en_los_errores():
    cliente, _ = elevenlabs_falso([500, 500, 500])
    proveedor = eleven(cliente)
    assert LLAVE not in repr(proveedor) and VOZ_ID not in repr(proveedor) and VOZ_ID not in proveedor.huella
    with pytest.raises(VozNoDisponible) as e:
        proveedor.sintetizar("Hola mundo")
    assert LLAVE not in repr(e.value) and VOZ_ID not in repr(e.value)


def test_la_huella_cambia_con_la_voz_el_modelo_y_el_idioma():
    huellas = {ElevenLabs("k", "voz-a", "flash").huella, ElevenLabs("k", "voz-b", "flash").huella,
               ElevenLabs("k", "voz-a", "multilingual").huella, ElevenLabs("k", "voz-a", "flash", "en-US").huella}
    assert len(huellas) == 4 and ElevenLabs("otra-key", "voz-a", "flash").huella == ElevenLabs("k", "voz-a", "flash").huella


# ── la voz local de pruebas ───────────────────────────────────────

def test_el_murmullo_suena_sin_instalar_nada_y_siempre_igual():
    a, b = Murmullo().sintetizar("Hola, ¿cómo estás?"), Murmullo().sintetizar("Hola, ¿cómo estás?")
    assert np.array_equal(a.muestras, b.muestras) and a.pico > 3000 and 500 < a.duracion_ms < 3000
    assert Murmullo().sintetizar("una frase bastante más larga que la otra").duracion_ms > a.duracion_ms


def test_el_murmullo_no_dice_lo_que_no_tiene_letras():
    with pytest.raises(Rechazado):
        Murmullo().sintetizar("¡¡...!!")


@pytest.mark.skipif(not shutil.which("espeak-ng"), reason="espeak-ng no está instalado")
def test_espeak_dice_la_frase_completa():
    audio = crear_local("es-MX", "espeak").sintetizar("Hola, soy una voz de pruebas. Gracias por la sub, Pedrito.")
    assert isinstance(crear_local("es-MX", "espeak"), EspeakLocal) and audio.frecuencia == FRECUENCIA
    assert 3000 < audio.duracion_ms < 9000 and audio.pico > 1000


def test_la_voz_local_se_elige_sola_y_se_puede_forzar():
    assert isinstance(crear_local("es-MX", "murmullo"), Murmullo)
    assert crear_local("es-MX").de_pruebas and crear_local("es-MX", "murmullo").nombre == "local"
    with pytest.raises(ValueError):
        crear_local("es-MX", "otra")


def test_si_espeak_falla_la_linea_falla(tmp_path):
    falso = tmp_path / "espeak-roto"
    falso.write_text("#!/bin/sh\nexit 3\n")
    falso.chmod(0o755)
    with pytest.raises(VozNoDisponible) as e:
        EspeakLocal(str(falso)).sintetizar("hola")
    assert e.value.codigo == "voz_local_fallo"


# ── caché ─────────────────────────────────────────────────────────

def test_la_cache_guarda_y_devuelve_el_mismo_audio(tmp_path):
    c = CacheVoz(tmp_path)
    a = onda(400)
    k = clave(texto="hola")
    assert c.leer("limpio", k) is None
    c.guardar("limpio", k, a, proveedor="x")
    b = c.leer("limpio", k)
    assert np.array_equal(a.muestras, b.muestras)
    assert c.leer("fx", k) is None, "cada tipo tiene su lugar"


def verificar_la_cache_no_sirve_audios_danados(carpeta):
    c = CacheVoz(carpeta)
    a, k = onda(400), clave(texto="hola")
    ruta = c.guardar("limpio", k, a)
    entero = ruta.read_bytes()
    alterado = bytearray(entero)
    alterado[100] ^= 1
    for dano in (entero[:-500], entero[:-1], entero[:44], b"", bytes(alterado)):
        ruta.write_bytes(dano)
        assert c.leer("limpio", k) is None, "se descarta y se pide de nuevo"
        assert not ruta.exists() and not ruta.with_suffix(".json").exists(), "y no se queda ahí"
        c.guardar("limpio", k, a)
    assert c.corruptos == 5
    assert np.array_equal(c.leer("limpio", k).muestras, a.muestras)


def test_la_cache_nunca_sirve_un_audio_cortado_ni_alterado(tmp_path):
    verificar_la_cache_no_sirve_audios_danados(tmp_path)


def test_un_wav_sin_su_json_es_una_escritura_a_medias_y_no_se_usa(tmp_path):
    c = CacheVoz(tmp_path)
    k = clave(texto="hola")
    ruta = c.guardar("limpio", k, onda(400))
    ruta.with_suffix(".json").unlink()
    assert c.leer("limpio", k) is None and not ruta.exists()


def test_si_se_cae_a_media_escritura_no_queda_nada_visible(tmp_path, monkeypatch):
    import os
    c = CacheVoz(tmp_path)
    k = clave(texto="hola")
    reales = os.replace
    llamadas = []

    def cae_en_el_segundo(origen, destino):
        llamadas.append(destino)
        if len(llamadas) == 2:              # el wav ya quedó, el .json no
            raise OSError("se fue la luz")
        return reales(origen, destino)

    monkeypatch.setattr(os, "replace", cae_en_el_segundo)
    with pytest.raises(OSError):
        c.guardar("limpio", k, onda(400))
    monkeypatch.undo()
    assert c.leer("limpio", k) is None
    assert not [f for f in tmp_path.rglob("*") if f.is_file()], "ni archivos temporales"


def test_la_cache_no_guarda_lo_que_se_dijo(tmp_path):
    s = ServicioVoz(VozDeTono(), tmp_path)
    s.audio("Gracias por la sub, Pedrito Ramírez", "grave_eco", SONIDERA)
    for archivo in tmp_path.rglob("*.json"):
        assert "Pedrito" not in archivo.read_text(encoding="utf-8")


def test_podar_borra_primero_lo_que_se_rehace_gratis(tmp_path):
    c = CacheVoz(tmp_path)
    c.guardar("limpio", clave(n=1), onda(2000))
    c.guardar("fx", clave(n=2), onda(2000))
    c.guardar("limpio", clave(n=3), onda(2000))
    tamano = c.ruta("limpio", clave(n=1)).stat().st_size
    assert c.podar(3 * tamano) == 0
    assert c.podar(2 * tamano + 10) == 1
    assert c.leer("fx", clave(n=2)) is None and c.leer("limpio", clave(n=1)) is not None
    assert c.leer("limpio", clave(n=3)) is not None


# ── el servicio ───────────────────────────────────────────────────

@pytest.fixture
def voz(tmp_path):
    return VozDeTono()


@pytest.fixture
def servicio(tmp_path, voz):
    return ServicioVoz(voz, tmp_path / "cache")


def test_lo_que_ya_se_dijo_no_se_vuelve_a_pagar(servicio, voz):
    a = servicio.audio("Hola a todos")
    b = servicio.audio("Hola a todos")
    assert voz.textos == ["Hola a todos"] and not a.desde_cache and b.desde_cache
    assert np.array_equal(a.audio.muestras, b.audio.muestras) and a.clave == b.clave


def test_la_cache_sobrevive_a_un_reinicio(tmp_path, voz):
    ServicioVoz(voz, tmp_path).audio("Hola a todos", "grave_eco", SONIDERA)
    otro = ServicioVoz(VozDeTono(), tmp_path)
    assert otro.audio("Hola a todos", "grave_eco", SONIDERA).desde_cache and otro.llamadas_al_proveedor == 0


def test_cambiar_el_filtro_no_cuesta_creditos(servicio, voz):
    servicio.audio("Hola a todos")
    grave = servicio.audio("Hola a todos", "grave_eco", SONIDERA)
    otro = servicio.audio("Hola a todos", "grave_eco", SONIDERA | {"tono": 0.5})
    assert len(voz.textos) == 1, "la voz limpia se sintetizó una sola vez"
    assert grave.clave != otro.clave and grave.audio.duracion_ms == otro.audio.duracion_ms
    assert servicio.audio("Hola a todos", "grave_eco", SONIDERA).desde_cache


def test_el_filtro_se_aplica_con_los_parametros_aprobados(servicio):
    limpia = servicio.audio("Hola a todos los que nos ven")
    sonidera = servicio.audio("Hola a todos los que nos ven", "grave_eco", SONIDERA)
    assert abs(frecuencia_dominante(limpia.audio) - 200) < 2 and abs(frecuencia_dominante(sonidera.audio, 300, 1200) - 80) < 2
    assert sonidera.audio.duracion_ms == limpia.audio.duracion_ms + 500, "con la cola del eco"
    assert sonidera.audio.pico <= 31_000 and sonidera.filtro == "grave_eco"


def test_los_espacios_no_cambian_lo_que_se_paga(servicio, voz):
    servicio.audio("Hola  a   todos\n")
    servicio.audio(" Hola a todos ")
    assert voz.textos == ["Hola a todos"]


def test_las_pronunciaciones_se_aplican_antes_de_sintetizar(tmp_path, voz):
    s = ServicioVoz(voz, tmp_path, pronunciaciones={"7r5": "siete erre cinco"})
    s.audio("Gracias, 7r5, y a Juanito7R518 también")
    assert voz.textos == ["Gracias, siete erre cinco, y a Juanito7R518 también"], "solo la palabra entera"


@pytest.mark.parametrize("texto", ["", "   ", "¡¡...!!", "🎵"])
def test_no_se_sintetiza_lo_que_no_tiene_letras(servicio, voz, texto):
    with pytest.raises(Rechazado) as e:
        servicio.audio(texto)
    assert e.value.codigo == "voz_texto_invalido" and voz.textos == []


def test_un_texto_demasiado_largo_se_rechaza(servicio):
    with pytest.raises(Rechazado):
        servicio.audio("a" * 2001)


def test_un_filtro_malo_se_rechaza_antes_de_gastar(servicio, voz):
    with pytest.raises(Rechazado):
        servicio.audio("Hola", "grave_eco", {"tonos": 0.4})
    assert voz.textos == []


def test_dos_peticiones_a_la_vez_de_lo_mismo_pagan_una_sola_vez(tmp_path):
    voz = VozDeTono()
    s = ServicioVoz(voz, tmp_path)
    resultados = []
    hilos = [threading.Thread(target=lambda: resultados.append(s.audio("Hola a todos", "grave_eco", SONIDERA)))
             for _ in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(resultados) == 8 and len(voz.textos) == 1
    assert len({r.clave for r in resultados}) == 1


def test_un_fallo_del_proveedor_no_deja_nada_en_la_cache(tmp_path):
    voz = VozDeTono(fallas=1)
    s = ServicioVoz(voz, tmp_path)
    with pytest.raises(VozNoDisponible):
        s.audio("Hola a todos")
    assert not list(tmp_path.rglob("*.wav"))
    assert s.audio("Hola a todos").audio.duracion_ms > 0, "y la siguiente vez se intenta de nuevo"


def test_precalentar_deja_listo_lo_que_se_va_a_decir(servicio, voz):
    assert servicio.precalentar([("Hola a todos", None, None), ("Hola a todos", "grave_eco", SONIDERA)]) == 1
    n = len(voz.textos)
    assert servicio.audio("Hola a todos", "grave_eco", SONIDERA).desde_cache and len(voz.textos) == n


def test_el_estado_dice_si_suena_la_voz_de_pruebas(tmp_path):
    s = ServicioVoz(VozDeTono(nombre="local", de_pruebas=True), tmp_path, motivo="prueba")
    s.audio("Hola a todos")
    e = s.estado()
    assert e["proveedor"] == "local" and e["de_pruebas"] is True and e["llamadas_al_proveedor"] == 1
    assert e["cache"]["audios"] == 1


# ── qué voz le toca al personaje ──────────────────────────────────

@pytest.fixture
def config():
    return cargar(RAIZ / "personajes" / "pixela").personaje.voz


def elegir(config, datos, secretos=None, entorno=None):
    return elegir_sintetizador(config, secretos or {}, datos, "es-MX", entorno or {})


def test_sin_key_suena_la_voz_local_de_pruebas(config, datos):
    s, motivo = elegir(config, datos)
    assert s.de_pruebas and s.nombre == "local"
    assert "key de ElevenLabs" in motivo and "elevenlabs_voz_id" in motivo


def test_con_key_y_voz_suena_elevenlabs(config, datos):
    s, motivo = elegir(config, datos, {"elevenlabs_voz_id": VOZ_ID}, {"ELEVENLABS_API_KEY": LLAVE})
    assert isinstance(s, ElevenLabs) and not s.de_pruebas and motivo == "ElevenLabs"
    assert s.modelo_id == "eleven_flash_v2_5"


def test_la_key_puede_estar_en_el_archivo_de_secretos_del_nas(config, datos):
    (datos / "secretos").mkdir(parents=True)
    (datos / "secretos" / "elevenlabs.yaml").write_text(f"api_key: {LLAVE}\n")
    s, _ = elegir(config, datos, {"elevenlabs_voz_id": VOZ_ID})
    assert isinstance(s, ElevenLabs)


def test_con_key_pero_sin_voz_suena_la_local_y_lo_dice(config, datos):
    s, motivo = elegir(config, datos, {}, {"ELEVENLABS_API_KEY": LLAVE})
    assert s.de_pruebas and "elevenlabs_voz_id" in motivo and "key de ElevenLabs" not in motivo


def test_vtshow_voz_local_no_gasta_creditos_aunque_haya_key(config, datos):
    s, motivo = elegir(config, datos, {"elevenlabs_voz_id": VOZ_ID}, {"ELEVENLABS_API_KEY": LLAVE, "VTSHOW_VOZ": "local"})
    assert s.de_pruebas and "VTSHOW_VOZ" in motivo


def test_el_motivo_nunca_trae_la_key_ni_el_id(config, datos):
    for entorno in ({}, {"ELEVENLABS_API_KEY": LLAVE}, {"ELEVENLABS_API_KEY": LLAVE, "VTSHOW_VOZ": "local"}):
        _, motivo = elegir(config, datos, {"elevenlabs_voz_id": VOZ_ID} if "VTSHOW_VOZ" in entorno else {}, entorno)
        assert LLAVE not in motivo and VOZ_ID not in motivo


def test_sin_key_nada_sale_a_la_red(config, datos, tmp_path, monkeypatch):
    def prohibido(*a, **k):
        raise AssertionError("la voz de pruebas intentó abrir la red")
    monkeypatch.setattr(socket.socket, "connect", prohibido)
    monkeypatch.setattr(socket, "create_connection", prohibido)
    s = crear_servicio(config, {}, datos, "es-MX", "pixela", entorno={"VTSHOW_VOZ_LOCAL": "murmullo"})
    assert s.audio("Hola a todos").audio.duracion_ms > 0 and s.de_pruebas


def test_crear_servicio_pone_la_cache_en_datos_voz_del_personaje(config, datos):
    s = crear_servicio(config, {}, datos, "es-MX", "pixela", entorno={"VTSHOW_VOZ_LOCAL": "murmullo"})
    s.audio("Hola a todos")
    assert list((datos / "voz" / "pixela").rglob("*.wav"))


def test_el_repo_no_trae_la_key_ni_el_id_de_la_voz():
    """Los secretos viven en datos/secretos/ (fuera del repo); validar ya lo cuida en los paquetes."""
    paquete = (RAIZ / "personajes" / "pixela" / "personaje.yaml").read_text(encoding="utf-8")
    assert "sk_" not in paquete and "api_key" not in paquete
    assert yaml.safe_load(paquete)["voz"]["secreto_voz_id"] == "elevenlabs_voz_id"


# ── el respaldo cuando el proveedor cae (#23) ─────────────────────

def _respaldo_local() -> VozDeTono:
    respaldo = VozDeTono(nombre="local", de_pruebas=True, hz=120.0)
    respaldo.huella = "doble-local:1"          # la local de verdad tiene su propia huella, distinta de la del proveedor
    return respaldo


def verificar_si_el_proveedor_cae_la_linea_suena_con_el_respaldo(tmp_path):
    """La verificación que cuida la regla del #23: también la usa la mutación."""
    caido = VozDeTono(fallas=99)
    s = ServicioVoz(caido, tmp_path / "cache", respaldo=_respaldo_local())
    dicho = s.audio("Hola a todos los que nos ven")
    assert dicho.de_respaldo and dicho.proveedor == "local" and dicho.de_pruebas
    assert dicho.audio.duracion_ms > 0 and dicho.audio.pico > 0, "la línea suena entera, no muda ni cortada"
    assert s.caidas_del_proveedor == 1 and s.lineas_con_respaldo == 1


def test_si_el_proveedor_cae_la_linea_suena_con_el_respaldo(tmp_path):
    verificar_si_el_proveedor_cae_la_linea_suena_con_el_respaldo(tmp_path)


def test_el_respaldo_tambien_cubre_las_lineas_con_filtro(tmp_path):
    s = ServicioVoz(VozDeTono(fallas=99), tmp_path / "cache", respaldo=_respaldo_local())
    dicho = s.audio("Hola a todos los que nos ven", "grave_eco", SONIDERA)
    assert dicho.de_respaldo and dicho.filtro == "grave_eco" and dicho.audio.duracion_ms > 0


def test_el_audio_de_respaldo_no_se_guarda_como_si_fuera_del_proveedor(tmp_path):
    vuelve = VozDeTono(fallas=1)                       # cae una vez y después responde
    s = ServicioVoz(vuelve, tmp_path / "cache", respaldo=_respaldo_local())
    primera = s.audio("La misma línea de siempre")
    assert primera.de_respaldo
    segunda = s.audio("La misma línea de siempre")
    assert not segunda.de_respaldo and not segunda.desde_cache and segunda.proveedor == "elevenlabs"
    assert s.audio("La misma línea de siempre").desde_cache, "ya con el proveedor, sí entra en su caché"


def test_una_segunda_linea_en_la_caida_reusa_el_respaldo_sin_resintetizar(tmp_path):
    respaldo = _respaldo_local()
    s = ServicioVoz(VozDeTono(fallas=99), tmp_path / "cache", respaldo=respaldo)
    s.audio("Hola a todos")
    otra = s.audio("Hola a todos")
    assert otra.de_respaldo and otra.desde_cache and respaldo.textos == ["Hola a todos"]


def test_sin_respaldo_la_linea_falla_como_siempre(tmp_path):
    s = ServicioVoz(VozDeTono(fallas=99), tmp_path / "cache")
    with pytest.raises(VozNoDisponible):
        s.audio("Hola a todos")


def test_si_tambien_cae_la_local_la_linea_falla(tmp_path):
    s = ServicioVoz(VozDeTono(fallas=99), tmp_path / "cache",
                    respaldo=VozDeTono(fallas=99, nombre="local", de_pruebas=True))
    with pytest.raises(VozNoDisponible):
        s.audio("Hola a todos")


def test_el_estado_dice_las_caidas_y_el_respaldo(tmp_path):
    s = ServicioVoz(VozDeTono(fallas=99), tmp_path / "cache", respaldo=_respaldo_local())
    assert s.estado()["respaldo"] == "local" and s.estado()["caidas_del_proveedor"] == 0
    s.audio("Hola a todos")
    estado = s.estado()
    assert estado["caidas_del_proveedor"] == 1 and estado["lineas_con_respaldo"] == 1


class ProveedorQueSeCuelga(VozDeTono):
    """Falla tardando lo que tarda un ciclo de reintentos colgado: al fallar, avanza el reloj falso."""

    def __init__(self, reloj, **kw):
        super().__init__(**kw)
        self.reloj_falso = reloj

    def sintetizar(self, texto):
        if self.fallas:
            self.reloj_falso.avanzar(30_000)
        return super().sintetizar(texto)


def test_tras_una_caida_lenta_las_lineas_no_repagan_la_espera(tmp_path):
    """El camino lento: el proveedor se cuelga (~92 s de reintentos) y el cliente se rinde a los 60.
    Tras esa primera falla se abre la ventana: las líneas siguientes salen del respaldo sin llamar
    al proveedor, y al vencer la ventana la siguiente lo sondea."""
    reloj = RelojFalso()
    proveedor = ProveedorQueSeCuelga(reloj, fallas=1)     # se cuelga una vez; después ya responde
    s = ServicioVoz(proveedor, tmp_path / "cache", respaldo=_respaldo_local(), reloj=reloj)
    assert s.audio("La primera línea").de_respaldo
    assert s.estado()["respaldo_activo"]
    segunda = s.audio("La segunda línea")
    assert segunda.de_respaldo and proveedor.textos == ["La primera línea"], "ni se llamó al proveedor"
    reloj.avanzar(121_000)                                 # vence la ventana: la siguiente línea NO sondea en primer plano
    tercera = s.audio("La tercera línea")
    assert tercera.de_respaldo, "la línea sale del respaldo; la sonda corre en un hilo aparte"
    s._hilo_sonda.join(timeout=5)
    assert proveedor.textos[-1] == "La tercera línea", "la sonda sí llamó al proveedor, en segundo plano"
    assert not s.estado()["respaldo_activo"], "la sonda respondió bien: la ventana se cierra"
    assert not s.audio("La cuarta línea").de_respaldo, "ya con la ventana cerrada, la línea va al proveedor"


class ProveedorQueSigueColgado(VozDeTono):
    """La primera falla es lenta (avanza el reloj falso y abre la ventana); después se queda colgado
    en un evento real hasta que la prueba lo suelta, y entonces falla. Si `ya_respondio`, contesta."""

    def __init__(self, reloj):
        super().__init__()
        self.reloj_falso = reloj
        self.llamadas = 0
        self.sonda_empezo = threading.Event()
        self.soltar_sonda = threading.Event()
        self.ya_respondio = False

    def sintetizar(self, texto):
        self.llamadas += 1
        self.textos.append(texto)
        if self.llamadas == 1:
            self.reloj_falso.avanzar(30_000)
            raise VozNoDisponible("voz_proveedor_caido", "el doble está colgado")
        if self.ya_respondio:
            return onda(500, self.hz)
        self.sonda_empezo.set()
        self.soltar_sonda.wait(timeout=10)
        raise VozNoDisponible("voz_proveedor_caido", "el doble sigue colgado")


def test_al_vencer_la_ventana_la_linea_sale_del_respaldo_y_la_sonda_va_en_otro_hilo(tmp_path):
    """El proveedor sigue colgado después de la ventana: la línea tras el vencimiento sale del
    respaldo rápido (no paga la sonda en primer plano), la ventana no se cierra mientras la sonda
    no responde, y las líneas que llegan con la sonda en curso tampoco se cuelgan ni re-sondean."""
    reloj = RelojFalso()
    proveedor = ProveedorQueSigueColgado(reloj)
    s = ServicioVoz(proveedor, tmp_path / "cache", respaldo=_respaldo_local(), reloj=reloj)
    assert s.audio("La primera línea").de_respaldo
    assert s.audio("La segunda línea").de_respaldo and proveedor.llamadas == 1
    reloj.avanzar(121_000)                                 # vence la ventana con el proveedor aún colgado
    inicio = time.monotonic()
    tercera = s.audio("La tercera línea")
    assert tercera.de_respaldo and time.monotonic() - inicio < 2, "la línea no espera a la sonda colgada"
    assert proveedor.sonda_empezo.wait(timeout=2), "la sonda sí arrancó, en su hilo"
    assert s.estado()["respaldo_activo"] and s.estado()["sonda_en_curso"]
    cuarta = s.audio("La cuarta línea")
    assert cuarta.de_respaldo and proveedor.llamadas == 2, "con la sonda en curso no hay segunda sonda ni llamada en primer plano"
    proveedor.soltar_sonda.set()
    s._hilo_sonda.join(timeout=5)
    assert not s._hilo_sonda.is_alive()
    assert s.estado()["respaldo_activo"], "la sonda falló: la ventana se abre de nuevo, no se cierra"
    assert s.audio("La quinta línea").de_respaldo and proveedor.llamadas == 2
    proveedor.ya_respondio = True
    reloj.avanzar(121_000)                                 # vence la ventana nueva: otra sonda, ahora sí responde
    assert s.audio("La sexta línea").de_respaldo
    s._hilo_sonda.join(timeout=5)
    assert not s.estado()["respaldo_activo"], "la sonda respondió bien: la ventana se cierra"
    assert not s.audio("La séptima línea").de_respaldo


def test_una_caida_rapida_no_abre_la_ventana(tmp_path):
    vuelve = VozDeTono(fallas=1)                           # falla al instante y a la siguiente ya está
    s = ServicioVoz(vuelve, tmp_path / "cache", respaldo=_respaldo_local())
    assert s.audio("La misma línea").de_respaldo
    assert not s.audio("La misma línea").de_respaldo       # sin ventana: se le pide al proveedor otra vez


def test_crear_servicio_acepta_un_respaldo_pasado_por_quien_llama(config, datos):
    respaldo = _respaldo_local()
    s = crear_servicio(config, {"elevenlabs_voz_id": VOZ_ID}, datos, "es-MX", "pixela",
                       entorno={"ELEVENLABS_API_KEY": LLAVE}, respaldo=respaldo)
    assert s.respaldo is respaldo


def test_crear_servicio_con_la_voz_real_deja_la_local_de_respaldo(config, datos):
    s = crear_servicio(config, {"elevenlabs_voz_id": VOZ_ID}, datos, "es-MX", "pixela",
                       entorno={"ELEVENLABS_API_KEY": LLAVE, "VTSHOW_VOZ_LOCAL": "murmullo"})
    assert not s.de_pruebas and s.respaldo is not None and s.respaldo.nombre == "local"


def test_crear_servicio_con_la_voz_local_no_se_respalda_a_si_misma(config, datos):
    s = crear_servicio(config, {}, datos, "es-MX", "pixela", entorno={"VTSHOW_VOZ_LOCAL": "murmullo"})
    assert s.de_pruebas and s.respaldo is None
