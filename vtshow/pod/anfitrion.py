"""El registro de la PC: CPU total, de la cocina y de WSL, cada 10 s, para que el informe pueda probar que la cocina corría.

Se corre en la PC (Windows), FUERA de Docker, mientras dura la medición del pod:

    pip install psutil
    vtshow pod anfitrion --salida anfitrion.csv --cocina-patron cocina_completa

y al terminar se pasa al informe: `vtshow pod informe <carpeta> --cocina anfitrion.csv`. El criterio del hito pide
«con la cocina activa»; sin este registro el veredicto no puede decir que lo estuvo (queda «no concluyente»).

Cada fila: `epoch` (segundos), `cpu_total`, `cpu_cocina`, `cpu_wsl` (todo en % de la máquina entera) y `mem_total`
(% de la memoria). «Cocina» es todo proceso cuyo nombre o línea de comando contenga el patrón, con sus hijos
(Demucs, RVC, yt-dlp cuelgan de ella). «WSL» es el proceso `vmmem*`, donde vive Docker Desktop.
"""
from __future__ import annotations

import csv
import os
import time
from pathlib import Path
from typing import Any, Callable

CAMPOS = ["epoch", "cpu_total", "cpu_cocina", "cpu_wsl", "mem_total"]


def _coincide(p, patron: str) -> bool:
    patron = patron.lower()
    try:
        return patron in (p.name() or "").lower() or patron in " ".join(p.cmdline() or []).lower()
    except Exception:         # psutil.NoSuchProcess, AccessDenied…: un proceso que no se deja leer no cuenta
        return False


def _con_hijos(psutil, raices: list) -> dict[int, Any]:
    todos = {}
    for r in raices:
        todos[r.pid] = r
        try:
            for h in r.children(recursive=True):
                todos[h.pid] = h
        except Exception:
            pass
    return todos


class Muestreador:
    def __init__(self, psutil, cocina_patron: str, wsl_patron: str = "vmmem", ahora: Callable[[], float] = time.time):
        self.psutil = psutil
        self.cocina_patron, self.wsl_patron = cocina_patron, wsl_patron
        self.ahora = ahora
        self.hilos = psutil.cpu_count(logical=True) or 1
        self.propio = os.getpid()
        self._previo: dict[str, dict[int, float]] = {"cocina": {}, "wsl": {}}
        self._t = ahora()
        psutil.cpu_percent(interval=None)          # la primera lectura no mide nada: se descarta

    def _cpu_grupo(self, clave: str, procesos: dict[int, Any], dt: float) -> float:
        """% de la máquina que gastó el grupo desde la muestra anterior."""
        previo, ahora_t, gastado = self._previo[clave], {}, 0.0
        for pid, p in procesos.items():
            try:
                t = p.cpu_times()
                total = t.user + t.system
                edad = self.ahora() - p.create_time()
            except Exception:
                continue
            ahora_t[pid] = total
            if pid in previo:
                gastado += max(total - previo[pid], 0.0)
            elif edad <= dt + 1:                    # nació dentro de la ventana: todo su CPU fue de esta ventana
                gastado += total
        self._previo[clave] = ahora_t
        return gastado / dt / self.hilos * 100 if dt > 0 else 0.0

    def muestrear(self) -> dict[str, float]:
        ps = self.psutil
        ahora = self.ahora()
        dt, self._t = ahora - self._t, ahora
        cocina_raices, wsl = [], []
        for p in ps.process_iter():
            if p.pid == self.propio:
                continue
            if _coincide(p, self.wsl_patron):
                wsl.append(p)
            elif _coincide(p, self.cocina_patron):
                cocina_raices.append(p)
        return {"epoch": round(ahora, 1), "cpu_total": ps.cpu_percent(interval=None),
                "cpu_cocina": round(self._cpu_grupo("cocina", _con_hijos(ps, cocina_raices), dt), 2),
                "cpu_wsl": round(self._cpu_grupo("wsl", {p.pid: p for p in wsl}, dt), 2),
                "mem_total": ps.virtual_memory().percent}


def hace_falta_encabezado(ruta: Path) -> bool:
    """Un archivo que no existe, o que existe pero está vacío (alguien lo creó antes, p. ej. con `New-Item`), sin encabezado
    no lo puede leer el informe: la primera fila de datos se tomaría por los nombres de las columnas."""
    ruta = Path(ruta)
    return not ruta.exists() or ruta.stat().st_size == 0


def registrar(salida: Path, cocina_patron: str, wsl_patron: str = "vmmem", cada_s: float = 10.0,
              duracion_s: float | None = None, psutil=None, dormir: Callable[[float], None] = time.sleep,
              detener: Callable[[], bool] = lambda: False, ahora: Callable[[], float] = time.time) -> int:
    if psutil is None:
        try:
            import psutil  # noqa: PLC0415
        except ImportError:
            raise SystemExit("falta psutil: pip install psutil") from None
    m = Muestreador(psutil, cocina_patron, wsl_patron, ahora)
    nuevo = hace_falta_encabezado(salida)
    n, inicio = 0, ahora()
    with open(salida, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        while not detener() and (duracion_s is None or ahora() - inicio < duracion_s):
            dormir(cada_s)
            w.writerow(m.muestrear())
            f.flush()
            n += 1
    return n
