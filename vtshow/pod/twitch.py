"""La salida a Twitch del pod (hito 7): la clave vive en un archivo de secretos y nunca pasa por un argumento.

El destino se configura SIN la clave (`rtmps://live.twitch.tv/app`, un servidor de la lista oficial de ingesta
de Twitch) y la clave se lee de `VTSHOW_POD_CLAVE_ARCHIVO` solo en memoria, dentro del supervisor. FFmpeg no
puede recibir la URL completa sin que la clave salga en `ps`, así que transmite a un relevo local (el `Rele`):
su URL lleva un marcador del mismo largo que la clave, y el relevo —un hilo del propio supervisor que habla
TLS con el servidor de ingesta— sustituye el marcador por la clave en los primeros bytes de la conexión, que
es donde va el `publish` de RTMP, antes de que pase ningún dato de video. La clave no aparece en `ps`, ni en
variables de entorno, ni en los registros, ni en el estado del pod (`pod.json` guarda el destino sin la ruta).

Y sin autorización del manager no hay salida: además de `VTSHOW_POD_PERMITIR_REMOTO=1` y de la clave, el pod
exige el archivo de autorización (`VTSHOW_POD_AUTORIZACION_ARCHIVO`): el JSON que se deja en los secretos
cuando el manager autoriza con `autorizar_autonomia` — `{"personaje": "<slug>", "hasta": <epoch>}` — y que
tiene que estar vigente a la hora de arrancar. Sin cualquiera de las tres cosas, el pod no sale (código 3).

El relevo vive lo que vive el supervisor: si muere, la conexión de FFmpeg se cae y el pod entero se declara
caído, como con cualquier otra pieza. La prueba real contra Twitch no se hace aquí: va en los issues #50 y #52.
"""
from __future__ import annotations

import hashlib
import json
import re
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import ConfigPodInvalida

# Los servidores de ingesta de la lista oficial de Twitch: el principal y los de respaldo (live-video.net).
HOSTS_TWITCH = ("live.twitch.tv", "contribute.live-video.net")
VENTANA_SUSTITUCION = 16384          # el `connect` y el `publish` de RTMP van en los primeros bytes; el video, después


def es_destino_twitch(url: str) -> bool:
    """¿Es un servidor de ingesta de Twitch, por TLS y SIN la clave en la URL (`rtmps://…/app` y nada más)?"""
    partes = urlsplit(url)
    if partes.scheme != "rtmps" or partes.username or partes.password or partes.query or partes.fragment:
        return False
    host = (partes.hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in HOSTS_TWITCH):
        return False
    return partes.path.rstrip("/") == "/app"


def cargar_clave(ruta: str) -> str:
    """La clave de transmisión, de su archivo de secretos. Los errores nunca escriben su contenido."""
    if not ruta:
        raise ConfigPodInvalida(
            "sin_clave_twitch",
            "salir a Twitch exige VTSHOW_POD_CLAVE_ARCHIVO: la clave va en un archivo de secretos, "
            "nunca en el destino, en el entorno ni en un argumento")
    try:
        crudo = Path(ruta).read_text("utf-8")
    except OSError:
        raise ConfigPodInvalida("sin_clave_twitch", f"no se pudo leer el archivo de la clave de Twitch: {ruta}") from None
    clave = crudo.strip()
    if len(clave) < 8 or not re.fullmatch(r"[A-Za-z0-9_-]+", clave):
        raise ConfigPodInvalida(
            "sin_clave_twitch",
            "el archivo de la clave de Twitch no trae una clave válida (una sola línea, sin espacios)")
    return clave


def leer_autorizacion(ruta: str, ahora: float) -> dict:
    """La autorización del manager (`autorizar_autonomia`) tal como quedó en los secretos, vigente a `ahora`."""
    if not ruta:
        raise ConfigPodInvalida(
            "sin_autorizacion",
            "salir a Twitch exige la autorización del manager (autorizar_autonomia): su archivo va en los "
            "secretos y se apunta con VTSHOW_POD_AUTORIZACION_ARCHIVO")
    try:
        datos = json.loads(Path(ruta).read_text("utf-8"))
    except (OSError, ValueError):
        raise ConfigPodInvalida("sin_autorizacion", f"no se pudo leer el archivo de autorización del manager: {ruta}") from None
    hasta = datos.get("hasta") if isinstance(datos, dict) else None
    if not isinstance(hasta, (int, float)) or isinstance(hasta, bool) or not datos.get("personaje"):
        raise ConfigPodInvalida(
            "sin_autorizacion",
            "el archivo de autorización del manager no trae «personaje» ni la fecha «hasta» de la autorización")
    if hasta <= ahora:
        raise ConfigPodInvalida(
            "autorizacion_vencida",
            "la autorización del manager para transmitir ya venció: el pod no sale a Twitch")
    return datos


def validar_salida(cfg) -> None:
    """Lo que un destino remoto exige para que el pod salga: que sea Twitch, la clave y la autorización."""
    from .config import _sin_clave
    if not es_destino_twitch(cfg.destino):
        raise ConfigPodInvalida(
            "destino_remoto_invalido",
            "un destino remoto solo puede ser un servidor de ingesta de Twitch, por rtmps y SIN la clave "
            f"(rtmps://<ingesta>/app). «{_sin_clave(cfg.destino)}» no vale")
    cargar_clave(cfg.clave_archivo)
    leer_autorizacion(cfg.autorizacion_archivo, time.time())


def marcador(clave: str) -> str:
    """El texto que ocupa el lugar de la clave en la URL del relevo: su mismo largo, sin ser la clave ni servir para sacarla."""
    huella = hashlib.sha256(clave.encode("utf-8")).hexdigest()
    return (huella * (len(clave) // len(huella) + 1))[:len(clave)]


def url_para_ffmpeg(cfg) -> str:
    """La URL que sí recibe FFmpeg: la del relevo local, con el marcador donde iría la clave."""
    return f"rtmp://127.0.0.1:{cfg.rele_puerto}/app/{marcador(cargar_clave(cfg.clave_archivo))}"


def crear_rele(cfg) -> "Rele":
    return Rele(cfg.destino, cargar_clave(cfg.clave_archivo), cfg.rele_puerto)


# ── la sustitución del marcador por la clave ────────────────────────

class Sustituidor:
    """Sustituye el marcador por la clave solo en los primeros `ventana` bytes del flujo (donde va el `publish`).

    El marcador puede venir partido entre dos lecturas de la red: se guarda la cola que podría ser su principio.
    Pasada la ventana ya solo pasa video y audio: ahí no se toca nada.
    """

    def __init__(self, marcador_: bytes, clave: bytes, ventana: int = VENTANA_SUSTITUCION):
        self._m, self._c, self._ventana = marcador_, clave, ventana
        self._buf = bytearray()
        self._entregados = 0
        self._agotada = False

    def _corte_seguro(self, candidato: bytes, hasta: int) -> int:
        """Cuánto se puede soltar sin partir un marcador: si el corte cae dentro de uno posible (el trozo
        termina con el principio del marcador), se retrocede hasta su inicio."""
        corte = hasta
        while corte > 0:
            k = 0
            for n in range(min(len(self._m) - 1, corte), 0, -1):
                if candidato[corte - n:corte] == self._m[:n]:
                    k = n
                    break
            if not k:
                break
            corte -= k
        return corte

    def alimentar(self, datos: bytes) -> bytes:
        if self._agotada:
            return datos
        self._buf += datos
        candidato = bytes(self._buf)
        quedan = self._ventana - self._entregados
        if len(candidato) > quedan:
            # la ventana se acaba en esta entrega: se sustituye hasta donde llega y el resto pasa tal cual
            trozo = candidato[:quedan].replace(self._m, self._c)
            self._buf = bytearray()
            self._entregados += len(candidato)
            self._agotada = True
            return trozo + candidato[quedan:]
        corte = self._corte_seguro(candidato, max(0, len(candidato) - (len(self._m) - 1)))
        trozo = candidato[:corte].replace(self._m, self._c)
        self._buf = bytearray(candidato[corte:])
        self._entregados += corte
        return trozo

    def vaciar(self) -> bytes:
        """Lo que quedó en la cola al cerrarse la conexión (ya no se puede esperar al resto del marcador)."""
        resto = bytes(self._buf)
        if not self._agotada:
            resto = resto.replace(self._m, self._c)
        self._buf = bytearray()
        return resto


# ── el relevo ───────────────────────────────────────────────────────

class Rele:
    """Un puente TCP local: FFmpeg publica aquí sin la clave y el puente lo lleva al servidor de ingesta con ella.

    Vive en hilos del supervisor (no es un proceso: no sale en `ps` con nada). Hacia Twitch habla TLS si el
    destino es `rtmps` (el puerto por defecto es 443; con `rtmp` sería 1935, solo para las pruebas locales).
    """

    def __init__(self, destino: str, clave: str, puerto: int):
        partes = urlsplit(destino)
        self.host = partes.hostname or ""
        self.puerto_remoto = partes.port or (443 if partes.scheme == "rtmps" else 1935)
        self.tls = partes.scheme == "rtmps"
        self._clave = clave.encode("utf-8")
        self._marcador = marcador(clave).encode("utf-8")
        self.puerto = puerto
        self._srv: socket.socket | None = None
        self._parar = threading.Event()
        self._hilos: list[threading.Thread] = []
        self._conexiones: list[socket.socket] = []

    @property
    def url(self) -> str:
        return f"rtmp://127.0.0.1:{self.puerto}/app/{self._marcador.decode('ascii')}"

    def iniciar(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.puerto))
        srv.listen(4)
        srv.settimeout(0.5)
        self._srv = srv
        h = threading.Thread(target=self._aceptar, daemon=True, name="pod-rele-twitch")
        h.start()
        self._hilos.append(h)

    def detener(self) -> None:
        self._parar.set()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
        for s in list(self._conexiones):
            try:
                s.close()
            except OSError:
                pass
        for h in self._hilos:
            h.join(timeout=2)

    def _aceptar(self) -> None:
        while not self._parar.is_set():
            try:
                cliente, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            h = threading.Thread(target=self._puente, args=(cliente,), daemon=True, name="pod-rele-twitch-conexion")
            h.start()
            self._hilos.append(h)

    def _abrir_remoto(self) -> socket.socket:
        remoto = socket.create_connection((self.host, self.puerto_remoto), timeout=15)
        if self.tls:
            remoto = ssl.create_default_context().wrap_socket(remoto, server_hostname=self.host)
        return remoto

    def _puente(self, cliente: socket.socket) -> None:
        try:
            remoto = self._abrir_remoto()
        except OSError:
            cliente.close()
            return
        self._conexiones += [cliente, remoto]
        sustituidor = Sustituidor(self._marcador, self._clave)
        hilos = [threading.Thread(target=self._bombear, args=(cliente, remoto, sustituidor.alimentar, sustituidor.vaciar),
                                  daemon=True),
                 threading.Thread(target=self._bombear, args=(remoto, cliente, None, None), daemon=True)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        for s in (cliente, remoto):
            try:
                s.close()
            except OSError:
                pass

    @staticmethod
    def _bombear(origen: socket.socket, destino: socket.socket, transformar=None, al_cerrar=None) -> None:
        try:
            while True:
                datos = origen.recv(65536)
                if not datos:
                    break
                salida = transformar(datos) if transformar else datos
                if salida:
                    destino.sendall(salida)
            if al_cerrar:
                resto = al_cerrar()
                if resto:
                    destino.sendall(resto)
        except OSError:
            pass
        finally:
            try:
                destino.shutdown(socket.SHUT_WR)
            except OSError:
                pass
