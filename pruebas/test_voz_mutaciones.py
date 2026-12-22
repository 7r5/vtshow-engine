"""Cada regla de la voz se rompe a propósito para ver que su prueba lo nota.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada regla se rompe con un parche (la
«mutación») y se vuelve a correr la verificación que la cuida: con la regla rota tiene que fallar, y sin
parche tiene que pasar. Si una mutación sobrevive, la prueba no cuidaba nada.
"""
import numpy as np
import pytest

from vtshow.adaptadores.voz import ReproductorFalso, VozReal
from vtshow.reloj import RelojFalso
from vtshow.voz import filtros, proveedores
from vtshow.voz.audio import Audio
from vtshow.voz.cache import CacheVoz
from vtshow.voz.proveedores import ElevenLabs
from vtshow.voz.servicio import ServicioVoz

import test_voz
import test_voz_adaptador
from dobles_voz import LLAVE, VOZ_ID, VozDeTono, elevenlabs_falso


def detecta(parche, verificacion, *args):
    """La verificación pasa sola, y con la regla rota (el parche) falla."""
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):     # `Failed` de pytest no es una Exception
            verificacion(*args)


# ── filtros ───────────────────────────────────────────────────────

def _ganancia_antes_del_eco(audio, p):
    x = filtros.amplificar(audio.a_float(), p["ganancia"])
    x = filtros.grave(x, p["tono"], audio.frecuencia) if p["tono"] != 1.0 else x
    return Audio.desde_float(filtros.eco(x, p["eco"], p["eco_retardos_ms"], audio.frecuencia), audio.frecuencia)


MUTACIONES_DE_FILTRO = {
    "la ganancia va antes del eco": (test_voz.verificar_orden_tono_eco_ganancia,
                                     lambda mp: mp.setitem(filtros.FILTROS, "grave_eco", (
                                         *filtros.FILTROS["grave_eco"][:1], _ganancia_antes_del_eco,
                                         filtros.FILTROS["grave_eco"][2]))),
    "sin recorte a ±31000": (test_voz.verificar_ganancia_recortada,
                             lambda mp: mp.setattr(filtros, "amplificar", lambda x, g: x * g)),
    "el tono se ignora": (test_voz.verificar_tono_grave_a_velocidad_normal,
                          lambda mp: mp.setattr(filtros, "grave", lambda x, tono, fr: x)),
    "el tono grave se queda en cámara lenta": (
        test_voz.verificar_tono_grave_a_velocidad_normal,
        lambda mp: mp.setattr(filtros, "devolver_a_duracion", lambda x, largo, fr: x)),
    "las ventanas se traslapan sin alinear la onda": (
        test_voz.verificar_tono_grave_a_velocidad_normal,
        lambda mp: mp.setattr(filtros, "BUSQUEDA_MS", 0)),
    "se corta la cola del eco": (test_voz.verificar_eco_con_su_cola,
                                 lambda mp: mp.setattr(filtros, "eco", (lambda real: lambda x, g, d, fr: real(x, g, d, fr)[:len(x)])(filtros.eco))),
    "el eco no repite": (test_voz.verificar_eco_con_su_cola,
                         lambda mp: mp.setattr(filtros, "eco", lambda x, g, d, fr: x)),
}


@pytest.mark.parametrize("nombre", MUTACIONES_DE_FILTRO)
def test_los_filtros_notan_que_se_les_rompa_una_regla(nombre):
    verificacion, parche = MUTACIONES_DE_FILTRO[nombre]
    detecta(parche, verificacion)


# ── caché y proveedor ─────────────────────────────────────────────

def _leer_sin_revisar(self, tipo, k):
    ruta = self._ruta(tipo, k)
    try:
        return Audio.desde_wav(ruta.read_bytes())
    except Exception:
        return None


def test_la_cache_nota_que_se_deje_de_revisar_lo_que_lee(tmp_path):
    carpetas = iter(range(100))
    detecta(lambda mp: mp.setattr(CacheVoz, "leer", _leer_sin_revisar),
            lambda: test_voz.verificar_la_cache_no_sirve_audios_danados(tmp_path / str(next(carpetas))))


@pytest.mark.parametrize("como", ["a_la_mitad", "con_la_cola_cortada", "en_silencio", "vacio"])
def test_el_proveedor_nota_que_se_acepte_un_audio_cortado(como):
    """Sin la comprobación de duración y de silencio, un audio cortado o mudo llegaría al aire."""
    sin_comprobar = lambda mp: mp.setattr(proveedores, "comprobar", lambda audio, texto: audio)
    if como == "vacio":      # este lo frena la decodificación del MP3, aunque no se compruebe la duración
        pytest.skip("lo detiene Audio.desde_mp3: no depende de la comprobación")
    detecta(sin_comprobar, test_voz.verificar_un_audio_cortado_o_mudo_no_se_acepta, como)


def test_se_nota_que_se_pida_el_formato_viejo():
    """Con el formato viejo (`pcm_22050`) en vez del aprobado (#22), la petición ya no es la decidida."""
    detecta(lambda mp: mp.setattr(proveedores, "FORMATO_ELEVENLABS", "pcm_22050"),
            test_voz.verificar_se_pide_el_formato_aprobado)


def test_la_key_nota_que_se_escape_en_el_repr():
    def verificar():
        cliente, _ = elevenlabs_falso()
        proveedor = ElevenLabs(LLAVE, VOZ_ID, "flash", cliente=cliente, reloj=RelojFalso())
        assert LLAVE not in repr(proveedor) and VOZ_ID not in repr(proveedor)
    detecta(lambda mp: mp.setattr(ElevenLabs, "__repr__", lambda self: f"ElevenLabs({self._api_key})"), verificar)


def test_sin_key_se_nota_que_se_elija_elevenlabs_de_todos_modos():
    from vtshow.personajes import cargar
    from vtshow.voz import servicio as modulo
    from conftest import RAIZ
    from pathlib import Path
    config = cargar(RAIZ / "personajes" / "pixela").personaje.voz

    def verificar():
        s, _ = modulo.elegir_sintetizador(config, {}, Path("/no/existe"), "es-MX", {})
        assert s.de_pruebas and not isinstance(s, ElevenLabs)

    class Siempre(ElevenLabs):
        def __init__(self, *a, **k):
            pass

        de_pruebas = False
        huella = "x"

    detecta(lambda mp: mp.setattr(modulo, "crear_local", lambda *a, **k: Siempre()), verificar)


# ── reproducir ────────────────────────────────────────────────────

def _armar(reloj_cls=RelojFalso):
    reloj = reloj_cls()
    import tempfile
    reproductor = ReproductorFalso(reloj)
    return VozReal(ServicioVoz(VozDeTono(), tempfile.mkdtemp()), reproductor, reloj), reproductor, reloj


def test_se_nota_que_la_voz_diga_terminado_antes_de_tiempo():
    def verificar():
        v, _, reloj = _armar()
        test_voz_adaptador.verificar_terminado_solo_al_final(v, reloj)
    adelantada = lambda mp: mp.setattr(ReproductorFalso, "estado", lambda self, clave: "terminado" if clave in self._sonando else "desconocido")
    detecta(adelantada, verificar)


def test_se_nota_que_la_voz_diga_terminado_un_instante_antes():
    """Un reproductor que redondea hacia abajo cortaría el último sonido de la frase."""
    def verificar():
        v, _, reloj = _armar()
        test_voz_adaptador.verificar_terminado_solo_al_final(v, reloj)

    def casi(self, clave):
        s = self._sonando.get(clave)
        if s is None:
            return "desconocido"
        return "terminado" if self.reloj.ahora() >= s[1] - 1 else "sonando"
    detecta(lambda mp: mp.setattr(ReproductorFalso, "estado", casi), verificar)


def test_se_nota_que_la_misma_clave_se_diga_dos_veces():
    def verificar():
        v, reproductor, reloj = _armar()
        test_voz_adaptador.verificar_la_misma_clave_una_sola_vez(v, reproductor, reloj)

    def sin_candado(self, clave, texto, filtro=None, filtro_parametros=None):
        dicho = self.fuente.audio(texto, filtro, filtro_parametros)
        self.reproductor.iniciar(clave, dicho)
        ahora = self.reloj.ahora()
        from vtshow.adaptadores.voz import Dicha
        self.registro.append(Dicha(clave, texto, ahora, ahora + dicho.duracion_ms, filtro, filtro_parametros, dicho=dicho))
    detecta(lambda mp: mp.setattr(VozReal, "reproducir", sin_candado), verificar)


# ── el respaldo cuando el proveedor cae (#23) ─────────────────────

def test_se_nota_que_la_linea_se_quede_muda_si_el_proveedor_cae(tmp_path):
    """Sin el respaldo, la caída del proveedor deja la línea sin sonar: la verificación del #23 lo nota."""
    from vtshow.errores import VozNoDisponible

    def sin_respaldo(self, hablado):
        raise VozNoDisponible("voz_proveedor_caido", "mutación: no hay respaldo")

    detecta(lambda mp: mp.setattr(ServicioVoz, "_con_respaldo", sin_respaldo),
            test_voz.verificar_si_el_proveedor_cae_la_linea_suena_con_el_respaldo, tmp_path / "mutacion")


# ── el tope de la caché de audio (#128) ───────────────────────────

def test_la_cache_nota_que_el_servicio_deje_de_podar_mientras_guarda(tmp_path):
    import test_voz_cache_tope
    carpetas = iter(range(100))
    detecta(lambda mp: mp.setattr(ServicioVoz, "_quizas_podar", lambda self: None),
            lambda: test_voz_cache_tope.verificar_la_cache_vuelve_a_su_tope_sin_tocar_lo_de_la_fila(
                tmp_path / str(next(carpetas))))


def test_la_cache_nota_que_la_poda_se_lleve_lo_de_la_fila(tmp_path):
    """Sin la protección de lo usado hace poco, la poda borraría el audio que el Cerebro acaba de precalentar."""
    import test_voz_cache_tope
    real = CacheVoz.podar
    carpetas = iter(range(100))
    detecta(lambda mp: mp.setattr(CacheVoz, "podar", lambda self, max_bytes, **kw: real(self, max_bytes)),
            lambda: test_voz_cache_tope.verificar_lo_protegido_no_se_poda_aunque_solo_ya_pase_del_tope(
                tmp_path / str(next(carpetas))))


# ── la caché guarda el MP3 que llegó (#128) ───────────────────────

def _ruptura_guarda_wav_aunque_llego_mp3():
    real = CacheVoz.guardar
    return lambda self, tipo, k, audio, **meta: real(self, tipo, k, Audio(audio.muestras, audio.frecuencia), **meta)


def _ruptura_el_filtro_hereda_el_mp3():
    from dataclasses import replace
    real = filtros.aplicar
    return lambda audio, filtro, parametros=None: replace(real(audio, filtro, parametros), mp3=audio.mp3)


def _leer_mp3_sin_revisar(self, tipo, k):
    try:
        return Audio.desde_mp3(self._existente(tipo, k).read_bytes())
    except Exception:
        return None


def _peso_sin_mp3(self):
    return list(self.carpeta.rglob("*.wav")) if self.carpeta.is_dir() else []


MUTACIONES_DE_CACHE_MP3 = {
    "se guarda el WAV aunque el proveedor mandó MP3": (
        "verificar_el_limpio_se_guarda_como_el_mp3_que_llego",
        lambda mp: mp.setattr(CacheVoz, "guardar", _ruptura_guarda_wav_aunque_llego_mp3()), ()),
    "un audio con filtro hereda el MP3 del limpio": (
        "verificar_un_fx_y_lo_que_no_es_mp3_se_guardan_como_wav",
        lambda mp: mp.setattr(filtros, "aplicar", _ruptura_el_filtro_hereda_el_mp3()), ()),
    "se sirve un MP3 sin revisar su SHA-256": (
        "verificar_un_mp3_danado_no_se_sirve",
        lambda mp: mp.setattr(CacheVoz, "leer", _leer_mp3_sin_revisar), ()),
    "el peso y la poda no ven los MP3": (
        "verificar_la_poda_y_el_peso_cuentan_los_mp3",
        lambda mp: mp.setattr(CacheVoz, "_audios", _peso_sin_mp3), ()),
    "no se compara la duración al decodificar el MP3": (
        "verificar_un_decodificador_que_falla_no_borra_el_mp3",
        lambda mp: mp.setattr("vtshow.voz.cache.TOLERANCIA_DECODIFICACION_MS", 10 ** 9), ("otra_duracion",)),
}


@pytest.mark.parametrize("nombre", MUTACIONES_DE_CACHE_MP3)
def test_la_cache_nota_que_se_rompa_una_regla_del_mp3(nombre, tmp_path):
    import test_voz_cache_mp3
    verificacion, parche, args = MUTACIONES_DE_CACHE_MP3[nombre]
    carpetas = iter(range(100))
    detecta(parche, lambda: getattr(test_voz_cache_mp3, verificacion)(tmp_path / str(next(carpetas)), *args))
