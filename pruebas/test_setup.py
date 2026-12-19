"""`vtshow setup`: la instalación entera en una lista, sin imprimir nunca un secreto."""
import os
import stat

import pytest
import yaml

from vtshow.cli import main
from vtshow.instalacion import arreglar, bloquea, revisar

CANARIO = "sk-prueba-CANARIO-nunca-debe-salir-1234567890"   # «sk-prueba-»: la marca que el escaneo de keys del repo reconoce como falsa


def which_falso(nombre):
    return {"ffmpeg": "/usr/bin/ffmpeg", "docker": "/usr/bin/docker", "chromium": "/usr/bin/chromium"}.get(nombre)


def revisar_de(tmp_path, **kw):
    kw.setdefault("entorno", {})
    kw.setdefault("which", which_falso)
    kw.setdefault("puerto_libre", lambda p: True)
    kw.setdefault("version", lambda exe: "ffmpeg version 6.0 (falso)")
    kw.setdefault("sonda_pod", lambda docker: ("bien", "pod: 3 contenedor(es) de vtshow en marcha y sin unhealthy"))
    kw.setdefault("sonda_http", lambda p: False)
    return revisar(tmp_path / "datos", tmp_path / "personajes", **kw)


@pytest.fixture
def completo(tmp_path):
    """Una instalación completa y sana: datos, secretos 0600, tokens, personajes y keys con su forma."""
    datos = tmp_path / "datos"
    (datos / "secretos").mkdir(parents=True)
    (datos / "secretos" / "tokens.yaml").write_text(
        yaml.safe_dump({"tokens": [{"sha256": "a" * 64, "cliente": "muse", "personajes": ["pixela"]}]}),
        encoding="utf-8")
    (datos / "secretos" / "openai.yaml").write_text(f"api_key: {CANARIO}\n", encoding="utf-8")
    (datos / "secretos" / "elevenlabs.yaml").write_text("api_key: clave-de-voz-de-prueba\n", encoding="utf-8")
    if os.name == "posix":
        for p in (datos / "secretos").iterdir():
            p.chmod(0o600)
    (tmp_path / "personajes" / "pixela").mkdir(parents=True)
    return tmp_path


def test_instalacion_completa_sin_bloqueos(completo):
    lineas = revisar_de(completo)
    assert not bloquea(lineas), [t for e, t in lineas if e == "mal"]
    todo = "\n".join(t for _, t in lineas)
    assert "tokens: 1 guardado(s)" in todo and "muse" in todo
    assert "con la forma de OpenAI" in todo
    assert CANARIO not in todo


def test_cada_fallo_por_separado(tmp_path):
    """Un datos/ vacío: cada ✗ dice qué falta y cómo se arregla, y el conjunto bloquea."""
    lineas = revisar_de(tmp_path)
    assert bloquea(lineas)
    todo = "\n".join(t for _, t in lineas)
    assert "no existe la carpeta de datos" in todo
    assert "no hay tokens.yaml" in todo
    assert "no hay paquetes de personaje" in todo


def test_personajes_host_que_no_existe_bloquea(tmp_path):
    lineas = revisar_de(tmp_path, entorno={"VTSHOW_PERSONAJES_HOST": str(tmp_path / "no-hay")})
    malas = [t for e, t in lineas if e == "mal"]
    assert any("VTSHOW_PERSONAJES_HOST apunta a una carpeta que NO existe" in t for t in malas)


def test_sin_personajes_host_avisa_del_personaje_de_ejemplo(completo):
    lineas = revisar_de(completo)
    avisos = [t for e, t in lineas if e == "aviso"]
    assert any("arranca el personaje de ejemplo" in t for t in avisos)


@pytest.mark.skipif(os.name != "posix", reason="los permisos 0600 son de POSIX")
def test_secreto_con_permisos_abiertos_bloquea(completo):
    (completo / "datos" / "secretos" / "openai.yaml").chmod(0o644)
    lineas = revisar_de(completo)
    malas = [t for e, t in lineas if e == "mal"]
    assert any("openai.yaml tiene permisos 644" in t for t in malas)


def test_key_con_forma_de_otro_proveedor_bloquea(completo):
    (completo / "datos" / "secretos" / "openai.yaml").write_text("api_key: LLM_eso-es-de-meta\n", encoding="utf-8")
    lineas = revisar_de(completo)
    malas = [t for e, t in lineas if e == "mal"]
    assert any("no empieza como una key de OpenAI" in t for t in malas)
    assert "LLM_eso-es-de-meta" not in "\n".join(t for _, t in lineas)


def test_puerto_ocupado_por_el_propio_vtshow_no_bloquea(completo):
    """La instalación sana y corriendo: los puertos los tiene vtshow y setup no lo marca roto."""
    lineas = revisar_de(completo, puerto_libre=lambda p: False, sonda_http=lambda p: True)
    assert not bloquea(lineas)
    assert any("lo tiene el propio vtshow" in t for _, t in lineas)


def test_puerto_ocupado_por_otro_programa_es_aviso_no_bloqueo(completo):
    lineas = revisar_de(completo, puerto_libre=lambda p: p != 8770, sonda_http=lambda p: False)
    assert not bloquea(lineas)
    assert any(e == "aviso" and "8770" in t and "VTSHOW_PUERTO" in t for e, t in lineas)


def test_los_puertos_salen_del_entorno(completo):
    vistos = []

    def libre(p):
        vistos.append(p)
        return True

    revisar_de(completo, entorno={"VTSHOW_PUERTO": "9770"}, puerto_libre=libre)
    assert 9770 in vistos and 8770 not in vistos


def test_llave_sola_en_una_linea_se_acepta(completo):
    """El archivo con la llave sola, sin `api_key:`, es el que cargar_llave del Cerebro acepta."""
    (completo / "datos" / "secretos" / "openai.yaml").write_text(CANARIO + "\n", encoding="utf-8")
    lineas = revisar_de(completo)
    assert not bloquea(lineas)
    assert any("con la forma de OpenAI" in t for _, t in lineas)
    assert CANARIO not in "\n".join(t for _, t in lineas)


def test_llave_por_variable_de_entorno(completo, tmp_path):
    suelta = tmp_path / "llave-openai.txt"
    suelta.write_text(CANARIO + "\n", encoding="utf-8")
    (completo / "datos" / "secretos" / "openai.yaml").unlink()
    lineas = revisar_de(completo, entorno={"OPENAI_API_KEY_FILE": str(suelta)})
    assert any("con la forma de OpenAI" in t for _, t in lineas)
    assert CANARIO not in "\n".join(t for _, t in lineas)


def test_token_con_alcances_viejos_bloquea(completo):
    (completo / "datos" / "secretos" / "tokens.yaml").write_text(
        yaml.safe_dump({"tokens": [{"sha256": "b" * 64, "cliente": "cerebro", "personajes": ["pixela"],
                                    "alcances": ["cerebro"]}]}), encoding="utf-8")
    lineas = revisar_de(completo)
    malas = [t for e, t in lineas if e == "mal"]
    assert any("voz_precalentar" in t and "token nuevo" in t for t in malas)


def _docker_falso(tmp_path, filas):
    script = tmp_path / "docker"
    cuerpo = "\n".join(f"print({f!r})" for f in filas)
    script.write_text(f"#!/usr/bin/env python3\n{cuerpo}\n", encoding="utf-8")
    script.chmod(0o755)
    return str(script)


@pytest.mark.skipif(os.name != "posix", reason="el docker falso es un script ejecutable")
def test_pod_con_un_contenedor_salido_y_un_servicio_ausente(tmp_path):
    from vtshow.instalacion import _pod
    docker = _docker_falso(tmp_path, [
        "vtshow-v2-nucleo-1\tUp 2 hours (healthy)\tnucleo",
        "vtshow-v2-mcp-1\tExited (1) 3 minutes ago\tmcp",
    ])
    linea = _pod(docker)
    assert linea is not None and linea[0] == "mal"
    assert "ya salió" in linea[1] and "respaldo" in linea[1]


@pytest.mark.skipif(os.name != "posix", reason="el docker falso es un script ejecutable")
def test_pod_sano_con_los_servicios_esperados(tmp_path):
    from vtshow.instalacion import _pod
    docker = _docker_falso(tmp_path, [
        "vtshow-v2-nucleo-1\tUp 2 hours (healthy)\tnucleo",
        "vtshow-v2-mcp-1\tUp 2 hours (healthy)\tmcp",
        "vtshow-v2-respaldo-1\tUp 2 hours\trespaldo",
    ])
    linea = _pod(docker)
    assert linea is not None and linea[0] == "bien"


def test_setup_lee_el_env_file_de_compose(completo, tmp_path, capsys, monkeypatch):
    env_file = tmp_path / "instalacion.env"
    env_file.write_text(f"VTSHOW_DATOS_HOST={completo / 'datos'}\n"
                        f"VTSHOW_PERSONAJES_HOST={completo / 'personajes'}\n", encoding="utf-8")
    monkeypatch.delenv("VTSHOW_DATOS", raising=False)
    monkeypatch.delenv("VTSHOW_DATOS_HOST", raising=False)
    monkeypatch.chdir(tmp_path)
    codigo = main(["setup", "--env-file", str(env_file)])
    salida = capsys.readouterr().out
    assert codigo == 0, salida
    assert "VTSHOW_PERSONAJES_HOST: 1 paquete(s)" in salida
    assert CANARIO not in salida


def test_arreglar_sin_terminal_no_truena(completo, capsys, monkeypatch):
    monkeypatch.setenv("VTSHOW_DATOS", str(completo / "datos"))
    monkeypatch.setenv("VTSHOW_PERSONAJES", str(completo / "personajes"))

    def sin_terminal(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", sin_terminal)
    assert main(["setup", "--arreglar"]) == 0
    assert "sin arreglos" in capsys.readouterr().out


def test_sin_docker_es_aviso_no_bloqueo(completo):
    lineas = revisar_de(completo, which=lambda n: {"ffmpeg": "/usr/bin/ffmpeg"}.get(n),
                        version=lambda exe: "ffmpeg version 6.0 (falso)")
    assert not bloquea(lineas)
    assert any(e == "aviso" and "sin Docker" in t for e, t in lineas)


def test_ningun_secreto_sale_en_la_salida_del_comando(completo, capsys, monkeypatch):
    monkeypatch.setenv("VTSHOW_DATOS", str(completo / "datos"))
    monkeypatch.setenv("VTSHOW_PERSONAJES", str(completo / "personajes"))
    codigo = main(["setup"])
    salida = capsys.readouterr().out
    assert codigo == 0
    assert "✓" in salida
    assert CANARIO not in salida and "clave-de-voz-de-prueba" not in salida


def test_el_comando_sale_con_error_si_algo_bloquea(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("VTSHOW_DATOS", str(tmp_path / "datos"))
    monkeypatch.setenv("VTSHOW_PERSONAJES", str(tmp_path / "personajes"))
    assert main(["setup"]) == 1
    assert "✗" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "posix", reason="los permisos 0600 son de POSIX")
def test_arreglar_solo_lo_seguro(tmp_path):
    datos = tmp_path / "datos"
    hechos = arreglar(datos)
    assert datos.is_dir() and (datos / "secretos").is_dir() and hechos
    if os.name == "posix":
        assert stat.S_IMODE((datos / "secretos").stat().st_mode) == 0o700
    secreto = datos / "secretos" / "openai.yaml"
    secreto.write_text(f"api_key: {CANARIO}\n", encoding="utf-8")
    secreto.chmod(0o644)
    hechos = arreglar(datos)
    assert stat.S_IMODE(secreto.stat().st_mode) == 0o600
    assert any("0600" in h for h in hechos)
    # Y nunca crea la carpeta de personajes del host: un directorio vacío ahí escondería el error.
    assert not (tmp_path / "no-hay").exists()


def test_arreglar_por_cli_exige_confirmacion(completo, capsys, monkeypatch):
    datos = completo / "datos"
    secreto = datos / "secretos" / "openai.yaml"
    if os.name == "posix":
        secreto.chmod(0o644)
    monkeypatch.setenv("VTSHOW_DATOS", str(datos))
    monkeypatch.setenv("VTSHOW_PERSONAJES", str(completo / "personajes"))
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert main(["setup", "--arreglar"]) == (1 if os.name == "posix" else 0)
    assert "sin arreglos" in capsys.readouterr().out
    if os.name == "posix":
        assert stat.S_IMODE(secreto.stat().st_mode) == 0o644   # sin el sí, no se toca nada
    monkeypatch.setattr("builtins.input", lambda prompt="": "s")
    assert main(["setup", "--arreglar"]) == 0
    if os.name == "posix":
        assert stat.S_IMODE(secreto.stat().st_mode) == 0o600
