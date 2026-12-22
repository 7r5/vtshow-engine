"""La PC de la cocina: su configuración, su candado, su proceso y su diario.

Reglas que vienen de la cocina actual y aquí se cumplen igual:
- UNA sola cocina viva en la PC, de cualquier origen. Antes de tomar un trabajo se toma el candado
  del sistema operativo (el mismo mutex que usa el lanzador viejo, para que se cuiden entre sí) y se
  revisa que no haya ningún proceso de cocina vivo. Si no se puede verificar, no se toma nada.
- Si la cocina se cuelga, NO se mata ni se reintenta sola: se deja de latir y el Núcleo la marca
  «atorada»; destrabar es decisión del manager. Latir significa «la cocina avanza» (CPU, salida o
  archivos nuevos), no «el adaptador sigue vivo».
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import psutil
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

log = logging.getLogger("vtshow.cocina")

PROCESOS_DE_COCINA = ("cocina_completa.py", "producir_pc.py", "producir_cancion.py")
CPU_MINIMO_S = 0.5     # cuánta CPU nueva cuenta como «avanzó»


class Interruptor:
    """Una casilla sí/no del YAML de la configuración que se vuelve a leer cada vez que se pregunta: quien edite el
    archivo (el manager, o Muse por SSH) cambia el comportamiento desde la siguiente canción, sin reiniciar el
    adaptador. Un archivo ilegible, a medio escribir o con un valor que no es sí/no NO cambia nada: vale el último
    valor bueno. Si la línea no está, vale `defecto`."""

    def __init__(self, ruta: Path, clave: str, defecto: bool, valor: bool | None = None):
        self.ruta, self.clave, self.defecto = Path(ruta), clave, defecto
        self.valor = defecto if valor is None else valor

    def __call__(self) -> bool:
        try:
            datos = yaml.safe_load(self.ruta.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, yaml.YAMLError):
            return self.valor
        if not isinstance(datos, dict):
            return self.valor
        nuevo = datos.get(self.clave, self.defecto)
        if isinstance(nuevo, bool) and nuevo != self.valor:
            log.info("%s: ahora está %s", self.clave, "encendido" if nuevo else "apagado")
            self.valor = nuevo
        return self.valor


class ConfigPC(BaseModel):
    """Lo que cambia de una PC a otra. Un token nunca va aquí: va en el archivo `token_archivo` (o, como último
    recurso, en la variable de entorno `token_env`; ver vtshow/cocina/token.py)."""
    model_config = ConfigDict(extra="forbid")

    api: str
    token_archivo: Path | None = None              # archivo con el token (relativo a esta configuración, o absoluto)
    token_env: str = "VTSHOW_TOKEN_COCINA"         # último recurso: lo ve cualquier programa del mismo usuario
    dueno: str = Field("pc-cocina", min_length=1, max_length=60)
    script: Path                                   # cocina_completa.py
    python: str = sys.executable
    trabajo: Path                                  # donde la cocina deja `cancion-<id>/`
    canciones: Path                                # canciones/ (copia de sistema, letra, guía)
    con_nombre: Path                               # canciones-con-nombre/
    estado: Path                                   # diario y salidas del adaptador
    yt_dlp: str | None = None
    ffprobe: str | None = None
    guia: str                                      # dónde deja la cocina la voz guía; {trabajo} y {kid} se rellenan
    # Los tiempos de la letra se ponen contra la voz ORIGINAL (la que separa Demucs), no contra la convertida
    voz_original: str = "{trabajo}/cancion-{kid}/completa/demucs/htdemucs/full/vocals.wav"
    alineador_python: str | None = None            # Python con stable-ts y faster-whisper; sin él, tiempos aproximados
    alineador_modelo: str = "small"
    base_id: int = Field(1000, ge=0)
    mutex: str | None = None                       # nombre del mutex de Windows que comparte con el lanzador viejo
    procesos_de_cocina: list[str] = list(PROCESOS_DE_COCINA)
    latido_cada_s: float = Field(15.0, gt=0, le=20)    # el Núcleo da 60 s de margen
    espera_s: float = Field(5.0, gt=0)
    sin_progreso_s: float = Field(900.0, gt=0)
    genero_por_internet: bool = True               # buscar el género en MusicBrainz si el manager no lo ha puesto
    letra_por_internet: bool = True                # buscar la letra con tiempos (LRCLIB) y alinearla con la voz
    contacto: str | None = Field(None, max_length=120)   # opcional: va en el User-Agent de MusicBrainz y de LRCLIB, que lo piden

    @field_validator("api")
    @classmethod
    def _api(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("api debe ser una URL http(s)")
        return v.rstrip("/")

    @classmethod
    def desde_yaml(cls, ruta: Path) -> "ConfigPC":
        datos = yaml.safe_load(Path(ruta).read_text(encoding="utf-8")) or {}
        if datos.get("token_archivo"):                 # una ruta relativa se cuenta desde la carpeta de este archivo
            datos["token_archivo"] = (Path(ruta).resolve().parent / str(datos["token_archivo"])
                                      if not Path(str(datos["token_archivo"])).is_absolute() else datos["token_archivo"])
        return cls(**datos)

    def kid(self, trabajo_id: int) -> int:
        """El número de la cocina para un trabajo. Con base_id no choca con las canciones del sistema anterior
        (sus carpetas `cancion-<n>` se reutilizan si ya existen: dos canciones con el mismo número se pisarían)."""
        return self.base_id + trabajo_id

    def ruta_guia(self, kid: int) -> Path:
        return Path(self.guia.format(trabajo=self.trabajo, kid=kid))

    def ruta_voz_original(self, kid: int) -> Path:
        return Path(self.voz_original.format(trabajo=self.trabajo, kid=kid))


# ── candado de la PC ───────────────────────────────────────────────

class Candado:
    """No bloquea: `tomar()` es True si esta instancia quedó como la única cocina de la PC. En Windows es un
    mutex con nombre (`mutex` en la configuración: el mismo que el lanzador viejo, para cuidarse entre sí; los
    mutex son de quien los toma, así que se toma y se suelta desde el mismo hilo); en los demás, un flock."""

    def __init__(self, ruta: Path, mutex: str | None = None):
        self.ruta, self.mutex = ruta, mutex
        self._fd = None
        self._h = None

    def tomar(self) -> bool:
        if self._fd is not None or self._h is not None:
            return True
        if os.name == "nt":
            return self._tomar_windows()
        return self._tomar_flock()

    def _tomar_flock(self) -> bool:
        import fcntl
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.ruta, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def _tomar_windows(self) -> bool:                       # pragma: no cover - lo cubre la CI de Windows
        """Dos mutex: el de la SESIÓN (sin prefijo; es el que usa el lanzador viejo, así que se cuidan entre sí) y el
        GLOBAL (`Global\\`; sin él, una cocina lanzada por SSH, que corre en otra sesión de Windows, no se ve).
        Si el global existe pero otro nivel de permisos no deja abrirlo, tampoco se toma: no se cocina a ciegas."""
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.ReleaseMutex.argtypes = [ctypes.c_void_p]
        base = self.mutex or "vtshow-cocina-" + hashlib.sha1(str(self.ruta).lower().encode()).hexdigest()[:12]
        tomados = []
        for nombre in (base, "Global\\" + base):
            h = k.CreateMutexW(None, False, nombre)
            if h and k.WaitForSingleObject(h, 0) in (0x0, 0x80):   # WAIT_OBJECT_0, WAIT_ABANDONED (el dueño murió: es nuestro)
                tomados.append((k, h))
                continue
            if h:
                k.CloseHandle(h)
            for k_, h_ in tomados:
                k_.ReleaseMutex(h_)
                k_.CloseHandle(h_)
            return False
        self._h = tomados
        return True

    def soltar(self) -> None:
        if self._fd is not None:
            import fcntl
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
        if self._h is not None:                            # pragma: no cover
            for k, h in self._h:
                k.ReleaseMutex(h)
                k.CloseHandle(h)
            self._h = None


# ── procesos ───────────────────────────────────────────────────────

HOLGURA_RELOJ_S = 2.0       # la hora de un archivo y la del reloj no coinciden al milisegundo (ni en todos los sistemas)


def _es_interprete(nombre: str) -> bool:
    n = (nombre or "").lower().removesuffix(".exe")
    return n.startswith("python") or n in ("py", "pythonw")


def ultima_actividad(carpetas) -> float:
    """La hora (epoch) del archivo más reciente bajo `carpetas`; 0.0 si no hay ninguno."""
    mtime = 0.0
    for c in carpetas:
        try:
            for raiz, _, archivos in os.walk(c):
                for a in archivos:
                    try:
                        mtime = max(mtime, os.stat(os.path.join(raiz, a)).st_mtime)
                    except OSError:
                        pass
        except OSError:
            pass
    return mtime


@dataclass
class Sonda:
    """Lo que se ve de la PC antes de lanzar una cocina."""
    vivas: list[tuple[int, str]]            # cocinas que SÍ se ven (pid, línea de comando)
    ciegos: list[tuple[int, str]]           # intérpretes de python cuya línea de comando no se puede leer (otro nivel de
                                            # permisos: p. ej. una cocina lanzada por SSH como administrador)
    ajena_hace_s: float | None              # hace cuánto cambió un archivo de trabajo que no es de esta instancia
    ventana_s: float

    @property
    def sospechosa(self) -> bool:
        """Hay intérpretes que no se pueden mirar Y la carpeta de trabajo se movió hace poco: puede ser una cocina ahí."""
        return bool(self.ciegos) and self.ajena_hace_s is not None and self.ajena_hace_s < self.ventana_s

    @property
    def ocupada(self) -> bool:
        return bool(self.vivas) or self.sospechosa

    def lista(self) -> list[tuple[int, str]]:
        out = list(self.vivas)
        if self.sospechosa:
            out.append((self.ciegos[0][0], f"{len(self.ciegos)} proceso(s) de python que no puedo mirar (permisos) y la carpeta "
                                           f"de trabajo cambió hace {self.ajena_hace_s:.0f} s: puede ser una cocina de otra sesión"))
        return out


def sondear(patrones, excepto: set[int] = frozenset(), *, carpetas=(), ventana_s: float = 0.0, desde: float = 0.0,
            ahora=time.time) -> Sonda:
    """Mira los procesos de la PC. `desde`: la actividad en `carpetas` anterior a esa hora (epoch) es de esta instancia
    y no cuenta como ajena. Lo que no se puede mirar se dice en `ciegos`; nunca se da por «no hay nada»."""
    patrones = {x.lower() for x in patrones}
    vivas, ciegos = [], []
    yo = os.getpid()
    for p in psutil.process_iter(["pid", "name"]):
        if p.pid in excepto or p.pid == yo:
            continue
        try:
            cmd = p.cmdline()
        except (psutil.AccessDenied, PermissionError):
            if _es_interprete(p.info.get("name") or ""):
                ciegos.append((p.pid, p.info.get("name") or ""))
            continue
        except (psutil.Error, OSError):
            continue
        if any(os.path.basename(a).lower() in patrones for a in cmd):
            try:
                if p.status() == psutil.STATUS_ZOMBIE:
                    continue
            except psutil.Error:
                pass
            vivas.append((p.pid, " ".join(cmd)[:200]))
    ultima = ultima_actividad(carpetas) if carpetas else 0.0
    return Sonda(vivas, ciegos, ahora() - ultima if ultima > desde + HOLGURA_RELOJ_S else None, ventana_s)


def cocinas_vivas(patrones, excepto: set[int] = frozenset(), **kw) -> list[tuple[int, str]]:
    """Procesos de cocina vivos en la PC (pid, texto), incluida la sospecha de una que no se puede ver (ver `Sonda`)."""
    return sondear(patrones, excepto, **kw).lista()


@dataclass
class Proceso:
    """La cocina en marcha. Sobrevive al adaptador: se puede volver a tomar por su pid + hora de inicio."""
    pid: int
    inicio: float                       # create_time: protege contra un pid reutilizado
    popen: subprocess.Popen | None = None

    def viva(self) -> bool:
        if self.popen is not None:
            return self.popen.poll() is None
        try:
            p = psutil.Process(self.pid)
            return abs(p.create_time() - self.inicio) < 1.0 and p.status() != psutil.STATUS_ZOMBIE
        except psutil.Error:
            return False

    def _arbol(self) -> list[psutil.Process]:
        try:
            raiz = psutil.Process(self.pid)
            return [raiz, *raiz.children(recursive=True)]
        except psutil.Error:
            return []

    def cpu_s(self) -> float:
        total = 0.0
        for p in self._arbol():
            try:
                t = p.cpu_times()
                total += t.user + t.system
            except psutil.Error:
                pass
        return total

    def matar(self) -> None:
        """Solo cuando el Núcleo dice que el trabajo ya no es nuestro (lo descartó o lo regresó el manager)."""
        arbol = self._arbol()
        for p in arbol:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _, vivos = psutil.wait_procs(arbol, timeout=5)
        for p in vivos:
            try:
                p.kill()
            except psutil.Error:
                pass
        psutil.wait_procs(vivos, timeout=5)
        if self.popen is not None:
            try:
                self.popen.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def lanzar(cfg: ConfigPC, kid: int, url: str, salida: Path) -> Proceso:
    """`python cocina_completa.py <id> <url>`, con su salida a un archivo (como el lanzador viejo): si el
    adaptador se reinicia, la cocina sigue y su último JSON queda ahí."""
    salida.parent.mkdir(parents=True, exist_ok=True)
    flags = 0
    extra: dict = {}
    if os.name == "nt":                                    # pragma: no cover
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        extra["start_new_session"] = True
    with open(salida, "ab") as f:
        popen = subprocess.Popen([cfg.python, str(cfg.script), str(kid), url], cwd=str(Path(cfg.script).parent),
                                 stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, creationflags=flags,
                                 env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}, **extra)
    try:
        inicio = psutil.Process(popen.pid).create_time()
    except psutil.Error:
        inicio = time.time()
    return Proceso(popen.pid, inicio, popen)


def ultimo_json(texto: str, clave: str | None = None) -> dict:
    """La última línea que es un JSON objeto (con `clave`, si se pide): lo que imprime la cocina al terminar.
    Las líneas de avance de etapa («{"etapa": …}») no son un resultado."""
    for linea in reversed((texto or "").strip().splitlines()):
        linea = linea.strip()
        if linea.startswith("{"):
            try:
                v = json.loads(linea)
            except ValueError:
                continue
            if isinstance(v, dict) and (clave is None or clave in v):
                return v
    return {}


def leer_cola(ruta: Path, bytes_: int = 65536) -> str:
    try:
        with open(ruta, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - bytes_))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


# ── progreso ───────────────────────────────────────────────────────

@dataclass
class Pulso:
    """¿La cocina avanza? CPU de todo su árbol, salida nueva o archivos nuevos en su carpeta de trabajo."""
    proceso: Proceso
    salida: Path
    carpetas: list[Path]
    sin_progreso_s: float
    reloj: callable = time.monotonic
    _huella: tuple | None = None
    _desde: float = field(default=0.0)

    def _medir(self) -> tuple:
        mtime = ultima_actividad(self.carpetas)
        try:
            tam = self.salida.stat().st_size
        except OSError:
            tam = 0
        return self.proceso.cpu_s(), tam, mtime

    def avanza(self) -> bool:
        ahora = self.reloj()
        m = self._medir()
        h = self._huella
        if h is None or abs(m[0] - h[0]) >= CPU_MINIMO_S or m[1:] != h[1:]:
            self._huella, self._desde = m, ahora
            return True
        return ahora - self._desde < self.sin_progreso_s


# ── diario ─────────────────────────────────────────────────────────

class DiarioDanado(RuntimeError):
    """El diario no se puede leer: no se cocina nada hasta que alguien lo revise."""


class Diario:
    """Qué trabajo está cocinando esta PC, para retomarlo si el adaptador se reinicia."""

    def __init__(self, ruta: Path):
        self.ruta = ruta

    def guardar(self, datos: dict) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta.with_name(f".{self.ruta.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.ruta)

    def leer(self) -> dict | None:
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise DiarioDanado(f"el diario {self.ruta} está dañado: revísalo a mano antes de cocinar (no se borra solo)")
        return datos if isinstance(datos, dict) else None

    def borrar(self) -> None:
        self.ruta.unlink(missing_ok=True)
