"""El medidor del hito 2: corre dentro del pod, mientras transmite, y deja los datos crudos en una carpeta.

    vtshow pod medir --horas 2 --carpeta /medicion/2026-12-17

Cada cuánto, qué (todo ajustable):

    10 s    CPU y memoria del contenedor (cgroup), por programa (Chromium, FFmpeg…), los descriptores
            abiertos del renderer de Chromium (total y por tipo, de `/proc/<pid>/fd`), lo que dice FFmpeg
            (fotogramas, duplicados, descartados, bitrate), lo que dice MediaMTX (bytes, desde cuándo está lista)
            y la salud de la página de escenas (`pagina_viva` y `edad_ms` de su `/v1/salud`, #65)
     5 min  ffprobe del stream: códec, tamaño, fps, audio, e intervalo entre fotogramas clave
    30 min  desfase de audio y video (14 s leyendo el stream), y uno más al terminar, de 26 s (el doble de pares)
     1 min  una captura de la pantalla (JPEG)

Solo guarda datos crudos (JSON por líneas): el veredicto lo calcula `informe`, así los umbrales se pueden
ajustar después sin volver a medir 2 horas. La CPU de la propia medición (este programa y sus ffprobe/ffmpeg)
se resta de la del pod, para no medirse a sí misma.

Y mientras mide, el propio runner mantiene `estado.json` en la carpeta (ver `estado.py`, #160): fase,
transcurrido y último dato, consultable con `vtshow pod estado <carpeta>` sin entrar a la máquina.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from ..reloj import MINUTO, SEGUNDO, Reloj, RelojReal
from . import comandos as cmd
from . import desfase as modulo_desfase
from . import estado as modulo_estado
from .config import Config

GRUPOS = (("chrom", "chromium"), ("ffmpeg", "ffmpeg"), ("xvfb", "xvfb"), ("pulseaudio", "pulseaudio"),
          ("mediamtx", "mediamtx"), ("python", "python"), ("vtshow", "python"))


def grupo_de(comm: str) -> str:
    bajo = comm.lower()
    return next((g for prefijo, g in GRUPOS if bajo.startswith(prefijo)), "otros")


# ── lecturas del sistema (cada una se prueba con archivos de muestra) ───────

def _clave(ruta: Path, clave: str) -> int | None:
    try:
        for linea in ruta.read_text().splitlines():
            nombre, _, valor = linea.partition(" ")
            if nombre == clave:
                return int(valor)
    except (OSError, ValueError):
        pass
    return None


def _detalle_memoria(ruta: Path, nombres: dict[str, str]) -> dict[str, int]:
    """De qué está hecha la memoria: heap de los programas (`anon`), caché de archivos, memoria compartida, núcleo.

    Sirve para saber *dónde* crece cuando la memoria de trabajo crece; no entra al veredicto. Lo que falte se omite.
    """
    valores: dict[str, int] = {}
    try:
        for linea in ruta.read_text().splitlines():
            nombre, _, valor = linea.partition(" ")
            valores[nombre] = int(valor)
    except (OSError, ValueError):
        return {}
    return {nuestro: valores[suyo] for nuestro, suyo in nombres.items() if suyo in valores}


_DETALLE_V2 = {"anon": "anon", "archivo": "file", "compartida": "shmem", "archivo_activo": "active_file",
               "archivo_inactivo": "inactive_file", "nucleo": "kernel", "anon_thp": "anon_thp"}
_DETALLE_V1 = {"anon": "total_rss", "archivo": "total_cache", "compartida": "total_shmem",
               "archivo_activo": "total_active_file", "archivo_inactivo": "total_inactive_file", "anon_thp": "total_rss_huge"}


def leer_cgroup(raiz: str = "/sys/fs/cgroup") -> dict[str, Any] | None:
    """CPU acumulada (µs) y memoria de trabajo (bytes) del contenedor. cgroup v2 o v1 (Docker Desktop usa uno u otro).

    Memoria de trabajo = uso − caché inactiva de archivos: lo mismo que muestra `docker stats`. `detalle` desglosa la
    memoria (bytes) para poder decir dónde crece.
    """
    r = Path(raiz)
    try:
        if (r / "cpu.stat").exists() and (r / "memory.current").exists():                       # v2
            uso = int((r / "memory.current").read_text())
            inactivo = _clave(r / "memory.stat", "inactive_file") or 0
            cpu = _clave(r / "cpu.stat", "usage_usec")
            if cpu is None:
                return None
            return {"version": 2, "cpu_us": cpu, "mem_bytes": max(uso - inactivo, 0),
                    "detalle": _detalle_memoria(r / "memory.stat", _DETALLE_V2)}
        if (r / "cpuacct" / "cpuacct.usage").exists() and (r / "memory" / "memory.usage_in_bytes").exists():   # v1
            uso = int((r / "memory" / "memory.usage_in_bytes").read_text())
            inactivo = _clave(r / "memory" / "memory.stat", "total_inactive_file") or 0
            return {"version": 1, "cpu_us": int((r / "cpuacct" / "cpuacct.usage").read_text()) // 1000,
                    "mem_bytes": max(uso - inactivo, 0),
                    "detalle": _detalle_memoria(r / "memory" / "memory.stat", _DETALLE_V1)}
    except (OSError, ValueError):
        return None
    return None


def _paginas_enormes(ruta: Path) -> int | None:
    """Bytes de memoria anónima de un proceso que el kernel tiene en páginas enormes (THP), de `smaps_rollup`."""
    try:
        for linea in ruta.read_text().splitlines():
            if linea.startswith("AnonHugePages:"):
                return int(linea.split()[1]) * 1024                  # el archivo da kB
    except (OSError, ValueError, IndexError):
        pass
    return None


def _tipo_descriptor(destino: str) -> str:
    """De qué es un descriptor, por el destino de su enlace en `/proc/<pid>/fd`: para saber qué fuga (#19)."""
    if destino.startswith("socket:"):
        return "sockets"
    if destino.startswith("pipe:"):
        return "pipes"
    if destino.startswith("anon_inode:"):
        return "anon_inode"
    if "memfd" in destino or destino.startswith("/dev/shm"):
        return "memfd_shm"
    if destino.startswith("/"):
        return "archivos"
    return "otros"


def descriptores_de_un_proceso(carpeta_fd: Path) -> tuple[int, dict[str, int]] | None:
    """Cuántos descriptores tiene abiertos un proceso y de qué tipo son.

    Si la carpeta `fd` no se puede leer (sin permiso o el proceso murió), regresa `None` — «no se
    pudo leer» — en vez de un 0 que se sumaría como dato real y escondería la fuga (#116): es el
    mismo criterio del resto del módulo, donde lo que no se puede leer se omite y no se inventa.
    """
    total, por_tipo = 0, {}
    try:
        entradas = list(carpeta_fd.iterdir())
    except OSError:
        return None
    for entrada in entradas:
        try:
            destino = os.readlink(entrada)
        except OSError:
            continue                      # el descriptor se cerró mientras se contaba
        total += 1
        tipo = _tipo_descriptor(destino)
        por_tipo[tipo] = por_tipo.get(tipo, 0) + 1
    return total, por_tipo


def _es_renderer(carpeta: Path) -> bool:
    """Si el proceso es un renderer de Chromium: su línea de comandos trae `--type=renderer`.

    La `cmdline` se separa por `\\0` Y por espacios: los renderer que salen del zygote reescriben su
    título con setproctitle y su `cmdline` queda como una sola cadena separada por espacios, así que
    buscar el token solo entre los separados por `\\0` no los reconoce y no se registran sus
    descriptores.
    """
    try:
        return b"--type=renderer" in (carpeta / "cmdline").read_bytes().replace(b"\0", b" ").split()
    except OSError:
        return False


def leer_procesos(proc: str = "/proc", excluir_desde: int | None = None) -> dict[str, dict[str, Any]]:
    """Por programa: procesos, CPU acumulada (ticks de reloj) y memoria residente (bytes).

    `excluir_desde`: el pid de la medición; ella y todo lo que lanzó (ffprobe, ffmpeg) no cuentan como pod.
    `thp_bytes`: parte de esa memoria que está en páginas enormes; solo aparece si el kernel deja leerla.
    `descriptores_renderer` y `descriptores_renderer_por_tipo` (solo en el grupo de Chromium, y solo si
    se vio algún renderer): los descriptores abiertos de los renderer, para que la fuga del #19 se note
    en el informe en vez de descubrirse cuando Chromium se cae con SIGTRAP. Un renderer cuya carpeta
    `fd` no se puede leer no se suma (ni como 0): si ningún renderer se pudo leer, no hay dato.
    """
    pagina = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    filas: dict[int, tuple[str, int, int, int]] = {}
    for d in Path(proc).iterdir():
        if not d.name.isdigit():
            continue
        try:
            texto = (d / "stat").read_text()
            fin = texto.rindex(")")
            comm = texto[texto.index("(") + 1:fin]
            resto = texto[fin + 2:].split()
            filas[int(d.name)] = (comm, int(resto[1]), int(resto[11]) + int(resto[12]), int(resto[21]) * pagina)
        except (OSError, ValueError, IndexError):
            continue                      # el proceso murió mientras se leía
    propios: set[int] = set()
    if excluir_desde is not None:
        propios = {excluir_desde}
        crecio = True
        while crecio:
            crecio = False
            for pid, (_, ppid, _, _) in filas.items():
                if ppid in propios and pid not in propios:
                    propios.add(pid)
                    crecio = True
    grupos: dict[str, dict[str, Any]] = {}
    for pid, (comm, _, ticks, rss) in filas.items():
        if pid in propios:
            continue
        g = grupos.setdefault(grupo_de(comm), {"n": 0, "cpu_ticks": 0, "rss_bytes": 0})
        g["n"] += 1
        g["cpu_ticks"] += ticks
        g["rss_bytes"] += rss
        enormes = _paginas_enormes(Path(proc) / str(pid) / "smaps_rollup")
        if enormes is not None:
            g["thp_bytes"] = g.get("thp_bytes", 0) + enormes
        if grupo_de(comm) == "chromium" and _es_renderer(Path(proc) / str(pid)):
            leidos = descriptores_de_un_proceso(Path(proc) / str(pid) / "fd")
            if leidos is not None:               # fd ilegible: no se suma, ni como 0 (ver la función)
                total, por_tipo = leidos
                g["descriptores_renderer"] = g.get("descriptores_renderer", 0) + total
                acumulado = g.setdefault("descriptores_renderer_por_tipo", {})
                for tipo, cuenta in por_tipo.items():
                    acumulado[tipo] = acumulado.get(tipo, 0) + cuenta
    return grupos


def leer_vmstat_thp(ruta: str = "/proc/vmstat") -> dict[str, int]:
    """Lo que hace el kernel con las páginas enormes, de todo el sistema (la VM de WSL2, no solo el contenedor).

    `colapsos`: páginas que `khugepaged` juntó después de que el programa las usó (si sube a la vez que la memoria de FFmpeg,
    es el escalón); `fallos`: páginas enormes dadas al primer uso; `paginas`: las que hay ahora. Lo que falte se omite.
    """
    nombres = {"colapsos": "thp_collapse_alloc", "fallos": "thp_fault_alloc", "paginas": "nr_anon_transparent_hugepages"}
    try:
        valores = {}
        for linea in Path(ruta).read_text().splitlines():
            nombre, _, valor = linea.partition(" ")
            if nombre in nombres.values():
                valores[nombre] = int(valor)
    except (OSError, ValueError):
        return {}
    return {nuestro: valores[suyo] for nuestro, suyo in nombres.items() if suyo in valores}


def leer_thp(raiz: str = "/sys/kernel/mm/transparent_hugepage") -> dict[str, Any]:
    """Cómo tiene el kernel configuradas las páginas enormes: modo (`always`, `madvise` o `never`) y ritmo de `khugepaged`."""
    r = Path(raiz)

    def texto(ruta: Path) -> str | None:
        try:
            return ruta.read_text().strip()
        except OSError:
            return None

    def numero(ruta: Path) -> int | None:
        try:
            return int(ruta.read_text())
        except (OSError, ValueError):
            return None

    def elegido(opciones: str | None) -> str | None:        # «always [madvise] never» → madvise
        if opciones is None:
            return None
        return next((x.strip("[]") for x in opciones.split() if x.startswith("[")), opciones)

    datos = {"modo": elegido(texto(r / "enabled")), "defrag": elegido(texto(r / "defrag")),
             "khugepaged_pausa_ms": numero(r / "khugepaged" / "scan_sleep_millisecs"),
             "khugepaged_paginas": numero(r / "khugepaged" / "pages_to_scan")}
    return {k: v for k, v in datos.items() if v is not None}


def cpu_propia_us() -> int:
    """CPU que ha gastado este programa y todo lo que terminó de lo que lanzó (µs)."""
    import resource
    a, b = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return int((a.ru_utime + a.ru_stime + b.ru_utime + b.ru_stime) * 1_000_000)


def leer_estado_pod(ruta: Path) -> dict[str, Any] | None:
    try:
        return json.loads(Path(ruta).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def leer_mediamtx(api: str, ruta: str, timeout: float = 3.0) -> dict[str, Any]:
    """Lo que MediaMTX dice de la transmisión: si está lista, desde cuándo, cuántos bytes ha recibido."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(f"{api.rstrip('/')}/v3/paths/get/{ruta}", timeout=timeout) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"error": f"MediaMTX respondió {e.code}"}
    except (OSError, ValueError) as e:
        return {"error": f"{type(e).__name__}: {e}"}
    if not isinstance(d, dict):
        return {"error": "MediaMTX no respondió un objeto JSON"}
    # 1.22 trae los nombres nuevos (online/onlineTime) junto a los viejos (ready/readyTime, ya marcados como obsoletos):
    # se prefieren los nuevos y los viejos quedan por si se usa una versión anterior.
    return {"listo": bool(d["online"] if "online" in d else d.get("ready")), "listo_desde": d.get("onlineTime") or d.get("readyTime"),
            "bytes": d.get("inboundBytes", d.get("bytesReceived")),
            "lectores": d.get("readerCount", len(d.get("readers") or [])),
            "fotogramas_con_error": d.get("inboundFramesInError")}


def leer_salud_escena(base: str, timeout: float = 3.0) -> dict[str, Any]:
    """La salud de la página de escenas, de su `/v1/salud`: si reporta fresca (`pagina_viva`) y hace cuánto (`edad_ms`).

    Es lo que la medición del 17 dic no miró: la página dejó de reportar a los ~57 min y el informe dijo
    APROBADO igual (#65). Sin servidor o sin respuesta, queda el error: no saber no es «página viva».
    """
    import urllib.error
    import urllib.parse
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.parse.urljoin(base, "/v1/salud"), timeout=timeout) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"error": f"el servidor de escenas respondió {e.code}", "http": e.code}
    except (OSError, ValueError) as e:
        return {"error": f"{type(e).__name__}: {e}"}
    if not isinstance(d, dict):
        return {"error": "el servidor de escenas no respondió un objeto JSON"}
    return {"pagina_viva": bool(d.get("pagina_viva")), "pagina_lista": bool(d.get("pagina_lista")),
            "edad_ms": d.get("edad_ms")}


def sonda_ffprobe(url: str, *, ffprobe: str = "ffprobe", ventana_s: int = 10) -> dict[str, Any]:
    """Lo que ve quien abre el stream: códecs, tamaño, fps y cada cuánto hay un fotograma clave."""
    argv = [ffprobe, "-v", "error", "-read_intervals", f"%+{ventana_s}", "-show_entries",
            "stream=codec_type,codec_name,profile,width,height,avg_frame_rate,sample_rate,channels:"
            "packet=codec_type,pts_time,flags", "-of", "json", url]
    try:
        r = subprocess.run(argv, capture_output=True, timeout=ventana_s + 30)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "ffprobe no terminó a tiempo"}
    except OSError as e:
        return {"ok": False, "error": f"no se pudo ejecutar ffprobe: {e}"}
    if r.returncode != 0:
        return {"ok": False, "error": r.stderr.decode("utf-8", "replace").strip()[-300:] or f"código {r.returncode}"}
    try:
        d = json.loads(r.stdout)
    except ValueError:
        return {"ok": False, "error": "ffprobe no entregó JSON"}
    video = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not video or not audio:
        return {"ok": False, "error": "el stream no trae " + ("video" if not video else "audio")}
    claves = sorted(float(p["pts_time"]) for p in d.get("packets", [])
                    if p.get("codec_type") == "video" and "K" in p.get("flags", "") and "pts_time" in p)
    num, _, den = str(video.get("avg_frame_rate", "0/1")).partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    return {"ok": True, "video": {"codec": video.get("codec_name"), "perfil": video.get("profile"),
                                   "ancho": video.get("width"), "alto": video.get("height"), "fps": round(fps, 2)},
            "audio": {"codec": audio.get("codec_name"), "frecuencia": int(audio.get("sample_rate", 0)),
                      "canales": audio.get("channels")},
            "claves_s": [round(b - a, 3) for a, b in zip(claves, claves[1:])]}


def capturar(c: Config, destino: Path) -> bool:
    destino.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(cmd.argv_captura_pantalla(c, destino=str(destino)), capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and destino.exists()


# Las esquinas donde la escena de prueba no dibuja nada (fondo oscuro), en una pantalla de 1280×720: x, y, ancho, alto.
# Ahí aparecería una burbuja o una barra del navegador (traducir, restaurar sesión, descargas…).
ESQUINAS = {"arriba a la derecha": (1000, 0, 280, 140), "abajo a la izquierda": (0, 560, 300, 160),
            "abajo a la derecha": (980, 560, 300, 160)}


def esquinas_con_navegador(imagen: Path | str, *, ffmpeg: str = "ffmpeg", luma_max: int = 80) -> list[str]:
    """Las esquinas de una captura que tienen algo claro donde la escena de prueba es oscura. Vacío = pantalla limpia.

    Solo vale para la escena de prueba del pod (en una escena real, esas esquinas pueden tener cosas). Si no se puede
    leer la imagen levanta OSError: no saber no es lo mismo que estar limpia.
    """
    import numpy as np
    r = subprocess.run([ffmpeg, "-v", "error", "-i", str(imagen), "-vf", "scale=1280:720,format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, timeout=30)
    if r.returncode != 0 or len(r.stdout) != 1280 * 720:
        raise OSError(f"no se pudo leer {imagen}: {r.stderr.decode('utf-8', 'replace').strip()[-200:]}")
    cuadro = np.frombuffer(r.stdout, dtype=np.uint8).reshape(720, 1280)
    return [nombre for nombre, (x, y, w, h) in ESQUINAS.items() if int(cuadro[y:y + h, x:x + w].max()) > luma_max]


# ── las fuentes: lo único que toca el mundo, para poder simularlo ──────────

class Fuentes(Protocol):
    def cgroup(self) -> dict[str, Any] | None: ...
    def procesos(self) -> dict[str, dict[str, int]]: ...
    def thp(self) -> dict[str, int]: ...
    def propia_us(self) -> int: ...
    def estado_pod(self) -> dict[str, Any] | None: ...
    def mediamtx(self) -> dict[str, Any]: ...
    def escena(self) -> dict[str, Any]: ...
    def sonda(self) -> dict[str, Any]: ...
    def captura(self, destino: Path) -> bool: ...
    def desfase(self, final: bool = False) -> dict[str, Any]: ...


@dataclass
class FuentesReales:
    cfg: Config
    url: str
    api_mediamtx: str | None
    ruta_mediamtx: str
    pulso_s: float = 2.0
    ventana_desfase_s: float = 14.0
    ventana_desfase_final_s: float = 26.0      # la lectura que decide el veredicto: ~12 pares destello-pitido en vez de ~6
    ffprobe: str = "ffprobe"

    def cgroup(self): return leer_cgroup()
    def procesos(self): return leer_procesos(excluir_desde=os.getpid())
    def thp(self): return leer_vmstat_thp()
    def propia_us(self): return cpu_propia_us()
    def estado_pod(self): return leer_estado_pod(self.cfg.ruta_estado)
    def mediamtx(self): return leer_mediamtx(self.api_mediamtx, self.ruta_mediamtx) if self.api_mediamtx else {"error": "sin API"}
    def escena(self): return leer_salud_escena(self.cfg.escena_url)
    def sonda(self): return sonda_ffprobe(self.url, ffprobe=self.ffprobe)
    def captura(self, destino): return capturar(self.cfg, destino)
    def desfase(self, final: bool = False):
        segundos = self.ventana_desfase_final_s if final else self.ventana_desfase_s
        return modulo_desfase.medir(self.url, segundos=segundos, pulso_s=self.pulso_s, ffmpeg=self.cfg.ffmpeg)


@dataclass
class Opciones:
    carpeta: Path
    duracion_ms: int = 120 * MINUTO
    muestra_ms: int = 10 * SEGUNDO
    sonda_ms: int = 5 * MINUTO
    captura_ms: int = 1 * MINUTO
    desfase_ms: int = 30 * MINUTO
    calentamiento_ms: int = 0           # lo que no cuenta para el veredicto (p. ej. 1 h de una medición de 3 h); se fija ANTES de medir
    extra_meta: dict[str, Any] = field(default_factory=dict)


class _Salida:
    """Un archivo JSON por líneas que se vacía en cada línea: si se corta, lo medido hasta ahí queda."""

    def __init__(self, ruta: Path):
        self.f = open(ruta, "a", encoding="utf-8")

    def escribir(self, d: dict) -> None:
        self.f.write(json.dumps(d, ensure_ascii=False) + "\n")
        self.f.flush()

    def cerrar(self) -> None:
        self.f.close()


def metadatos(c: Config, op: Opciones, version_cgroup: int | None) -> dict[str, Any]:
    def version(programa: str) -> str:
        try:
            return subprocess.run([programa, "-version"], capture_output=True, timeout=5).stdout.decode().splitlines()[0]
        except (OSError, subprocess.TimeoutExpired, IndexError):
            return "?"
    return {
        "hilos_visibles": os.cpu_count(), "clk_tck": os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100, "sistema": platform.platform(), "python": sys.version.split()[0],
        "ffmpeg": version(c.ffmpeg), "cgroup": version_cgroup, "thp": leer_thp(),
        "perfil": {"ancho": c.ancho, "alto": c.alto, "fps": c.fps, "kbps": c.kbps, "audio_kbps": c.audio_kbps,
                   "clave_cada_s": c.clave_cada_s, "preset": c.preset},
        "plan": {"duracion_s": op.duracion_ms // 1000, "muestra_s": op.muestra_ms // 1000, "sonda_s": op.sonda_ms // 1000,
                 "captura_s": op.captura_ms // 1000, "desfase_s": op.desfase_ms // 1000,
                 "calentamiento_s": op.calentamiento_ms // 1000},
        **op.extra_meta,
    }


def correr(op: Opciones, fuentes: Fuentes, reloj: Reloj, cfg: Config, *, detener: Callable[[], bool] = lambda: False,
           avisar: Callable[[str], None] = lambda texto: None) -> int:
    """Mide hasta que se cumple la duración (o `detener()`), y deja los datos crudos en la carpeta. Regresa las muestras."""
    carpeta = Path(op.carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    estado_med = modulo_estado.Estado(carpeta, duracion_ms=op.duracion_ms, muestra_ms=op.muestra_ms,
                                      calentamiento_ms=op.calentamiento_ms)
    estado_med.preparar(reloj.ahora())          # estado.json existe ANTES de arrancar el reloj (#160)
    inicio = reloj.ahora()
    estado_med.arrancar(inicio)
    primera = fuentes.cgroup()
    (carpeta / "meta.json").write_text(json.dumps({"inicio_epoch_ms": inicio, **metadatos(cfg, op, (primera or {}).get("version"))},
                                                  indent=2, ensure_ascii=False), "utf-8")
    muestras, sondas, desfases = (_Salida(carpeta / n) for n in ("muestras.jsonl", "sondas.jsonl", "desfases.jsonl"))
    n_captura = n_muestras = 0
    proximo_aviso = inicio

    def muestrear():
        nonlocal n_muestras
        n_muestras += 1
        dato = {"epoch_ms": reloj.ahora(), "cgroup": fuentes.cgroup(), "propia_us": fuentes.propia_us(),
                "procesos": fuentes.procesos(), "thp": fuentes.thp(), "pod": fuentes.estado_pod(),
                "mediamtx": fuentes.mediamtx(), "escena": fuentes.escena()}
        muestras.escribir(dato)
        estado_med.muestra(reloj.ahora(), muestras=n_muestras, escena=dato.get("escena"), pod=dato.get("pod"))

    def sondear():
        sondas.escribir({"epoch_ms": reloj.ahora(), **fuentes.sonda()})

    def capturar_ahora():
        nonlocal n_captura
        n_captura += 1
        ok = fuentes.captura(carpeta / "capturas" / f"{n_captura:04d}.jpg")
        if not ok:
            avisar(f"la captura {n_captura} falló")

    def desfasar(final: bool = False):
        # La lectura «al final» es la que decide el veredicto: se marca y se toma con una ventana más larga.
        desfases.escribir({"epoch_ms": reloj.ahora(), **fuentes.desfase(final=final), **({"final": True} if final else {})})

    tareas = [  # nombre, periodo, qué hacer. El orden es el de prioridad cuando coinciden.
        ["muestra", op.muestra_ms, muestrear, inicio], ["captura", op.captura_ms, capturar_ahora, inicio],
        ["sonda", op.sonda_ms, sondear, inicio], ["desfase", op.desfase_ms, desfasar, inicio],
    ]
    fin = inicio + op.duracion_ms
    try:
        while not detener():
            ahora = reloj.ahora()
            if ahora >= fin:
                break
            hecho = False
            for t in tareas:
                if ahora >= t[3]:
                    t[2]()
                    hecho = True
                    ahora = reloj.ahora()
                    if t[0] != "muestra":
                        estado_med.latido(ahora)      # una tarea larga no debe hacer pasar al runner por congelado (#160)
                    while t[3] <= ahora:                 # si algo tardó, no se acumulan atrasos
                        t[3] += t[1]
            if hecho and reloj.ahora() >= proximo_aviso:
                avisar(f"{(reloj.ahora() - inicio) // SEGUNDO} s de {op.duracion_ms // SEGUNDO} s · {n_muestras} muestras")
                proximo_aviso += 10 * MINUTO
            reloj.dormir(max(1, min(min(t[3] for t in tareas), fin) - reloj.ahora()))
        # lo último: una muestra, una sonda, una captura y el desfase «al final» que pide el criterio
        muestrear(); sondear(); estado_med.latido(reloj.ahora()); capturar_ahora(); estado_med.latido(reloj.ahora())
        desfasar(final=True)
    except Exception as e:
        try:
            estado_med.fallar(reloj.ahora(), f"{type(e).__name__}: {e}")
        except OSError:
            pass                      # el error original es el que importa; el estado no lo tapa
        raise
    finally:
        for s in (muestras, sondas, desfases):
            s.cerrar()
    estado_med.terminar(reloj.ahora())
    return n_muestras


def medir(op: Opciones, cfg: Config, *, url: str, api_mediamtx: str | None, ruta_mediamtx: str,
          reloj: Reloj | None = None, detener: Callable[[], bool] = lambda: False) -> int:
    fuentes = FuentesReales(cfg, url, api_mediamtx, ruta_mediamtx)
    print(f"[medir] {op.duracion_ms // MINUTO} min en {op.carpeta} (stream {url})", flush=True)
    return correr(op, fuentes, reloj or RelojReal(), cfg, detener=detener, avisar=lambda t: print(f"[medir] {t}", flush=True))
