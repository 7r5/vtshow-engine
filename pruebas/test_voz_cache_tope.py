"""El tope de la caché de audio (#128): se aplica al arrancar y mientras se guarda, y no toca lo usado hace poco.

Antes `max_cache_bytes` existía pero nadie lo pasaba, así que la caché del NAS (WAV a 44,1 kHz, unos 40 MB por hora de
show) crecía sin límite. Las pruebas usan audios chicos y el reloj falso.
"""
import os
import time

import pytest

from vtshow.reloj import HORA, MINUTO, RelojFalso
from vtshow.voz.cache import CacheVoz, clave
from vtshow.voz.servicio import (CACHE_MAX_MB_DEFECTO, CACHE_PROTEGIDO_S, ServicioVoz, crear_servicio, tope_de_cache)

from dobles_voz import VozDeTono, onda

TEXTOS = [f"linea numero {n:02d} de la prueba" for n in range(40)]


def _wavs(carpeta):
    return sorted(carpeta.rglob("*.wav"))


def _envejecer(archivos, segundos):
    """Hace que estos audios se vean como no usados hace `segundos`."""
    pasado = time.time() - segundos
    for a in archivos:
        os.utime(a, (pasado, pasado))


def _servicio(tmp_path, tope_audios, reloj=None, **kw):
    """Un servicio cuyo tope es de `tope_audios` audios de los que dice la voz de prueba."""
    reloj = reloj or RelojFalso()
    voz = VozDeTono(ms_por_letra=10)
    s = ServicioVoz(voz, tmp_path / "cache", reloj=reloj, **kw)
    s.audio(TEXTOS[0])                                   # mide cuánto pesa un audio
    peso = _wavs(tmp_path / "cache")[0].stat().st_size
    s.max_cache_bytes = int(tope_audios * peso)
    s._ultima_poda_ms = None
    return s, reloj, peso


# ── el servicio poda mientras guarda ──────────────────────────────

def verificar_la_cache_vuelve_a_su_tope_sin_tocar_lo_de_la_fila(tmp_path):
    s, reloj, peso = _servicio(tmp_path, tope_audios=5)
    for texto in TEXTOS[1:10]:
        s.audio(texto)
    viejos = _wavs(tmp_path / "cache")
    assert len(viejos) == 10
    # Lo que el Cerebro acaba de precalentar y el Conductor está por decir: la fila.
    fila = [TEXTOS[n] for n in (20, 21)]
    for texto in fila:
        s.audio(texto)
    _envejecer(viejos, 2 * HORA / 1000)                 # los otros 10, nadie los usa desde hace 2 h
    reloj.avanzar(2 * MINUTO)
    s.audio(TEXTOS[22])                                  # esta escritura pasa el tope y dispara la poda
    assert s.audios_podados > 0
    assert s.cache.estadisticas()["bytes"] <= s.max_cache_bytes, "la caché volvió a su tope"
    for t in fila + [TEXTOS[22]]:
        k = clave(v=1, voz=s.sintetizador.huella, texto=s.pronunciar(t))
        assert s.cache.ruta("limpio", k).is_file(), "lo de la fila no se poda"


def test_la_cache_vuelve_a_su_tope_sin_tocar_lo_de_la_fila(tmp_path):
    verificar_la_cache_vuelve_a_su_tope_sin_tocar_lo_de_la_fila(tmp_path)


def verificar_lo_protegido_no_se_poda_aunque_solo_ya_pase_del_tope(tmp_path):
    s, reloj, peso = _servicio(tmp_path, tope_audios=2)
    for texto in TEXTOS[1:6]:
        s.audio(texto)
    _envejecer(_wavs(tmp_path / "cache")[:3], 2 * HORA / 1000)
    reloj.avanzar(2 * MINUTO)
    s.audio(TEXTOS[7])
    quedan = _wavs(tmp_path / "cache")
    assert len(quedan) == 4, "se podaron los 3 viejos y quedaron los 3 recientes y el nuevo"
    assert s.cache.estadisticas()["bytes"] > s.max_cache_bytes, "lo reciente pasa del tope hasta que envejezca"


def test_lo_protegido_no_se_poda_aunque_solo_ya_pase_del_tope(tmp_path):
    verificar_lo_protegido_no_se_poda_aunque_solo_ya_pase_del_tope(tmp_path)


def test_no_se_poda_mientras_no_se_pase_el_tope(tmp_path):
    s, reloj, peso = _servicio(tmp_path, tope_audios=10)
    for texto in TEXTOS[1:10]:
        s.audio(texto)
    _envejecer(_wavs(tmp_path / "cache"), 2 * HORA / 1000)
    reloj.avanzar(2 * MINUTO)
    s.audio(TEXTOS[10])                                  # 11 audios en un tope de 10: aún dentro del 10 % de holgura
    assert s.audios_podados == 0, "mientras no pase del tope por más del 10 % no se borra nada"
    _envejecer(_wavs(tmp_path / "cache"), 2 * HORA / 1000)
    reloj.avanzar(2 * MINUTO)
    s.audio(TEXTOS[11])                                  # 12 audios: pasó del tope por más del 10 %
    assert s.audios_podados > 0


def test_se_poda_una_vez_por_hora_aunque_no_se_pase(tmp_path):
    s, reloj, peso = _servicio(tmp_path, tope_audios=10)
    s.audio(TEXTOS[1])
    antes = s.podas
    reloj.avanzar(30 * MINUTO)
    s.audio(TEXTOS[2])
    assert s.podas == antes, "a la media hora no toca"
    reloj.avanzar(31 * MINUTO)
    s.audio(TEXTOS[3])
    assert s.podas == antes + 1, "pasada la hora, poda"


def test_una_poda_a_la_vez_y_no_mas_de_una_por_minuto(tmp_path):
    s, reloj, peso = _servicio(tmp_path, tope_audios=1)
    for texto in TEXTOS[1:8]:
        s.audio(texto)                                   # el reloj no avanza: lo protegido pasa del tope, no hay tormenta
    assert s.podas <= 1
    reloj.avanzar(MINUTO + 1)
    s.audio(TEXTOS[9])
    assert s.podas <= 2


def test_sin_tope_no_se_borra_nada(tmp_path):
    s = ServicioVoz(VozDeTono(ms_por_letra=10), tmp_path / "cache", reloj=RelojFalso())
    for texto in TEXTOS[:12]:
        s.audio(texto)
    assert s.podas == 0 and len(_wavs(tmp_path / "cache")) == 12


def test_al_arrancar_se_poda_lo_que_ya_pasaba_del_tope(tmp_path):
    carpeta = tmp_path / "cache"
    c = CacheVoz(carpeta)
    for n in range(6):
        c.guardar("limpio", clave(n=n), onda(1000))
    peso = _wavs(carpeta)[0].stat().st_size
    _envejecer(_wavs(carpeta), 2 * HORA / 1000)
    s = ServicioVoz(VozDeTono(), carpeta, max_cache_bytes=int(2.5 * peso), reloj=RelojFalso())
    assert len(_wavs(carpeta)) == 2 and s.audios_podados == 4
    s2 = ServicioVoz(VozDeTono(), carpeta, max_cache_bytes=1, reloj=RelojFalso(), podar_al_iniciar=False)
    assert len(_wavs(carpeta)) == 2 and s2.audios_podados == 0, "mirar no poda"


# ── la caché misma ────────────────────────────────────────────────

def test_podar_primero_lo_que_se_rehace_gratis_y_luego_lo_menos_usado(tmp_path):
    c = CacheVoz(tmp_path)
    c.guardar("limpio", clave(n=1), onda(1000))
    c.guardar("fx", clave(n=2), onda(1000))
    c.guardar("limpio", clave(n=3), onda(1000))
    _envejecer(_wavs(tmp_path), 3 * HORA / 1000)
    os.utime(c.ruta("limpio", clave(n=1)), (time.time() - 5 * HORA / 1000,) * 2)          # el más viejo de los limpios
    peso = c.ruta("fx", clave(n=2)).stat().st_size
    assert c.podar(2 * peso, proteger_s=CACHE_PROTEGIDO_S) == 1
    assert not c.ruta("fx", clave(n=2)).exists(), "el fx es lo primero que se va"
    assert c.podar(1 * peso, proteger_s=CACHE_PROTEGIDO_S) == 1
    assert not c.ruta("limpio", clave(n=1)).exists() and c.ruta("limpio", clave(n=3)).exists()


def test_usar_un_audio_lo_protege_de_la_poda(tmp_path):
    c = CacheVoz(tmp_path)
    c.guardar("limpio", clave(n=1), onda(1000))
    _envejecer(_wavs(tmp_path), 3 * HORA / 1000)
    assert c.leer("limpio", clave(n=1)) is not None            # leerlo renueva su fecha
    assert c.podar(1, proteger_s=CACHE_PROTEGIDO_S) == 0 and c.ruta("limpio", clave(n=1)).exists()


def test_el_peso_que_lleva_la_cache_cuadra_con_el_disco(tmp_path):
    c = CacheVoz(tmp_path)
    assert c.bytes_totales() == 0
    for n in range(4):
        c.guardar("limpio", clave(n=n), onda(500))
    c.guardar("limpio", clave(n=0), onda(500))                # el mismo audio otra vez: no suma dos veces
    assert c.bytes_totales() == c.estadisticas()["bytes"] == sum(a.stat().st_size for a in _wavs(tmp_path))
    c.podar(0)
    assert c.bytes_totales() == 0 == c.estadisticas()["bytes"]


def test_un_audio_corrupto_se_borra_y_el_peso_se_vuelve_a_medir(tmp_path):
    c = CacheVoz(tmp_path)
    c.guardar("limpio", clave(n=1), onda(500))
    c.guardar("limpio", clave(n=2), onda(500))
    assert c.bytes_totales() > 0
    c.ruta("limpio", clave(n=1)).write_bytes(b"roto")
    assert c.leer("limpio", clave(n=1)) is None and c.corruptos == 1
    assert c.bytes_totales() == c.ruta("limpio", clave(n=2)).stat().st_size


def test_borrar_quita_primero_el_json_para_que_un_lector_no_vea_un_audio_roto(tmp_path):
    c = CacheVoz(tmp_path)
    c.guardar("limpio", clave(n=1), onda(500))
    orden = []
    real = type(c.ruta("limpio", clave(n=1))).unlink
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(type(c.ruta("limpio", clave(n=1))), "unlink",
                   lambda self, missing_ok=False: (orden.append(self.suffix), real(self, missing_ok=missing_ok))[1])
        c.podar(0)
    assert orden == [".json", ".wav"], orden


# ── el tope que viene de la configuración ─────────────────────────

class _Config:
    def __init__(self, cache_max_mb=CACHE_MAX_MB_DEFECTO):
        self.cache_max_mb = cache_max_mb


def test_el_tope_por_defecto_es_de_2_gb():
    assert tope_de_cache(_Config(), {}) == 2 * 1024 ** 3


def test_el_personaje_y_la_variable_cambian_el_tope_y_la_variable_gana():
    assert tope_de_cache(_Config(500), {}) == 500 * 1024 ** 2
    assert tope_de_cache(_Config(500), {"VTSHOW_VOZ_CACHE_MAX_MB": "64"}) == 64 * 1024 ** 2


def test_cero_es_sin_tope_y_un_valor_mal_escrito_no_pasa_por_cero():
    assert tope_de_cache(_Config(0), {}) is None
    assert tope_de_cache(_Config(500), {"VTSHOW_VOZ_CACHE_MAX_MB": "0"}) is None
    for malo in ("2GB", "-5", "1.5", "dos"):
        with pytest.raises(ValueError, match="VTSHOW_VOZ_CACHE_MAX_MB"):
            tope_de_cache(_Config(500), {"VTSHOW_VOZ_CACHE_MAX_MB": malo})


def test_el_paquete_del_personaje_acepta_cache_max_mb_y_por_defecto_son_2_gb():
    from conftest import RAIZ
    from vtshow.personajes import cargar
    voz = cargar(RAIZ / "personajes" / "pixela").personaje.voz
    assert voz.cache_max_mb == 2048


def test_crear_servicio_pone_el_tope_y_el_estado_lo_dice(tmp_path):
    from conftest import RAIZ
    from vtshow.personajes import cargar
    voz = cargar(RAIZ / "personajes" / "pixela").personaje.voz
    s = crear_servicio(voz, {}, tmp_path, "es-MX", "pixela", entorno={"VTSHOW_VOZ": "local", "VTSHOW_VOZ_LOCAL": "murmullo",
                                                                      "VTSHOW_VOZ_CACHE_MAX_MB": "300"})
    assert s.max_cache_bytes == 300 * 1024 ** 2
    assert s.estado()["cache"]["tope_bytes"] == 300 * 1024 ** 2
    s2 = crear_servicio(voz, {}, tmp_path, "es-MX", "pixela", entorno={"VTSHOW_VOZ": "local", "VTSHOW_VOZ_LOCAL": "murmullo"})
    assert s2.max_cache_bytes == 2 * 1024 ** 3, "sin variable ni ajuste del personaje: el defecto de 2 GB"
    s3 = crear_servicio(voz, {}, tmp_path, "es-MX", "pixela", max_cache_bytes=1234,
                        entorno={"VTSHOW_VOZ": "local", "VTSHOW_VOZ_LOCAL": "murmullo"})
    assert s3.max_cache_bytes == 1234, "quien llama puede fijarlo (las pruebas)"
