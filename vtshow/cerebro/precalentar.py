"""Precalentar la voz: cuando el Núcleo acepta una línea del Cerebro, el audio ya se está haciendo.

Sin esto, la voz sintetiza la línea hasta que llega a ella (ElevenLabs tarda desde medio segundo hasta varios).
Con esto, el Cerebro le pide a la voz del Núcleo (`POST voz/precalentar`) el audio de cada línea que le aceptaron, y
cuando el Conductor la pide ya está en la caché. Lo pagado es lo mismo que se iba a pagar al decirla.

Lo que se pide es el TEXTO, sin filtro: lo que cuesta créditos es la voz limpia (la caché «limpio»); el filtro de
voz (sonidera, eco...) se aplica después, en el Núcleo, sin gastar nada, y lo decide el Núcleo (puede degradarlo si
hubo otro hace poco), no el Cerebro. Por eso el texto que se pide tiene que ser el mismo que se va a decir: letra por
letra el que el Núcleo aceptó.

Precalentar es una ayuda, nunca un paso. Reglas:

- **No bloquea.** En el servicio real las peticiones salen por un hilo propio con una cola corta: si la voz tarda, la
  cola se llena y lo que sobra se descarta (esa línea se sintetiza al decirla, como siempre). Ni una redacción ni un
  turno esperan a la voz.
- **No tumba.** Cualquier falla (la voz caída, el Núcleo sin responder, un error mío) se anota y se sigue; nada de
  aquí sube al trabajador. La línea ya está entregada cuando se pide precalentarla.
- **No gasta de más.** Topes propios por hora (líneas y letras), un corta-circuito si la voz falla seguido (pausa cada
  vez más larga, con alarma al manager) y, aparte, el tope duro del Núcleo para este token (`api/voz.py`). Una línea
  que se aceptó y nunca se dice es lo único que cuesta de más, y los topes lo acotan.
- **Sin permiso, se calla.** Un token del Cerebro creado antes de que existiera el alcance `voz_precalentar` recibe
  403: se deja de intentar (y se avisa una vez) en vez de golpear la API cada línea.
- **No cuenta lo que no dijo.** Nunca se escribe el texto en el log ni en las alarmas: son frases con nombres de fans.
"""
from __future__ import annotations

import logging
import queue
import threading
from collections import Counter, deque

import httpx

from ..errores import ErrorVtshow, Rechazado, SinPermiso
from ..personajes.paquete import PrecalentarVozYaml
from ..reloj import HORA, Reloj
from ..voz.proveedores import MAX_TEXTO
from .backend import Backend
from .guardia import CortaCircuito
from .respuesta import Respuesta
from .secretos import Llave, ocultar

log = logging.getLogger("vtshow.cerebro")

CLAVE_ALARMA = "voz-precalentar"                # el backend la guarda como «cerebro-voz-precalentar»
CLAVE_SIN_PERMISO = "voz-precalentar-permiso"


class Precalentador:
    def __init__(self, backend: Backend, reloj: Reloj, config: dict | None, metricas: Counter, *,
                 llave: Llave | None = None):
        # Un Núcleo anterior a esta función no manda la sección «voz»: valen los valores por defecto.
        self.cfg = {**PrecalentarVozYaml().model_dump(), **(config or {})}
        self.backend = backend
        self.reloj = reloj
        self.llave = llave
        self.metricas = metricas
        self.circuito = CortaCircuito(reloj, fallas_seguidas=self.cfg["fallas_seguidas"],
                                      pausa_s=self.cfg["pausa_s"], pausa_maxima_s=self.cfg["pausa_maxima_s"])
        self._candado = threading.Lock()                # ventana, circuito y permiso se comparten con el hilo
        self._enviadas: deque[tuple[int, int]] = deque()    # (cuándo, letras) de lo que se pidió en la última hora
        self._sin_permiso = False
        self._cola: queue.Queue[str] | None = None      # None = sin hilo: se pide en el momento (simulación y pruebas)
        self._hilo: threading.Thread | None = None
        self._parar: threading.Event | None = None

    # ── lo que usa el Cerebro ─────────────────────────────────────

    def pedir(self, texto: str) -> str:
        """Pide dejar listo el audio de una línea ya aceptada. NUNCA lanza ni espera a la voz (con hilo). Regresa qué
        pasó, que también cuenta en las métricas como `voz_<resultado>`: apagado, sin_permiso, texto, pausa, tope,
        llena, en_cola; y con la petición hecha en el momento: hecha, omitida, sin_destino, rechazada, fallo."""
        try:
            return self._contar(self._pedir(texto))
        except Exception as e:                          # un error mío no cuesta una línea ni tumba al Cerebro
            log.error("voz: error inesperado al pedir precalentar (%s)", ocultar(type(e).__name__, self.llave))
            return self._contar("error_interno")

    def _pedir(self, texto: str) -> str:
        if not self.cfg["activo"]:
            return "apagado"
        texto = " ".join((texto or "").split())
        if not any(c.isalnum() for c in texto) or len(texto) > MAX_TEXTO:
            return "texto"
        letras = len(texto)
        with self._candado:
            if self._sin_permiso:
                return "sin_permiso"
            if not self.circuito.permite():
                return "pausa"
            if not self._cabe(letras):
                return "tope"
            if self._cola is not None and self._cola.full():
                return "llena"                          # no se cuenta: no se mandó nada
            self._enviadas.append((self.reloj.ahora(), letras))
            if self._cola is not None:
                self._cola.put_nowait(texto)
                return "en_cola"
        return self._hacer(texto)

    def _cabe(self, letras: int) -> bool:
        """El tope propio: líneas y letras en la última hora (ventana corrida). Con el candado puesto."""
        ahora = self.reloj.ahora()
        while self._enviadas and ahora - self._enviadas[0][0] >= HORA:
            self._enviadas.popleft()
        return (len(self._enviadas) + 1 <= self.cfg["lineas_por_hora"]
                and sum(n for _, n in self._enviadas) + letras <= self.cfg["caracteres_por_hora"])

    def _contar(self, resultado: str) -> str:
        self.metricas[f"voz_{resultado}"] += 1
        return resultado

    # ── la petición ───────────────────────────────────────────────

    def _hacer(self, texto: str) -> str:
        """Una petición a la voz. Todo lo que pasa se traduce a un resultado: no lanza."""
        with self._candado:                             # lo que esperó en la cola pudo cambiar: se mira otra vez
            if self._sin_permiso:
                return "sin_permiso"
            if not self.circuito.permite():
                return "pausa"
        try:
            respuesta = self.backend.precalentar_voz([texto])
        except SinPermiso:
            self._sin_permiso_ahora()
            return "sin_permiso"
        except Rechazado as e:                          # la línea no sirve para la voz: no es culpa del servicio
            log.info("voz: no se precalentó una línea (%s)", ocultar(e.codigo, self.llave))
            return "rechazada"
        except (ErrorVtshow, httpx.HTTPError, OSError) as e:
            self._falla(getattr(e, "codigo", None) or type(e).__name__)
            return "fallo"
        except Exception as e:
            log.error("voz: error inesperado al precalentar (%s)", ocultar(type(e).__name__, self.llave))
            self._falla("error_interno")
            return "fallo"
        if respuesta is None:
            return "sin_destino"                        # no hay voz de este lado (simulación sin --voz): nada que decir
        self._bien()
        self.metricas["voz_sintetizadas"] += int(respuesta.get("sintetizadas") or 0)
        omitidas = int(respuesta.get("omitidas") or 0)
        self.metricas["voz_omitidas_por_el_nucleo"] += omitidas
        return "omitida" if omitidas else "hecha"

    def _bien(self) -> None:
        with self._candado:
            cambio = self.circuito.anotar(Respuesta("ok"))
        if cambio == "cierra":
            self._alarma(None, "resolver", CLAVE_ALARMA)

    def _falla(self, codigo: str) -> None:
        codigo = ocultar(str(codigo), self.llave)[:60]
        with self._candado:
            cambio = self.circuito.anotar(Respuesta("error_red", detalle=codigo))
            pausa = self.circuito.segundos_restantes()
            seguidas = self.circuito.fallas
        log.warning("voz: no se pudo precalentar (%s)", codigo)
        if cambio == "abre":
            self._alarma("aviso", f"precalentar la voz viene fallando ({seguidas} seguidas, la última: {codigo}). El "
                         f"Cerebro deja de precalentar {pausa} s; las líneas suenan igual, solo que se sintetizan al "
                         "decirlas (un poco más tarde).", CLAVE_ALARMA)

    def _sin_permiso_ahora(self) -> None:
        with self._candado:
            primera = not self._sin_permiso
            self._sin_permiso = True
        if primera:
            log.warning("voz: el token del Cerebro no puede precalentar la voz (falta el alcance voz_precalentar)")
            self._alarma("info", "el token del Cerebro no tiene el alcance «voz_precalentar»: no se precalienta la voz "
                         "(todo suena igual, sintetizado al decirlo). Crea un token nuevo con `vtshow token nuevo "
                         "--cliente cerebro`, ponlo en el Cerebro y reinícialo; o apaga «voz.activo» en cerebro.yaml.",
                         CLAVE_SIN_PERMISO)

    def _alarma(self, severidad: str | None, accion: str, clave: str) -> None:
        """Avisar nunca puede ser lo que falle: si el Núcleo no responde, se queda en el log."""
        try:
            if accion == "resolver":
                self.backend.resolver_alarma(clave)
            else:
                self.backend.alarma(severidad, ocultar(accion, self.llave), clave=clave)
        except Exception as e:
            log.warning("voz: no pude avisar al Núcleo (%s)", ocultar(type(e).__name__, self.llave))

    # ── el hilo (servicio real) ───────────────────────────────────

    def iniciar(self, parar: threading.Event) -> None:
        """Pasa a pedir por un hilo propio. Sin esto, `pedir` espera a la voz (lo que conviene en simulación y pruebas)."""
        if self._hilo is not None:
            return
        self._parar = parar
        self._cola = queue.Queue(maxsize=self.cfg["cola_max"])
        self._hilo = threading.Thread(target=self._trabajar, args=(parar, self._cola), daemon=True, name="voz-precalentar")
        self._hilo.start()

    def detener(self, espera_s: float = 5.0) -> None:
        if self._hilo is None:
            return
        if self._parar is not None:
            self._parar.set()
        self._hilo.join(timeout=espera_s)
        self._hilo = None

    def _trabajar(self, parar: threading.Event, cola: queue.Queue) -> None:
        while not parar.is_set():
            try:
                texto = cola.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._contar(self._hacer(texto))
            except Exception as e:                      # el hilo nunca muere por una línea
                log.error("voz: error inesperado en el hilo de precalentar (%s)", ocultar(type(e).__name__, self.llave))
                self._contar("error_interno")
