"""La salida a Twitch (hito 7, #46): la clave desde los secretos, la autorización del manager y el relevo.

La clave de mentira de estas pruebas no sigue el formato de una de verdad a propósito: es un texto
inventado que no puede confundirse con una clave real ni disparar el escaneo de claves del repo.
"""
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from vtshow.pod import comandos as cmd
from vtshow.pod import twitch
from vtshow.pod.config import Config, ConfigPodInvalida

CLAVE = "clave_mentira_46_inventada"
DESTINO = "rtmps://live.twitch.tv/app"
HASTA_LEJOS = 4_102_444_800          # 2100-01-01: una autorización que no vence en estas pruebas


def archivos(tmp_path: Path, *, clave: str | None = CLAVE, hasta: float = HASTA_LEJOS) -> dict:
    """Los dos archivos de secretos de mentira y los argumentos de Config que apuntan a ellos."""
    salida = {}
    if clave is not None:
        ruta = tmp_path / "clave-twitch.txt"
        ruta.write_text(clave + "\n", "utf-8")
        salida["clave_archivo"] = str(ruta)
    if hasta is not None:
        ruta = tmp_path / "autorizacion.json"
        ruta.write_text(json.dumps({"personaje": "pixela", "hasta": hasta}), "utf-8")
        salida["autorizacion_archivo"] = str(ruta)
    return salida


def config_twitch(tmp_path: Path, **cambios) -> Config:
    base = {"destino": DESTINO, "permitir_remoto": True, **archivos(tmp_path)}
    base.update(cambios)
    return Config(**base)


def verificar_la_salida_exige_la_variable_la_clave_y_la_autorizacion(tmp_path: Path):
    # sin VTSHOW_POD_PERMITIR_REMOTO=1: la regla de siempre (destino no local)
    with pytest.raises(ConfigPodInvalida) as e:
        Config(destino=DESTINO, **archivos(tmp_path))
    assert e.value.codigo == "destino_no_local"
    # con la variable pero sin el archivo de la clave
    with pytest.raises(ConfigPodInvalida) as e:
        Config(destino=DESTINO, permitir_remoto=True, autorizacion_archivo=archivos(tmp_path)["autorizacion_archivo"])
    assert e.value.codigo == "sin_clave_twitch"
    # el archivo de la clave no existe, está vacío o no trae una clave
    for contenido in ("", "con espacios no vale", "corta"):
        ruta = tmp_path / "clave.txt"
        ruta.write_text(contenido, "utf-8")
        with pytest.raises(ConfigPodInvalida) as e:
            Config(destino=DESTINO, permitir_remoto=True, clave_archivo=str(ruta),
                   autorizacion_archivo=archivos(tmp_path)["autorizacion_archivo"])
        assert e.value.codigo == "sin_clave_twitch", contenido
    # con la clave pero sin la autorización del manager
    with pytest.raises(ConfigPodInvalida) as e:
        Config(destino=DESTINO, permitir_remoto=True, clave_archivo=archivos(tmp_path)["clave_archivo"])
    assert e.value.codigo == "sin_autorizacion"
    # la autorización existe pero ya venció
    vencida = tmp_path / "autorizacion-vencida.json"
    vencida.write_text(json.dumps({"personaje": "pixela", "hasta": 1_000_000}), "utf-8")
    with pytest.raises(ConfigPodInvalida) as e:
        Config(destino=DESTINO, permitir_remoto=True, clave_archivo=archivos(tmp_path)["clave_archivo"],
               autorizacion_archivo=str(vencida))
    assert e.value.codigo == "autorizacion_vencida"
    # con todo: sale
    c = config_twitch(tmp_path)
    assert c.en_twitch and c.destino == DESTINO


def test_la_salida_a_twitch_exige_la_variable_la_clave_y_la_autorizacion(tmp_path):
    verificar_la_salida_exige_la_variable_la_clave_y_la_autorizacion(tmp_path)


def verificar_el_destino_remoto_solo_puede_ser_twitch_y_sin_la_clave(tmp_path: Path):
    for destino in ("rtmps://a.rtmp.youtube.com/live2", "rtmp://live.twitch.tv/app",
                    "rtmps://live.twitch.tv/app/" + CLAVE, "rtmps://ejemplo.com/app",
                    "rtmps://live.twitch.tv/en_vivo", "rtmp://8.8.8.8/x"):
        with pytest.raises(ConfigPodInvalida) as e:
            config_twitch(tmp_path, destino=destino)
        assert e.value.codigo == "destino_remoto_invalido", destino
        assert CLAVE not in str(e.value)
    # los servidores de respaldo de la lista oficial también valen
    config_twitch(tmp_path, destino="rtmps://a.contribute.live-video.net/app")


def test_el_destino_remoto_solo_puede_ser_twitch_y_sin_la_clave(tmp_path):
    verificar_el_destino_remoto_solo_puede_ser_twitch_y_sin_la_clave(tmp_path)


def verificar_la_clave_no_sale_en_la_linea_de_ffmpeg(tmp_path: Path):
    c = config_twitch(tmp_path)
    a = cmd.argv_ffmpeg(c)
    assert all(CLAVE not in x for x in a), "la clave saldría en `ps`"
    assert all("twitch" not in x for x in a)
    destino = a[-1]
    assert destino.startswith("rtmp://127.0.0.1:") and destino.endswith("/" + twitch.marcador(CLAVE))
    assert twitch.marcador(CLAVE) != CLAVE and len(twitch.marcador(CLAVE)) == len(CLAVE)
    # el destino local de siempre no cambia
    assert cmd.argv_ffmpeg(Config())[-1] == "rtmp://mediamtx:1935/escena"


def test_la_clave_no_sale_en_la_linea_de_ffmpeg(tmp_path):
    verificar_la_clave_no_sale_en_la_linea_de_ffmpeg(tmp_path)


def test_la_configuracion_se_lee_del_entorno(tmp_path):
    a = archivos(tmp_path)
    c = Config.desde_entorno({"VTSHOW_POD_DESTINO": DESTINO, "VTSHOW_POD_PERMITIR_REMOTO": "1",
                              "VTSHOW_POD_CLAVE_ARCHIVO": a["clave_archivo"],
                              "VTSHOW_POD_AUTORIZACION_ARCHIVO": a["autorizacion_archivo"],
                              "VTSHOW_POD_RELE_PUERTO": "1937"})
    assert c.en_twitch and c.rele_puerto == 1937 and c.destino_ffmpeg.startswith("rtmp://127.0.0.1:1937/app/")


def test_el_marcador_no_es_la_clave_ni_sirve_para_sacarla():
    m = twitch.marcador(CLAVE)
    assert m != CLAVE and len(m) == len(CLAVE) and CLAVE not in m


# ── la sustitución y el relevo ──────────────────────────────────────

def verificar_el_sustituidor_cambia_el_marcador_por_la_clave():
    s = twitch.Sustituidor(b"MARCADOR", b"la-clave", ventana=64)
    # el marcador partido entre dos lecturas de la red: nada se suelta hasta saber si era el marcador
    partes = [s.alimentar(b"publish MARC"), s.alimentar(b"ADOR y mas"), s.vaciar()]
    assert b"".join(partes) == b"publish la-clave y mas"
    # pasada la ventana ya no se toca nada: lo que se parece al marcador dentro del video pasa tal cual
    s = twitch.Sustituidor(b"MARCADOR", b"la-clave", ventana=16)
    salida = s.alimentar(b"MARCADOR" + b"x" * 32) + s.alimentar(b"MARCADOR") + s.vaciar()
    assert salida.count(b"la-clave") == 1 and salida.endswith(b"MARCADOR")


def test_el_sustituidor_cambia_el_marcador_por_la_clave():
    verificar_el_sustituidor_cambia_el_marcador_por_la_clave()


def _servidor_falso() -> tuple[socket.socket, int, list[bytes]]:
    """Un «Twitch» de mentira en 127.0.0.1: guarda lo que recibe y contesta con un eco fijo."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    recibido: list[bytes] = []

    def atender():
        conn, _ = srv.accept()
        with conn:
            while True:
                datos = conn.recv(65536)
                if not datos:
                    break
                recibido.append(datos)
                conn.sendall(b"respuesta-del-ingesta")
    threading.Thread(target=atender, daemon=True).start()
    return srv, srv.getsockname()[1], recibido


def verificar_el_relevo_lleva_la_clave_y_solo_al_servidor():
    srv, puerto_remoto, recibido = _servidor_falso()
    with socket.socket() as s:                       # un puerto libre de verdad para el relevo
        s.bind(("127.0.0.1", 0))
        puerto_rele = s.getsockname()[1]
    rele = twitch.Rele(f"rtmp://127.0.0.1:{puerto_remoto}/app", CLAVE, puerto_rele)
    rele.iniciar()
    try:
        marcador = twitch.marcador(CLAVE).encode()
        with socket.create_connection(("127.0.0.1", rele.puerto), timeout=5) as cliente:
            cliente.sendall(b"connect rtmp://127.0.0.1/app publish " + marcador[:7])
            cliente.sendall(marcador[7:] + b" video...")
            respuesta = cliente.recv(1024)
        assert respuesta == b"respuesta-del-ingesta"
        time.sleep(0.2)
        junto = b"".join(recibido)
        assert CLAVE.encode() in junto and marcador not in junto, junto
        assert rele.url.endswith("/" + twitch.marcador(CLAVE)) and CLAVE not in rele.url
    finally:
        rele.detener()
        srv.close()


def test_el_relevo_lleva_la_clave_y_solo_al_servidor():
    verificar_el_relevo_lleva_la_clave_y_solo_al_servidor()
