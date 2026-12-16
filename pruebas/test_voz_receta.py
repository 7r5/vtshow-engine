"""La receta de la voz de Pixela: ajustes de ElevenLabs y pronunciación solo para la síntesis.

Lo fijado por el manager (2026-11-25: Flash, español forzado, similitud 0.90, sin pitch ni ecualizador) tiene que
llegar tal cual a la petición, y cada regla de la pronunciación se rompe a propósito para ver que su prueba lo nota.
Sin red y sin keys reales: ElevenLabs es un doble por HTTP.
"""
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from vtshow.personajes import cargar, validar
from vtshow.voz import proveedores, servicio as modulo_servicio
from vtshow.voz.proveedores import ElevenLabs
from vtshow.voz.servicio import ServicioVoz, crear_servicio

from conftest import RAIZ
from dobles_voz import LLAVE, VOZ_ID, VozDeTono, elevenlabs_falso
from test_voz_mutaciones import detecta

RECETA = {"stability": 0.5, "similarity_boost": 0.9, "style": 0.0, "use_speaker_boost": True, "speed": 1.0}
LINEA_APROBADA = "Hola chicos, ya estamos en stream. Pásense por acá. ¿De qué vamos a hablar?"
LINEA_HABLADA = "Hola chicos, ya estamos en strim. Pásense por acá. ¿De qué vamos a hablar?"


def voz_de_pixela():
    return cargar(RAIZ / "personajes" / "pixela").personaje.voz


def hablado(texto: str, carpeta=None) -> str:
    """Lo que la voz de Pixela recibe en vez de `texto`."""
    voz = VozDeTono()
    ServicioVoz(voz, carpeta or tempfile.mkdtemp(), pronunciaciones=voz_de_pixela().pronunciaciones).audio(texto)
    return voz.textos[0]


# ── los ajustes de ElevenLabs ─────────────────────────────────────

def test_elevenlabs_manda_los_ajustes_de_la_voz_tal_cual():
    cliente, recibidas = elevenlabs_falso()
    ElevenLabs(LLAVE, VOZ_ID, "flash", "es-MX", ajustes=RECETA, cliente=cliente).sintetizar("Hola")
    assert json.loads(recibidas[0].content)["voice_settings"] == RECETA


def test_sin_ajustes_vale_lo_que_la_voz_trae_guardado_en_elevenlabs():
    cliente, recibidas = elevenlabs_falso()
    ElevenLabs(LLAVE, VOZ_ID, "flash", "es-MX", cliente=cliente).sintetizar("Hola")
    assert "voice_settings" not in json.loads(recibidas[0].content)


def test_otros_ajustes_son_otra_voz_para_la_cache():
    """Si cambian los ajustes no se puede servir el audio que se pagó con los de antes."""
    huellas = {ElevenLabs("k", "voz-a", "flash").huella,
               ElevenLabs("k", "voz-a", "flash", ajustes=RECETA).huella,
               ElevenLabs("k", "voz-a", "flash", ajustes={**RECETA, "similarity_boost": 0.75}).huella}
    assert len(huellas) == 3
    assert ElevenLabs("k", "voz-a", "flash", ajustes=dict(reversed(RECETA.items()))).huella == \
        ElevenLabs("k", "voz-a", "flash", ajustes=RECETA).huella, "el orden de los ajustes no es otra voz"


def verificar_pixela_pide_su_receta_a_elevenlabs(carpeta):
    cliente, recibidas = elevenlabs_falso()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(proveedores.httpx, "Client", lambda **k: cliente)
        servicio = crear_servicio(voz_de_pixela(), {"elevenlabs_voz_id": VOZ_ID}, Path(carpeta), "es-MX", "pixela",
                                  entorno={"ELEVENLABS_API_KEY": LLAVE})
    assert not servicio.de_pruebas
    servicio.audio(LINEA_APROBADA)
    peticion = recibidas[0]
    assert peticion.url.path == f"/v1/text-to-speech/{VOZ_ID}"
    assert json.loads(peticion.content) == {"text": LINEA_HABLADA, "model_id": "eleven_flash_v2_5",
                                            "language_code": "es", "voice_settings": RECETA}


def test_pixela_pide_a_elevenlabs_la_receta_que_fijo_el_manager():
    verificar_pixela_pide_su_receta_a_elevenlabs(tempfile.mkdtemp())


def test_los_ajustes_del_paquete_se_validan(personajes_dir):
    ruta = personajes_dir / "pixela" / "personaje.yaml"
    for campo, valor in (("similitud", 1.5), ("estabilidad", -0.1), ("velocidad", 3)):
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
        datos["voz"]["ajustes"][campo] = valor
        ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
        assert any("ajustes" in x for x in validar(personajes_dir / "pixela")), campo


def test_una_pronunciacion_vacia_no_pasa_la_validacion(personajes_dir):
    ruta = personajes_dir / "pixela" / "personaje.yaml"
    for escrito, dicho in (("", "algo"), ("stream", " ")):
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
        datos["voz"]["pronunciaciones"] = {escrito: dicho}
        ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
        assert any("pronunciaci" in x for x in validar(personajes_dir / "pixela")), (escrito, dicho)


def test_el_id_de_la_voz_no_esta_en_ningun_archivo_del_paquete():
    """El id de la voz va en datos/secretos/pixela.yaml; en el paquete solo está el nombre de la clave."""
    for archivo in (RAIZ / "personajes" / "pixela").rglob("*.yaml"):
        assert not re.search(r"voice_?id\s*:\s*['\"]?[A-Za-z0-9]{20}\b", archivo.read_text(encoding="utf-8"), re.I), archivo


# ── la pronunciación de Pixela ──────────────────────────────────────

@pytest.mark.parametrize("escrito, dicho", [
    ("Hola chicos, ya estamos en stream.", "Hola chicos, ya estamos en strim."),
    ("Qué buen STREAMING, amigos", "Qué buen strimin, amigos"),
    ("Vamos a hacer raid con los followers", "Vamos a hacer reid con los folouers"),
    ("Gracias por el follow", "Gracias por el folou"),
    ("Hoy jugamos Minecraft y League   of Legends", "Hoy jugamos maincraft y lig of leyends"),
    ("Mucho LoL y mucho hype", "Mucho lolcito y mucho jaip"),
    ("Gracias Nube, GG", "Gracias Lun, yiyi"),
    ("Gracias @7r5gg y 7r5", "Gracias siete erre cinco y siete erre cinco"),
    ("Ya vimos soy.nube.canal y nube.canal", "Ya vimos Lun y Lun"),
])
def test_pixela_lee_los_anglicismos_y_los_nombres_como_se_dicen(escrito, dicho):
    assert hablado(escrito) == dicho


@pytest.mark.parametrize("texto", [
    "Sígueme en twitch.tv/pixela_canal",
    "Mi canal: https://www.youtube.com/@pixela-canal",
    "Escríbele a @stream_pro",
    "La página stream.com abre hoy",
    "Una lolita, un streamers, el hypermercado, Lunes y Lunera",
])
def test_la_pronunciacion_no_toca_links_usuarios_ni_palabras_enteras_distintas(texto):
    assert hablado(texto) == texto


def test_lo_que_se_ve_no_cambia_solo_lo_que_va_a_la_voz(tmp_path):
    voz = VozDeTono()
    s = ServicioVoz(voz, tmp_path, pronunciaciones=voz_de_pixela().pronunciaciones)
    texto = "Hola, Nube, ya empezó el stream"
    assert s.pronunciar(texto) == "Hola, Lun, ya empezó el strim" and texto == "Hola, Nube, ya empezó el stream"
    assert s.audio(texto).desde_cache is False and voz.textos == ["Hola, Lun, ya empezó el strim"]


def test_el_texto_dicho_se_pone_tal_cual_sin_leer_barras_del_yaml(tmp_path):
    voz = VozDeTono()
    s = ServicioVoz(voz, tmp_path, pronunciaciones={"xd": r"jaja \1 \g<0> \n"})
    s.audio("Ja xd ja")
    assert voz.textos == [r"Ja jaja \1 \g<0> \n ja"]


# ── cada regla, rota a propósito ──────────────────────────────────

def _sin_los_ajustes(mp):
    original = ElevenLabs.__init__
    mp.setattr(ElevenLabs, "__init__", lambda self, *a, ajustes=None, **k: original(self, *a, **k))


def _con_los_ajustes_de_fabrica(mp):
    original = ElevenLabs.__init__
    mp.setattr(ElevenLabs, "__init__", lambda self, *a, ajustes=None, **k: original(
        self, *a, ajustes={**(ajustes or {}), "similarity_boost": 0.75}, **k))


def _sin_los_ajustes_en_la_huella(mp):
    mp.setattr(proveedores, "json", SimpleNamespace(dumps=lambda *a, **k: ""))


def _patron_sin(guardas=True, mayusculas=True, palabra=True):
    def patron_de(escrito):
        cuerpo = re.escape(" ".join(escrito.split()))
        antes = r"(?<![\w@/])" if guardas else (r"(?<!\w)" if palabra else "")
        despues = r"(?![\w/]|\.\w)" if guardas else (r"(?!\w)" if palabra else "")
        return re.compile(antes + cuerpo + despues, re.IGNORECASE if mayusculas else 0)
    return patron_de


MUTACIONES = {
    "los ajustes no viajan en la petición": (
        lambda: verificar_pixela_pide_su_receta_a_elevenlabs(tempfile.mkdtemp()), _sin_los_ajustes),
    "la similitud vuelve a la de fábrica": (
        lambda: verificar_pixela_pide_su_receta_a_elevenlabs(tempfile.mkdtemp()), _con_los_ajustes_de_fabrica),
    "la cache no distingue los ajustes": (
        test_otros_ajustes_son_otra_voz_para_la_cache, _sin_los_ajustes_en_la_huella),
    "la pronunciación toca @usuarios, links y dominios": (
        lambda: [hablado(t) == t or pytest.fail(t) for t in ("Sígueme en twitch.tv/pixela_canal", "Escríbele a @stream_pro",
                                                           "La página stream.com abre hoy")],
        lambda mp: mp.setattr(modulo_servicio, "_patron_de", _patron_sin(guardas=False))),
    "la pronunciación cambia pedazos de otras palabras": (
        lambda: hablado("Una lolita y un hypermercado") == "Una lolita y un hypermercado" or pytest.fail("trozos"),
        lambda mp: mp.setattr(modulo_servicio, "_patron_de", _patron_sin(guardas=False, palabra=False))),
    "la pronunciación distingue mayúsculas": (
        lambda: hablado("Qué buen STREAMING y GG") == "Qué buen strimin y yiyi" or pytest.fail("mayúsculas"),
        lambda mp: mp.setattr(modulo_servicio, "_patron_de", _patron_sin(mayusculas=False))),
}


@pytest.mark.parametrize("nombre", MUTACIONES)
def test_la_receta_nota_que_se_le_rompa_una_regla(nombre):
    verificacion, parche = MUTACIONES[nombre]
    detecta(parche, verificacion)
