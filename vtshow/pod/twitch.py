"""Salida a Twitch del pod (issue #96, que rehace el #46): un relé local con la clave fuera de FFmpeg.

FFmpeg nunca ve la clave de transmisión. Transmite a un relé que escucha en esta misma máquina
(`rtmp://127.0.0.1:<puerto>/app/<MARCADOR>`) y el relé:

- sustituye el marcador por la clave **una sola vez**, dentro de la ventana inicial del flujo, reteniendo
  solo la cola de bytes que de verdad puede ser el principio del marcador (nunca `len(marcador)-1` bytes
  a ciegas: eso trababa el handshake RTMP en el intento anterior, el PR #89);
- conecta con Twitch por `rtmps://` y, ya conectado, deja el socket **sin timeout de lectura** y con
  keepalive TCP: un Twitch callado no corta la sesión (en #89 el `timeout=15` de `create_connection`
  se heredaba al socket TLS y la sesión moría a los 15 s de silencio);
- filtra también el sentido Twitch→FFmpeg (clave→marcador), para que un mensaje de error de Twitch
  que repita la clave no la deje escrita en `ffmpeg.log`;
- solo deja salir mientras el Núcleo tenga una autorización de autonomía **vigente para ese
  personaje**: la consulta al arrancar y la repite en un hilo vigilante; si se revoca o vence a media
  transmisión, corta las conexiones y registra el motivo (sin la clave, nunca).

La clave se lee **una sola vez**, de su archivo de secretos, al arrancar el relé. No va en argumentos
(visible en `ps`), ni en el entorno, ni en registros, ni en errores: solo vive en la memoria del relé
y en el flujo ya sustituido camino a Twitch.
"""
from __future__ import annotations

import argparse
import socket
import ssl
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .arranque import ErrorArranque

# Lo que FFmpeg pone en su URL en vez de la clave. No es un secreto: puede salir en `ps` y en registros.
MARCADOR = "PON-AQUI-LA-CLAVE"

# La sustitución solo se busca al principio del flujo (la URL del `connect` de RTMP va ahí); pasado
# este tanto, el marcador ya no apareció y el flujo pasa tal cual, con un aviso registrado.
VENTANA_SUSTITUCION = 64 * 1024

# Lo retenido que puede ser el principio del marcador se suelta si no llega nada nuevo en este tiempo:
# retener indefinidamente trababa el handshake de pregunta-respuesta (la falla de #89).
RETENCION_MAX_S = 0.5

TIMEOUT_CONEXION_S = 15.0        # solo para conectar; jamás se hereda a la sesión ya abierta
REVISION_AUTORIZACION_S = 30.0   # cada cuánto pregunta el vigilante si la autorización sigue vigente


def _registrar(texto: str) -> None:
    print(f"[rele-twitch] {texto}", file=sys.stderr, flush=True)


# ── sustitución en flujo ────────────────────────────────────────────

class ReemplazoEnFlujo:
    """Reemplaza `buscar` por `reemplazar` en un flujo de bytes que llega en trozos de cualquier tamaño.

    Retiene, como mucho, la cola que es prefijo propio de `buscar` (lo único que puede completar la
    palabra en el siguiente trozo); todo lo demás sale en el momento. Con `ventana`, la búsqueda solo
    ocurre en los primeros `ventana` bytes: pasada la ventana, lo que quedaba retenido sale tal cual y
    `agotada` queda en True (el llamador registra el aviso que toque).
    """

    def __init__(self, buscar: bytes, reemplazar: bytes, ventana: int | None = None):
        if not buscar:
            raise ValueError("lo que se busca no puede estar vacío")
        self.buscar = buscar
        self.reemplazar = reemplazar
        self.ventana = ventana
        self.hecho = False               # ya se hizo el reemplazo (o la ventana se agotó)
        self.agotada = False             # la ventana se agotó sin encontrar `buscar`
        self._retenido = b""
        self._vistos = 0

    def alimentar(self, datos: bytes) -> bytes:
        if self.hecho:
            return datos
        buf = self._retenido + datos
        self._vistos += len(datos)
        pos = buf.find(self.buscar)
        if pos >= 0:
            self.hecho = True
            self._retenido = b""
            return buf[:pos] + self.reemplazar + buf[pos + len(self.buscar):]
        if self.ventana is not None and self._vistos - len(self._retenido) >= self.ventana:
            self.hecho = True
            self.agotada = True
            self._retenido = b""
            return buf
        # Retener solo la cola que puede ser el principio de `buscar`; el resto sale ya.
        tope = min(len(buf), len(self.buscar) - 1)
        while tope > 0 and not self.buscar.startswith(buf[-tope:]):
            tope -= 1
        self._retenido = buf[-tope:] if tope else b""
        return buf[:len(buf) - tope] if tope else buf

    def soltar(self) -> bytes:
        """Lo retenido, tal cual: se acabó la espera (no llegó nada nuevo en el tiempo de retención)."""
        resto, self._retenido = self._retenido, b""
        return resto

    @property
    def retenido(self) -> bytes:
        return self._retenido


# ── la clave y la autorización ──────────────────────────────────────

def leer_clave(ruta: str | Path) -> str:
    """La clave, leída una sola vez de su archivo de secretos. Nunca aparece en el error."""
    try:
        clave = Path(ruta).read_text("utf-8").strip()
    except OSError as e:
        raise ErrorArranque(f"twitch: no se pudo leer la clave de transmisión en {ruta} ({type(e).__name__}): "
                            "móntala como secreto (ver docs/pod-pc.md, «Salida a Twitch»)") from e
    if not clave:
        raise ErrorArranque(f"twitch: el archivo de la clave de transmisión está vacío: {ruta}")
    return clave


def autorizacion_desde_anfitrion(anfitrion, slug: str) -> Callable[[], bool]:
    """La consulta directa a la tabla `autorizaciones` del Núcleo (la misma que escriben
    `autorizar_autonomia` y `revocar_autonomia`): vigente = no revocada y cubriendo este instante,
    para ESTE personaje."""
    def vigente() -> bool:
        return anfitrion.autorizacion_actual(slug) is not None
    return vigente


class AutorizacionApi:
    """La misma consulta, pero por la API del Núcleo (así la hace el pod, que no tiene la base).

    Ante cualquier fallo (red, token, respuesta rara) responde False: sin autorización demostrada
    no se sale. El token se lee de su archivo en cada consulta, como hace el Conductor con el suyo;
    la clave de transmisión jamás pasa por aquí.
    """

    def __init__(self, api_url: str, slug: str, token_archivo: str, *, timeout_s: float = 10.0,
                 registrar: Callable[[str], None] = _registrar):
        self.url = f"{api_url.rstrip('/')}/v1/personajes/{slug}/autonomia"
        self.slug = slug
        self.token_archivo = token_archivo
        self.timeout_s = timeout_s
        self.registrar = registrar
        self._ultimo_error = ""

    def __call__(self) -> bool:
        import httpx
        try:
            token = Path(self.token_archivo).read_text("utf-8").strip()
            r = httpx.get(self.url, headers={"Authorization": f"Bearer {token}"}, timeout=self.timeout_s, trust_env=False)
            r.raise_for_status()
            return bool(r.json().get("vigente"))
        except Exception as e:      # sin autorización demostrada, no se sale; el detalle no lleva secretos
            detalle = f"{type(e).__name__}: {e}"
            if detalle != self._ultimo_error:
                self._ultimo_error = detalle
                self.registrar(f"no se pudo comprobar la autorización de {self.slug} ({detalle}): no se sale")
            return False


# ── el relé ─────────────────────────────────────────────────────────

class Conexion:
    """Una sesión FFmpeg→relé→Twitch, con sus dos sentidos filtrados y sus hilos registrados."""

    def __init__(self, cliente: socket.socket, remoto: socket.socket, clave: bytes):
        self.cliente = cliente
        self.remoto = remoto
        self.salida = ReemplazoEnFlujo(MARCADOR.encode(), clave, ventana=VENTANA_SUSTITUCION)
        self.entrada = ReemplazoEnFlujo(clave, MARCADOR.encode())
        self.hilos: list[threading.Thread] = []
        self.timeout_remoto_al_conectar: float | None = remoto.gettimeout()   # None: sin timeout heredado
        self.cerrada = False
        self.motivo_cierre = ""
        self._lock = threading.Lock()

    def cerrar(self, motivo: str = "") -> None:
        with self._lock:
            if self.cerrada:
                return
            self.cerrada = True
            self.motivo_cierre = motivo or self.motivo_cierre
        for s in (self.cliente, self.remoto):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass


class ReleTwitch:
    """Escucha en local, y por cada conexión de FFmpeg abre la suya a Twitch si hay autorización."""

    def __init__(self, *, puerto: int, destino: str, clave: str, autorizacion: Callable[[], bool],
                 personaje: str = "", host: str = "127.0.0.1",
                 registrar: Callable[[str], None] = _registrar,
                 revision_s: float = REVISION_AUTORIZACION_S, retencion_s: float = RETENCION_MAX_S,
                 timeout_conexion_s: float = TIMEOUT_CONEXION_S,
                 conectar: Callable[[str, int, float], socket.socket] | None = None,
                 envolver: Callable[[socket.socket, str], socket.socket] | None = None):
        partes = urlsplit(destino)
        if partes.scheme not in ("rtmp", "rtmps") or not partes.hostname:
            raise ErrorArranque(f"twitch: el destino tiene que ser rtmps://<host>[:puerto]/…, no «{destino.split('/')[0]}//…»")
        try:
            puerto_destino = partes.port or (443 if partes.scheme == "rtmps" else 1935)
        except ValueError:
            raise ErrorArranque("twitch: el puerto del destino no es un número válido") from None
        if not 1 <= puerto_destino <= 65535:
            raise ErrorArranque(f"twitch: el puerto del destino va de 1 a 65535, no {puerto_destino}")
        if not 1 <= puerto <= 65535:
            raise ErrorArranque(f"twitch: el puerto local del relé va de 1 a 65535, no {puerto}")
        self.puerto = puerto
        self.host = host
        self.destino_host = partes.hostname
        self.destino_puerto = puerto_destino
        self.con_tls = partes.scheme == "rtmps"
        self._clave = clave.encode()
        self.autorizacion = autorizacion
        self.personaje = personaje
        self.registrar = registrar
        self.revision_s = revision_s
        self.retencion_s = retencion_s
        self.timeout_conexion_s = timeout_conexion_s
        self._conectar = conectar or (lambda h, p, t: socket.create_connection((h, p), timeout=t))
        self._envolver = envolver or self._envolver_tls
        self._oidor: socket.socket | None = None
        self._parar = threading.Event()
        self._lock = threading.Lock()
        self.conexiones: list[Conexion] = []
        self.hilos: list[threading.Thread] = []
        self.motivo_corte = ""           # por qué se cortó la salida (revocación, vencimiento…), sin secretos

    # arranque y cierre
    def iniciar(self) -> None:
        oidor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        oidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            oidor.bind((self.host, self.puerto))
        except OSError as e:
            oidor.close()
            raise ErrorArranque(f"twitch: el puerto local del relé ({self.puerto}) está ocupado o no se "
                                f"puede abrir ({type(e).__name__})") from e
        oidor.listen(4)
        oidor.settimeout(0.25)
        self._oidor = oidor
        for destino, nombre in ((self._aceptar, "aceptar"), (self._vigilar, "vigilante")):
            h = threading.Thread(target=destino, name=f"rele-twitch-{nombre}", daemon=True)
            h.start()
            self.hilos.append(h)
        self.registrar(f"escuchando en {self.host}:{self.puerto} para {self.personaje or 'el personaje'}; "
                       f"el destino es {self.destino_host}:{self.destino_puerto} (sin la clave)")

    def detener(self) -> None:
        self._parar.set()
        if self._oidor is not None:
            try:
                self._oidor.close()
            except OSError:
                pass
            self._oidor = None
        with self._lock:
            vivas = list(self.conexiones)
        for c in vivas:
            c.cerrar("el relé se detuvo")
        for h in list(self.hilos):
            h.join(timeout=2)

    def vivo(self) -> bool:
        return self._oidor is not None and not self._parar.is_set()

    # conexiones
    def _envolver_tls(self, s: socket.socket, host: str) -> socket.socket:
        return ssl.create_default_context().wrap_socket(s, server_hostname=host)

    def _abrir_remoto(self) -> socket.socket:
        s = self._conectar(self.destino_host, self.destino_puerto, self.timeout_conexion_s)
        if self.con_tls:
            s = self._envolver(s, self.destino_host)
        # Ya conectado: la sesión no hereda el timeout de conexión (la falla de #89). Un silencio
        # largo de Twitch es normal y no debe cortar nada; keepalive detecta la muerte de verdad.
        s.settimeout(None)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        return s

    def _aceptar(self) -> None:
        while not self._parar.is_set():
            try:
                cliente, _ = self._oidor.accept()
            except socket.timeout:
                continue
            except OSError:
                break                    # el oidor se cerró al detener
            h = threading.Thread(target=self._atender, args=(cliente,), name="rele-twitch-conexion", daemon=True)
            h.start()
            with self._lock:
                self.hilos.append(h)

    def _atender(self, cliente: socket.socket) -> None:
        if not self.autorizacion():
            self.motivo_corte = "sin autorización de autonomía vigente para este personaje"
            self.registrar(f"conexión rechazada: {self.motivo_corte}")
            cliente.close()
            return
        try:
            remoto = self._abrir_remoto()
        except OSError as e:
            self.registrar(f"no se pudo conectar con el destino ({type(e).__name__}): la conexión se cierra")
            cliente.close()
            return
        conexion = Conexion(cliente, remoto, self._clave)
        with self._lock:
            self.conexiones.append(conexion)
        try:
            for origen, destino_sock, filtro in ((cliente, remoto, conexion.salida),
                                                 (remoto, cliente, conexion.entrada)):
                h = threading.Thread(target=self._bombear, args=(conexion, origen, destino_sock, filtro),
                                     name="rele-twitch-bomba", daemon=True)
                h.start()
                conexion.hilos.append(h)
            for h in conexion.hilos:
                h.join()
        finally:
            conexion.cerrar()
            with self._lock:
                if conexion in self.conexiones:
                    self.conexiones.remove(conexion)
            if conexion.salida.agotada:
                self.registrar("aviso: el marcador no apareció en la ventana inicial del flujo; "
                               "la salida siguió sin sustituir (¿FFmpeg trae el marcador en su destino?)")
            if conexion.motivo_cierre:
                self.registrar(f"conexión cerrada: {conexion.motivo_cierre}")

    def _bombear(self, conexion: Conexion, origen: socket.socket, destino: socket.socket,
                 filtro: ReemplazoEnFlujo) -> None:
        """Mueve bytes en un sentido, filtrados. Lo retenido por el filtro se suelta si no llega nada
        nuevo en `retencion_s`: el handshake RTMP es pregunta-respuesta y no puede esperar al
        siguiente trozo para recibir lo que ya mandó."""
        origen.settimeout(self.retencion_s)
        try:
            while not conexion.cerrada:
                try:
                    datos = origen.recv(65536)
                except socket.timeout:
                    resto = filtro.soltar()
                    if resto:
                        destino.sendall(resto)
                    continue
                except OSError:
                    break
                if not datos:
                    resto = filtro.soltar()
                    if resto:
                        try:
                            destino.sendall(resto)
                        except OSError:
                            pass
                    break
                salida = filtro.alimentar(datos)
                if salida:
                    destino.sendall(salida)
        except OSError:
            pass
        finally:
            conexion.cerrar()

    def _vigilar(self) -> None:
        """Si la autorización se revoca o vence a media transmisión, la salida se corta y queda el motivo."""
        while not self._parar.wait(self.revision_s):
            with self._lock:
                vivas = list(self.conexiones)
            if not vivas:
                continue
            if not self.autorizacion():
                self.motivo_corte = "la autorización de autonomía se revocó o venció durante la transmisión"
                self.registrar(f"cortando la salida: {self.motivo_corte}")
                for c in vivas:
                    c.cerrar(self.motivo_corte)


# ── el proceso del relé (lo lanza el supervisor del pod) ────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vtshow.pod.twitch", description="Relé local de la salida a Twitch del pod")
    ap.add_argument("--puerto", type=int, required=True)
    ap.add_argument("--destino", required=True, help="rtmps://<host>[:puerto]/… (sin la clave)")
    ap.add_argument("--clave-archivo", required=True, help="el archivo de secretos con la clave (solo su ruta)")
    ap.add_argument("--api", required=True, help="la URL privada de la API del Núcleo")
    ap.add_argument("--personaje", required=True)
    ap.add_argument("--token-archivo", required=True, help="el archivo con el token para la API (solo su ruta)")
    ap.add_argument("--revision-s", type=float, default=REVISION_AUTORIZACION_S)
    a = ap.parse_args(argv)
    try:
        clave = leer_clave(a.clave_archivo)                       # una sola lectura en todo el proceso
        rele = ReleTwitch(puerto=a.puerto, destino=a.destino, clave=clave,
                          autorizacion=AutorizacionApi(a.api, a.personaje, a.token_archivo),
                          personaje=a.personaje, revision_s=a.revision_s)
        if not rele.autorizacion():
            _registrar("no hay autorización de autonomía vigente para este personaje: el relé no arranca")
            return 2
        rele.iniciar()
    except ErrorArranque as e:
        _registrar(f"no arrancó: {e.detalle or e}")
        return 2
    try:
        while rele.vivo():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        rele.detener()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
