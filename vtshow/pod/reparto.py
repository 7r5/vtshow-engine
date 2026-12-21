"""El repartidor del pod (issue #100): una sola codificación, dos destinos.

Con el espejo de YouTube encendido, FFmpeg ya no transmite al relé de Twitch: transmite **una
sola vez** a esta pieza local, y el repartidor copia cada mensaje RTMP a los dos relés (el de
Twitch, #96, y el de YouTube, #100), cada uno con su clave y su autorización. FFmpeg codifica una
vez; el reparto es a nivel de mensaje, con el parser y el troceador del propio relé
(`ReescritorRtmp._trocear` y `_EstadoMensaje`), sin un segundo FFmpeg ni una segunda codificación.

Las reglas del reparto:

- **El destino principal (Twitch) manda.** Si su relé no acepta la conexión o se cae y no vuelve
  en `espera_principal_s`, el repartidor cierra la conexión de FFmpeg: el pod se entera igual que
  cuando el relé de Twitch rechazaba la conexión directa (sin autorización, FFmpeg no transmite
  a ninguna parte, tampoco a YouTube).
- **El espejo (YouTube) nunca tumba al principal.** Si su relé no está o se cae, sus mensajes se
  descartan y se reconecta con espera creciente (1 s → 30 s); al volver recibe primero el
  **preámbulo** de la sesión (los mensajes hasta la primera cabecera de video y la primera de audio: `connect`,
  `publish`, la metadata y las cabeceras de códec) y sigue con el vivo — el siguiente fotograma clave llega en
  ≤ `clave_cada_s` segundos. Su alarma la levanta su propio relé, no el repartidor.
- **Nada de claves aquí.** El repartidor solo ve el marcador, como FFmpeg: las claves viven en
  los relés. Lo que reparte son mensajes con el marcador intacto.
- **Las respuestas del principal vuelven a FFmpeg** (sus `_result`/`onStatus` son los de la
  sesión, como con el relé directo); las del espejo se drenan y se descartan.
"""
from __future__ import annotations

import argparse
import os
import queue
import select
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .arranque import ErrorArranque
from .twitch import ReescritorRtmp, _EstadoMensaje

_TAM_CHUNK_DEFECTO = 128
_TIPOS_AV = (8, 9)                     # audio y video: el preámbulo va hasta el primero de estos


def _registrar(texto: str) -> None:
    print(f"[repartidor] {texto}", file=sys.stderr, flush=True)


def _leer_n(sock: socket.socket, n: int) -> bytes:
    datos = b""
    while len(datos) < n:
        trozo = sock.recv(n - len(datos))
        if not trozo:
            raise ConnectionError(f"el otro lado cerró con {len(datos)} de {n} bytes del handshake")
        datos += trozo
    return datos


def handshake_servidor(sock: socket.socket) -> None:
    """El lado servidor del handshake RTMP, pregunta-respuesta: C0+C1 → S0+S1+S2 → C2."""
    c0c1 = _leer_n(sock, 1537)
    if c0c1[0] != 3:
        raise ConnectionError(f"versión RTMP no soportada: {c0c1[0]}")
    c1 = c0c1[1:]
    s1 = int(time.time()).to_bytes(4, "big") + b"\x00" * 4 + os.urandom(1528)
    sock.sendall(b"\x03" + s1 + c1)                       # S0 + S1 + S2 (el eco del C1)
    _leer_n(sock, 1536)                                   # el C2: su contenido no se verifica


def handshake_cliente(sock: socket.socket) -> None:
    """El lado cliente del handshake RTMP contra un relé: C0+C1 → S0+S1+S2 → C2 (eco del S1)."""
    c1 = int(time.time()).to_bytes(4, "big") + b"\x00" * 4 + os.urandom(1528)
    sock.sendall(b"\x03" + c1)
    s0s1 = _leer_n(sock, 1537)
    if s0s1[0] != 3:
        raise ConnectionError(f"versión RTMP no soportada: {s0s1[0]}")
    _leer_n(sock, 1536)                                   # el S2
    sock.sendall(s0s1[1:])                                # el C2 es el eco del S1


@dataclass(frozen=True)
class Mensaje:
    csid: int
    marca: int
    tipo: int
    flujo: int
    payload: bytes


class SeparadorMensajes:
    """Reensambla mensajes RTMP de un flujo de chunks (el mismo criterio que el parser del relé:
    el estado de cada csid solo se toca con el chunk entero en el búfer)."""

    def __init__(self):
        self._buf = bytearray()
        self._estados: dict[int, _EstadoMensaje] = {}
        self._tam = _TAM_CHUNK_DEFECTO

    def alimentar(self, datos: bytes) -> list[Mensaje]:
        self._buf += datos
        salida: list[Mensaje] = []
        while True:
            m = self._un_chunk()
            if m is None:
                return salida
            if m is not False:
                salida.append(m)

    def _un_chunk(self):
        buf = self._buf
        if not buf:
            return None
        b0 = buf[0]
        fmt, csid, pos = b0 >> 6, b0 & 0x3F, 1
        if csid == 0:
            if len(buf) < 2:
                return None
            csid, pos = 64 + buf[1], 2
        elif csid == 1:
            if len(buf) < 3:
                return None
            csid, pos = 64 + buf[1] + 256 * buf[2], 3
        estado = self._estados.setdefault(csid, _EstadoMensaje())
        mh = {0: 11, 1: 7, 2: 3, 3: 0}[fmt]
        if len(buf) < pos + mh:
            return None
        if fmt == 3:
            con_ext = estado.con_ext
        else:
            con_ext = int.from_bytes(buf[pos:pos + 3], "big") == 0xFFFFFF
        total = pos + mh + (4 if con_ext else 0)
        if len(buf) < total:
            return None
        cab = bytes(buf[pos:pos + mh])
        ext = int.from_bytes(buf[pos + mh:total], "big") if con_ext else 0
        if fmt == 0:
            nueva_marca = ext if con_ext else int.from_bytes(cab[0:3], "big")
            nueva_longitud = int.from_bytes(cab[3:6], "big")
            nuevo_tipo = cab[6]
            nuevo_flujo = int.from_bytes(cab[7:11], "little")
            nuevo_delta = nueva_marca
            abre = True
        elif fmt == 1:
            nuevo_delta = ext if con_ext else int.from_bytes(cab[0:3], "big")
            nueva_marca = estado.marca + nuevo_delta
            nueva_longitud = int.from_bytes(cab[3:6], "big")
            nuevo_tipo = cab[6]
            nuevo_flujo = estado.flujo
            abre = True
        elif fmt == 2:
            nuevo_delta = ext if con_ext else int.from_bytes(cab[0:3], "big")
            nueva_marca = estado.marca + nuevo_delta
            nueva_longitud = estado.longitud
            nuevo_tipo = estado.tipo
            nuevo_flujo = estado.flujo
            abre = True
        elif estado.restante == 0:
            nuevo_delta = estado.delta
            nueva_marca = estado.marca + nuevo_delta
            nueva_longitud = estado.longitud
            nuevo_tipo = estado.tipo
            nuevo_flujo = estado.flujo
            abre = True
        else:
            nueva_marca, nueva_longitud = estado.marca, estado.longitud
            nuevo_tipo, nuevo_flujo, nuevo_delta = estado.tipo, estado.flujo, estado.delta
            abre = False
        restante = nueva_longitud if abre else estado.restante
        tomar = min(self._tam, restante)
        if len(buf) < total + tomar:
            return None
        if abre:
            estado.marca = nueva_marca
            estado.longitud = nueva_longitud
            estado.tipo = nuevo_tipo
            estado.flujo = nuevo_flujo
            estado.delta = nuevo_delta
            estado.con_ext = con_ext
            estado.iniciado = True
            estado.parcial = bytearray()
            estado.restante = nueva_longitud
        estado.parcial += buf[total:total + tomar]
        estado.restante -= tomar
        del buf[:total + tomar]
        if estado.restante > 0:
            return False                                   # el mensaje sigue incompleto
        payload = bytes(estado.parcial)
        estado.parcial = bytearray()
        if estado.tipo == 1 and len(payload) >= 4:         # «Set Chunk Size» del cliente
            n = int.from_bytes(payload[:4], "big") & 0x7FFFFFFF
            if 1 <= n <= 0xFFFFFF:
                self._tam = n
        return Mensaje(csid=csid, marca=estado.marca, tipo=estado.tipo,
                       flujo=estado.flujo, payload=payload)


def trocear_mensaje(estados: dict[int, _EstadoMensaje], m: Mensaje) -> bytes:
    """El mensaje, troceado para UN destino (cada destino lleva su propio estado de csid)."""
    e = estados.setdefault(m.csid, _EstadoMensaje())
    e.marca, e.longitud, e.tipo, e.flujo = m.marca, len(m.payload), m.tipo, m.flujo
    e.con_ext = m.marca >= 0xFFFFFF
    return ReescritorRtmp._trocear(m.csid, e, m.payload)


class _Sesion:
    """Una conexión de FFmpeg y el estado compartido de su reparto."""

    def __init__(self, destinos: dict[str, int]):
        self.preambulo: list[Mensaje] = []
        self.preambulo_listo = False
        self._av_vistos: set[int] = set()
        self.colas: dict[str, queue.Queue] = {n: queue.Queue() for n in destinos}
        self.cerrar = threading.Event()
        self.lock = threading.Lock()

    def repartir(self, m: Mensaje) -> None:
        with self.lock:
            if not self.preambulo_listo:
                # El preámbulo llega hasta tener la primera cabecera de video Y la primera de audio: FFmpeg
                # (el muxer FLV) manda metadata, cabecera del video, cabecera del audio y luego los cuadros.
                # Un destino que se reconecta sin la cabecera del audio recibe el audio sin su configuración
                # y se queda sin sonido. Si llega un segundo mensaje del mismo tipo antes de que aparezca el
                # otro, la fuente es de un solo tipo: el preámbulo termina ahí (sin ese cuadro).
                if m.tipo in _TIPOS_AV and m.tipo in self._av_vistos:
                    self.preambulo_listo = True
                else:
                    self.preambulo.append(m)
                    if m.tipo in _TIPOS_AV:
                        self._av_vistos.add(m.tipo)
                        self.preambulo_listo = self._av_vistos >= set(_TIPOS_AV)
        for cola in self.colas.values():
            if cola.qsize() > 8192:                # un destino caído no acumula el show entero:
                try:                               # su cola se recorta y al volver recibe el
                    cola.get_nowait()              # preámbulo y el vivo, no el pasado
                except queue.Empty:
                    pass
            cola.put(m)


class Repartidor:
    """Escucha a FFmpeg y copia cada mensaje a los relés de sus destinos."""

    def __init__(self, *, puerto: int, destinos: dict[str, int], principal: str,
                 host: str = "127.0.0.1", registrar: Callable[[str], None] = _registrar,
                 espera_principal_s: float = 20.0, reconexion_min_s: float = 1.0,
                 reconexion_max_s: float = 30.0,
                 conectar: Callable[[str, int, float], socket.socket] | None = None):
        if principal not in destinos:
            raise ErrorArranque(f"reparto: el destino principal «{principal}» no está entre los destinos")
        if not 1 <= puerto <= 65535:
            raise ErrorArranque(f"reparto: el puerto local va de 1 a 65535, no {puerto}")
        for nombre, p in destinos.items():
            if not 1 <= p <= 65535:
                raise ErrorArranque(f"reparto: el puerto del destino «{nombre}» va de 1 a 65535, no {p}")
        self.puerto = puerto
        self.host = host
        self.destinos = dict(destinos)
        self.principal = principal
        self.registrar = registrar
        self.espera_principal_s = espera_principal_s
        self.reconexion_min_s = reconexion_min_s
        self.reconexion_max_s = reconexion_max_s
        self._conectar = conectar or (lambda h, p, t: socket.create_connection((h, p), timeout=t))
        self._oidor: socket.socket | None = None
        self._destino_ok: dict[str, bool] = {n: False for n in destinos}
        self._parar = threading.Event()
        self._cliente: socket.socket | None = None
        self._hilos: list[threading.Thread] = []

    def iniciar(self) -> None:
        oidor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        oidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            oidor.bind((self.host, self.puerto))
        except OSError as e:
            oidor.close()
            raise ErrorArranque(f"reparto: el puerto local ({self.puerto}) está ocupado o no se "
                                f"puede abrir ({type(e).__name__})") from e
        oidor.listen(4)
        oidor.settimeout(0.25)
        self._oidor = oidor
        h = threading.Thread(target=self._aceptar, name="repartidor-aceptar", daemon=True)
        h.start()
        self._hilos.append(h)
        self.registrar(f"escuchando en {self.host}:{self.puerto}; destinos: "
                       + ", ".join(f"{n}→:{p}" for n, p in self.destinos.items())
                       + f"; principal: {self.principal}")

    def detener(self) -> None:
        self._parar.set()
        if self._oidor is not None:
            try:
                self._oidor.close()
            except OSError:
                pass
            self._oidor = None
        self._cerrar_cliente()
        for h in list(self._hilos):
            h.join(timeout=2)

    def vivo(self) -> bool:
        return self._oidor is not None and not self._parar.is_set()

    def _cerrar_cliente(self) -> None:
        c, self._cliente = self._cliente, None
        if c is not None:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def _aceptar(self) -> None:
        while not self._parar.is_set():
            try:
                cliente, _ = self._oidor.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if self._cliente is not None:
                self.registrar("ya hay una fuente transmitiendo: la conexión nueva se cierra")
                cliente.close()
                continue
            h = threading.Thread(target=self._atender, args=(cliente,), name="repartidor-fuente", daemon=True)
            h.start()
            self._hilos.append(h)

    def _atender(self, cliente: socket.socket) -> None:
        self._cliente = cliente
        sesion = _Sesion(self.destinos)
        hilos = []
        try:
            cliente.settimeout(15)
            handshake_servidor(cliente)
            cliente.settimeout(None)
            for nombre, puerto_destino in self.destinos.items():
                h = threading.Thread(target=self._bucle_destino,
                                     args=(sesion, nombre, puerto_destino, cliente),
                                     name=f"repartidor-{nombre}", daemon=True)
                h.start()
                hilos.append(h)
            vigilante = threading.Thread(target=self._vigilar_principal, args=(sesion,),
                                         name="repartidor-vigilante", daemon=True)
            vigilante.start()
            separador = SeparadorMensajes()
            while not sesion.cerrar.is_set() and not self._parar.is_set():
                listos, _, _ = select.select([cliente], [], [], 0.5)
                if not listos:
                    continue
                datos = cliente.recv(65536)
                if not datos:
                    break
                for m in separador.alimentar(datos):
                    sesion.repartir(m)
        except (OSError, ConnectionError) as e:
            self.registrar(f"la fuente se cerró ({type(e).__name__})")
        finally:
            sesion.cerrar.set()
            self._cerrar_cliente()
            for h in hilos:
                h.join(timeout=2)

    def _vigilar_principal(self, sesion: _Sesion) -> None:
        """Sin el destino principal, la fuente no tiene a dónde salir: se cierra su conexión
        (FFmpeg falla y el supervisor del pod actúa, como cuando el relé rechaza la conexión)."""
        limite = time.monotonic() + self.espera_principal_s
        while not sesion.cerrar.wait(0.5):
            if self._destino_ok.get(self.principal, False):
                limite = time.monotonic() + self.espera_principal_s
                continue
            if time.monotonic() >= limite:
                self.registrar(f"el destino principal ({self.principal}) no volvió en "
                               f"{self.espera_principal_s:g} s: se cierra la fuente")
                sesion.cerrar.set()
                self._cerrar_cliente()
                return

    def _drenar(self, sesion: _Sesion, sock: socket.socket, devolver_a: socket.socket | None,
                perdido: threading.Event) -> None:
        """Lo que el destino contesta: el del principal vuelve a la fuente (sus `_result` y
        `onStatus` son los de la sesión de FFmpeg, como con el relé directo del #96); el del
        espejo se descarta. Drenar también detecta el cierre: cuando el destino cierra, `perdido`
        avisa al bucle de envío, que reconecta aunque la fuente no esté mandando nada en ese
        momento (sin el aviso solo se enteraba al fallar un envío: una fuente callada justo
        después del cierre dejaba al destino desconectado hasta el siguiente mensaje)."""
        try:
            while not sesion.cerrar.is_set():
                datos = sock.recv(65536)
                if not datos:
                    break
                if devolver_a is not None:
                    devolver_a.sendall(datos)
        except OSError:
            pass
        finally:
            perdido.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _bucle_destino(self, sesion: _Sesion, nombre: str, puerto_destino: int,
                       cliente: socket.socket) -> None:
        es_principal = nombre == self.principal
        espera = self.reconexion_min_s
        reconexion = False
        while not sesion.cerrar.is_set() and not self._parar.is_set():
            sock = None
            try:
                sock = self._conectar(self.host, puerto_destino, 5.0)
                sock.settimeout(15)
                handshake_cliente(sock)
                sock.settimeout(None)
                perdido = threading.Event()
                drenaje = threading.Thread(target=self._drenar,
                                           args=(sesion, sock, cliente if es_principal else None, perdido),
                                           name=f"repartidor-{nombre}-drenaje", daemon=True)
                drenaje.start()
                estados: dict[int, _EstadoMensaje] = {}
                cola = sesion.colas[nombre]
                if reconexion:
                    # Lo que se juntó en la cola mientras no había destino es vivo viejo: se
                    # descarta. El destino recibe el preámbulo de la sesión y sigue con el vivo.
                    while True:
                        try:
                            cola.get_nowait()
                        except queue.Empty:
                            break
                    with sesion.lock:
                        preambulo = list(sesion.preambulo)
                    for m in preambulo:
                        sock.sendall(trocear_mensaje(estados, m))
                    self.registrar(f"destino {nombre}: reconectado, preámbulo reenviado "
                                   f"({len(preambulo)} mensajes)")
                else:
                    self.registrar(f"destino {nombre}: conectado")
                self._destino_ok[nombre] = True
                espera = self.reconexion_min_s
                while not sesion.cerrar.is_set() and not self._parar.is_set():
                    if perdido.is_set():
                        raise ConnectionError("el destino cerró la conexión")
                    try:
                        m = cola.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    sock.sendall(trocear_mensaje(estados, m))
            except (OSError, ConnectionError) as e:
                self._destino_ok[nombre] = False
                if not sesion.cerrar.is_set():
                    self.registrar(f"destino {nombre}: se perdió la conexión ({type(e).__name__}); "
                                   f"se reintenta en {espera:g} s sin tocar a los demás")
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            reconexion = True
            if sesion.cerrar.wait(espera):
                return
            espera = min(espera * 2, self.reconexion_max_s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vtshow.pod.reparto", description="Repartidor local del pod: una codificación, dos destinos")
    ap.add_argument("--puerto", type=int, required=True)
    ap.add_argument("--principal", required=True, help="el nombre del destino que manda (twitch)")
    ap.add_argument("--destino", action="append", required=True,
                    help="NOMBRE:PUERTO del relé local de cada destino (se repite)")
    ap.add_argument("--espera-principal-s", type=float, default=20.0)
    a = ap.parse_args(argv)
    destinos: dict[str, int] = {}
    for d in a.destino:
        nombre, _, puerto = d.rpartition(":")
        if not nombre or not puerto.isdigit():
            ap.error(f"--destino espera NOMBRE:PUERTO, no «{d}»")
        destinos[nombre] = int(puerto)
    try:
        repartidor = Repartidor(puerto=a.puerto, destinos=destinos, principal=a.principal,
                                espera_principal_s=a.espera_principal_s)
        repartidor.iniciar()
    except ErrorArranque as e:
        _registrar(f"no arrancó: {e.detalle or e}")
        return 2
    try:
        while repartidor.vivo():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        repartidor.detener()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
