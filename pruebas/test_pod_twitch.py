"""La salida a Twitch del pod (issue #96): el relé local que guarda la clave fuera de FFmpeg.

Todo contra un ingest de mentira en esta misma máquina: nada sale a Twitch de verdad. El ingest
hace el handshake RTMP como pregunta-respuesta y **parsea los chunks y los comandos AMF** de lo
que recibe: la review del PR #103 demostró que con un cliente de mentira que manda texto plano
(`|connect|app/…`) las pruebas no veían que el reemplazo de bytes crudos corrompía el mensaje
(el largo AMF quedaba el del marcador y solo se sustituía el primer comando). Por eso el cliente
de mentira de aquí habla RTMP de verdad, y hay además una prueba con el ffmpeg real de la máquina.
"""
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

import pytest

from vtshow.pod import twitch
from vtshow.pod.arranque import ErrorArranque
from vtshow.pod.config import Config, ConfigPodInvalida
from vtshow.pod.twitch import (MARCADOR, AutorizacionApi, ReescritorRtmp,
                               ReleTwitch, autorizacion_desde_anfitrion, leer_clave,
                               reescribir_amf0)

CLAVE = "clave-de-mentira-12345"          # de mentira: solo vive en estas pruebas
CLAVE_LARGA = "live_" + "x" * 38          # 43 caracteres, como una clave de Twitch de verdad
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


# ── AMF0 y RTMP de mentira (del lado del cliente y del ingest) ──────

def amf_cadena(s: str) -> bytes:
    b = s.encode()
    return b"\x02" + struct.pack(">H", len(b)) + b


def amf_numero(n: float) -> bytes:
    return b"\x00" + struct.pack(">d", n)


def amf_objeto(pares: dict) -> bytes:
    salida = bytearray(b"\x03")
    for k, v in pares.items():
        kb = k.encode()
        salida += struct.pack(">H", len(kb)) + kb + v
    return bytes(salida) + b"\x00\x00\x09"


def comando_amf(nombre: str, *valores: bytes) -> bytes:
    return amf_cadena(nombre) + amf_numero(0) + b"".join(valores)


def trocear(csid: int, tipo: int, flujo: int, payload: bytes, tam: int = 128) -> bytes:
    """Un mensaje RTMP troceado como lo manda un cliente de verdad: fmt 0 y continuaciones fmt 3."""
    salida = bytearray([csid])
    salida += (0).to_bytes(3, "big") + len(payload).to_bytes(3, "big")
    salida.append(tipo)
    salida += flujo.to_bytes(4, "little")
    for i in range(0, max(len(payload), 1), tam):
        if i:
            salida.append(0xC0 | csid)
        salida += payload[i:i + tam]
    return bytes(salida)


def cadenas_amf(payload: bytes) -> list[str]:
    """Las cadenas de un payload AMF0, decodificadas de verdad (con su largo): si un largo quedó
    mal tras una sustitución, lo que sale de aquí no es la cadena original."""
    encontradas: list[str] = []

    def valor(d: bytes, p: int) -> int:
        tipo = d[p]
        if tipo == 0x00:
            return p + 9
        if tipo == 0x01:
            return p + 2
        if tipo in (0x05, 0x06):
            return p + 1
        if tipo == 0x07:
            return p + 3
        if tipo == 0x0B:
            return p + 11
        if tipo == 0x02:
            n = struct.unpack(">H", d[p + 1:p + 3])[0]
            encontradas.append(d[p + 3:p + 3 + n].decode("utf-8", "replace"))
            return p + 3 + n
        if tipo in (0x0C, 0x0F):
            n = struct.unpack(">I", d[p + 1:p + 5])[0]
            encontradas.append(d[p + 5:p + 5 + n].decode("utf-8", "replace"))
            return p + 5 + n
        if tipo in (0x03, 0x08, 0x10):
            p += 1
            if tipo == 0x08:
                p += 4
            if tipo == 0x10:
                n = struct.unpack(">H", d[p:p + 2])[0]
                p += 2 + n
            while d[p:p + 3] != b"\x00\x00\x09":
                n = struct.unpack(">H", d[p:p + 2])[0]
                p += 2 + n
                p = valor(d, p)
            return p + 3
        if tipo == 0x0A:
            n = struct.unpack(">I", d[p + 1:p + 5])[0]
            p += 5
            for _ in range(n):
                p = valor(d, p)
            return p
        raise ValueError(f"tipo AMF no soportado en la prueba: {tipo:#x}")

    p = 0
    while p < len(payload):
        p = valor(payload, p)
    return encontradas


class ParserRtmp:
    """Reensambla mensajes RTMP de un flujo de chunks (lo que el ingest de mentira ve)."""

    def __init__(self):
        self.buf = bytearray()
        self.estados: dict[int, dict] = {}
        self.tam = 128
        self.mensajes: list[tuple[int, bytes, int, int]] = []   # (tipo, payload, csid, flujo)
        self.marcas: list[int] = []                             # la marca de tiempo de cada mensaje, en orden

    def alimentar(self, datos: bytes) -> None:
        self.buf += datos
        while self._un_chunk():
            pass

    def _un_chunk(self) -> bool:
        buf = self.buf
        if not buf:
            return False
        b0 = buf[0]
        fmt, csid, pos = b0 >> 6, b0 & 0x3F, 1
        if csid == 0:
            if len(buf) < 2:
                return False
            csid, pos = 64 + buf[1], 2
        elif csid == 1:
            if len(buf) < 3:
                return False
            csid, pos = 64 + buf[1] + 256 * buf[2], 3
        e = self.estados.setdefault(csid, {"longitud": 0, "tipo": 0, "flujo": 0, "marca": 0, "delta": 0,
                                           "iniciado": False, "parcial": bytearray(), "restante": 0})
        mh = {0: 11, 1: 7, 2: 3, 3: 0}[fmt]
        if len(buf) < pos + mh:
            return False
        # Como el relé tras la re-review del #103: el estado solo se toca con el chunk entero en
        # el búfer. Este parser tenía el mismo bug (sumaba el delta al parsear la cabecera) y un
        # chunk partido entre dos `recv` del ingest corrompía las marcas de la corrida DIRECTA.
        if fmt == 0:
            marca = int.from_bytes(buf[pos:pos + 3], "big")
            delta = marca          # como el relé: el delta de un fmt 0 es su marca absoluta (ver _un_chunk)
            longitud = int.from_bytes(buf[pos + 3:pos + 6], "big")
            tipo = buf[pos + 6]
            flujo = int.from_bytes(buf[pos + 7:pos + 11], "little")
            abre = True
        elif fmt == 1:
            delta = int.from_bytes(buf[pos:pos + 3], "big")
            marca = e["marca"] + delta
            longitud = int.from_bytes(buf[pos + 3:pos + 6], "big")
            tipo = buf[pos + 6]
            flujo = e["flujo"]
            abre = True
        elif fmt == 2:
            delta = int.from_bytes(buf[pos:pos + 3], "big")
            marca = e["marca"] + delta
            longitud, tipo, flujo = e["longitud"], e["tipo"], e["flujo"]
            abre = True
        elif e["restante"] == 0:
            delta = e["delta"]                      # fmt 3 que abre mensaje: repite el último delta
            marca = e["marca"] + delta
            longitud, tipo, flujo = e["longitud"], e["tipo"], e["flujo"]
            abre = True
        else:
            delta, marca = e["delta"], e["marca"]
            longitud, tipo, flujo = e["longitud"], e["tipo"], e["flujo"]
            abre = False
        restante = longitud if abre else e["restante"]
        tomar = min(self.tam, restante)
        if len(buf) < pos + mh + tomar:
            return False
        if abre:
            e.update(marca=marca, delta=delta, longitud=longitud, tipo=tipo, flujo=flujo,
                     iniciado=True, parcial=bytearray(), restante=longitud)
        e["parcial"] += buf[pos + mh:pos + mh + tomar]
        e["restante"] -= tomar
        del buf[:pos + mh + tomar]
        if e["restante"] == 0:
            payload = bytes(e["parcial"])
            self.mensajes.append((e["tipo"], payload, csid, e["flujo"]))
            self.marcas.append(e["marca"])
            if e["tipo"] == 1 and len(payload) >= 4:
                self.tam = int.from_bytes(payload[:4], "big") & 0x7FFFFFFF or self.tam
        return True


class IngestFalso:
    """Un Twitch de mentira: handshake pregunta-respuesta, parsea RTMP y graba los mensajes."""

    def __init__(self):
        self.puerto = puerto_libre()
        self.recibido = bytearray()
        self.parser = ParserRtmp()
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
            c2 = leer_n(conn, 1536)                         # el C2, crudo
            self.recibido += c2
            parser = ParserRtmp()                           # un parser por conexión…
            self.parser = parser
            vistos = 0
            while True:                                     # los chunks, parseados a mensajes
                datos = conn.recv(65536)
                if not datos:
                    break
                self.recibido += datos
                parser.alimentar(datos)
                while vistos < len(parser.mensajes):        # …y se responde como un servidor de verdad
                    tipo, payload, csid, flujo = parser.mensajes[vistos]
                    vistos += 1
                    if tipo in (17, 20) and payload:
                        self._responder(conn, payload, csid, flujo)
        except OSError:
            pass

    def _responder(self, conn: socket.socket, payload: bytes, csid: int, flujo: int) -> None:
        """Lo mínimo de un ingest real: sin `_result` del connect/createStream y sin el
        `onStatus NetStream.Publish.Start`, un cliente de verdad (ffmpeg) cuelga con error."""
        cuerpo = payload[1:] if payload[:1] == b"\x00" else payload
        cadenas = cadenas_amf(cuerpo)
        if not cadenas:
            return
        nombre = cadenas[0]
        txn = 0.0
        p = 1 + 2 + len(cadenas[0].encode())
        if cuerpo[p:p + 1] == b"\x00":
            txn = struct.unpack(">d", cuerpo[p + 1:p + 9])[0]
        if nombre == "connect":
            conn.sendall(trocear(2, 5, 0, struct.pack(">I", 5000000)))        # Window Acknowledgement
            # Sin «Set Chunk Size»: el tamaño queda en 128, el mismo al que trocea `trocear`
            # (declarar otro y trocear a 128 desincroniza al cliente, que lee el chunk entero).
            resultado = (amf_cadena("_result") + amf_numero(txn)
                         + amf_objeto({"fmsVer": amf_cadena("FMS/3,5,7,7009"),
                                       "capabilities": amf_numero(31), "mode": amf_numero(1)})
                         + amf_objeto({"level": amf_cadena("status"),
                                       "code": amf_cadena("NetConnection.Connect.Success"),
                                       "description": amf_cadena("Connection succeeded.")}))
            conn.sendall(trocear(3, 20, 0, resultado))
        elif nombre == "createStream":
            conn.sendall(trocear(3, 20, 0, amf_cadena("_result") + amf_numero(txn) + b"\x05" + amf_numero(1)))
        elif nombre == "publish":
            estado = (amf_cadena("onStatus") + amf_numero(0) + b"\x05"
                      + amf_objeto({"level": amf_cadena("status"),
                                    "code": amf_cadena("NetStream.Publish.Start"),
                                    "description": amf_cadena("Started publishing."),
                                    "details": amf_cadena(cadenas[1] if len(cadenas) > 1 else "")}))
            conn.sendall(trocear(csid, 20, flujo, estado))

    def comandos(self) -> list[tuple[str, list[str]]]:
        """Los comandos AMF recibidos, como (nombre, cadenas): lo que Twitch vería, con largos bien."""
        salida = []
        for tipo, payload, _csid, _flujo in self.parser.mensajes:
            if tipo in (17, 20) and payload:
                cuerpo = payload[1:] if tipo == 17 and payload[:1] == b"\x00" else payload
                cadenas = cadenas_amf(cuerpo)
                if cadenas:
                    salida.append((cadenas[0], cadenas))
        return salida

    def enviar(self, datos: bytes):
        for c in self.conexiones:
            c.sendall(datos)

    def cortar(self):
        """El destino cierra de verdad: FIN al instante. `close()` desde otro hilo NO sirve: el hilo que atiende
        la conexión está bloqueado en `recv` (timeout de 10 s) y mientras siga ahí el sistema no suelta el
        socket, así que el cierre llegaba solo con el siguiente dato o a los 10 s, justo el tiempo que las
        pruebas esperan. `shutdown` manda el FIN ya y despierta ese `recv`."""
        for c in list(self.conexiones):
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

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


def hacer_rele(ingest, **kwargs) -> ReleTwitch:
    datos = dict(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/app",
                 clave=CLAVE, autorizacion=lambda: True, personaje="pixela",
                 registrar=lambda texto: None, revision_s=0.1, retencion_s=0.05)
    datos.update(kwargs)
    return ReleTwitch(**datos)


@pytest.fixture
def rele(ingest):
    r = hacer_rele(ingest)
    r.iniciar()
    yield r
    r.detener()


def cliente_del_rele(rele: ReleTwitch) -> socket.socket:
    return socket.create_connection(("127.0.0.1", rele.puerto), timeout=5)


def handshake_y_comandos(cliente: socket.socket, playpath: str = MARCADOR) -> None:
    """El cliente RTMP de mentira, pero de verdad: C0+C1, ESPERA S0/S1 antes de seguir
    (pregunta-respuesta), el C2, y los comandos AMF troceados donde FFmpeg pone el playpath:
    `releaseStream`, `FCPublish` y `publish`, con el marcador en el lugar de la clave."""
    c1 = b"\x03" + bytes(1536)
    cliente.sendall(c1)
    s0s1s2 = leer_n(cliente, 1537 + 1536)
    assert s0s1s2[:1] == b"\x03"
    cliente.sendall(bytes(1536))                            # el C2
    app = amf_objeto({"app": amf_cadena("app"), "tcUrl": amf_cadena("rtmp://127.0.0.1/app"),
                      "type": amf_cadena("nonprivate")})
    cliente.sendall(trocear(3, 20, 0, comando_amf("connect", app)))
    cliente.sendall(trocear(3, 20, 0, comando_amf("releaseStream", amf_cadena(playpath))))
    cliente.sendall(trocear(3, 20, 0, comando_amf("FCPublish", amf_cadena(playpath))))
    cliente.sendall(trocear(3, 20, 0, comando_amf("createStream")))
    cliente.sendall(trocear(8, 20, 1, comando_amf("publish", amf_cadena(playpath))))


def vaciar(cliente: socket.socket) -> None:
    """Lee lo que el ingest ya respondió (los `_result`/`onStatus` de sus comandos) hasta que el
    socket se queda callado: lo que se aserta después es solo lo que llegue a partir de ahí."""
    cliente.settimeout(0.3)
    try:
        while cliente.recv(65536):
            pass
    except (socket.timeout, TimeoutError):
        pass
    cliente.settimeout(5)


def esperar(condicion, segundos: float = 5.0) -> bool:
    limite = time.time() + segundos
    while time.time() < limite:
        if condicion():
            return True
        time.sleep(0.02)
    return condicion()


# ── el handshake y la sustitución a nivel de mensaje ────────────────

def test_handshake_pregunta_respuesta_y_la_clave_llega_al_ingest(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_comandos(cliente)
    assert esperar(lambda: CLAVE.encode() in bytes(ingest.recibido))
    recibido = bytes(ingest.recibido)
    assert CLAVE.encode() in recibido                       # el ingest recibió la clave de verdad…
    assert MARCADOR.encode() not in recibido                # …y nunca el marcador
    cliente.close()


def test_los_tres_comandos_llevan_la_clave_con_el_largo_amf_bien(ingest):
    """La crítica de la review del #103: con una clave de 43 caracteres (el marcador tiene 17),
    `releaseStream`, `FCPublish` y `publish` tienen que llegar parseables y con la clave entera."""
    rele = hacer_rele(ingest, clave=CLAVE_LARGA)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: len(ingest.comandos()) >= 5)
        comandos = dict()
        for nombre, cadenas in ingest.comandos():
            comandos.setdefault(nombre, cadenas)
        for nombre in ("releaseStream", "FCPublish", "publish"):
            assert nombre in comandos, f"el ingest no recibió el comando {nombre}"
            assert CLAVE_LARGA in comandos[nombre], f"{nombre} no trae la clave: {comandos[nombre]}"
        todas = [c for _, cadenas in ingest.comandos() for c in cadenas]
        assert MARCADOR not in todas                        # el marcador no llega en ningún comando
        cliente.close()
    finally:
        rele.detener()


def test_reescribir_amf0_recalcula_largos_y_no_toca_lo_demas():
    payload = comando_amf("publish", amf_cadena(MARCADOR))
    nuevo, n, comando = reescribir_amf0(payload, MARCADOR.encode(), CLAVE_LARGA.encode())
    assert comando == "publish" and n == 1
    assert cadenas_amf(nuevo) == ["publish", CLAVE_LARGA]    # parsea con el largo nuevo, no con 17
    intacto, n2, _ = reescribir_amf0(comando_amf("createStream"), MARCADOR.encode(), CLAVE_LARGA.encode())
    assert n2 == 0 and intacto == comando_amf("createStream")
    assert reescribir_amf0(b"\xff\xff\xff", MARCADOR.encode(), CLAVE_LARGA.encode()) is None


def _chunk_fmt0(csid: int, tipo: int, flujo: int, marca: int, payload: bytes) -> bytes:
    return (bytes([csid]) + marca.to_bytes(3, "big") + len(payload).to_bytes(3, "big")
            + bytes([tipo]) + flujo.to_bytes(4, "little") + payload)


def _chunk_fmt1(csid: int, tipo: int, delta: int, payload: bytes) -> bytes:
    return (bytes([0x40 | csid]) + delta.to_bytes(3, "big") + len(payload).to_bytes(3, "big")
            + bytes([tipo]) + payload)


def _reescritor_con_handshake() -> ReescritorRtmp:
    r = ReescritorRtmp(MARCADOR.encode(), CLAVE.encode())
    handshake = b"\x03" + bytes(1536) + bytes(1536)        # C0+C1 y el C2, crudos
    assert r.alimentar(handshake) == handshake
    return r


def test_un_chunk_fmt1_partido_no_suma_el_delta_dos_veces():
    """La alta de la re-review del #103: en fmt 1/2 la marca se sumaba ANTES de saber si el chunk
    llegó entero; partido en dos `recv`, la cabecera se reparseaba y el delta contaba dos veces
    (un delta 23 salía como 46 y el audio se separaba del video)."""
    r = _reescritor_con_handshake()
    parser = ParserRtmp()
    parser.alimentar(r.alimentar(_chunk_fmt0(8, 8, 1, 100, b"aaaa")))
    chunk = _chunk_fmt1(8, 8, 23, b"bbbb")
    assert r.alimentar(chunk[:5]) == b""                    # partido: no sale nada…
    parser.alimentar(r.alimentar(chunk[5:]))
    assert parser.marcas == [100, 123]                      # …y el delta se sumó UNA vez: 100+23, no 146
    assert [m[1] for m in parser.mensajes] == [b"aaaa", b"bbbb"]


def test_un_chunk_fmt2_partido_no_suma_el_delta_dos_veces():
    r = _reescritor_con_handshake()
    parser = ParserRtmp()
    parser.alimentar(r.alimentar(_chunk_fmt0(8, 8, 1, 100, b"aaaa")))
    chunk = bytes([0x80 | 8]) + (40).to_bytes(3, "big") + b"cccc"   # fmt 2: solo el delta
    assert r.alimentar(chunk[:3]) == b""
    parser.alimentar(r.alimentar(chunk[3:]))
    assert parser.marcas == [100, 140]


def test_un_fmt3_que_abre_mensaje_suma_el_ultimo_delta():
    """La media de la re-review del #103: un fmt 3 que abre mensaje nuevo repite tipo, tamaño y
    DELTA del anterior (así los manda ffmpeg); repetir la marca anterior dejaba dos mensajes con
    el mismo timestamp."""
    r = _reescritor_con_handshake()
    parser = ParserRtmp()
    parser.alimentar(r.alimentar(_chunk_fmt0(8, 8, 1, 100, b"aaaa")))
    parser.alimentar(r.alimentar(_chunk_fmt1(8, 8, 23, b"bbbb")))
    parser.alimentar(r.alimentar(bytes([0xC0 | 8]) + b"cccc"))      # fmt 3 que abre mensaje nuevo
    assert parser.marcas == [100, 123, 146]
    # Y si el mensaje anterior fue fmt 0, el delta de un fmt 3 es la marca ABSOLUTA de ese fmt 0
    # (la baja de la re-review de las 16:30 del #103: no la diferencia contra la marca anterior):
    # fmt 0 de 200 seguido de fmt 3 da 200 + 200 = 400, no 300.
    r2 = _reescritor_con_handshake()
    parser2 = ParserRtmp()
    parser2.alimentar(r2.alimentar(_chunk_fmt0(8, 8, 1, 100, b"aaaa")))
    parser2.alimentar(r2.alimentar(_chunk_fmt0(8, 8, 1, 200, b"bbbb")))
    parser2.alimentar(r2.alimentar(bytes([0xC0 | 8]) + b"cccc"))
    assert parser2.marcas == [100, 200, 400]
    # Y el caso de la review, tal cual: un fmt 0 de 23 seguido de un fmt 3 da 46, no 23.
    r3 = _reescritor_con_handshake()
    parser3 = ParserRtmp()
    parser3.alimentar(r3.alimentar(_chunk_fmt0(8, 8, 1, 23, b"aaaa")))
    parser3.alimentar(r3.alimentar(bytes([0xC0 | 8]) + b"bbbb"))
    assert parser3.marcas == [23, 46]


def test_el_set_chunk_size_del_cliente_se_reescribe_al_de_salida():
    """La baja de la re-review del #103: el relé siempre vuelve a trocear a 128, así que el
    «Set Chunk Size» del cliente no puede pasar tal cual (el otro lado parsearía todo lo que
    sigue con otro tamaño). El valor del cliente sí manda al parsear lo que ENTRA."""
    r = _reescritor_con_handshake()
    parser = ParserRtmp()
    parser.alimentar(r.alimentar(_chunk_fmt0(2, 1, 0, 0, (4096).to_bytes(4, "big"))))
    assert parser.mensajes[0][1] == (128).to_bytes(4, "big")        # hacia Twitch sale 128, no 4096
    grande = bytes(range(256)) + bytes(44)                          # 300 bytes en UN solo chunk…
    parser.alimentar(r.alimentar(_chunk_fmt0(9, 9, 1, 7, grande)))
    assert parser.mensajes[-1][1] == grande                         # …y entra entero: el 4096 sí se aplicó al parsear


def test_el_ingest_callado_no_corta_la_sesion(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_comandos(cliente)
    assert esperar(lambda: bool(rele.conexiones)), "el relé no abrió la conexión al ingest"
    assert rele.conexiones[0].timeout_remoto_al_conectar is None   # sin timeout heredado: la falla de #89
    vaciar(cliente)                                         # las respuestas del ingest a sus comandos
    time.sleep(1.5)                                         # el ingest se queda callado…
    aviso = trocear(3, 20, 0, comando_amf("onStatus", amf_cadena("sigues-ahi")))
    ingest.enviar(aviso)                                    # …y al hablar (RTMP de verdad), la sesión sigue viva
    assert leer_n(cliente, len(aviso)) == aviso
    cliente.close()


def test_la_congestion_del_destino_no_tumba_la_sesion(ingest, rele):
    """La alta de la review del #103: si el destino deja de leer unos segundos, el `sendall`
    bloqueante espera y la sesión sobrevive; con el timeout de 0,5 s en el socket moría a los 0,55 s."""
    a1, a2 = socket.socketpair()                            # el «FFmpeg» de mentira
    b1, b2 = socket.socketpair()                            # el «Twitch» que no lee
    b1.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2048)
    from vtshow.pod.twitch import Conexion
    conexion = Conexion(a2, b1, CLAVE.encode())

    class FiltroDirecto:
        """Un filtro de mentira que pasa todo: lo que se prueba aquí es la bomba, no el filtro
        (el filtro de bytes crudos que usaba este hueco se quitó con la re-review
        de las 16:30 del #103 porque el relé ya no lo usa)."""
        def alimentar(self, datos):
            return datos
        def soltar(self):
            return b""
    filtro = FiltroDirecto()
    hilo = threading.Thread(target=rele._bombear, args=(conexion, a2, b1, filtro), daemon=True)
    hilo.start()
    try:
        a1.settimeout(10)
        b2.settimeout(10)
        emisor = threading.Thread(target=lambda: a1.sendall(b"x" * 262144), daemon=True)
        emisor.start()                                      # mucho más que el búfer: sendall se bloquea
        time.sleep(1.2)                                     # la congestión dura más que la retención
        assert not conexion.cerrada                         # …y la sesión sigue viva
        recibido = b""
        while len(recibido) < 262144:                       # al volver a leer, llega todo, íntegro
            trozo = b2.recv(65536)
            assert trozo
            recibido += trozo
        assert recibido == b"x" * 262144
    finally:
        conexion.cerrar()
        for s in (a1, a2, b1, b2):
            s.close()
        hilo.join(timeout=3)


def test_la_respuesta_con_la_clave_no_la_devuelve_a_ffmpeg(ingest, rele):
    """La media condicional de la re-review del #103: el sentido de vuelta también reescribe a nivel
    de mensaje. Un `onStatus` de Twitch que repite la clave (de otro largo que el marcador)
    llega a FFmpeg con el marcador y los largos AMF recalculados, parseable; con bytes crudos el
    mensaje salía mal formado."""
    cliente = cliente_del_rele(rele)
    handshake_y_comandos(cliente)
    assert esperar(lambda: bool(ingest.conexiones))
    vaciar(cliente)                                         # las respuestas del ingest a sus comandos
    ingest.enviar(trocear(3, 20, 0, comando_amf(
        "onStatus", amf_cadena(f"error: la clave {CLAVE} no vale"))))
    parser = ParserRtmp()
    crudo = bytearray()
    cliente.settimeout(5)
    while not parser.mensajes:
        trozo = cliente.recv(65536)
        assert trozo, "el relé cerró sin devolver el mensaje de vuelta"
        crudo += trozo
        parser.alimentar(trozo)
    tipo, payload, _csid, _flujo = parser.mensajes[0]
    assert tipo == 20
    assert CLAVE.encode() not in bytes(crudo)               # la clave no vuelve a FFmpeg…
    assert cadenas_amf(payload) == ["onStatus", f"error: la clave {MARCADOR} no vale"]  # …y parsea con el largo nuevo
    cliente.close()


# ── el filtro de bytes, por piezas ──────────────────────────────────

def test_aviso_temprano_si_el_playpath_no_trae_el_marcador(ingest):
    """La baja de la review del #103: el aviso salía al cerrar la conexión, horas después; ahora
    sale en cuanto el comando con playpath se completa, con la conexión aún abierta."""
    avisos: list[str] = []
    rele = hacer_rele(ingest, registrar=avisos.append)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente, playpath="OTRA-COSA-DISTINTA")
        assert esperar(lambda: any("sin el marcador" in a or "sin sustituir" in a for a in avisos))
        assert rele.conexiones                              # el aviso salió con la conexión viva
        cliente.close()
    finally:
        rele.detener()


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
        handshake_y_comandos(cliente)
        assert esperar(lambda: bool(rele2.conexiones))
        anfitrion.revocar("pixela")                         # el manager revoca a media transmisión…
        assert esperar(lambda: not rele2.conexiones)        # …y la salida se corta, con su motivo
        assert "revocó o venció" in rele2.motivo_corte
        cliente.close()
    finally:
        rele2.detener()


def test_el_vencimiento_a_media_transmision_corta_la_salida(ingest):
    """La prueba que faltaba según la review del #103: la autorización VENCE con el stream en
    marcha (no una revocación) y la salida se corta con el motivo registrado. La autorización la vence la
    prueba cuando la conexión ya está en pie, no un reloj de pared: con la máquina cargada el handshake podía
    tardar más que esos 0,6 s y el relé rechazaba la conexión antes de empezar (#126)."""
    vigente = threading.Event()
    vigente.set()
    rele = hacer_rele(ingest, autorizacion=vigente.is_set, revision_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: bool(rele.conexiones))
        vigente.clear()                                     # vence con la transmisión en marcha
        assert esperar(lambda: not rele.conexiones)         # el vigilante cortó solo
        assert "revocó o venció" in rele.motivo_corte
        cliente.close()
    finally:
        rele.detener()


def test_un_fallo_suelto_de_la_autorizacion_no_corta(ingest):
    """La baja de la review del #103: una sola consulta fallida (un tropiezo de red) no puede
    tumbar un stream en vivo; hacen falta los fallos seguidos que pide el vigilante. Un fallo de
    red se modela con None (sin confirmar), no con False: False es una negativa confirmada del
    Núcleo y corta en esa revisión (ver la prueba siguiente). El fallo se da cuando la conexión
    ya está en pie y se espera a que el vigilante haga más consultas (no un `sleep`): contar
    llamadas por tiempo dependía de la carga de la máquina (#126)."""
    estado = {"llamadas": 0, "fallar": False, "fallos": 0}

    def autorizacion():
        estado["llamadas"] += 1
        if estado["fallar"] and estado["fallos"] == 0:
            estado["fallos"] = 1
            return None                                     # un solo fallo suelto, ya con la conexión viva
        return True

    rele = hacer_rele(ingest, autorizacion=autorizacion, revision_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: bool(rele.conexiones))
        estado["fallar"] = True
        assert esperar(lambda: estado["fallos"] == 1)       # el fallo ya llegó…
        antes = estado["llamadas"]
        assert esperar(lambda: estado["llamadas"] >= antes + 4, 10)   # …y el vigilante siguió consultando
        assert rele.conexiones                              # la salida sigue en pie
        cliente.close()
    finally:
        rele.detener()


def test_una_negativa_confirmada_corta_en_esa_revision(ingest):
    """La media de la re-review de las 16:30 del #103: un `vigente: false` que el Núcleo contesta
    bien NO es un fallo de red. Contarlo hasta FALLOS_PARA_CORTAR dejaba la salida viva 3
    revisiones (60–90 s) tras una revocación; #112 da por hecho que el relé corta de inmediato.
    La revocación llega cuando la conexión ya está en pie (no por número de llamada: con la máquina
    cargada el relé cortaba en pleno handshake, #126)."""
    estado = {"revocada": False, "negativas": 0}

    def autorizacion():
        if not estado["revocada"]:
            return True
        estado["negativas"] += 1
        return False                                        # negativa confirmada, desde la primera

    rele = hacer_rele(ingest, autorizacion=autorizacion, revision_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: bool(rele.conexiones))
        estado["revocada"] = True
        assert esperar(lambda: not rele.conexiones)         # cortó…
        # …sin juntar los FALLOS_PARA_CORTAR de los fallos sin confirmar (puede haber una consulta más
        # antes de que la conexión salga de la lista, por eso no se pide «exactamente 1»)
        assert 1 <= estado["negativas"] < 3
        assert "revocó o venció" in rele.motivo_corte
        cliente.close()
    finally:
        rele.detener()


def test_tres_fallos_sin_confirmar_si_cortan(ingest):
    """El otro lado de la misma regla: los fallos de red/token (None) sí cuentan, y al llegar a
    FALLOS_PARA_CORTAR seguidos la salida se corta igual. La red «se cae» cuando la conexión ya está en pie:
    antes la primera llamada era la buena y las demás fallaban, y con la máquina cargada el vigilante juntaba
    los tres fallos (0,15 s) antes de que terminara el handshake y el relé cortaba una conexión sin empezar (#126)."""
    estado = {"red_caida": False, "fallos": 0}

    def autorizacion():
        if not estado["red_caida"]:
            return True
        estado["fallos"] += 1
        return None                                         # pura red caída

    rele = hacer_rele(ingest, autorizacion=autorizacion, revision_s=0.05)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: bool(rele.conexiones))
        estado["red_caida"] = True
        assert esperar(lambda: not rele.conexiones)         # a la tercera sin confirmar, cortó
        assert estado["fallos"] >= 3                    # la regla: tres seguidos
        cliente.close()
    finally:
        rele.detener()


def test_la_autorizacion_vencida_no_cuenta(anfitrion, reloj):
    anfitrion.autorizar("pixela", desde=reloj.ahora() - 2 * HORA_MS, hasta=reloj.ahora() - HORA_MS)
    assert autorizacion_desde_anfitrion(anfitrion, "pixela")() is False


def test_el_endpoint_de_autonomia(api_y_nucleo):
    cliente, tokens, nucleo, reloj = api_y_nucleo
    url = "/v1/personajes/pixela/autonomia"
    for quien in ("pod", "conductor", "muse"):
        h = {"Authorization": f"Bearer {tokens[quien]}"}
        assert cliente.get(url, headers=h).json()["vigente"] is False, quien
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + HORA_MS)
    for quien in ("pod", "conductor", "muse"):
        r = cliente.get(url, headers={"Authorization": f"Bearer {tokens[quien]}"})
        assert r.json()["vigente"] is True and r.json()["hasta"] == reloj.ahora() + HORA_MS, quien
    # Sin el alcance de solo lectura no hay lectura: un token con solo fila/voz recibe 403
    # (era el fallo de la review del #103 con el token del Conductor antes del alcance nuevo)…
    assert cliente.get(url, headers={"Authorization": f"Bearer {tokens['solo_fila_voz']}"}).status_code == 403
    # …y el token del pod, que SÍ lee la ruta, no puede autorizarse a sí mismo por comandos:
    assert cliente.get(url).status_code == 401
    assert cliente.get(url, headers={"Authorization": f"Bearer {tokens['pod_otra']}"}).status_code == 403


@pytest.fixture
def api_y_nucleo(nucleo, reloj):
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["muse", "conductor", "pod"]}
    t["pod_otra"] = tokens.nuevo("pod", ["otra"])
    t["solo_fila_voz"] = tokens.nuevo("conductor", ["pixela"])
    tokens.entradas[-1]["alcances"] = ["fila", "voz"]       # un token de Conductor anterior al alcance nuevo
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
        assert consulta() is False                          # negativa CONFIRMADA: False, no None
        estado["vigente"] = True
        estado["cortada"] = True
        assert consulta() is False                          # la suspensión explícita (#112) también es confirmada
    finally:
        servidor.shutdown()


def test_el_endpoint_de_autonomia_expone_la_suspension_del_turno(api_y_nucleo):
    """Re-review del #112: el endpoint de #103 solo devolvía `vigente`/`hasta` y nadie
    consultaba la suspensión: la salida seguía 60–90 s tras el corte. Ahora la respuesta
    suma `cortada` desde `Anfitrion.estado_autonomia`: con el turno suspendido,
    `cortada` es True (y el hueco de la suspensión deja `vigente` en False)."""
    cliente, tokens, nucleo, reloj = api_y_nucleo
    url = "/v1/personajes/pixela/autonomia"
    h = {"Authorization": f"Bearer {tokens['pod']}"}
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora() - HORA_MS, hasta=reloj.ahora() + 7 * 24 * HORA_MS)
    r = cliente.get(url, headers=h).json()
    assert r["vigente"] is True and r["cortada"] is False
    nucleo.anfitrion.suspender_turno("pixela", reloj.ahora() - HORA_MS // 2, reloj.ahora() + HORA_MS,
                                     motivo="corte del manager")
    r = cliente.get(url, headers=h).json()
    assert r["cortada"] is True, "la suspensión del turno no llegó al endpoint: el relé no la lee"
    assert r["vigente"] is False


def test_autorizacion_api_sin_consulta_devuelve_none_no_false(tmp_path):
    """La distinción de la re-review de las 16:30 del #103, en la propia `AutorizacionApi`: si no
    se pudo consultar (servidor caído o token ilegible) el resultado es None — «sin confirmar» —,
    no False; solo una respuesta válida con `vigente: false` es False."""
    token = tmp_path / "token.txt"
    token.write_text("token-de-mentira", "utf-8")
    caido = AutorizacionApi(f"http://127.0.0.1:{puerto_libre()}", "pixela", str(token),
                            timeout_s=2.0, registrar=lambda t: None)
    assert caido() is None                                  # nadie contesta: sin confirmar
    sin_token = AutorizacionApi("http://127.0.0.1:1", "pixela", str(tmp_path / "no-existe.txt"),
                                timeout_s=2.0, registrar=lambda t: None)
    assert sin_token() is None                              # token ilegible: sin confirmar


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


def test_el_listo_del_rele_sale_del_propio_hijo(tmp_path):
    """La media de la review del #103: con el puerto tomado por otro proceso, la sonda decía
    «listo» y el relé moría detrás. Ahora el listo es la línea «escuchando» del propio hijo."""
    from vtshow.pod.arranque import Servicio, rele_listo
    log = tmp_path / "rele-twitch.log"
    dormir = [sys.executable, "-c", "import time; time.sleep(30)"]
    ajeno = Servicio("rele-twitch", dormir, log=log)        # un proceso vivo que NO es el relé…
    ajeno.iniciar()
    try:
        assert not rele_listo(ajeno, 0)                     # …no dice «listo» aunque esté vivo
        with log.open("a", encoding="utf-8") as f:
            f.write("[rele-twitch] escuchando en 127.0.0.1:1936 para pixela\n")
        assert rele_listo(ajeno, 0)                         # la línea del propio hijo sí vale
        assert not rele_listo(ajeno, log.stat().st_size)    # pero no una línea de una corrida anterior
    finally:
        ajeno.detener()


def test_las_conexiones_se_limpian_al_cerrar(ingest, rele):
    cliente = cliente_del_rele(rele)
    handshake_y_comandos(cliente)
    assert esperar(lambda: len(rele.conexiones) == 1)
    cliente.close()
    assert esperar(lambda: rele.conexiones == [])           # ni conexiones ni hilos colgando


def test_los_hilos_de_conexiones_cerradas_no_se_acumulan(ingest, rele):
    """La baja de la review del #103: `ReleTwitch.hilos` crecía con cada conexión de la sesión."""
    for _ in range(3):
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        cliente.close()
    assert esperar(lambda: rele.conexiones == [])
    time.sleep(0.6)                                         # el aceptador purga en su ciclo de espera
    assert len(rele.hilos) <= 3                             # quedan el aceptador y el vigilante, no 3 por conexión


# ── el canario de verdad: ffmpeg real contra el ingest que parsea ───

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="sin ffmpeg en esta máquina")
def test_ffmpeg_real_contra_un_ingest_que_parsea_rtmp(ingest):
    """La prueba que la review del #103 pidió: ffmpeg REAL (el de la máquina) contra el relé y un
    ingest que parsea RTMP. Los tres comandos tienen que llegar con la clave de 43 caracteres y
    los largos bien, el marcador no puede llegar nunca, y el medio (audio/video) tiene que fluir.
    Canario: ni en el argv de ffmpeg (leído de /proc, como lo vería `ps`) ni en el entorno va la clave."""
    rele = hacer_rele(ingest, clave=CLAVE_LARGA)
    rele.iniciar()
    proc = None
    try:
        proc = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=30:size=320x240:rate=15",
             "-f", "lavfi", "-i", "sine=duration=30:frequency=440",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-f", "flv", f"rtmp://127.0.0.1:{rele.puerto}/app/{MARCADOR}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert esperar(lambda: any(n == "publish" for n, _ in ingest.comandos()), segundos=20)
        with open(f"/proc/{proc.pid}/cmdline", "rb") as f:
            argv_real = f.read()
        assert MARCADOR.encode() in argv_real               # ffmpeg solo conoce el marcador…
        assert CLAVE_LARGA.encode() not in argv_real        # …la clave no está en su argv
        comandos = {}
        for nombre, cadenas in ingest.comandos():
            comandos.setdefault(nombre, cadenas)
        for nombre in ("releaseStream", "FCPublish", "publish"):
            assert nombre in comandos, f"ffmpeg mandó {sorted(comandos)} y falta {nombre}"
            assert CLAVE_LARGA in comandos[nombre], f"{nombre} no trae la clave: {comandos[nombre]}"
        todas = [c for _, cadenas in ingest.comandos() for c in cadenas]
        assert MARCADOR not in todas
        assert esperar(lambda: any(t in (8, 9) for t, *_ in ingest.parser.mensajes), segundos=20)  # hay medio
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)
        rele.detener()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="sin ffmpeg en esta máquina")
def test_ffmpeg_real_los_timestamps_y_el_payload_coinciden_con_la_corrida_directa(ingest, tmp_path):
    """La prueba que la re-review del #103 pidió: ya no basta con que «haya medio». La corrida por
    el relé tiene que entregar los mensajes de audio (8) y video (9) con los MISMOS timestamps y
    el MISMO payload que una corrida directa de ffmpeg al mismo ingest, sin relé de por medio.
    Con el delta sumado dos veces, el audio por el relé terminaba en 7852 ms contra 6014 ms en
    directo. El medio se codifica UNA vez a un archivo y ambas corridas lo mandan con `-c copy`:
    codificar dos veces en vivo no es determinista entre corridas (comprobado: dos corridas
    directas seguidas ya difieren en marcas y payload), y la comparación no mediría al relé.
    Ojo: el parser del ingest tenía el MISMO bug del delta sumado antes de tiempo; con él, la
    corrida directa salía con las marcas corrompidas al azar (audio hasta 4065 ms en un medio de
    3 s) y la comparación fallaba sin que el relé tuviera la culpa."""
    archivo = tmp_path / "medio.flv"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=15",
         "-f", "lavfi", "-i", "sine=duration=3:frequency=440",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-f", "flv", str(archivo)],
        check=True, timeout=60)
    directo = IngestFalso().iniciar()
    rele = hacer_rele(ingest, clave=CLAVE_LARGA)
    rele.iniciar()

    def correr(destino: str, ing: IngestFalso) -> None:
        proc = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(archivo),
             "-c", "copy", "-f", "flv", destino],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=60)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
        # ffmpeg ya salió, pero el ingest parsea en su hilo: se espera a que el conteo se asiente
        vistos = -1
        limite = time.time() + 10
        while time.time() < limite:
            if len(ing.parser.mensajes) == vistos:
                return
            vistos = len(ing.parser.mensajes)
            time.sleep(0.3)

    def medio(parser: ParserRtmp) -> list[tuple[int, int, bytes]]:
        return [(tipo, marca, payload)
                for (tipo, payload, _c, _f), marca in zip(parser.mensajes, parser.marcas)
                if tipo in (8, 9)]

    try:
        correr(f"rtmp://127.0.0.1:{directo.puerto}/app/{CLAVE_LARGA}", directo)   # sin relé: la referencia
        correr(f"rtmp://127.0.0.1:{rele.puerto}/app/{MARCADOR}", ingest)          # por el relé
        assert any(n == "publish" for n, _ in ingest.comandos())
        referencia, por_rele = medio(directo.parser), medio(ingest.parser)
        assert len(referencia) > 20, f"la corrida directa trajo poco medio: {len(referencia)} mensajes"
        assert por_rele == referencia, (
            f"el medio por el relé difiere del directo: {len(por_rele)} contra {len(referencia)} mensajes; "
            f"primeras marcas directo {[m for _, m, _ in referencia[:6]]}, "
            f"por el relé {[m for _, m, _ in por_rele[:6]]}")
    finally:
        rele.detener()
        directo.detener()


# ── verificaciones para las mutaciones (sin fixtures: las usa test_pod_mutaciones) ──

def verificar_handshake():
    ingest = IngestFalso().iniciar()
    rele = hacer_rele(ingest)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        try:
            handshake_y_comandos(cliente)
        except OSError as e:
            raise AssertionError(f"el handshake no se completó: {e}") from e
        assert esperar(lambda: CLAVE.encode() in bytes(ingest.recibido))
        assert CLAVE.encode() in bytes(ingest.recibido)
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def verificar_sin_timeout_heredado():
    ingest = IngestFalso().iniciar()
    rele = hacer_rele(ingest)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: bool(rele.conexiones))
        assert rele.conexiones and rele.conexiones[0].timeout_remoto_al_conectar is None
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def verificar_soltar_del_reescritor():
    """La retención del relé REAL (la casilla del #96 tras la re-review de las 16:30 del #103):
    `ReescritorRtmp` retiene el handshake que llega a trozos sin emitir nada, y su `soltar` lo
    devuelve tal cual y deja el resto de la conexión pasando sin parsear."""
    r = ReescritorRtmp(MARCADOR.encode(), CLAVE.encode())
    trozo = b"\x03" + bytes(100)                            # un principio de C0+C1, a medias
    assert r.alimentar(trozo) == b""                        # retenido: aún no sale nada
    assert r.soltar() == trozo                              # y se suelta tal cual, sin perder ni un byte
    assert r.alimentar(b"lo-que-siga") == b"lo-que-siga"    # degradado a transparente, pero no se traba


def verificar_estado_hasta_chunk_entero():
    """El estado del reescritor solo se aplica con el chunk entero en el búfer (la alta que la
    re-review anterior cazó y la de las 16:30 volvió a pedir como mutación): un fmt 1 partido en
    dos trozos suma su delta UNA vez."""
    r = _reescritor_con_handshake()
    parser = ParserRtmp()
    parser.alimentar(r.alimentar(_chunk_fmt0(8, 8, 1, 100, b"aaaa")))
    chunk = _chunk_fmt1(8, 8, 23, b"bbbb")
    assert r.alimentar(chunk[:5]) == b""
    parser.alimentar(r.alimentar(chunk[5:]))
    assert parser.marcas == [100, 123]


def verificar_sin_autorizacion_no_sale():
    ingest = IngestFalso().iniciar()
    rele = hacer_rele(ingest, autorizacion=lambda: False)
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
