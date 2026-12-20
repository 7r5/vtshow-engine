"""Lo que comparten las pruebas del pod: las marcas de lo que necesitan del sistema y las fuentes falsas del medidor."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

from vtshow.reloj import RelojFalso

EXIGIR = os.environ.get("VTSHOW_EXIGIR_POD") == "1"        # el CI lo pone: sin FFmpeg, la prueba falla en vez de saltarse


def requiere(binario: str):
    """Salta la prueba si falta el programa. En CI (VTSHOW_EXIGIR_POD=1) no salta: si falta, la prueba falla."""
    if EXIGIR:
        return pytest.mark.skipif(False, reason="")
    return pytest.mark.skipif(shutil.which(binario) is None, reason=f"falta {binario}")


posix = pytest.mark.skipif(sys.platform == "win32", reason="usa grupos de procesos de POSIX")


# ── fuentes falsas del medidor ──────────────────────────────────────

class FuentesFalsas:
    """Un pod que se comporta como se le diga: CPU, memoria, fotogramas, desfase… en función del tiempo (segundos)."""

    def __init__(self, reloj: RelojFalso, *, hilos: Callable[[float], float] = lambda t: 3.0,
                 mem_mb: Callable[[float], float] = lambda t: 1500.0, dup_por_s: float = 0.0, drop_por_s: float = 0.0,
                 desfase: Callable[[float], float | None] = lambda t: -20.0, reinicios_en: tuple[float, ...] = (),
                 sonda: Callable[[float], dict] | None = None, congelado: bool = False, fps: int = 30,
                 rss_mb: Callable[[str, float], float] | None = None, detalle_mb: Callable[[float], dict] | None = None,
                 dispersion: Callable[[float], float] = lambda t: 3.0,
                 thp_mb: Callable[[str, float], float] | None = None, thp_sistema: Callable[[float], dict] | None = None,
                 escena: Callable[[float], dict] | None = None,
                 descriptores_renderer: Callable[[float], int] | None = None):
        self.reloj = reloj
        self.t0 = reloj.ahora() / 1000
        self.hilos, self.mem_mb, self.dup_por_s, self.drop_por_s = hilos, mem_mb, dup_por_s, drop_por_s
        self.desfase_f, self.reinicios_en, self.sonda_f, self.congelado, self.fps = desfase, reinicios_en, sonda, congelado, fps
        self.rss_mb, self.detalle_mb, self.dispersion_f = rss_mb, detalle_mb, dispersion
        self.thp_mb, self.thp_sistema = thp_mb, thp_sistema
        self.escena_f = escena
        self.descriptores_renderer_f = descriptores_renderer
        self._cpu_us = 5_000_000.0
        self._propio_us = 0.0
        self._ultimo = self.t0

    def _t(self) -> float:
        return self.reloj.ahora() / 1000 - self.t0

    def _avanzar(self) -> None:
        ahora = self.reloj.ahora() / 1000
        dt = ahora - self._ultimo
        self._cpu_us += self.hilos(self._t()) * dt * 1e6
        self._propio_us += 0.02 * dt * 1e6               # lo que gasta la medición misma: se resta
        self._cpu_us += 0.02 * dt * 1e6
        self._ultimo = ahora

    def _arranque(self) -> float:
        """Segundo (desde el inicio) en que arrancó la última vez el pod."""
        return max([0.0] + [r for r in self.reinicios_en if r <= self._t()])

    def cgroup(self):
        self._avanzar()
        r = {"version": 2, "cpu_us": int(self._cpu_us), "mem_bytes": int(self.mem_mb(self._t()) * 1024 * 1024)}
        if self.detalle_mb:
            r["detalle"] = {k: int(v * 1024 * 1024) for k, v in self.detalle_mb(self._t()).items()}
        return r

    def propia_us(self):
        return int(self._propio_us)

    def procesos(self):
        t = self._t()
        rss = self.rss_mb or (lambda programa, t: {"chromium": 900.0, "ffmpeg": 250.0}[programa])
        g = {"chromium": {"n": 12, "cpu_ticks": int(t * 100 * 2.0), "rss_bytes": int(rss("chromium", t) * 1024 * 1024)},
             "ffmpeg": {"n": 1, "cpu_ticks": int(t * 100 * 1.0), "rss_bytes": int(rss("ffmpeg", t) * 1024 * 1024)}}
        if self.thp_mb:
            for nombre, datos in g.items():
                datos["thp_bytes"] = int(self.thp_mb(nombre, t) * 1024 * 1024)
        if self.descriptores_renderer_f is not None:
            total = int(self.descriptores_renderer_f(t))
            g["chromium"]["descriptores_renderer"] = total
            g["chromium"]["descriptores_renderer_por_tipo"] = {"memfd_shm": total // 2, "sockets": total - total // 2}
        return g

    def thp(self):
        return self.thp_sistema(self._t()) if self.thp_sistema else {}

    def estado_pod(self):
        t = self._t()
        desde = self._arranque()
        activo = t - desde
        base = self.t0 + desde
        return {"estado": "transmitiendo", "motivo": "", "desde_epoch": base, "actualizado_epoch": self.t0 + t,
                "servicios": {"ffmpeg": {"pid": 100 + int(desde), "inicio_epoch": base + 1, "vivo": True}},
                "ffmpeg": {"frame": str(int(activo * self.fps)), "dup_frames": str(int(activo * self.dup_por_s)),
                           "drop_frames": str(int(activo * self.drop_por_s)), "progress": "continue"},
                "ffmpeg_actualizado_epoch": self.t0 + t, "advertencias_ffmpeg": 2}

    def mediamtx(self):
        t = self._t()
        return {"listo": True, "listo_desde": f"hora-{self._arranque():.0f}", "bytes": int((t - self._arranque()) * 3_200_000 / 8),
                "lectores": 0, "fotogramas_con_error": 0}

    def escena(self):
        if self.escena_f:
            return self.escena_f(self._t())
        return {"pagina_viva": True, "pagina_lista": True, "edad_ms": 120}

    def sonda(self):
        if self.sonda_f:
            return self.sonda_f(self._t())
        return {"ok": True, "video": {"codec": "h264", "perfil": "High", "ancho": 1280, "alto": 720, "fps": 30.0},
                "audio": {"codec": "aac", "frecuencia": 48000, "canales": 2}, "claves_s": [2.0, 2.0, 2.0, 2.0]}

    def captura(self, destino: Path) -> bool:
        destino.parent.mkdir(parents=True, exist_ok=True)
        contenido = b"JPEG-congelado" if self.congelado else f"JPEG-{self._t():.1f}".encode()
        destino.write_bytes(contenido)
        return True

    def desfase(self, final: bool = False):
        v = self.desfase_f(self._t())
        if v is None:
            return {"desfase_ms": None, "pares": 0, "motivo": "no se oyó ningún pitido en el audio"}
        d = self.dispersion_f(self._t())
        return {"desfase_ms": v, "pares": 12 if final else 6, "min_ms": round(v - d / 2, 1), "max_ms": round(v + d / 2, 1),
                "dispersion_ms": d, "motivo": ""}


def correr_simulacion(carpeta: Path, *, horas: float = 2.0, cfg=None, calentamiento_min: float = 0.0, **kw) -> RelojFalso:
    """Mide `horas` de un pod falso, con el reloj falso, y deja los datos crudos en `carpeta`."""
    from vtshow.pod import medir
    from vtshow.pod.config import Config
    from vtshow.reloj import HORA
    reloj = RelojFalso()
    fuentes = FuentesFalsas(reloj, **kw)
    medir.correr(medir.Opciones(carpeta=carpeta, duracion_ms=int(horas * HORA), calentamiento_ms=int(calentamiento_min * 60_000)),
                 fuentes, reloj, cfg or Config())
    return reloj


def csv_de_la_pc(ruta: Path, reloj_inicio_s: float, horas: float = 2.0, cocina_pct=40.0, cada_s: float = 10.0) -> Path:
    """El registro de la PC de una medición, con la cocina a `cocina_pct` de la máquina (un número o una función del tiempo, en s)."""
    filas = ["epoch,cpu_total,cpu_cocina,cpu_wsl,mem_total"]
    t = 0.0
    while t <= horas * 3600:
        c = cocina_pct(t) if callable(cocina_pct) else cocina_pct
        filas.append(f"{reloj_inicio_s + t:.1f},{c + 20:.1f},{c:.1f},12.0,55.0")
        t += cada_s
    ruta.write_text("\n".join(filas) + "\n")
    return ruta
