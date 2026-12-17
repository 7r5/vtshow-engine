"""Los archivos de despliegue del pod: que digan lo que el criterio del hito necesita que digan."""
import configparser
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from vtshow.pod.config import es_destino_local

RAIZ = Path(__file__).resolve().parents[1]
POD = RAIZ / "despliegue" / "pod"
COMPOSE = yaml.safe_load((POD / "compose.yaml").read_text("utf-8"))
MEDIAMTX = yaml.safe_load((POD / "mediamtx.yml").read_text("utf-8"))
DOCKERFILE = (POD / "Dockerfile").read_text("utf-8")


def verificar_el_pod_no_tiene_limites_que_falseen_la_medicion():
    pod = COMPOSE["services"]["pod"]
    prohibidos = {"cpus", "cpu_count", "cpu_percent", "cpu_quota", "cpu_shares", "cpuset", "mem_limit", "memswap_limit", "mem_reservation"}
    assert not prohibidos & set(pod), "un tope de CPU o de memoria falsearía la medición (se vería «bien» porque lo ahogaron)"
    assert "resources" not in (pod.get("deploy") or {})


def test_el_pod_no_tiene_limites_que_falseen_la_medicion():
    verificar_el_pod_no_tiene_limites_que_falseen_la_medicion()


def test_el_destino_del_compose_es_local_y_nunca_twitch():
    destino = COMPOSE["services"]["pod"]["environment"]["VTSHOW_POD_DESTINO"]
    assert es_destino_local(destino) and "twitch" not in destino.lower()
    texto = (POD / "compose.yaml").read_text("utf-8")
    assert "VTSHOW_POD_PERMITIR_REMOTO" not in re.sub(r"(?m)^\s*#.*$", "", texto)       # ni descomentado
    assert not re.search(r"live_\d+_", texto)                                           # ninguna clave de Twitch


def test_solo_el_rtmp_sale_y_solo_a_la_propia_pc():
    puertos = COMPOSE["services"]["mediamtx"]["ports"]
    assert len(puertos) == 1 and puertos[0].startswith("127.0.0.1:") and puertos[0].endswith(":1935")
    assert "ports" not in COMPOSE["services"]["pod"]
    assert not any("9997" in str(p) for p in puertos), "la API de MediaMTX no se publica"


def test_mediamtx_va_con_version_fija():
    imagen = COMPOSE["services"]["mediamtx"]["image"]
    assert re.search(r":-bluenviron/mediamtx:\d+\.\d+\.\d+\}", imagen), imagen
    assert "latest" not in imagen


def test_chromium_tiene_memoria_compartida_de_sobra():
    assert COMPOSE["services"]["pod"]["shm_size"] in ("1gb", "1g", "2gb", "2g")


def test_la_medicion_se_guarda_fuera_del_contenedor():
    assert any(v.endswith(":/medicion") for v in COMPOSE["services"]["pod"]["volumes"])
    assert "despliegue/pod/medicion/" in (RAIZ / ".gitignore").read_text("utf-8")


def test_el_compose_es_valido_para_docker():
    if shutil.which("docker") is None:
        pytest.skip("no hay docker")
    r = subprocess.run(["docker", "compose", "-f", str(POD / "compose.yaml"), "config", "-q"], capture_output=True, text=True)
    if "unknown shorthand flag" in r.stderr or "is not a docker command" in r.stderr:
        pytest.skip("docker sin el plugin compose")
    assert r.returncode == 0, r.stderr


def test_mediamtx_solo_habla_rtmp_y_deja_a_la_api_a_la_red_de_docker():
    for protocolo in ("rtsp", "hls", "webrtc", "srt"):
        assert MEDIAMTX[protocolo] in (False, "no"), f"{protocolo} sigue prendido"
    assert MEDIAMTX["rtmp"] in (True, "yes") and MEDIAMTX["api"] in (True, "yes")
    assert "escena" in MEDIAMTX["paths"]
    # por defecto la API solo se deja usar desde 127.0.0.1 y el medidor llega desde otro contenedor
    acciones = {p["action"] for u in MEDIAMTX["authInternalUsers"] if u["user"] == "any" for p in u["permissions"]}
    assert {"publish", "read", "api"} <= acciones


def test_la_imagen_es_sin_root_y_se_cuida_sola():
    assert re.search(r"(?m)^USER vtshow$", DOCKERFILE)
    assert re.search(r"(?m)^HEALTHCHECK .*vtshow.*pod.*salud", DOCKERFILE)
    assert 'ENTRYPOINT ["tini"' in DOCKERFILE and 'CMD ["vtshow", "pod", "servir"]' in DOCKERFILE


def test_la_imagen_trae_todo_lo_que_el_pod_ejecuta():
    from vtshow.pod import comandos as cmd
    from vtshow.pod.config import Config
    paquetes = set(re.search(r"apt-get install[^\n]*\\\n((?:\s+[^\n]*\\\n)*\s+[^\n]*)", DOCKERFILE).group(0).replace("\\", " ").split())
    # cada programa que el pod lanza o consulta tiene su paquete (ffprobe y ffmpeg son del mismo)
    for programa, paquete in (("Xvfb", "xvfb"), ("xdpyinfo", "x11-utils"), ("pulseaudio", "pulseaudio"), ("pactl", "pulseaudio-utils"),
                              ("chromium", "chromium"), ("ffmpeg", "ffmpeg")):
        assert paquete in paquetes, f"falta el paquete {paquete} (para {programa})"
    c = Config()
    usados = {cmd.argv_xvfb(c)[0], cmd.argv_pulseaudio(c)[0], cmd.argv_chromium(c)[0], cmd.argv_ffmpeg(c)[0]}
    assert usados == {"Xvfb", "pulseaudio", "chromium", "ffmpeg"}


def test_el_dockerfile_copia_lo_que_instala():
    """Si el Dockerfile copiara solo parte del paquete, el pod arrancaría sin escena o sin CLI."""
    assert "COPY pyproject.toml" in DOCKERFILE and "COPY vtshow ./vtshow" in DOCKERFILE


def test_el_wslconfig_de_ejemplo_se_lee_y_pone_limites():
    c = configparser.ConfigParser()
    c.read(POD / "wslconfig.ejemplo", encoding="utf-8")
    assert {"memory", "processors"} <= set(c["wsl2"])
    assert re.fullmatch(r"\d+GB", c["wsl2"]["memory"]) and int(c["wsl2"]["processors"]) >= 4
    # estas dos son experimentales: en [wsl2] WSL las ignora sin avisar
    assert "automemoryreclaim" not in c["wsl2"] and {"automemoryreclaim", "sparsevhd"} <= set(c["experimental"])


def test_los_archivos_del_pod_no_se_convierten_a_crlf():
    attrs = (RAIZ / ".gitattributes").read_text("utf-8")
    assert re.search(r"despliegue/pod/\*\*\s+text eol=lf", attrs) and re.search(r"vtshow/pod/\*\*\s+text eol=lf", attrs)
    for ruta in list(POD.iterdir()) + list((RAIZ / "vtshow" / "pod").rglob("*.*")):
        if ruta.is_file() and ruta.suffix in {".py", ".yml", ".yaml", ".js", ".html", ""}:
            assert b"\r\n" not in ruta.read_bytes(), f"{ruta} trae CRLF"
