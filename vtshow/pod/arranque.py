"""El supervisor del pod: arranca cada pieza en orden, comprueba que quedó lista y, si una cae, cae todo.

Orden: Xvfb → PulseAudio (+ el sumidero virtual, creado aquí) → la escena → Chromium → FFmpeg.
Cada pieza tiene que estar *lista* (no solo viva) antes de arrancar la siguiente:

    Xvfb        responde y mide lo que dice la configuración
    PulseAudio  responde, y el sumidero virtual existe, es el de salida por defecto y tiene su monitor
    escena      la página responde 200
    Chromium    la pantalla ya pinta algo (no está en blanco ni negra)
    FFmpeg      ya entregó su primer bloque de progreso con fotogramas

Nada se reinicia en silencio: si una pieza cae, o si FFmpeg deja de avanzar, el pod entero se detiene con un
código distinto de cero y la causa en el registro; Docker lo levanta limpio (`restart: unless-stopped`). Un pod
que «sigue» con la escena congelada es peor que uno que cae.

La única excepción es el Conductor, y es a propósito: su estado no vive en su proceso sino en la fila del
Núcleo (con su lease y su recuperación), así que un Conductor nuevo retoma la tarea donde quedó sin repetir
lo que ya sonó. Si cae, el supervisor lo repone — en voz alta en el registro y contando los reinicios en el
estado — hasta `conductor_max_reinicios` veces; si no lo puede reponer, el pod cae como con cualquier pieza
y `salud` lo reporta. Las piezas que pintan o suenan no se reponen así: una escena «reiniciada» a media
canción sería peor que un pod caído.

La página de escenas se vigila aparte (#125): mientras transmite, el supervisor lee su `/v1/salud`
cada pocos segundos; si lleva más de 30 s sin reportar fresca, levanta la alarma `pagina_sin_reportar`
en el Núcleo (alcance `pod_alarmas`) y la sonda de Docker pasa a no sano — sin reiniciar FFmpeg ni la
pestaña, porque el cuadro congelado es justo lo que se está avisando. Si la página vuelve, la alarma
se resuelve con la misma clave.

El corte directo (issue #47): si aparece el archivo `corte` en la carpeta del corte (lo deja
`vtshow pod cortar`), el supervisor detiene el pod entero en su siguiente vuelta — es el corte que queda
cuando el Conductor o el NAS no responden, porque no pasa por ninguno de los dos. El estado en disco
anota cuándo se pidió y cuánto tardó FFmpeg en detenerse (`corte_ms`): el corte se mide, no se supone.
El corte SOBREVIVE a los reinicios: un archivo `corte` presente al arrancar impide transmitir (el pod
no arranca ninguna pieza) hasta que el manager lo quite (`vtshow pod reanudar`). En el
despliegue la carpeta del corte es un volumen de Docker (`VTSHOW_POD_CORTE_DIR`): el archivo sobrevive
al contenedor detenido, `reanudar` se puede correr con el pod parado vía `docker compose run` (que
comparte el volumen) y el servicio puede usar `restart: unless-stopped` — tras reiniciar la PC el pod
vuelve solo, y si hay un corte pedido, arranca, lo ve y se queda ESPERANDO sin transmitir: salir con 0
era un ciclo de arrancar-y-salir con `unless-stopped` (Docker levanta el contenedor otra vez), y cada
arranque reescribía el estado con la medición del corte en None. Esperando, la medición se conserva
(el estado previo se relee al arrancar) y al quitar el corte el pod arranca la salida sin reiniciar.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import numpy as np

from . import comandos as cmd
from .config import Config

SALIDA_OK, SALIDA_CAIDA, SALIDA_NO_ARRANCO = 0, 1, 2


class ErrorArranque(Exception):
    """Una pieza no quedó lista a tiempo, o no pudo arrancar."""


def _registrar(texto: str) -> None:
    print(f"[pod] {texto}", file=sys.stderr, flush=True)


# ── estado compartido con los hilos que leen a FFmpeg ───────────────

class EstadoPod:
    """Lo último que dijo FFmpeg y cuántas advertencias ha dado. Lo escriben dos hilos; lo lee el bucle."""

    def __init__(self, ahora: Callable[[], float] = time.time):
        self._ahora = ahora
        self._lock = threading.Lock()
        self._bloque: dict[str, str] = {}
        self.progreso: dict[str, str] = {}
        self.progreso_epoch: float = 0.0
        self.advertencias = 0
        self.ultimas_advertencias: deque[str] = deque(maxlen=20)

    def linea_progreso(self, linea: str) -> None:
        """Una línea `clave=valor` de `-progress`; el bloque termina con `progress=continue|end`."""
        clave, igual, valor = linea.strip().partition("=")
        if not igual:
            return
        with self._lock:
            self._bloque[clave] = valor
            if clave == "progress":
                self.progreso, self._bloque = dict(self._bloque), {}
                self.progreso_epoch = self._ahora()

    def linea_advertencia(self, linea: str) -> None:
        with self._lock:
            self.advertencias += 1
            self.ultimas_advertencias.append(linea.rstrip())

    def foto(self) -> tuple[dict[str, str], float, int]:
        with self._lock:
            return dict(self.progreso), self.progreso_epoch, self.advertencias


# ── una pieza del pod ───────────────────────────────────────────────

class Servicio:
    def __init__(self, nombre: str, argv: list[str], *, entorno: dict[str, str] | None = None,
                 listo: Callable[[], bool] | None = None, preparar: Callable[[], None] | None = None,
                 espera_s: float = 60.0, senal_de_cierre: int = signal.SIGTERM, gracia_s: float = 5.0,
                 log: Path | None = None, al_stdout: Callable[[str], None] | None = None,
                 al_stderr: Callable[[str], None] | None = None, cierre_normal: tuple[int, ...] = (0,),
                 reposo_s: float = 0.0, antes: Callable[[], None] | None = None,
                 reiniciable: bool = False, max_reinicios: int = 3,
                 reinicio_espera_s: float = 2.0, reinicio_tras_s: float = 300.0):
        self.nombre = nombre
        self.reiniciable = reiniciable      # si cae, el supervisor la repone (solo el Conductor: ver el docstring)
        self.max_reinicios = max_reinicios
        self.reinicios = 0
        self.reinicio_espera_s = reinicio_espera_s   # espera base entre reposiciones: se duplica en cada una
        self.reinicio_tras_s = reinicio_tras_s       # si la pieza vivió al menos esto, su cuenta de reinicios se perdona
        self.antes = antes                  # corre antes de lanzar el programa (si levanta ErrorArranque, el pod no arranca)
        self.argv = argv
        self.entorno = entorno or {}
        self.listo = listo
        self.preparar = preparar
        self.espera_s = espera_s
        self.senal_de_cierre = senal_de_cierre
        self.gracia_s = gracia_s
        self.log = log
        self.al_stdout = al_stdout
        self.al_stderr = al_stderr
        self.cierre_normal = cierre_normal
        self.reposo_s = reposo_s
        self.proc: subprocess.Popen | None = None
        self.inicio_epoch = 0.0
        self._hilos: list[threading.Thread] = []
        self._archivo = None

    # arranque
    def iniciar(self) -> None:
        # Una reposición no hereda lo del proceso anterior: su grupo se mata entero (como en
        # `detener`, que no queden hijos sueltos) y su archivo de registro se cierra antes de
        # abrir el nuevo — sin esto cada reinicio fugaba un descriptor y dejaba el grupo viejo.
        if self.proc is not None:
            self._senal(signal.SIGKILL)
        if self._archivo:
            self._archivo.close()
            self._archivo = None
        env = {**os.environ, **self.entorno}
        if self.log:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            self._archivo = open(self.log, "ab")
        salida = subprocess.PIPE if self.al_stdout else (self._archivo or subprocess.DEVNULL)
        error = subprocess.PIPE if self.al_stderr else (self._archivo or subprocess.DEVNULL)
        try:
            self.proc = subprocess.Popen(self.argv, env=env, stdin=subprocess.DEVNULL, stdout=salida, stderr=error,
                                         start_new_session=True)      # su propio grupo: se cierra con todos sus hijos
        except OSError as e:
            raise ErrorArranque(f"{self.nombre}: no se pudo ejecutar «{self.argv[0]}»: {e}") from e
        self.inicio_epoch = time.time()
        for flujo, destino in ((self.proc.stdout, self.al_stdout), (self.proc.stderr, self.al_stderr)):
            if destino and flujo:
                h = threading.Thread(target=self._leer, args=(flujo, destino), daemon=True)
                h.start()
                self._hilos.append(h)

    def _leer(self, flujo, destino: Callable[[str], None]) -> None:
        for linea in iter(flujo.readline, b""):
            texto = linea.decode("utf-8", "replace")
            if self._archivo:
                try:
                    self._archivo.write(linea)
                    self._archivo.flush()
                except ValueError:       # el archivo ya se cerró: el servicio terminó
                    pass
            destino(texto)

    def vivo(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def esperar_listo(self, dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], float] = time.monotonic) -> None:
        limite = ahora() + self.espera_s
        while True:
            if not self.vivo():
                raise ErrorArranque(f"{self.nombre} se cerró al arrancar (código {self.proc.returncode if self.proc else '?'})"
                                    + self._con_cola())
            try:
                if self.listo is None or self.listo():
                    return
            except Exception as e:      # una comprobación que revienta es una pieza que no está lista
                ultimo = f" ({type(e).__name__}: {e})"
            else:
                ultimo = ""
            if ahora() >= limite:
                raise ErrorArranque(f"{self.nombre} no quedó listo en {self.espera_s:g} s{ultimo}" + self._con_cola())
            dormir(0.25)

    # cierre
    def detener(self, dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], float] = time.monotonic) -> int | None:
        p = self.proc
        if p is None:
            return None
        if p.poll() is None:
            self._senal(self.senal_de_cierre)
            limite = ahora() + self.gracia_s
            while p.poll() is None and ahora() < limite:
                dormir(0.05)
            if p.poll() is None:
                _registrar(f"{self.nombre} no cerró en {self.gracia_s:g} s: se mata")
                self._senal(signal.SIGKILL)
                p.wait()
        else:
            self._senal(signal.SIGKILL)   # ya murió el principal: que no queden sus hijos sueltos
        for h in self._hilos:
            h.join(timeout=2)
        if self._archivo:
            self._archivo.close()
            self._archivo = None
        return p.returncode

    def _senal(self, senal: int) -> None:
        try:
            os.killpg(self.proc.pid, senal)
        except (ProcessLookupError, PermissionError):
            pass

    def cola_del_log(self, lineas: int = 15) -> str:
        if not self.log or not self.log.exists():
            return ""
        return "\n".join(self.log.read_text("utf-8", "replace").splitlines()[-lineas:])

    def _con_cola(self) -> str:
        """Lo último que dijo la pieza, para el mensaje de un arranque fallido: con la escena de un personaje, la causa
        (un archivo de arte que falta) vive en su registro, y el pod que se reinicia solo no deja tiempo de ir a buscarla."""
        cola = self.cola_del_log(20)
        return f":\n{cola}" if cola else ""


# ── el pod ──────────────────────────────────────────────────────────

class Pod:
    CLAVE_ALARMA_PAGINA = "pagina_sin_reportar"

    def __init__(self, cfg: Config, servicios: list[Servicio], estado: EstadoPod | None = None, *,
                 dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], float] = time.monotonic,
                 reloj: Callable[[], float] = time.time, vigilado: str = "ffmpeg", periodo_s: float = 1.0,
                 leer_pagina: Callable[[], dict] | None = None, alarmas=None,
                 pagina_alarma_s: float = 30.0, pagina_revision_s: float = 5.0):
        self.cfg = cfg
        self.servicios = servicios
        self.estado = estado or EstadoPod(reloj)
        self.dormir = dormir
        self.ahora = ahora
        self.reloj = reloj
        self.vigilado = vigilado                    # la pieza cuyo progreso tiene que avanzar
        self.periodo_s = periodo_s                  # cada cuánto revisa que todo siga en pie
        # La página de escenas (#125): el supervisor la vigila mientras transmite. Sin lector
        # inyectado lee su `/v1/salud` de verdad; las alarmas son las del Núcleo (`AlarmasApi`,
        # alcance `pod_alarmas`) o None si el pod no tiene cómo avisar (se registra igual).
        self.leer_pagina = leer_pagina
        self.alarmas = alarmas
        self.pagina_alarma_s = pagina_alarma_s      # sin reportar fresca más que esto: alarma y sonda no sana
        self.pagina_revision_s = pagina_revision_s  # cada cuánto se lee la salud de la página
        self._pagina_viva: bool | None = None
        self._pagina_edad_ms: float | None = None
        self._pagina_muerta_desde: float | None = None
        self._pagina_alarma_levantada = False
        self._pagina_ultima_lectura: float | None = None
        self._pagina_sin_salud = False              # el servidor de la página no tiene `/v1/salud` (la página mínima)
        self._fin_pagina = threading.Event()
        self.fase = "arrancando"
        self.motivo = ""
        self._parar = threading.Event()
        self._inicio = reloj()
        self._corte_en: float | None = None         # cuándo se pidió el corte directo (epoch), si se pidió
        self._ffmpeg_detenido_en: float | None = None
        self._corte_ms_previo: int | None = None    # la medición de un corte ya detenido en una corrida anterior
        self._cortado = False

    def pedir_parar(self, *_):
        self._parar.set()

    # estado en disco (lo leen la sonda de salud y el medidor)
    def escribir_estado(self) -> None:
        progreso, progreso_epoch, advertencias = self.estado.foto()
        datos = {
            "estado": self.fase, "motivo": self.motivo, "desde_epoch": self._inicio, "actualizado_epoch": self.reloj(),
            "servicios": {s.nombre: {"pid": s.proc.pid if s.proc else None, "inicio_epoch": s.inicio_epoch,
                                     "vivo": s.vivo(), "reinicios": s.reinicios} for s in self.servicios},
            "ffmpeg": progreso, "ffmpeg_actualizado_epoch": progreso_epoch, "advertencias_ffmpeg": advertencias,
            "ultimas_advertencias_ffmpeg": list(self.estado.ultimas_advertencias),
            # Mezcla con el PR #103 (ya en main): conviven los campos `corte_*` de #47
            # y el `destino` tomado de `destino_efectivo` que trajo ese PR.
            # La página de escenas (#125): lo que la sonda de salud necesita para decir «no sano»
            # cuando la página lleva más de `pagina_alarma_s` sin reportar fresca.
            "pagina_viva": self._pagina_viva,
            "pagina_edad_ms": self._pagina_edad_ms,
            "pagina_muerta_s": self._pagina_muerta_s(),
            "corte_en_epoch": self._corte_en,
            "corte_ms": (round((self._ffmpeg_detenido_en - self._corte_en) * 1000)
                         if self._corte_en is not None and self._ffmpeg_detenido_en is not None
                         else self._corte_ms_previo),
            "destino": _sin_clave(self.cfg.destino_efectivo),
        }
        ruta = self.cfg.ruta_estado
        ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps(datos), "utf-8")
        os.replace(tmp, ruta)

    def arrancar(self) -> None:
        for s in self.servicios:
            _registrar(f"arrancando {s.nombre}")
            if s.antes:
                s.antes()
            s.iniciar()
            s.esperar_listo(self.dormir, self.ahora)
            if s.preparar:
                s.preparar()
            if s.reposo_s:
                self.dormir(s.reposo_s)
            self.escribir_estado()
            _registrar(f"{s.nombre} listo")

    def detener(self) -> None:
        if self.fase != "caido":
            self.fase = "parando"
        # En un corte, FFmpeg va PRIMERO: detener antes al Conductor (con su gracia) dejaba la
        # salida mandando segundos de más. En el resto de paradas manda el orden inverso de siempre.
        orden = list(reversed(self.servicios))
        if self._cortado:
            orden.sort(key=lambda s: s.nombre != "ffmpeg")
        for s in orden:
            codigo = s.detener(self.dormir, self.ahora)
            if s.nombre == "ffmpeg":
                self._ffmpeg_detenido_en = self.reloj()   # la salida ya no manda nada: aquí se mide el corte
            _registrar(f"{s.nombre} detenido (código {codigo})")
        if self.fase == "parando":
            self.fase = "cortado" if self._cortado else "detenido"
        self.escribir_estado()

    def _corte_pedido(self) -> float | None:
        """El epoch en que se pidió el corte directo, o None si nadie lo ha pedido en esta corrida.

        El contenido del archivo es el epoch de quien lo pidió (`vtshow pod cortar`); un contenido
        ilegible vale como el momento de su última escritura: ante la duda, el corte manda."""
        ruta = self.cfg.ruta_corte
        try:
            crudo = ruta.read_text("utf-8").strip()
        except OSError:
            return None
        try:
            return float(crudo)
        except ValueError:
            try:
                return ruta.stat().st_mtime
            except OSError:
                return self.reloj()

    def _estado_previo(self) -> dict:
        """El estado en disco de una corrida anterior, si quedó uno legible.

        Al arrancar con un corte ya pedido, la medición de ese corte (`corte_ms`) vive
        solo aquí: el proceso nuevo aún no detuvo ningún FFmpeg. Sin releerlo, el primer
        `escribir_estado` de la corrida nueva lo pisaba con None (re-review del #112)."""
        try:
            datos = json.loads(self.cfg.ruta_estado.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return datos if isinstance(datos, dict) else {}

    def _reintentar_muertos(self) -> bool:
        """¿Se repuso todo lo que cayó? Solo las piezas reiniciables (el Conductor) y solo hasta su tope de
        reinicios; cualquier otra pieza muerta, o un Conductor que ya agotó sus reinicios o que no vuelve a
        quedar listo, regresa False y el pod cae con la causa de `_caida`."""
        muertos = [s for s in self.servicios if not s.vivo()]
        for s in muertos:
            # Una pieza que vivió lo suyo antes de caer no quema su presupuesto: cuatro caídas
            # aisladas a lo largo del stream no son un bucle de caídas. Su cuenta vuelve a cero.
            if (s.reiniciable and s.reinicios and s.inicio_epoch
                    and self.reloj() - s.inicio_epoch >= s.reinicio_tras_s):
                _registrar(f"{s.nombre} llevaba {self.reloj() - s.inicio_epoch:.0f} s arriba: "
                           "su cuenta de reinicios vuelve a cero")
                s.reinicios = 0
        if not muertos or any(not s.reiniciable or s.reinicios >= s.max_reinicios for s in muertos):
            return False
        for s in muertos:
            s.reinicios += 1
            _registrar(f"{s.nombre} cayó: reinicio {s.reinicios} de {s.max_reinicios}")
            # Y entre reposiciones se espera, duplicando: reponer en caliente a un Conductor que
            # cae al instante era un bucle de procesos; la espera la pone el `dormir` del pod.
            espera = min(s.reinicio_espera_s * 2 ** (s.reinicios - 1), 60.0)
            if espera > 0:
                _registrar(f"{s.nombre}: se repone en {espera:g} s")
                self.dormir(espera)
            try:
                if s.antes:
                    s.antes()
                s.iniciar()
                s.esperar_listo(self.dormir, self.ahora)
                if s.preparar:
                    s.preparar()
            except ErrorArranque as e:
                _registrar(f"{s.nombre} no se pudo reponer: {e}")
                return False
            _registrar(f"{s.nombre} repuesto")
        return True

    def _caida(self) -> str | None:
        """La causa de la caída, o None si todo sigue bien."""
        for s in self.servicios:
            if not s.vivo():
                codigo = s.proc.returncode if s.proc else None
                if codigo in s.cierre_normal and self._parar.is_set():
                    continue
                cola = s.cola_del_log()
                return f"{s.nombre} se cerró (código {codigo})" + (f":\n{cola}" if cola else "")
        vigilado = next((s for s in self.servicios if s.nombre == self.vigilado), None)
        if vigilado is not None:
            _, epoch, _ = self.estado.foto()
            referencia = max(epoch, vigilado.inicio_epoch)
            silencio = self.reloj() - referencia
            if silencio > self.cfg.silencio_ffmpeg_max_s:
                return f"{self.vigilado} lleva {silencio:.0f} s sin avanzar (máximo {self.cfg.silencio_ffmpeg_max_s:g} s)"
        return None

    def _pagina_muerta_s(self) -> float | None:
        """Cuántos segundos lleva la página sin reportar fresca. El hilo de vigilancia pone y quita
        `_pagina_muerta_desde` mientras el supervisor escribe el estado: se lee UNA vez, para que
        la página que vuelve justo ahora no deje un `None` dentro de la resta."""
        desde = self._pagina_muerta_desde
        return round(self.reloj() - desde, 1) if desde is not None else None

    def _leer_pagina_real(self) -> dict:
        from .medir import leer_salud_escena
        return leer_salud_escena(self.cfg.escena_url)

    def _vigilar_pagina(self) -> None:
        """La página de escenas mientras transmite (#125): si deja de reportar fresca más de
        `pagina_alarma_s`, alarma al Núcleo y el estado en disco lo dice (la sonda de Docker pasa
        a no sano). NO reinicia FFmpeg ni la pestaña: el cuadro congelado es justo lo que se está
        avisando, y reponer piezas que pintan a media canción es peor que avisar (ver la cabecera).
        Si la página vuelve, la alarma se resuelve con la misma clave."""
        if self._pagina_sin_salud:
            return
        ahora_reloj = self.reloj()
        if (self._pagina_ultima_lectura is not None
                and ahora_reloj - self._pagina_ultima_lectura < self.pagina_revision_s):
            return
        self._pagina_ultima_lectura = ahora_reloj
        try:
            d = (self.leer_pagina or self._leer_pagina_real)()
        except Exception as e:      # no saber no es «página viva»: cuenta como no viva, sin tumbar el bucle
            d = {"error": f"{type(e).__name__}: {e}"}
        if isinstance(d, dict) and d.get("http") == 404:
            # La página mínima (`python -m http.server`) no tiene `/v1/salud`: ese modo no reporta la salud de
            # la página y no hay nada que vigilar. Sin esto, el pod sencillo se marcaba no sano a los 30 s.
            self._pagina_sin_salud = True
            self._pagina_viva = self._pagina_edad_ms = self._pagina_muerta_desde = None
            _registrar("el servidor de la página no reporta su salud (404): no se vigila la página en este modo")
            return
        viva = bool(d.get("pagina_viva")) if isinstance(d, dict) else False
        self._pagina_viva = viva
        edad = d.get("edad_ms") if isinstance(d, dict) else None
        self._pagina_edad_ms = edad if isinstance(edad, (int, float)) else None
        if viva:
            self._pagina_muerta_desde = None
            if self._pagina_alarma_levantada:
                self._pagina_alarma_levantada = False
                _registrar("la página de escenas volvió a reportar fresca: alarma resuelta")
                if self.alarmas is not None:
                    self.alarmas.resolver(self.CLAVE_ALARMA_PAGINA)
            return
        if self._pagina_muerta_desde is None:
            self._pagina_muerta_desde = ahora_reloj
            return
        muerta_s = ahora_reloj - self._pagina_muerta_desde
        if muerta_s >= self.pagina_alarma_s and not self._pagina_alarma_levantada:
            self._pagina_alarma_levantada = True
            mensaje = (f"la página de escenas lleva {muerta_s:.0f} s sin reportar fresca "
                       f"(edad_ms={self._pagina_edad_ms}); FFmpeg puede estar mandando el último cuadro")
            _registrar(f"ALARMA: {mensaje}")
            if self.alarmas is not None:
                self.alarmas.levantar(self.CLAVE_ALARMA_PAGINA, "critica", mensaje)

    def _bucle_pagina(self) -> None:
        """Corre en su propio hilo: leer la página (3 s de espera) o avisar al Núcleo (10 s) no puede retrasar el
        corte directo ni la vigilancia de FFmpeg, justo cuando la página o el NAS no responden."""
        while not self._fin_pagina.is_set() and not self._parar.is_set():
            try:
                self._vigilar_pagina()
            except Exception as e:          # vigilar nunca tumba al pod
                _registrar(f"la vigilancia de la página falló ({type(e).__name__}): {e}")
            self._fin_pagina.wait(max(self.pagina_revision_s, 0.2))

    def correr(self) -> int:
        corte_previo = self._corte_pedido()
        if corte_previo is not None:
            # El corte sobrevive a los reinicios: con el archivo presente el pod NO transmite.
            # Se queda ESPERANDO a que el manager quite el corte (`vtshow pod reanudar`), no
            # sale: con `restart: unless-stopped` una salida con 0 hacía que Docker levantara
            # el mismo contenedor una y otra vez (ciclo de arrancar-y-salir), y cada arranque
            # reescribía pod.json con la medición del corte en None. La medición de la corrida
            # que sí detuvo FFmpeg se conserva releyendo el estado previo (re-review del #112).
            self._corte_en, self._cortado = corte_previo, True
            previo = self._estado_previo()
            if previo.get("corte_en_epoch") == corte_previo and isinstance(previo.get("corte_ms"), int):
                self._corte_ms_previo = previo["corte_ms"]
            self.fase = "cortado"
            self.motivo = "hay un corte pedido sin quitar: no se transmite"
            _registrar("hay un corte pedido sin quitar: el pod no arranca la salida y espera")
            self.escribir_estado()
            while not self._parar.is_set() and self._corte_pedido() is not None:
                self._parar.wait(self.periodo_s)
            if self._parar.is_set():
                return SALIDA_OK
            _registrar("el corte se quitó: el pod arranca la salida")
            self._corte_en, self._cortado, self._corte_ms_previo = None, False, None
            self.fase, self.motivo = "arrancando", ""
        try:
            self.arrancar()
        except ErrorArranque as e:
            self.fase, self.motivo = "caido", str(e)
            _registrar(f"no arrancó: {e}")
            self.detener()
            return SALIDA_NO_ARRANCO
        except BaseException:
            self.detener()
            raise
        self.fase = "transmitiendo"
        self.escribir_estado()
        _registrar(f"transmitiendo {self.cfg.tam}@{self.cfg.fps} a {_sin_clave(self.cfg.destino_efectivo)}")
        codigo = SALIDA_OK
        self._fin_pagina.clear()
        threading.Thread(target=self._bucle_pagina, name="vigilar-pagina", daemon=True).start()
        while not self._parar.is_set():
            corte_en = self._corte_pedido()
            if corte_en is not None:
                self._corte_en, self._cortado = corte_en, True
                _registrar("corte pedido en el pod: se detiene la salida")
                break
            causa = self._caida()
            if causa:
                if self._reintentar_muertos():       # el Conductor se repone: su estado vive en la fila del Núcleo
                    self.escribir_estado()
                    continue
                self.fase, self.motivo = "caido", causa
                _registrar(f"CAÍDA: {causa}")
                codigo = SALIDA_CAIDA
                break
            self.escribir_estado()
            self._parar.wait(self.periodo_s)
        else:
            _registrar("pidieron detener")
        self._fin_pagina.set()
        self.detener()
        return codigo


def _sin_clave(url: str) -> str:
    from .config import _sin_clave as f
    return f(url)


# ── cómo se sabe que cada pieza está lista ──────────────────────────

def _correr(argv: list[str], env: dict[str, str], timeout: float = 5.0, entrada: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, env={**os.environ, **env}, capture_output=True, timeout=timeout, input=entrada)


def xvfb_listo(c: Config) -> bool:
    r = _correr(["xdpyinfo", "-display", c.pantalla], {}, 3)
    return r.returncode == 0 and f"{c.ancho}x{c.alto} pixels" in r.stdout.decode("utf-8", "replace")


def crear_sumidero(c: Config, env: dict[str, str]) -> None:
    """El sumidero virtual, por código: se crea, se pone de salida por defecto y se comprueba que existe su monitor."""
    r = _correr(cmd.argv_crear_sumidero(c), env)
    if r.returncode != 0:
        raise ErrorArranque(f"no se pudo crear el sumidero «{c.sumidero}»: {r.stderr.decode('utf-8', 'replace').strip()}")
    r = _correr(["pactl", "set-default-sink", c.sumidero], env)
    if r.returncode != 0:
        raise ErrorArranque(f"no se pudo poner «{c.sumidero}» como salida por defecto: {r.stderr.decode('utf-8', 'replace').strip()}")
    por_defecto = _correr(["pactl", "get-default-sink"], env).stdout.decode().strip()
    fuentes = _correr(["pactl", "list", "short", "sources"], env).stdout.decode()
    if por_defecto != c.sumidero:
        raise ErrorArranque(f"la salida por defecto es «{por_defecto}», no «{c.sumidero}»")
    if c.monitor not in {linea.split("\t")[1] for linea in fuentes.splitlines() if "\t" in linea}:
        raise ErrorArranque(f"el sumidero «{c.sumidero}» no tiene monitor «{c.monitor}» (fuentes: {fuentes.strip()!r})")


def http_listo(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def pantalla_pinta(c: Config, minimo_desviacion: float = 4.0) -> bool:
    """La pantalla ya muestra algo: un fotograma gris con variación (no una pantalla en blanco ni negra)."""
    r = _correr(cmd.argv_captura_pantalla(c), {}, 10)
    if r.returncode != 0 or len(r.stdout) != c.ancho * c.alto:
        return False
    return float(np.frombuffer(r.stdout, dtype=np.uint8).std()) >= minimo_desviacion


def escribir_perfil_chromium(c: Config) -> None:
    """Deja el perfil de Chromium como debe estar ANTES de abrirlo (sin traducción, sin avisos de sesión cerrada).

    Se reescribe en cada arranque: un perfil que Chromium modificó en otra vida del pod no tiene por qué seguir valiendo.
    """
    carpeta = Path(c.ejecucion) / "chromium"
    for resto in ("SingletonLock", "SingletonSocket", "SingletonCookie"):      # de un Chromium que murió a la fuerza
        try:
            (carpeta / resto).unlink()
        except OSError:
            pass
    (carpeta / "Default").mkdir(parents=True, exist_ok=True)
    destino = carpeta / "Default" / "Preferences"
    tmp = destino.with_suffix(".tmp")
    tmp.write_text(json.dumps(cmd.preferencias_chromium(c)), "utf-8")
    os.replace(tmp, destino)


def esperar_destino(c: Config, dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], float] = time.monotonic) -> None:
    """Que el destino RTMP ya acepte conexiones: con `docker compose up`, MediaMTX y el pod arrancan a la vez."""
    partes = urlsplit(c.destino_efectivo)
    puerto = partes.port or 1935
    limite = ahora() + c.espera_arranque_s
    while True:
        try:
            socket.create_connection((partes.hostname, puerto), timeout=2).close()
            return
        except OSError as e:
            ultimo = e
        if ahora() >= limite:
            raise ErrorArranque(f"el destino {_sin_clave(c.destino_efectivo)} (puerto {puerto}) no aceptó conexiones en {c.espera_arranque_s:g} s: {ultimo}")
        dormir(0.5)


def ffmpeg_listo(estado: EstadoPod) -> Callable[[], bool]:
    def listo() -> bool:
        progreso, _, _ = estado.foto()
        return int(progreso.get("frame", "0") or 0) > 0
    return listo


# ── el pod de verdad ────────────────────────────────────────────────

def escena_dir(c: Config) -> str:
    if c.escena_dir:
        return c.escena_dir
    from importlib import resources
    return str(resources.files("vtshow.pod") / "escena")


def argv_conductor(c: Config) -> list[str]:
    """El comando del Conductor dentro del pod. Lleva la RUTA del archivo del token, nunca el token:
    ni en `ps`, ni en el estado en disco, ni en los registros."""
    audio = c.conductor_audio or str(Path(os.environ.get("VTSHOW_DATOS", "datos")) / "personajes" / c.conductor_personaje)
    return ["vtshow", "conductor", "--api", c.api_url, "--personaje", c.conductor_personaje,
            "--token-archivo", c.conductor_token_archivo, "--audio", audio,
            *(["--registro-esperas", c.conductor_esperas] if c.conductor_esperas else [])]


def revisar_token_conductor(c: Config) -> None:
    """El secreto montado tiene que estar y traer algo: sin él el Conductor no puede ni presentarse al Núcleo,
    y es mejor decirlo al arrancar que dejar un pod «sano» que nunca dice una línea."""
    ruta = Path(c.conductor_token_archivo)
    try:
        contenido = ruta.read_text("utf-8").strip()
    except OSError as e:
        raise ErrorArranque(f"conductor: no se pudo leer su token en {ruta} ({type(e).__name__}): "
                            "móntalo como secreto (ver docs/pod-pc.md, «El Conductor dentro del pod»)") from e
    if not contenido:
        raise ErrorArranque(f"conductor: el archivo de su token está vacío: {ruta}")


def argv_rele_twitch(c: Config) -> list[str]:
    """El comando del relé de Twitch (issue #96). Lleva las RUTAS de los secretos (la clave y el
    token), nunca su contenido: ni en `ps`, ni en el estado en disco, ni en los registros."""
    return [sys.executable, "-m", "vtshow.pod.twitch",
            "--puerto", str(c.twitch_rele_puerto), "--destino", c.twitch_destino,
            "--clave-archivo", c.twitch_clave_archivo, "--api", c.api_url,
            "--personaje", c.personaje_twitch, "--token-archivo", c.token_twitch]


def argv_rele_youtube(c: Config) -> list[str]:
    """El comando del relé de YouTube (issue #100): el mismo módulo de relé con su clave y su
    destino. Como el de Twitch, solo lleva las RUTAS de los secretos, nunca su contenido."""
    return [sys.executable, "-m", "vtshow.pod.youtube",
            "--puerto", str(c.youtube_rele_puerto), "--destino", c.youtube_destino,
            "--clave-archivo", c.youtube_clave_archivo, "--api", c.api_url,
            "--personaje", c.personaje_youtube, "--token-archivo", c.token_twitch]


def argv_repartidor(c: Config) -> list[str]:
    """El comando del repartidor (issue #100): FFmpeg le transmite a él y él copia cada mensaje
    a los dos relés. No conoce ninguna clave: solo puertos locales y nombres de destino."""
    return [sys.executable, "-m", "vtshow.pod.reparto",
            "--puerto", str(c.reparto_puerto), "--principal", "twitch",
            "--destino", f"twitch:{c.twitch_rele_puerto}",
            "--destino", f"youtube:{c.youtube_rele_puerto}"]


def rele_listo(servicio: Servicio, desde: int = 0) -> bool:
    """El «listo» del relé sale del PROPIO hijo (la media de la review del #103): su línea
    «escuchando en …» en su registro, escrita tras abrir el puerto, y el proceso sigue vivo.
    Sondear el puerto no sirve: si otro proceso lo tiene tomado, la sonda conecta con ESE proceso
    y dice «listo» mientras el relé arranca y muere al no poder abrirlo. `desde` es el tamaño que
    el registro tenía antes de lanzar esta corrida: una línea de una corrida anterior no vale."""
    if not servicio.vivo() or servicio.log is None:
        return False
    try:
        with servicio.log.open("rb") as f:
            f.seek(desde)
            cola = f.read().decode("utf-8", "replace")
    except OSError:
        return False
    return "escuchando en" in cola


def construir_servicios(c: Config, estado: EstadoPod) -> list[Servicio]:
    ejec = Path(c.ejecucion)
    logs = ejec / "logs"
    pulse = cmd.entorno_pulse(c)
    ambiente = {"DISPLAY": c.pantalla, "HOME": os.environ.get("HOME", "/tmp"), **pulse}
    for d in (Path(pulse["XDG_RUNTIME_DIR"]), Path(cmd.socket_pulse(c)).parent):
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)
    espera = c.espera_arranque_s
    servicios = [
        Servicio("xvfb", cmd.argv_xvfb(c), listo=lambda: xvfb_listo(c), espera_s=espera, log=logs / "xvfb.log"),
        Servicio("pulseaudio", cmd.argv_pulseaudio(c), entorno=pulse,
                 listo=lambda: _correr(["pactl", "info"], pulse, 3).returncode == 0,
                 preparar=lambda: crear_sumidero(c, pulse), espera_s=espera, log=logs / "pulseaudio.log"),
        Servicio("escena", list(c.escena_cmd) or cmd.argv_servidor_escena(c, escena_dir(c)),
                 listo=lambda: http_listo(c.escena_url), espera_s=espera, log=logs / "escena.log"),
        Servicio("chromium", cmd.argv_chromium(c), entorno=ambiente, listo=lambda: pantalla_pinta(c),
                 espera_s=espera, log=logs / "chromium.log", gracia_s=8.0,
                 reposo_s=c.reposo_s, antes=lambda: escribir_perfil_chromium(c)),
        Servicio("ffmpeg", cmd.argv_ffmpeg_pod(c), entorno=ambiente, listo=ffmpeg_listo(estado), espera_s=espera,
                 senal_de_cierre=signal.SIGINT, gracia_s=10.0, log=logs / "ffmpeg.log",
                 al_stdout=estado.linea_progreso, al_stderr=lambda l: (estado.linea_advertencia(l), _registrar(f"ffmpeg: {l.rstrip()}")),
                 cierre_normal=(0, 255), antes=lambda: esperar_destino(c)),         # FFmpeg sale con 255 al recibir SIGINT: es su cierre normal
    ]
    if c.twitch:
        # Antes de FFmpeg: el relé tiene que estar escuchando (y con la autorización comprobada:
        # su proceso no arranca sin ella) para que FFmpeg le transmita a él, nunca a Twitch directo.
        # Su «listo» es su propia línea «escuchando» en su registro (ver `rele_listo`), no una sonda
        # al puerto: la marca es el tamaño del registro antes de lanzarlo, para no leer una línea vieja.
        log_rele = logs / "rele-twitch.log"
        marca_rele = {"desde": 0}

        def _antes_rele() -> None:
            try:
                marca_rele["desde"] = log_rele.stat().st_size
            except OSError:
                marca_rele["desde"] = 0

        servicio_rele = Servicio("rele-twitch", argv_rele_twitch(c), espera_s=espera, log=log_rele,
                                 antes=_antes_rele)
        servicio_rele.listo = lambda: rele_listo(servicio_rele, marca_rele["desde"])
        servicios.insert(len(servicios) - 1, servicio_rele)
    if c.youtube:
        # El espejo (issue #100): el relé de YouTube y, delante de FFmpeg, el repartidor. FFmpeg
        # transmite al repartidor y este copia a los dos relés; si el de YouTube no arranca, su
        # «no arrancó» es el del pod entero (arrancar el espejo a medias sería descubrirlo al aire).
        log_rele_yt = logs / "rele-youtube.log"
        marca_yt = {"desde": 0}

        def _antes_rele_yt() -> None:
            try:
                marca_yt["desde"] = log_rele_yt.stat().st_size
            except OSError:
                marca_yt["desde"] = 0

        servicio_yt = Servicio("rele-youtube", argv_rele_youtube(c), espera_s=espera, log=log_rele_yt,
                               antes=_antes_rele_yt)
        servicio_yt.listo = lambda: rele_listo(servicio_yt, marca_yt["desde"])
        servicios.insert(len(servicios) - 1, servicio_yt)
        log_rep = logs / "repartidor.log"
        marca_rep = {"desde": 0}

        def _antes_rep() -> None:
            try:
                marca_rep["desde"] = log_rep.stat().st_size
            except OSError:
                marca_rep["desde"] = 0

        servicio_rep = Servicio("repartidor", argv_repartidor(c), espera_s=espera, log=log_rep,
                                antes=_antes_rep)
        servicio_rep.listo = lambda: rele_listo(servicio_rep, marca_rep["desde"])
        servicios.insert(len(servicios) - 1, servicio_rep)
    if c.conductor:
        # El último: necesita el show ya sirviendo (escenas :8773 y avatar :8772, dentro de la pieza «escena»)
        # y la pantalla ya transmitiendo. Sin `listo`: no sirve ningún puerto; estar vivo es estar conduciendo
        # (su trabajo se ve en la fila del Núcleo, no en una sonda local).
        servicios.append(Servicio("conductor", argv_conductor(c), espera_s=espera, log=logs / "conductor.log",
                                  antes=lambda: revisar_token_conductor(c),
                                  reiniciable=True, max_reinicios=c.conductor_max_reinicios))
    return servicios


def config_solo_ejecucion() -> Config:
    """La configuración mínima para pedir/quitar un corte: solo las carpetas.

    Un botón de emergencia no depende de que el resto de la configuración del pod valide
    (destino, Conductor, token…): con las carpetas basta para saber dónde va el archivo.
    La carpeta del corte cuenta: en el despliegue es un volumen aparte
    (`VTSHOW_POD_CORTE_DIR`) y pedir/quitar el corte tiene que caer en el mismo archivo
    que vigila el supervisor, también desde un contenedor de un solo uso."""
    return Config(ejecucion=os.environ.get("VTSHOW_POD_EJECUCION") or Config.__dataclass_fields__["ejecucion"].default,
                  corte_dir=os.environ.get("VTSHOW_POD_CORTE_DIR") or "")


def pedir_corte(c: Config | None = None, ahora: Callable[[], float] = time.time) -> Path:
    """Deja pedido el corte directo de la salida y regresa la ruta del archivo.

    El supervisor lo ve en su siguiente vuelta (1 s) y detiene el pod entero; cuánto tardó
    FFmpeg en detenerse queda medido en el estado (`corte_ms` de `pod.json`). Escribir el
    archivo es todo lo que hace falta: ni Núcleo, ni Conductor, ni red."""
    c = c or config_solo_ejecucion()
    ruta = c.ruta_corte
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(f"{ahora():.3f}", "utf-8")
    os.replace(tmp, ruta)
    return ruta


def quitar_corte(c: Config | None = None) -> Path:
    """Quita el corte pedido: es la única vía para que el pod vuelva a transmitir tras un corte."""
    c = c or config_solo_ejecucion()
    c.ruta_corte.unlink(missing_ok=True)
    return c.ruta_corte


def servir(c: Config | None = None) -> int:
    """Punto de entrada del contenedor: `vtshow pod servir`."""
    c = c or Config.desde_entorno()
    estado = EstadoPod()
    alarmas = None
    if c.api_url and c.conductor_personaje and c.conductor_token_archivo:
        from .twitch import AlarmasApi
        alarmas = AlarmasApi(c.api_url, c.conductor_personaje, c.conductor_token_archivo, registrar=_registrar)
    pod = Pod(c, construir_servicios(c, estado), estado, alarmas=alarmas)
    signal.signal(signal.SIGTERM, pod.pedir_parar)
    signal.signal(signal.SIGINT, pod.pedir_parar)
    return pod.correr()


# ── la sonda de salud de Docker ─────────────────────────────────────

def salud(c: Config | None = None, ahora: Callable[[], float] = time.time, frescura_s: float = 20.0,
          *, pagina_max_s: float = 30.0) -> tuple[bool, str]:
    """Sano = transmitiendo, con FFmpeg avanzando hace poco y con la página de escenas reportando
    fresca (#125: más de `pagina_max_s` sin reportar = no sano, aunque FFmpeg siga mandando el
    último cuadro). Es lo que revisa el HEALTHCHECK. Un estado viejo sin el dato de la página no
    se castiga por él: el campo llegó con #125."""
    c = c or Config.desde_entorno()
    try:
        d = json.loads(c.ruta_estado.read_text("utf-8"))
    except (OSError, ValueError):
        return False, "sin estado del pod"
    if d.get("estado") != "transmitiendo":
        return False, f"estado «{d.get('estado')}»: {d.get('motivo', '')}".strip()
    if ahora() - d.get("actualizado_epoch", 0) > frescura_s:
        return False, "el supervisor dejó de actualizar su estado"
    if ahora() - d.get("ffmpeg_actualizado_epoch", 0) > frescura_s:
        return False, "FFmpeg no avanza"
    muerta_s = d.get("pagina_muerta_s")
    if isinstance(muerta_s, (int, float)) and muerta_s > pagina_max_s:
        return False, f"la página de escenas lleva {muerta_s:.0f} s sin reportar fresca"
    return True, f"transmitiendo, {d.get('ffmpeg', {}).get('frame', '?')} fotogramas"
