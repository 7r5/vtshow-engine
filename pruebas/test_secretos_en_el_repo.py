"""Ni un secreto ni un archivo de secretos en el repo público (#129).

Antes solo se conocían las keys de OpenAI y Meta. Hoy el sistema maneja también las de ElevenLabs, Google, los
OAuth y las claves de transmisión de Twitch y YouTube, los tokens de la propia API y los de GitHub. Esta prueba
es la que corren `ci.yml` y `docs.yml` (un PR de solo documentación también la pasa por aquí).
"""
import subprocess

import pytest

import patrones_secretos as ps
from conftest import RAIZ


@pytest.mark.parametrize("patron", ps.PATRONES, ids=lambda p: p.nombre)
def test_cada_formato_encuentra_su_muestra_y_no_la_parecida(patron):
    assert patron.regex.search(patron.positivo), f"{patron.nombre}: no encuentra su muestra"
    assert not patron.regex.search(patron.negativo), f"{patron.nombre}: encuentra algo que no es una clave"
    assert [f for f, _ in ps.buscar(patron.positivo)], f"{patron.nombre}: su muestra pasaría por marcador falso"


@pytest.mark.parametrize("marcador", [
    "sk-" + "prueba-" + "1" * 24,
    "sk-" + "a" * 30,
    "sk-proj-" + "b" * 30,
    "LLM_" + "7_" + "prueba" + "x" * 12,
    "sk_" + "0" * 40,
    "AIza" + "A" * 35,
    "ya29." + "z" * 30,
    "live_" + "123456_" + "q" * 24,
    "vts_" + "ejemplo" + "r" * 40,
    "xxxx-xxxx-xxxx-xxxx-xxxx",
])
def test_los_marcadores_falsos_de_las_pruebas_pasan(marcador):
    assert ps.buscar(f"token: {marcador}") == [], marcador


def test_un_secreto_puesto_a_proposito_en_un_md_hace_fallar_el_escaneo(tmp_path):
    """El gate de docs.yml: un .md con una clave de verdad (cualquier formato) rompe la prueba del árbol."""
    for patron in ps.PATRONES:
        (tmp_path / "docs").mkdir(exist_ok=True)
        (tmp_path / "docs" / "nota.md").write_text(f"# Nota\n\nla clave es {patron.positivo}\n", encoding="utf-8")
        problemas = ps.escanear(tmp_path, ["docs/nota.md"])
        assert problemas == [f"docs/nota.md: parece una clave de {patron.nombre}"], (patron.nombre, problemas)
    (tmp_path / "docs" / "nota.md").write_text("# Nota\n\nnada que ocultar: sk-prueba-1234\n", encoding="utf-8")
    assert ps.escanear(tmp_path, ["docs/nota.md"]) == []


def test_el_escaneo_nunca_imprime_lo_que_encontro(tmp_path):
    secreto = ps.PATRONES[0].positivo
    (tmp_path / "a.txt").write_text(secreto, encoding="utf-8")
    assert secreto not in "".join(ps.escanear(tmp_path, ["a.txt"]))


@pytest.mark.parametrize("ruta", [
    "twitch_clave.txt", "despliegue/youtube_clave.txt", "clave-twitch.txt", "twitch.yaml", "despliegue/youtube.yaml",
    "elevenlabs.yaml", "tokens.yaml", "tokens-cocina.yaml", "openai.yaml", "meta.yaml", "kuma.yaml", "servidor.key",
    "secretos/pixela.yaml", "datos/secretos/openai.yaml", "despliegue/.env", ".env",
])
def test_un_archivo_de_secretos_en_el_arbol_se_marca(tmp_path, ruta):
    (tmp_path / ruta).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / ruta).write_text("nada\n", encoding="utf-8")
    assert ps.escanear(tmp_path, [ruta]) == [f"{ruta}: es un archivo de secretos y no puede estar en el repositorio"]


def test_los_archivos_normales_no_se_marcan():
    for ruta in ["docs/ingesta-twitch.md", "vtshow/ingesta/twitch.py", "pruebas/test_pod_youtube.py",
                 "personajes/pixela/cerebro.yaml", "despliegue/.env.ejemplo", "vtshow/ingesta/secretos.py"]:
        assert not ps.es_archivo_de_secretos(ruta), ruta


def test_en_el_repo_no_hay_ninguna_clave_ni_su_archivo():
    problemas = ps.escanear(RAIZ, ps.archivos_rastreados(RAIZ))
    assert problemas == [], "\n".join(problemas)


def test_git_ignora_cada_archivo_de_secretos_aunque_este_fuera_de_datos():
    if not (RAIZ / ".git").exists():
        pytest.skip("sin repositorio")
    rutas = ["twitch_clave.txt", "despliegue/twitch_clave.txt", "youtube_clave.txt", "despliegue/youtube_clave.txt",
             "twitch.yaml", "youtube.yaml", "elevenlabs.yaml", "tokens.yaml", "despliegue/tokens-cocina.yaml",
             "servidor.key", "despliegue/pod/clave.key", "datos/secretos/openai.yaml", "despliegue/.env",
             "secretos/twitch.yaml"]
    r = subprocess.run(["git", "check-ignore", *rutas], cwd=RAIZ, capture_output=True, text=True)
    assert set(r.stdout.split()) == set(rutas), f"git no ignora: {sorted(set(rutas) - set(r.stdout.split()))}"


def test_estan_los_formatos_que_el_sistema_maneja():
    """Si alguien quita un formato de la tabla, esta prueba lo nota (los demás tests recorren la tabla misma)."""
    nombres = {p.nombre for p in ps.PATRONES}
    for requerido in ["OpenAI", "Meta (Muse Ember)", "ElevenLabs", "Google (API key)", "Google (token OAuth)",
                      "Twitch (clave de transmisión)", "YouTube (clave de transmisión)", "GitHub",
                      "Token de la API de vtshow", "Llave privada"]:
        assert requerido in nombres, f"falta el formato «{requerido}»"
