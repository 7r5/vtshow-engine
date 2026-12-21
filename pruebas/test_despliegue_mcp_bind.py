"""La interfaz donde se publica el MCP del NAS se elige en .env (#67).

Sin `VTSHOW_MCP_BIND`, el MCP se sigue publicando SOLO en 127.0.0.1: es el
comportamiento de siempre y el seguro. La variable existe porque un cloudflared
que llega por la IP del NAS no alcanza un puerto atado a 127.0.0.1, y la salida
no puede ser editar el compose a mano en el NAS (un `git reset --hard` lo
borraría en silencio). Con cualquier interfaz, el MCP exige token igual.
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

MAPEO_MCP = COMPOSE["services"]["mcp"]["ports"][0]


def _expandir(texto, entorno):
    """La interpolación de compose que usa el mapeo: ${VAR} y ${VAR:-defecto}."""
    def al_expandir(m):
        nombre, defecto = m.group(1), m.group(2)
        return entorno.get(nombre) or (defecto if defecto is not None else "")
    return re.sub(r"\$\{([A-Z_]+)(?::-([^}]*))?\}", al_expandir, texto)


def verificar_sin_la_variable_el_mcp_solo_se_publica_en_local():
    assert MAPEO_MCP.startswith("${VTSHOW_MCP_BIND:-127.0.0.1}:"), MAPEO_MCP
    render = _expandir(MAPEO_MCP, {})
    assert render == "127.0.0.1:8781:8771", render


def test_sin_la_variable_el_mcp_solo_se_publica_en_local():
    verificar_sin_la_variable_el_mcp_solo_se_publica_en_local()


def test_la_variable_cambia_la_interfaz_de_verdad():
    render = _expandir(MAPEO_MCP, {"VTSHOW_MCP_BIND": "192.0.2.9"})
    assert render == "192.0.2.9:8781:8771", render
    render = _expandir(MAPEO_MCP, {"VTSHOW_MCP_BIND": "192.0.2.9", "VTSHOW_MCP_PUERTO": "9999"})
    assert render == "192.0.2.9:9999:8771", render


def test_ningun_servicio_publica_el_mcp_fijo_ni_en_todas_las_interfaces():
    texto = (DESPLIEGUE / "compose.yaml").read_text("utf-8")
    sin_comentarios = re.sub(r"(?m)^\s*#.*$", "", texto)
    assert "127.0.0.1:${VTSHOW_MCP_PUERTO" not in sin_comentarios, "el bind fijo volvió: la variable ya no manda"
    # La única excepción es la API del Núcleo: su 0.0.0.0 por defecto es el comportamiento de siempre, elegible con
    # VTSHOW_API_BIND (#131, ver pruebas/test_despliegue_api_bind.py). Ningún otro servicio publica así.
    for nombre, servicio in COMPOSE["services"].items():
        if nombre == "nucleo":
            continue
        for mapeo in servicio.get("ports", []):
            assert "0.0.0.0" not in str(mapeo), f"{nombre} publica en todas las interfaces por defecto: {mapeo}"


def test_el_env_ejemplo_documenta_la_variable_con_el_defecto_seguro():
    linea = next((l for l in ENV_EJEMPLO.splitlines() if l.startswith("VTSHOW_MCP_BIND=")), "")
    assert linea.startswith("VTSHOW_MCP_BIND=127.0.0.1"), linea or "falta VTSHOW_MCP_BIND en .env.ejemplo"


def test_la_doc_dice_cuando_cada_interfaz_y_que_el_mcp_siempre_exige_token():
    assert "VTSHOW_MCP_BIND" in DOC
    assert "red del host" in DOC and "IP del NAS" in DOC
    assert "siempre exige token" in DOC


def test_con_docker_el_defecto_renderiza_solo_local_y_la_variable_manda():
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
        return json.loads(r.stdout)["services"]["mcp"]["ports"][0]

    puerto = render(base)
    assert puerto["host_ip"] == "127.0.0.1" and puerto["published"] == "8781", puerto
    puerto = render({**base, "VTSHOW_MCP_BIND": "192.0.2.9"})
    assert puerto["host_ip"] == "192.0.2.9", puerto
