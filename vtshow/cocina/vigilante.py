"""Que el adaptador de la cocina no se quede muerto ni muera callado (#191).

`cocina servir` corre como tarea oculta: si se cae, no hay ventana donde leer por qué ni nadie que lo levante. Por eso
el proceso de la tarea solo vigila: lanza el adaptador como hijo, anota en `vigilante.log` con qué código salió y lo
vuelve a levantar. El adaptador, al volver, retoma (o entrega) el trabajo que su diario tenía en curso. Lo que Python no
alcanza a escribir (una falla de bajo nivel) queda en `adaptador-caida.log`."""
from __future__ import annotations

import faulthandler
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import psutil

from .pc import Proceso
from .sinventana import sin_ventana

log = logging.getLogger("vtshow.cocina")

NO_LEVANTAR = 3                                   # se detuvo por algo que arregla una persona
DEFINITIVOS = frozenset({0, 2, NO_LEVANTAR})      # 0: terminó bien; 2: le falta algo en la configuración
PAUSAS_S = (5.0, 15.0, 60.0, 120.0)               # entre una caída y el siguiente arranque
CAIDAS_MAX, VENTANA_S = 5, 30 * 60.0              # tantas caídas en ese rato: ya no se insiste


# Con `-m vtshow.cli` Python mira primero la carpeta actual: la de la cocina tiene una subcarpeta `vtshow\` (ahí viven
# la configuración y el token) y, instalado con `pip install -e`, el hijo tomaría esa carpeta por el paquete. Se le da
# el mismo paquete que corre el vigilante.
ARRANQUE = "import sys; del sys.path[0]; sys.path.append(sys.argv.pop(1)); from vtshow.cli import main; raise SystemExit(main())"


def orden(config: str, token_archivo: str | None = None) -> list[str]:
    """Cómo se lanza el adaptador vigilado: la misma orden, avisándole quién lo vigila."""
    raiz = str(Path(__file__).resolve().parents[2])
    o = [sys.executable, "-c", ARRANQUE, raiz, "cocina", "servir", "--config", config, "--vigilado-por", str(os.getpid())]
    return o + (["--token-archivo", token_archivo] if token_archivo else [])


def _salidas() -> dict:
    """La consola del vigilante, si tiene: en Windows el hijo va sin ventana y sin esto no se vería nada."""
    salidas = {}
    for nombre, flujo in (("stdout", sys.stdout), ("stderr", sys.stderr)):
        try:
            flujo.fileno()
            salidas[nombre] = flujo
        except (AttributeError, OSError, ValueError):       # tarea sin consola (pythonw) o salida capturada
            salidas[nombre] = subprocess.DEVNULL
    return salidas


def lanzar_y_esperar(orden_: list[str]) -> int:
    hijo = subprocess.Popen(orden_, stdin=subprocess.DEVNULL, **_salidas(), **sin_ventana())
    try:
        while True:                    # de a ratos: en Windows una espera sin fin no atiende Ctrl+C
            try:
                return hijo.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
    finally:
        if hijo.poll() is None:        # me están deteniendo: el adaptador también (la cocina sigue y se retoma)
            hijo.terminate()
            hijo.wait(timeout=10)


def vigilar(orden_: list[str], *, lanzar: Callable[[list[str]], int] | None = None,
            reloj: Callable[[], float] = time.monotonic, esperar: Callable[[float], None] = time.sleep) -> int:
    """Lanza el adaptador y lo vuelve a levantar mientras se caiga. Regresa el código con el que se rinde."""
    lanzar = lanzar or lanzar_y_esperar
    caidas: list[float] = []
    log.info("vigilante en marcha (pid %s)", os.getpid())
    while True:
        codigo = lanzar(orden_)
        if codigo in DEFINITIVOS:
            if codigo:
                log.error("el adaptador se detuvo por algo que hay que arreglar a mano (código %s): ver adaptador.log", codigo)
            else:
                log.info("el adaptador terminó")
            return codigo
        ahora = reloj()
        caidas = [t for t in caidas if ahora - t < VENTANA_S] + [ahora]
        dicho = f"{codigo} (0x{codigo & 0xFFFFFFFF:08X})"    # Windows da sus fallas como 0xC0000005 y parecidas
        if len(caidas) >= CAIDAS_MAX:
            log.error("el adaptador se cayó %s veces en %.0f minutos (último código %s): no lo levanto más; "
                      "revisa adaptador.log y adaptador-caida.log", len(caidas), VENTANA_S / 60, dicho)
            return 1
        pausa = PAUSAS_S[min(len(caidas), len(PAUSAS_S)) - 1]
        log.error("el adaptador se cerró solo (código %s); lo levanto en %.0f s", dicho, pausa)
        esperar(pausa)


def sigue_vivo(pid: int) -> Callable[[], bool]:
    """¿Sigue el vigilante? Si detienen solo a él, el adaptador termina lo que está cocinando y sale: el siguiente
    arranque no debe convivir con uno viejo."""
    try:
        padre = Proceso(pid, psutil.Process(pid).create_time())
    except psutil.NoSuchProcess:
        padre = None
    except psutil.Error as e:                          # no lo puedo mirar: mejor seguir que dejar la PC sin cocina
        log.warning("no puedo mirar al vigilante (%s); sigo sin vigilarlo", e)
        return lambda: True

    def sigue() -> bool:
        if padre is not None and padre.viva():
            return True
        log.warning("el vigilante ya no está; me detengo")
        return False

    return sigue


def caja_negra(estado: Path):
    """Si Python muere por una falla de bajo nivel, su pila queda en `adaptador-caida.log`. Regresa el archivo abierto
    (hay que conservarlo), o None si no se pudo abrir."""
    try:
        estado.mkdir(parents=True, exist_ok=True)
        archivo = open(estado / "adaptador-caida.log", "a", encoding="utf-8")
    except OSError as e:
        log.warning("no puedo escribir adaptador-caida.log en %s: %s", estado, e)
        return None
    archivo.write(f"--- arranque {time.strftime('%Y-%m-%d %H:%M:%S')}, pid {os.getpid()}\n")
    archivo.flush()
    faulthandler.enable(file=archivo, all_threads=True)
    return archivo
