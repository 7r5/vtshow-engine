"""La salida a Twitch del pod (issue #96): el relé local que guarda la clave fuera de FFmpeg.

Todo contra un ingest de mentira en esta misma máquina: nada sale a Twitch de verdad. El ingest
hace el handshake RTMP como pregunta-respuesta (el cliente espera S0/S1 antes de seguir), que es
exactamente lo que el intento anterior (PR #89) trababa reteniendo bytes a ciegas.
"""
import socket
import threading
import time

import pytest

from vtshow.pod import twitch
from vtshow.pod.arranque import ErrorArranque
from vtshow.pod.config import Config, ConfigPodInvalida
from vtshow.pod.twitch import (MARCADOR, AutorizacionApi, ReemplazoEnFlujo, ReleTwitch,
                               autorizacion_desde_anfitrion, leer_clave)

CLAVE = "clave-de-mentira-12345"          # de mentira: solo vive en estas pruebas
HORA_MS = 3600 * 1000


def puerto_libre() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def leer_n(sock: socket.socket, n: int, timeout: float = 5.0) -> bytes:
    sock.settimeout(timeout)
    datos = b""
    while len(datos) < n:
        trozo = sock.recv(n - len(datos))
        if not trozo:
            raise ConnectionError(f"el otro lado cerró con {len(datos)} de {n} bytes")
        datos += trozo
    return datos


class IngestFalso:
    """Un Twitch de mentira: handshake pregunta-respuesta, graba lo que recibe y puede quedarse callado."""

    def __init__(self):
        self.puerto = puerto_libre()
        self.recibido = bytearray()
        self.conexiones: list[socket.socket] = []
        self._oidor = socket.socket()
        self._oidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._oidor.bind(("127.0.0.1", self.puerto))
        self._oidor.listen(4)
        self._oidor.settimeout(0.25)
        self._parar = threading.Event()
        self.hilo = threading.Thread(target=self._servir, daemon=True)

    def iniciar(self):
        self.hilo.start()
        return self

    def _servir(self):
        while not self._parar.is_set():
            try:
                conn, _ = self._oidor.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.conexiones.append(conn)
            threading.Thread(target=self._atender, args=(conn,), daemon=True).start()

    def _atender(self, conn: socket.socket):
        try:
            conn.settimeout(10)
            c0c1 = leer_n(conn, 1537)                       # C0 + C1
            self.recibido += c0c1
            conn.sendall(b"\x03" + c0c1[1:] + c0c1[1:])     # S0+S1 (eco) + S2
            resto = conn.recv(65536)                        # C2 + el `connect` con la URL
            self.recibido += resto
            while True:                                     # lo demás, tal cual llegue
                datos = conn.recv(65536)
                if not datos:
                    break
                self.recibido += datos
        except OSError:
            pass

    def enviar(self, datos: bytes):
        for c in self.conexiones:
            c.sendall(datos)

    def detener(self):
        self._parar.set()
        try:
            self._oidor.close()
        except OSError:
            pass
        for c in self.conexiones:
            try:
                c.close()
            except OSError:
                pass


@pytest.fixture
def ingest():
    i = IngestFalso().iniciar()
    yield i
    i.detener()


@pytest.fixture
def rele(ingest):
    r = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                   clave=CLAVE, autorizacion=lambda: True, personaje="pixela",
                   registrar=lambda texto: None, revision_s=0.1, retencion_s=0.05)
    r.iniciar()
    yield r
    r.detener()


def cliente_del_rele(rele: ReleTwitch) -> socket.socket:
    return socket.create_connection(("127.0.0.1", rele.puerto), timeout=5)


def handshake_y_connect(cliente: socket.socket, extra: bytes = b"") -> None:
    """El cliente RTMP de mentira: manda C0+C1, ESPERA S0/S1 antes de seguir (pregunta-respuesta)
    y después manda el `connect` con la URL que trae el marcador en el lugar de la clave."""
    c1 = b"\x03" + bytes(1536)
    cliente.sendall(c1)
    s0s1s2 = leer_n(cliente, 1537 + 1536)
    assert s0s1s2[:1] == b"\x03"
    cliente.sendall(bytes(1536) + b"|connect|app/" + MARCADOR.encode() + extra)


# ── el handshake y la sustitución ───────────────────────────────────

def test_handshake_pregunta_respuesta_y_la_clave_llega_al_ingest(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_connect(cliente, extra=b"|lo-que-sigue")
    limite = time.time() + 5
    while CLAVE.encode() not in bytes(ingest.recibido) and time.time() < limite:
        time.sleep(0.02)
    recibido = bytes(ingest.recibido)
    assert CLAVE.encode() in recibido                       # el ingest recibió la clave de verdad…
    assert MARCADOR.encode() not in recibido                # …y nunca el marcador
    assert b"|lo-que-sigue" in recibido                     # y el flujo siguió tras la sustitución
    cliente.close()


def test_el_ingest_callado_no_corta_la_sesion(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_connect(cliente)
    limite = time.time() + 5
    while not rele.conexiones and time.time() < limite:
        time.sleep(0.02)
    assert rele.conexiones, "el relé no abrió la conexión al ingest"
    assert rele.conexiones[0].timeout_remoto_al_conectar is None   # sin timeout heredado: la falla de #89
    time.sleep(1.5)                                         # el ingest se queda callado…
    ingest.enviar(b"sigues-ahi")                           # …y al hablar, la sesión sigue viva
    assert leer_n(cliente, len(b"sigues-ahi")) == b"sigues-ahi"
    cliente.close()


def test_la_respuesta_con_la_clave_no_la_devuelve_a_ffmpeg(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_connect(cliente)
    limite = time.time() + 5
    while not ingest.conexiones and time.time() < limite:
        time.sleep(0.02)
    ingest.enviar(f"error: la clave {CLAVE} no vale".encode())
    esperado = f"error: la clave {MARCADOR} no vale".encode()
    assert leer_n(cliente, len(esperado)) == esperado       # a FFmpeg le llega con el marcador, no la clave
    cliente.close()


# ── el filtro, por piezas ───────────────────────────────────────────

def test_el_filtro_solo_retiene_el_principio_del_marcador():
    f = ReemplazoEnFlujo(MARCADOR.encode(), CLAVE.encode(), ventana=1024)
    assert f.alimentar(b"abc") == b"abc"                    # nada que pueda ser el marcador: sale ya
    assert f.alimentar(b"xy" + MARCADOR[:4].encode()) == b"xy"   # solo se retiene ese principio
    resto = f.alimentar(MARCADOR[4:].encode() + b"fin")
    assert resto == CLAVE.encode() + b"fin"                 # al completarse, se sustituye una vez
    assert f.alimentar(b"mas") == b"mas"

def test_el_filtro_suelta_lo_retenido_y_avisa_si_no_hubo_marcador():
    f = ReemplazoEnFlujo(MARCADOR.encode(), CLAVE.encode(), ventana=8)
    assert f.alimentar(b"12345678") == b"12345678" and f.agotada   # pasada la ventana, todo pasa y queda el aviso
    assert f.alimentar(b"90") == b"90"
    g = ReemplazoEnFlujo(MARCADOR.encode(), CLAVE.encode(), ventana=1024)
    g.alimentar(b"abc" + MARCADOR[:3].encode())
    assert g.soltar() == MARCADOR[:3].encode()              # lo retenido se suelta tal cual al esperar


# ── la autorización: la tabla del Núcleo manda ──────────────────────

@pytest.fixture
def anfitrion(tmp_path, reloj):
    from vtshow.nucleo.anfitrion import Anfitrion
    a = Anfitrion.abrir(tmp_path / "anfitrion.db", reloj)
    for slug in ("pixela", "otra"):
        a.registrar_personaje(slug, f"/datos/{slug}", "America/Mexico_City")
    return a


def test_sin_autorizacion_no_sale(anfitrion, ingest):
    rele = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                      clave=CLAVE, autorizacion=autorizacion_desde_anfitrion(anfitrion, "pixela"),
                      personaje="pixela", registrar=lambda t: None, revision_s=0.1, retencion_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        cliente.settimeout(3)
        with pytest.raises((ConnectionError, OSError)):
            leer_n(cliente, 1)                              # el relé cierra sin abrir nada al ingest
        time.sleep(0.2)
        assert not ingest.conexiones
        cliente.close()
    finally:
        rele.detener()


def test_autorizacion_de_otro_personaje_no_sirve(anfitrion, reloj):
    anfitrion.autorizar("otra", desde=reloj.ahora(), hasta=reloj.ahora() + HORA_MS)
    assert autorizacion_desde_anfitrion(anfitrion, "pixela")() is False
    assert autorizacion_desde_anfitrion(anfitrion, "otra")() is True


def test_al_revocar_o_vencer_se_corta_la_salida(anfitrion, reloj, ingest, rele):
    # `rele` ya corre con autorización siempre válida; aquí se prueba el vigilante con la de verdad:
    anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + HORA_MS)
    rele2 = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                       clave=CLAVE, autorizacion=autorizacion_desde_anfitrion(anfitrion, "pixela"),
                       personaje="pixela", registrar=lambda t: None, revision_s=0.05, retencion_s=0.05)
    rele2.iniciar()
    try:
        cliente = cliente_del_rele(rele2)
        handshake_y_connect(cliente)
        limite = time.time() + 5
        while not rele2.conexiones and time.time() < limite:
            time.sleep(0.02)
        assert rele2.conexiones
        anfitrion.revocar("pixela")                         # el manager revoca a media transmisión…
        limite = time.time() + 5
        while rele2.conexiones and time.time() < limite:
            time.sleep(0.02)
        assert not rele2.conexiones                         # …y la salida se corta, con su motivo
        assert "revocó o venció" in rele2.motivo_corte
        cliente.close()
    finally:
        rele2.detener()


def test_la_autorizacion_vencida_no_cuenta(anfitrion, reloj):
    anfitrion.autorizar("pixela", desde=reloj.ahora() - 2 * HORA_MS, hasta=reloj.ahora() - HORA_MS)
    assert autorizacion_desde_anfitrion(anfitrion, "pixela")() is False


def test_el_endpoint_de_autonomia(api_y_nucleo):
    cliente, tokens, nucleo, reloj = api_y_nucleo
    h = {"Authorization": f"Bearer {tokens['muse']}"}
    assert cliente.get("/v1/personajes/pixela/autonomia", headers=h).json()["vigente"] is False
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + HORA_MS)
    r = cliente.get("/v1/personajes/pixela/autonomia", headers=h)
    assert r.json()["vigente"] is True and r.json()["hasta"] == reloj.ahora() + HORA_MS
    assert cliente.get("/v1/personajes/pixela/autonomia").status_code == 401
    assert cliente.get("/v1/personajes/pixela/autonomia",
                       headers={"Authorization": f"Bearer {tokens['muse_otra']}"}).status_code == 403


@pytest.fixture
def api_y_nucleo(nucleo, reloj):
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["muse"]}
    t["muse_otra"] = tokens.nuevo("muse", ["otra"])
    return TestClient(crear_app(nucleo, tokens, programar_cada_s=None)), t, nucleo, reloj


def test_autorizacion_api_contra_un_servidor_de_mentira(tmp_path):
    import http.server
    import json as jsonlib

    estado = {"vigente": True}
    class Manejador(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            cuerpo = jsonlib.dumps(estado).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)
        def log_message(self, *a):
            pass

    servidor = http.server.HTTPServer(("127.0.0.1", 0), Manejador)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    token = tmp_path / "token.txt"
    token.write_text("token-de-mentira", "utf-8")
    consulta = AutorizacionApi(f"http://127.0.0.1:{servidor.server_port}", "pixela", str(token),
                               registrar=lambda t: None)
    try:
        assert consulta() is True
        estado["vigente"] = False
        assert consulta() is False                          # la de otro momento ya no vale
    finally:
        servidor.shutdown()


# ── arranque limpio y canario ───────────────────────────────────────

def test_puerto_ocupado_es_error_de_arranque_no_traceback(ingest):
    ocupado = socket.socket()
    ocupado.bind(("127.0.0.1", 0))
    ocupado.listen(1)
    rele = ReleTwitch(puerto=ocupado.getsockname()[1], destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                      clave=CLAVE, autorizacion=lambda: True, registrar=lambda t: None)
    with pytest.raises(ErrorArranque):
        rele.iniciar()
    ocupado.close()


def test_puerto_invalido_del_destino_es_config_invalida():
    with pytest.raises(ConfigPodInvalida):
        Config(twitch=True, twitch_destino="rtmps://live.twitch.tv:99999/app",
               twitch_clave_archivo="/run/secrets/clave", twitch_personaje="pixela",
               api_url="http://nucleo:8000", twitch_token_archivo="/run/secrets/token")
    with pytest.raises(ErrorArranque):
        ReleTwitch(puerto=1936, destino="rtmps://live.twitch.tv:99999/app", clave=CLAVE,
                   autorizacion=lambda: True)


def test_clave_ilegible_es_error_de_arranque(tmp_path):
    with pytest.raises(ErrorArranque):
        leer_clave(tmp_path / "no-existe.txt")
    vacio = tmp_path / "vacio.txt"
    vacio.write_text("  \n", "utf-8")
    with pytest.raises(ErrorArranque):
        leer_clave(vacio)


def test_canario_la_clave_no_esta_en_el_argv_ni_en_el_destino(tmp_path):
    from vtshow.pod.arranque import argv_rele_twitch
    from vtshow.pod.comandos import argv_ffmpeg
    clave_archivo = tmp_path / "clave.txt"
    clave_archivo.write_text(CLAVE, "utf-8")
    c = Config(twitch=True, twitch_clave_archivo=str(clave_archivo), twitch_personaje="pixela",
               api_url="http://nucleo:8000", twitch_token_archivo="/run/secrets/token")
    assert CLAVE not in " ".join(argv_rele_twitch(c))       # solo la RUTA del secreto
    assert CLAVE not in " ".join(argv_ffmpeg(c))            # FFmpeg solo ve el marcador
    assert MARCADOR in c.destino_efectivo and CLAVE not in c.destino_efectivo
    assert leer_clave(clave_archivo) == CLAVE               # y se lee una vez, de su archivo


def test_las_conexiones_se_limpian_al_cerrar(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_connect(cliente)
    limite = time.time() + 5
    while not rele.conexiones and time.time() < limite:
        time.sleep(0.02)
    assert len(rele.conexiones) == 1
    cliente.close()
    limite = time.time() + 5
    while rele.conexiones and time.time() < limite:
        time.sleep(0.02)
    assert rele.conexiones == []                            # ni conexiones ni hilos colgando


# ── verificaciones para las mutaciones (sin fixtures: las usa test_pod_mutaciones) ──

def verificar_handshake():
    ingest = IngestFalso().iniciar()
    rele = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                      clave=CLAVE, autorizacion=lambda: True, personaje="pixela",
                      registrar=lambda t: None, revision_s=0.1, retencion_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        try:
            handshake_y_connect(cliente)
        except OSError as e:
            raise AssertionError(f"el handshake no se completó: {e}") from e
        limite = time.time() + 5
        while CLAVE.encode() not in bytes(ingest.recibido) and time.time() < limite:
            time.sleep(0.02)
        assert CLAVE.encode() in bytes(ingest.recibido)
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def verificar_sin_timeout_heredado():
    ingest = IngestFalso().iniciar()
    rele = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                      clave=CLAVE, autorizacion=lambda: True, personaje="pixela",
                      registrar=lambda t: None, revision_s=0.1, retencion_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_connect(cliente)
        limite = time.time() + 5
        while not rele.conexiones and time.time() < limite:
            time.sleep(0.02)
        assert rele.conexiones and rele.conexiones[0].timeout_remoto_al_conectar is None
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def verificar_sin_autorizacion_no_sale():
    ingest = IngestFalso().iniciar()
    rele = ReleTwitch(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                      clave=CLAVE, autorizacion=lambda: False, personaje="pixela",
                      registrar=lambda t: None, revision_s=0.1, retencion_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        cliente.settimeout(3)
        with pytest.raises((ConnectionError, OSError)):
            leer_n(cliente, 1)
        time.sleep(0.2)
        assert not ingest.conexiones
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()
