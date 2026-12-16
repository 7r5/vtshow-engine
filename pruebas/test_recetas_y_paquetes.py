"""Recetas en Markdown y paquetes de personaje."""
import re

import pytest
import yaml

from vtshow.cli import main as cli
from vtshow.personajes import validar
from vtshow.recetas import RecetaInvalida, materializar, parsear

from conftest import RAIZ

FRASES = {"presentacion_cancion": ["Esta va para {nombre}: {titulo}."], "despedida": ["Adiós, nos vemos {proximo}."]}
ESCENAS = {"EN_VIVO": "EN VIVO", "CANTO": "CANTO"}


def test_receta_se_materializa_con_texto_ya_escrito():
    r = parsear("# Canción\n\n1. decir: @presentacion_cancion\n2. escena: CANTO\n3. reproducir_medio: {archivo}\n"
                "4. celebracion (opcional)\n5. pausa: 2s\n", "cancion")
    pasos = materializar(r, frases=FRASES, variables={"nombre": "Ana", "titulo": "X", "archivo": "a.mp3"},
                         semilla="s", escenas=ESCENAS)
    assert [p.tipo for p in pasos] == ["decir", "escena", "reproducir_medio", "celebracion", "pausa"]
    assert pasos[0].texto == "Esta va para Ana: X."
    assert pasos[1].parametros == {"logica": "CANTO", "nombre": "CANTO"}
    assert pasos[3].obligatorio is False
    assert pasos[4].parametros == {"ms": 2000}


@pytest.mark.parametrize("texto, error", [
    ("1. decir: hola\n3. escena: CANTO\n", "se esperaba el paso 2"),
    ("1. bailar\n", "tipo de paso desconocido"),
    ("1. escena\n", "necesita un argumento"),
    ("1. pausa: un rato\n", "la pausa se escribe"),
    ("solo texto\n", "no tiene pasos"),
])
def test_receta_mal_escrita_se_rechaza_al_cargar(texto, error):
    with pytest.raises(RecetaInvalida, match=error):
        parsear(texto, "x")


def test_variable_faltante_falla_al_encolar_no_al_aire():
    r = parsear("1. decir: @presentacion_cancion\n", "cancion")
    with pytest.raises(RecetaInvalida, match="faltan variables"):
        materializar(r, frases=FRASES, variables={"nombre": "Ana"}, semilla="s", escenas=ESCENAS)


def test_escena_desconocida_falla_al_encolar():
    r = parsear("1. escena: BAILE\n", "x")
    with pytest.raises(RecetaInvalida, match="BAILE"):
        materializar(r, frases=FRASES, variables={}, semilla="s", escenas=ESCENAS)


def test_pendientes_de_cierre_se_expanden_en_pasos_decir():
    r = parsear("1. pendientes_cierre\n2. decir: @despedida\n", "cierre")
    pasos = materializar(r, frases=FRASES, variables={"proximo": "el jueves"}, semilla="s", escenas=ESCENAS,
                         pendientes_cierre=["¡Feliz cumpleaños, Pepe!", "Gracias, Ana"])
    assert [p.texto for p in pasos] == ["¡Feliz cumpleaños, Pepe!", "Gracias, Ana", "Adiós, nos vemos el jueves."]


def test_el_paquete_de_pixela_es_valido():
    assert validar(RAIZ / "personajes" / "pixela") == []


def test_personaje_nuevo_desde_plantilla_es_valido_sin_tocar_el_motor(personajes_dir):
    assert cli(["--personajes", str(personajes_dir), "personaje", "nuevo", "prueba", "--nombre", "Prueba"]) == 0
    assert validar(personajes_dir / "prueba") == []


def _romper(personajes_dir, archivo, fn):
    ruta = personajes_dir / "pixela" / archivo
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    fn(datos)
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    return validar(personajes_dir / "pixela")


def test_validar_detecta_frase_faltante(personajes_dir):
    problemas = _romper(personajes_dir, "frases.yaml", lambda d: d.pop("pedir_link"))
    assert any("pedir_link" in x for x in problemas)


def test_validar_detecta_variable_no_permitida(personajes_dir):
    problemas = _romper(personajes_dir, "frases.yaml", lambda d: d.update(sub=["Gracias {nombre_real}"]))
    assert any("nombre_real" in x for x in problemas)


def test_validar_detecta_escena_requerida_faltante(personajes_dir):
    problemas = _romper(personajes_dir, "escenas.yaml", lambda d: d["escenas"].pop("CANTO"))
    assert any("CANTO" in x for x in problemas)


def test_validar_detecta_secretos_y_binarios(personajes_dir):
    (personajes_dir / "pixela" / "notas.md").write_text("token: oauth:abcdefghijklmnopqrstuvwxyz123", encoding="utf-8")
    (personajes_dir / "pixela" / "arte" / "pixela.pngRemix").write_bytes(b"\x00\x01")
    problemas = validar(personajes_dir / "pixela")
    assert any("secreto" in x for x in problemas)
    assert any("binarios" in x for x in problemas)


def test_validar_detecta_slug_distinto_a_la_carpeta(personajes_dir):
    problemas = _romper(personajes_dir, "personaje.yaml", lambda d: d.update(slug="otra"))
    assert any("no coincide" in x for x in problemas)


def test_el_motor_no_menciona_a_ningun_personaje():
    """Si meter a otra VTuber exige tocar el motor, el diseño falló."""
    nombres = set()
    for paquete in (RAIZ / "personajes").iterdir():
        if paquete.is_dir() and not paquete.name.startswith("_"):
            datos = yaml.safe_load((paquete / "personaje.yaml").read_text(encoding="utf-8"))
            nombres |= {paquete.name, datos["nombre_publico"]}
    patrones = [re.compile(rf"\b{re.escape(n)}\b", re.IGNORECASE) for n in nombres]
    culpables = []
    for archivo in (RAIZ / "vtshow").rglob("*"):
        if archivo.suffix in {".py", ".sql"}:
            texto = archivo.read_text(encoding="utf-8")
            culpables += [f"{archivo.relative_to(RAIZ)}: {pt.pattern}" for pt in patrones if pt.search(texto)]
    assert not culpables, culpables
