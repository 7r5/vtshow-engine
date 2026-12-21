"""Los archivos de despliegue del pod: que digan lo que el criterio del hito necesita que digan."""
import configparser
import os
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


def test_el_corte_vive_en_un_volumen_y_el_pod_vuelve_tras_reiniciar_la_pc():
    """Re-review del #112: con el corte en la carpeta de ejecución, `vtshow pod reanudar`
    no se podía correr con el contenedor detenido (docker exec no corre en uno detenido y
    `compose run` tiene su propio /run/vtshow). El corte va en un volumen compartido con
    los contenedores de un solo uso, y el servicio vuelve a unless-stopped: tras reiniciar
    la PC el pod vuelve solo (y si hay corte pedido, arranca, lo ve y no transmite)."""
    pod = COMPOSE["services"]["pod"]
    assert pod["restart"] == "unless-stopped"
    assert pod["environment"]["VTSHOW_POD_CORTE_DIR"] == "/corte"
    assert any(v.endswith(":/corte") for v in pod["volumes"]), "el corte no está en un volumen"
    assert "corte" in (COMPOSE.get("volumes") or {}), "el volumen del corte no está declarado"
    assert "/corte" in DOCKERFILE, "la imagen no crea /corte (el volumen heredaría otro dueño)"


def test_chromium_tiene_descriptores_de_sobra():
    # El ulimits MITIGA una fuga de descriptores y no la corrige: la página del show abre ~250 por
    # minuto y el renderer no los suelta. El límite blando de 1024 del Docker CE de WSL solo hacía
    # visible la fuga en minutos (sin descriptores no puede crear memoria compartida, «Too many
    # open files», y Chromium se cae con SIGTRAP, issue #19); con 1048576 el tope se vuelve a
    # agotar en ~70 h de Chromium continuo (1048576 / 250 / 60). La fuga se busca en el issue #116.
    nofile = COMPOSE["services"]["pod"]["ulimits"]["nofile"]
    assert nofile["soft"] >= 1048576 and nofile["hard"] >= nofile["soft"]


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


# ── las escenas y el avatar de un personaje dentro del pod (hito 3) ──

ESCENAS = yaml.safe_load((POD / "compose.escenas.yaml").read_text("utf-8"))
TEXTO_ESCENAS = (POD / "compose.escenas.yaml").read_text("utf-8")


def test_el_compose_de_las_escenas_solo_toca_al_pod():
    assert set(ESCENAS) == {"services"} and set(ESCENAS["services"]) == {"pod"}
    assert set(ESCENAS["services"]["pod"]) == {"environment", "volumes"}, "ni puertos, ni límites, ni nada más"
    assert not {"ports", "cpus", "mem_limit", "privileged", "cap_add", "network_mode"} & set(ESCENAS["services"]["pod"])


def verificar_personajes_y_arte_entran_solo_de_lectura_y_deben_existir():
    montajes = ESCENAS["services"]["pod"]["volumes"]
    assert {m["target"] for m in montajes} == {"/app/personajes", "/datos/arte", "/datos/personajes/${VTSHOW_PERSONAJE}/canciones",
                                               "/datos/personajes/${VTSHOW_PERSONAJE}/voz"}
    for m in montajes:
        if m["target"].endswith("/voz"):
            continue        # la carpeta de la voz del Conductor es de escritura a propósito: la cuida su propia verificación
        assert m["type"] == "bind" and m["read_only"] is True, m
        assert m["bind"] == {"create_host_path": False}, "una ruta que falta no debe crearse vacía: el pod saldría con la escena a medias"


def verificar_la_voz_del_conductor_entra_por_su_carpeta_y_es_de_escritura():
    """El Conductor deja el WAV de cada línea en `<personaje>/voz/` y la página del avatar lo sirve en
    `/audio/voz/…`: es la única carpeta de escritura del pod, es solo esa (ni `datos/` ni la del personaje
    entera) y nace vacía a propósito, porque es una salida y no un insumo del show."""
    montajes = {m["target"]: m for m in ESCENAS["services"]["pod"]["volumes"]}
    m = montajes["/datos/personajes/${VTSHOW_PERSONAJE}/voz"]
    assert m["type"] == "bind" and not m.get("read_only"), "si la voz entrara en solo lectura, el Conductor no podría decir ni una línea"
    assert m["bind"] == {"create_host_path": True}
    assert m["source"].startswith("${VTSHOW_VOZ_HOST:-"), "su carpeta se puede mover con VTSHOW_VOZ_HOST, con un defecto junto al compose"


def test_la_voz_del_conductor_entra_por_su_carpeta_y_es_de_escritura():
    verificar_la_voz_del_conductor_entra_por_su_carpeta_y_es_de_escritura()


def test_personajes_y_arte_entran_solo_de_lectura_y_deben_existir():
    verificar_personajes_y_arte_entran_solo_de_lectura_y_deben_existir()


def verificar_del_disco_de_datos_solo_entra_el_arte_y_nunca_los_secretos():
    """`datos/` del NAS lleva las bases, la voz y las API keys. El pod muestra páginas web: solo ve el arte."""
    destinos = [m["target"] for m in ESCENAS["services"]["pod"]["volumes"]]
    assert "/datos" not in destinos and "/datos/secretos" not in destinos
    assert not re.search(r"secretos|openai|meta\.yaml", re.sub(r"(?m)^\s*#.*$", "", TEXTO_ESCENAS))


def test_del_disco_de_datos_solo_entra_el_arte_y_nunca_los_secretos():
    verificar_del_disco_de_datos_solo_entra_el_arte_y_nunca_los_secretos()


def verificar_las_canciones_entran_por_su_carpeta_y_solo_ella():
    """Las canciones cocinadas viven en `datos/personajes/<slug>/canciones` y la `ref` de la fila es relativa a la
    carpeta del personaje (`canciones/…`): el montaje las deja justo ahí, en solo lectura, y es obligatorio.
    Ni `datos/` entera ni la carpeta del personaje entera (ahí va también la voz del personaje)."""
    montajes = {m["target"]: m for m in ESCENAS["services"]["pod"]["volumes"]}
    assert "/datos/personajes/${VTSHOW_PERSONAJE}/canciones" in montajes, "las canciones no entran al pod: la página no puede cantar"
    m = montajes["/datos/personajes/${VTSHOW_PERSONAJE}/canciones"]
    assert m["source"].startswith("${VTSHOW_CANCIONES_HOST:?"), "sin la carpeta de canciones el pod no puede cantar: es obligatoria, como el arte"
    assert m["type"] == "bind" and m["read_only"] is True and m["bind"] == {"create_host_path": False}
    assert not {"/datos", "/datos/personajes", "/datos/personajes/${VTSHOW_PERSONAJE}"} & set(montajes), \
        "solo entra la carpeta de canciones, no su carpeta madre ni `datos/`"


def test_las_canciones_entran_por_su_carpeta_y_solo_ella():
    verificar_las_canciones_entran_por_su_carpeta_y_solo_ella()


def test_el_personaje_y_el_arte_son_obligatorios_y_el_personaje_se_pide_al_motor_sin_nombrarlo():
    entorno = ESCENAS["services"]["pod"]["environment"]
    montajes = {m["target"]: m["source"] for m in ESCENAS["services"]["pod"]["volumes"]}
    assert montajes["/datos/arte"].startswith("${VTSHOW_ARTE_HOST:?")
    assert montajes["/app/personajes"].startswith("${VTSHOW_PERSONAJES_HOST:-")
    # los personajes los carga el motor de estas carpetas, no de rutas propias del pod
    assert entorno["VTSHOW_PERSONAJES"] == "/app/personajes" and entorno["VTSHOW_DATOS"] == "/datos"
    assert re.fullmatch(r"vtshow escenas servir --personaje \$\{VTSHOW_PERSONAJE:\?[^}]+\}", entorno["VTSHOW_POD_ESCENA_CMD"])


def verificar_el_pod_transmite_la_pagina_que_sirve_el_motor_y_con_la_marca_de_desfase():
    from urllib.parse import urlsplit
    from vtshow.cli import crear_parser
    entorno = ESCENAS["services"]["pod"]["environment"]
    por_defecto = re.fullmatch(r"\$\{VTSHOW_POD_ESCENA_URL:-([^}]+)\}", entorno["VTSHOW_POD_ESCENA_URL"]).group(1)
    url = urlsplit(por_defecto)
    args = crear_parser().parse_args(["escenas", "servir", "--personaje", "x"])
    assert (url.hostname, url.port) == (args.host, args.puerto), "el pod abriría una página que nadie sirve"
    assert "medir=1" in url.query, "sin la marca, vtshow pod medir no puede medir el desfase y el veredicto queda no concluyente"


def test_el_pod_transmite_la_pagina_que_sirve_el_motor_y_con_la_marca_de_desfase():
    verificar_el_pod_transmite_la_pagina_que_sirve_el_motor_y_con_la_marca_de_desfase()


def verificar_el_compose_de_las_escenas_no_pone_limites_que_falseen_la_medicion():
    assert not {"cpus", "mem_limit", "cpu_quota", "memswap_limit", "cpu_shares", "mem_reservation"} & set(ESCENAS["services"]["pod"])


def test_la_espera_de_arranque_por_defecto_es_la_del_pod():
    """Subirla es la salida si el arte tarda en verificarse; pero sin tocarla no debe cambiar el comportamiento del pod."""
    from vtshow.pod.config import Config
    entorno = ESCENAS["services"]["pod"]["environment"]
    por_defecto = re.fullmatch(r"\$\{VTSHOW_POD_ESPERA_ARRANQUE_S:-(\d+)\}", entorno["VTSHOW_POD_ESPERA_ARRANQUE_S"]).group(1)
    assert float(por_defecto) == Config().espera_arranque_s


def test_el_compose_de_las_escenas_no_pone_limites_que_falseen_la_medicion():
    verificar_el_compose_de_las_escenas_no_pone_limites_que_falseen_la_medicion()
    verificar_el_pod_no_tiene_limites_que_falseen_la_medicion()


def test_el_compose_de_las_escenas_no_trae_la_clave_ni_el_destino_de_twitch():
    assert "VTSHOW_POD_DESTINO" not in ESCENAS["services"]["pod"]["environment"], "el destino local lo fija el compose del hito 2"
    assert "VTSHOW_POD_PERMITIR_REMOTO" not in re.sub(r"(?m)^\s*#.*$", "", TEXTO_ESCENAS)


def test_los_dos_compose_juntos_son_validos_para_docker():
    if shutil.which("docker") is None:
        pytest.skip("no hay docker")
    env = {**os.environ, "VTSHOW_PERSONAJE": "pixela", "VTSHOW_ARTE_HOST": str(RAIZ), "VTSHOW_CANCIONES_HOST": str(RAIZ)}
    r = subprocess.run(["docker", "compose", "-f", str(POD / "compose.yaml"), "-f", str(POD / "compose.escenas.yaml"), "config", "-q"],
                       capture_output=True, text=True, env=env)
    if "unknown shorthand flag" in r.stderr or "is not a docker command" in r.stderr:
        pytest.skip("docker sin el plugin compose")
    assert r.returncode == 0, r.stderr
