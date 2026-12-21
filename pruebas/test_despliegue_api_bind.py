"""La interfaz donde se publica la API del NAS se elige en .env (#131).

El valor por defecto sigue siendo todas las interfaces (0.0.0.0): es lo que el NAS ya hacía y cambiarlo
cortaría a quien hoy llega por la LAN. Cuando el manager ponga la IP del NAS en la tailnet, la variable la
cierra sin editar el compose. La API exige token en todo salvo `/v1/salud` (pruebas/test_api_rutas_sin_token.py).
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
DESPLIEGUE = RAIZ / "despliegue"
COMPOSE = yaml.safe_load((DESPLIEGUE / "compose.yaml").read_text("utf-8"))
ENV_EJEMPLO = (DESPLIEGUE / ".env.ejemplo").read_text("utf-8")
DOC = (RAIZ / "docs" / "despliegue-nas.md").read_text("utf-8")

MAPEO_API = COMPOSE["services"]["nucleo"]["ports"][0]


def _expandir(texto, entorno):
    def al_expandir(m):
        nombre, defecto = m.group(1), m.group(2)
        return entorno.get(nombre) or (defecto if defecto is not None else "")
    return re.sub(r"\$\{([A-Z_]+)(?::-([^}]*))?\}", al_expandir, texto)


def test_sin_la_variable_la_api_se_publica_como_siempre():
    assert _expandir(MAPEO_API, {}) == "0.0.0.0:8770:8770", MAPEO_API


def test_la_variable_cambia_la_interfaz_y_el_puerto():
    assert _expandir(MAPEO_API, {"VTSHOW_API_BIND": "100.64.0.9"}) == "100.64.0.9:8770:8770"
    assert _expandir(MAPEO_API, {"VTSHOW_API_BIND": "100.64.0.9", "VTSHOW_PUERTO": "9000"}) == "100.64.0.9:9000:8770"


def test_la_documentacion_de_la_api_viene_apagada_en_el_compose():
    entorno = COMPOSE["services"]["nucleo"]["environment"]
    assert _expandir(entorno["VTSHOW_API_DOCS"], {}) == "0", entorno


def test_el_env_ejemplo_documenta_las_dos_variables():
    lineas = ENV_EJEMPLO.splitlines()
    assert any(l.startswith("VTSHOW_API_BIND=") for l in lineas), "falta VTSHOW_API_BIND en .env.ejemplo"
    assert not any(l.startswith("VTSHOW_API_DOCS=1") for l in lineas), "la documentación no debe venir encendida"
    assert any("VTSHOW_API_DOCS" in l for l in lineas), "falta VTSHOW_API_DOCS en .env.ejemplo"


def test_la_doc_explica_la_interfaz_de_la_api_y_que_docs_esta_apagado():
    assert "VTSHOW_API_BIND" in DOC and "VTSHOW_API_DOCS" in DOC
    assert "/v1/salud" in DOC and "tailnet" in DOC


def test_con_docker_la_variable_manda_sobre_el_defecto():
    if shutil.which("docker") is None:
        pytest.skip("no hay docker")
    base = {"VTSHOW_DATOS_HOST": "/tmp/vtshow-datos", "VTSHOW_RESPALDOS_HOST": "/tmp/vtshow-respaldos"}

    def render(entorno):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            for k, v in entorno.items():
                f.write(f"{k}={v}\n")
            env_file = f.name
        try:
            r = subprocess.run(
                ["docker", "compose", "-f", str(DESPLIEGUE / "compose.yaml"), "--env-file", env_file,
                 "config", "--format", "json"],
                capture_output=True, text=True, env={**os.environ, **entorno})
        finally:
            os.unlink(env_file)
        if "is not a docker command" in r.stderr or "unknown shorthand flag" in r.stderr:
            pytest.skip("docker sin el plugin compose")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)["services"]["nucleo"]["ports"][0]

    puerto = render(base)
    assert puerto["host_ip"] == "0.0.0.0" and puerto["published"] == "8770", puerto
    puerto = render({**base, "VTSHOW_API_BIND": "100.64.0.9"})
    assert puerto["host_ip"] == "100.64.0.9", puerto
