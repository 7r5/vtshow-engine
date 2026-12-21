"""El repartidor del pod (issue #100): una sola codificación que se copia a los dos relés.

Los «relés» de mentira son dos `IngestFalso` de `test_pod_twitch` (RTMP de verdad): el
repartidor les habla como cliente a través de su handshake, así que lo que cada ingest parsea
es lo que su relé de verdad recibiría. La fuente de mentira habla RTMP como FFmpeg.
"""
import socket
import threading
import time

import pytest

from test_pod_twitch import (MARCADOR, IngestFalso, amf_cadena, amf_numero, amf_objeto,
                             comando_amf, esperar, leer_n, puerto_libre, trocear)
from vtshow.pod.reparto import Repartidor


class DestinoFalso:
    """Un relé de mentira que se puede apagar y volver a encender en el MISMO puerto."""

    def __init__(self, puerto: int):
        self.puerto = puerto
        self.ingest = None
        self.hilo = None

    def encender(self):
        ingest = IngestFalso.__new__(IngestFalso)
        ingest.puerto = self.puerto
        ingest.recibido = bytearray()
        from test_pod_twitch import ParserRtmp
        ingest.parser = ParserRtmp()
        ingest.conexiones = []
        ingest._oidor = socket.socket()
        ingest._oidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        for _ in range(50):                       # el puerto del «apagado» tarda un instante en soltarse
            try:
                ingest._oidor.bind(("127.0.0.1", self.puerto))
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise
        ingest._oidor.listen(4)
        ingest._oidor.settimeout(0.25)
        ingest._parar = threading.Event()
        ingest.hilo = threading.Thread(target=ingest._servir, daemon=True)
        ingest.iniciar()
        self.ingest = ingest
        return ingest

    def apagar(self):
        if self.ingest is not None:
            self.ingest.detener()
            self.ingest = None


@pytest.fixture
def escenario():
    tw = DestinoFalso(puerto_libre())
    tw.encender()
    yt = DestinoFalso(puerto_libre())
    yt.encender()
    repartidor = Repartidor(puerto=puerto_libre(),
                            destinos={"twitch": tw.puerto, "youtube": yt.puerto},
                            principal="twitch", registrar=lambda texto: None,
                            espera_principal_s=3.0, reconexion_min_s=0.2, reconexion_max_s=0.5)
    repartidor.iniciar()
    yield repartidor, tw, yt
    repartidor.detener()
    tw.apagar()
    yt.apagar()


def fuente(repartidor: Repartidor) -> socket.socket:
    """La fuente de mentira (FFmpeg): handshake pregunta-respuesta contra el repartidor."""
    s = socket.create_connection(("127.0.0.1", repartidor.puerto), timeout=5)
    s.sendall(b"\x03" + bytes(1536))
    leer_n(s, 1537 + 1536)
    s.sendall(bytes(1536))
    return s


def comandos_fuente(s: socket.socket, playpath: str = MARCADOR) -> None:
    app = amf_objeto({"app": amf_cadena("app"), "tcUrl": amf_cadena("rtmp://127.0.0.1/app"),
                      "type": amf_cadena("nonprivate")})
    s.sendall(trocear(3, 20, 0, comando_amf("connect", app)))
    s.sendall(trocear(3, 20, 0, comando_amf("releaseStream", amf_cadena(playpath))))
    s.sendall(trocear(3, 20, 0, comando_amf("createStream")))
    s.sendall(trocear(8, 20, 1, comando_amf("publish", amf_cadena(playpath))))


def mensajes_av(s: socket.socket, n: int, marca: int = 0) -> None:
    for i in range(n):
        s.sendall(trocear(8, 9, 1, b"\xaf\x01" + bytes([i]) * 20))   # video de mentira
        s.sendall(trocear(7, 8, 1, b"\xaf\x01" + bytes([i]) * 10))   # audio de mentira


def av_recibidos(ingest) -> int:
    return sum(1 for tipo, *_ in ingest.parser.mensajes if tipo in (8, 9))


def test_los_dos_destinos_reciben_el_mismo_flujo_de_una_sola_fuente(escenario):
    repartidor, tw, yt = escenario
    s = fuente(repartidor)
    comandos_fuente(s)
    mensajes_av(s, 5)
    assert esperar(lambda: av_recibidos(tw.ingest) >= 10)
    assert esperar(lambda: av_recibidos(yt.ingest) >= 10)
    for ingest in (tw.ingest, yt.ingest):
        nombres = [n for n, _ in ingest.comandos()]
        assert nombres[:4] == ["connect", "releaseStream", "createStream", "publish"]
    s.close()


def test_si_youtube_se_cae_twitch_sigue_y_la_fuente_no_se_cierra(escenario):
    repartidor, tw, yt = escenario
    s = fuente(repartidor)
    comandos_fuente(s)
    mensajes_av(s, 3)
    assert esperar(lambda: av_recibidos(yt.ingest) >= 6)
    yt.apagar()
    mensajes_av(s, 4)
    assert esperar(lambda: av_recibidos(tw.ingest) >= 14)
    s.sendall(trocear(7, 8, 1, b"\xaf\x01sigue"))          # la fuente sigue viva y mandando
    assert esperar(lambda: av_recibidos(tw.ingest) >= 15)
    s.close()


def test_cuando_youtube_vuelve_recibe_el_preambulo_y_el_vivo(escenario):
    repartidor, tw, yt = escenario
    s = fuente(repartidor)
    comandos_fuente(s)
    mensajes_av(s, 3)
    assert esperar(lambda: av_recibidos(yt.ingest) >= 6)
    yt.apagar()
    mensajes_av(s, 3)
    yt.encender()
    assert esperar(lambda: yt.ingest is not None and av_recibidos(yt.ingest) >= 1)
    nombres = [n for n, _ in yt.ingest.comandos()]
    assert nombres[:1] == ["connect"], "al volver recibe primero el preámbulo de la sesión"
    mensajes_av(s, 2)
    assert esperar(lambda: av_recibidos(yt.ingest) >= 5)
    s.close()


CABECERA_VIDEO = b"\x17\x00CABECERA-VIDEO"
CABECERA_AUDIO = b"\xaf\x00CABECERA-AUDIO"


def _fuente_con_cabeceras_como_ffmpeg(s: socket.socket) -> None:
    """El orden real del muxer FLV de FFmpeg: metadata, cabecera del video, cabecera del audio, cuadros."""
    s.sendall(trocear(4, 18, 1, b"\x02\x00\x0aonMetaData"))
    s.sendall(trocear(8, 9, 1, CABECERA_VIDEO))
    s.sendall(trocear(7, 8, 1, CABECERA_AUDIO))


def verificar_youtube_reconectado_recibe_las_cabeceras_de_video_y_de_audio():
    """Sin la cabecera del audio, YouTube reconectado recibe audio sin configuración: se queda sin sonido
    hasta que el pod se reinicie."""
    repartidor, tw, yt = _escenario_propio()
    try:
        s = fuente(repartidor)
        comandos_fuente(s)
        _fuente_con_cabeceras_como_ffmpeg(s)
        mensajes_av(s, 3)
        assert esperar(lambda: av_recibidos(yt.ingest) >= 8)
        yt.apagar()
        mensajes_av(s, 3)
        nuevo = yt.encender()
        assert esperar(lambda: av_recibidos(nuevo) >= 2), "al volver recibe el preámbulo"
        mensajes_av(s, 2)
        assert esperar(lambda: av_recibidos(nuevo) >= 6), "y sigue con el vivo"
        cargas = [p for tipo, p, *_ in nuevo.parser.mensajes if tipo in (8, 9)]
        assert CABECERA_VIDEO in cargas, "al volver recibe la cabecera del video"
        assert CABECERA_AUDIO in cargas, "al volver recibe la cabecera del audio"
        s.close()
    finally:
        repartidor.detener()
        tw.apagar()
        yt.apagar()


def verificar_un_destino_que_cierra_con_la_fuente_callada_se_reconecta():
    """YouTube cierra justo después del último mensaje de la fuente: el repartidor se entera por el cierre, no
    solo al fallar el siguiente envío, y reconecta sin esperar a que la fuente vuelva a mandar."""
    repartidor, tw, yt = _escenario_propio()
    try:
        s = fuente(repartidor)
        comandos_fuente(s)
        _fuente_con_cabeceras_como_ffmpeg(s)
        mensajes_av(s, 2)
        assert esperar(lambda: av_recibidos(yt.ingest) >= 6)
        # YouTube cierra de verdad (FIN al instante: `close()` desde otro hilo no despierta el `recv` del ingest
        # de mentira, y su cierre solo llegaba con el siguiente envío) y la fuente no manda nada más.
        for conexion in list(yt.ingest.conexiones):
            conexion.shutdown(socket.SHUT_RDWR)
        yt.apagar()
        nuevo = yt.encender()
        assert esperar(lambda: av_recibidos(nuevo) >= 2), "no reconectó: se quedó esperando un mensaje que enviar"
        s.close()
    finally:
        repartidor.detener()
        tw.apagar()
        yt.apagar()


def test_un_destino_que_cierra_con_la_fuente_callada_se_reconecta():
    verificar_un_destino_que_cierra_con_la_fuente_callada_se_reconecta()


def test_cuando_youtube_vuelve_recibe_las_cabeceras_de_video_y_de_audio():
    verificar_youtube_reconectado_recibe_las_cabeceras_de_video_y_de_audio()


# ── verificaciones para las mutaciones (test_pod_mutaciones) ───────

def _escenario_propio():
    tw = DestinoFalso(puerto_libre())
    tw.encender()
    yt = DestinoFalso(puerto_libre())
    yt.encender()
    repartidor = Repartidor(puerto=puerto_libre(),
                            destinos={"twitch": tw.puerto, "youtube": yt.puerto},
                            principal="twitch", registrar=lambda texto: None,
                            espera_principal_s=3.0, reconexion_min_s=0.2, reconexion_max_s=0.5)
    repartidor.iniciar()
    return repartidor, tw, yt


def verificar_los_dos_destinos_reciben():
    repartidor, tw, yt = _escenario_propio()
    try:
        s = fuente(repartidor)
        comandos_fuente(s)
        mensajes_av(s, 5)
        assert esperar(lambda: av_recibidos(tw.ingest) >= 10)
        assert esperar(lambda: av_recibidos(yt.ingest) >= 10), "el espejo también recibe el flujo"
        s.close()
    finally:
        repartidor.detener()
        tw.apagar()
        yt.apagar()


def verificar_youtube_caido_no_tumba_al_principal():
    repartidor, tw, yt = _escenario_propio()
    try:
        s = fuente(repartidor)
        comandos_fuente(s)
        mensajes_av(s, 3)
        assert esperar(lambda: av_recibidos(yt.ingest) >= 6)
        yt.apagar()
        mensajes_av(s, 4)
        assert esperar(lambda: av_recibidos(tw.ingest) >= 14), "Twitch sigue recibiendo sin YouTube"
        s.sendall(trocear(7, 8, 1, b"\xaf\x01sigue"))
        assert esperar(lambda: av_recibidos(tw.ingest) >= 15), "la fuente sigue viva"
        time.sleep(4)          # más que la espera del principal: el espejo caído no cierra nada
        s.sendall(trocear(7, 8, 1, b"\xaf\x01sigue2"))
        assert esperar(lambda: av_recibidos(tw.ingest) >= 16), "pasada la espera, la fuente sigue viva"
        s.close()
    finally:
        repartidor.detener()
        tw.apagar()
        yt.apagar()


# ── el canario de verdad: ffmpeg real, una codificación, dos ingests ──

import shutil
import subprocess

from vtshow.pod.twitch import ReleTwitch
from vtshow.pod.youtube import hacer_rele as hacer_rele_youtube

CLAVE_TW = "clave-twitch-de-mentira-1234"
CLAVE_YT = "clave-youtube-de-mentira-6789"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="sin ffmpeg en esta máquina")
def test_ffmpeg_real_una_codificacion_dos_destinos_con_su_clave_cada_uno():
    """ffmpeg REAL transmite una sola vez al repartidor; los dos ingests reciben el publish con
    SU clave (la sustituye su relé), el marcador no llega a ninguno y ninguna clave va en el
    argv de ffmpeg (leído de /proc, como lo vería `ps`) ni en su entorno."""
    ingest_tw = IngestFalso().iniciar()
    ingest_yt = IngestFalso().iniciar()
    rele_tw = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest_tw.puerto}/app",
                         clave=CLAVE_TW, autorizacion=lambda: True, personaje="pixela",
                         registrar=lambda texto: None, revision_s=0.5, retencion_s=0.05)
    import vtshow.pod.youtube as yt_mod
    original = yt_mod.revisar_destino_youtube
    yt_mod.revisar_destino_youtube = lambda destino: None    # el ingest de mentira es local
    try:
        rele_yt = hacer_rele_youtube(puerto=puerto_libre(),
                                     destino=f"rtmp://127.0.0.1:{ingest_yt.puerto}/live2",
                                     clave=CLAVE_YT, autorizacion=lambda: True, personaje="pixela",
                                     registrar=lambda texto: None, revision_s=0.5, retencion_s=0.05)
    finally:
        yt_mod.revisar_destino_youtube = original
    repartidor = Repartidor(puerto=puerto_libre(),
                            destinos={"twitch": rele_tw.puerto, "youtube": rele_yt.puerto},
                            principal="twitch", registrar=lambda texto: None,
                            espera_principal_s=10.0, reconexion_min_s=0.5, reconexion_max_s=2.0)
    rele_tw.iniciar()
    rele_yt.iniciar()
    repartidor.iniciar()
    proc = None
    try:
        proc = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=30:size=320x240:rate=15",
             "-f", "lavfi", "-i", "sine=duration=30:frequency=440",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-f", "flv", f"rtmp://127.0.0.1:{repartidor.puerto}/app/{MARCADOR}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for ingest, clave in ((ingest_tw, CLAVE_TW), (ingest_yt, CLAVE_YT)):
            assert esperar(lambda i=ingest: any(n == "publish" for n, _ in i.comandos()), segundos=25), \
                "los dos ingests reciben el publish"
            cadenas_publish = [c for n, cs in ingest.comandos() if n == "publish" for c in cs]
            assert clave in cadenas_publish, f"el publish trae la clave de su servicio: {cadenas_publish}"
            assert MARCADOR not in cadenas_publish
            assert esperar(lambda i=ingest: av_recibidos(i) > 0, segundos=25), "hay medio en los dos"
        with open(f"/proc/{proc.pid}/cmdline", "rb") as f:
            argv_real = f.read()
        assert MARCADOR.encode() in argv_real
        assert CLAVE_TW.encode() not in argv_real and CLAVE_YT.encode() not in argv_real
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)
        repartidor.detener()
        rele_tw.detener()
        rele_yt.detener()
        ingest_tw.detener()
        ingest_yt.detener()


def test_sin_el_principal_la_fuente_se_cierra(escenario):
    repartidor, tw, yt = escenario
    repartidor.espera_principal_s = 1.0
    s = fuente(repartidor)
    comandos_fuente(s)
    mensajes_av(s, 2)
    assert esperar(lambda: av_recibidos(tw.ingest) >= 4)
    tw.apagar()
    s.settimeout(5)
    cerrado = False
    try:
        for _ in range(50):
            datos = s.recv(65536)
            if not datos:
                cerrado = True
                break
            time.sleep(0.1)
    except (ConnectionResetError, socket.timeout):
        cerrado = True
    assert cerrado, "sin destino principal, la fuente se cierra y el pod se entera"
    s.close()
