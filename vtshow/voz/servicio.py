"""El servicio de voz: texto (y su filtro) entra, audio completo sale, y lo ya dicho sale de la caché.

    texto ─ pronunciación ─► caché «limpio» ─(si falta)─► proveedor ─► caché «limpio»
                                   │
                                   └─ filtro de voz ─► caché «fx» ─► audio

Sin key de ElevenLabs, la voz es la local de pruebas; así se prueba todo sin gastar nada. Pero la
voz local nunca pasa por la real: `de_pruebas` viaja con cada audio y el estado de la voz lo dice.

Si el proveedor real cae a media transmisión, la línea no se queda muda: suena con la voz local de
respaldo (decisión del manager, #23). El audio de respaldo nunca se guarda en la caché con la clave
del proveedor: cuando el proveedor vuelve, la misma línea se pide de nuevo a la voz real. Cada
respaldo queda contado en el estado y el `Dicho` lo dice (`de_respaldo`), para que el Núcleo avise.

Y si la caída es de las lentas (el proveedor colgado que quema su ciclo de reintentos y tarda más
que lo que el cliente espera), se abre una ventana de respaldo: durante ella las líneas ni siquiera
llaman al proveedor, para no pagar esa espera línea tras línea. Al vencer la ventana, la línea
sigue saliendo del respaldo y el proveedor se sondea en un hilo aparte: la ventana solo se cierra
si la sonda responde bien; si la sonda falla, se abre otra ventana. Ninguna línea en vivo paga la
sonda en primer plano. Las caídas rápidas no abren la ventana: el proveedor puede volver a la
línea siguiente.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..errores import Rechazado, VozNoDisponible
from ..reloj import HORA, MINUTO, Reloj, RelojReal
from . import cache as _cache
from . import filtros
from .audio import Audio, hay_ffmpeg
from .cache import CacheVoz
from .proveedores import MAX_TEXTO, ElevenLabs, Sintetizador, crear_local, letras


@dataclass(frozen=True)
class Dicho:
    """Un audio listo para sonar, con lo que hace falta para saber de dónde salió."""
    audio: Audio
    proveedor: str              # "elevenlabs" | "local"
    de_pruebas: bool
    desde_cache: bool           # la voz limpia ya estaba guardada: no se llamó al proveedor
    filtro: str | None
    clave: str                  # la del audio final: la misma línea con el mismo filtro da la misma
    de_respaldo: bool = False   # el proveedor cayó y esta línea salió con la voz local de respaldo

    @property
    def duracion_ms(self) -> int:
        return self.audio.duracion_ms

    def a_wav(self) -> bytes:
        return self.audio.a_wav()


def _patron_de(escrito: str) -> re.Pattern:
    """Palabra (o frase) entera, sin mayúsculas, y sin tocar lo que va pegado a un @, a un / o a un dominio:
    «stream» cambia, pero «@stream», «twitch.tv/stream» y «stream.com» no."""
    cuerpo = re.escape(" ".join(escrito.split()))        # el texto ya llega con un solo espacio entre palabras
    return re.compile(rf"(?<![\w@/]){cuerpo}(?![\w/]|\.\w)", re.IGNORECASE)


# El tope de la caché de audio (#128). El `limpio` de ElevenLabs se guarda como el MP3 que llegó (~16 KB por segundo, el
# manager eligió MP3 el 22 dic); un `fx` o la voz local, como WAV a 44,1 kHz (~90 KB por segundo): a 8 minutos de voz por
# hora son unos 8 MB por hora de show de `limpio` más lo que pesen los `fx`. 2 GB alcanzan para cientos de horas de voz y
# el NAS no se llena; el manager lo cambia con `voz.cache_max_mb` del personaje o con VTSHOW_VOZ_CACHE_MAX_MB (0 = sin tope).
CACHE_MAX_MB_DEFECTO = 2048
# Se poda al pasar el tope un 10 % o, aunque no se pase, una vez por hora; nunca más de una vez por minuto.
CACHE_HOLGURA = 1.10
PODA_CADA_MS = HORA
PODA_MIN_ENTRE_DOS_MS = MINUTO
# Lo guardado o usado en la última hora no se poda: es lo que el Cerebro precalentó y el Conductor está por decir.
CACHE_PROTEGIDO_S = 3600.0


class ServicioVoz:
    def __init__(self, sintetizador: Sintetizador, carpeta_cache: Path | str, *,
                 pronunciaciones: dict[str, str] | None = None, motivo: str = "", reloj: Reloj | None = None,
                 max_cache_bytes: int | None = None, respaldo: Sintetizador | None = None,
                 respaldo_ventana_ms: int = 120_000, respaldo_tras_falla_lenta_ms: int = 10_000,
                 podar_al_iniciar: bool = True):
        self.sintetizador = sintetizador
        # La voz local de respaldo solo tiene sentido si la principal no es ya la local.
        self.respaldo = respaldo if respaldo is not None and respaldo is not sintetizador else None
        self.cache = CacheVoz(carpeta_cache)
        self.motivo = motivo
        self.reloj = reloj or RelojReal()
        self._pronunciaciones = [(_patron_de(a), b) for a, b in (pronunciaciones or {}).items()]
        self._candados: dict[str, threading.Lock] = {}
        self._maestro = threading.Lock()
        self.llamadas_al_proveedor = 0
        self.aciertos = 0
        self.caidas_del_proveedor = 0
        self.lineas_con_respaldo = 0
        # El interruptor del respaldo: tras una falla LENTA, hasta cuándo se sirve directo del
        # respaldo sin llamar al proveedor. Las caídas rápidas no lo abren.
        self.respaldo_ventana_ms = respaldo_ventana_ms
        self.respaldo_tras_falla_lenta_ms = respaldo_tras_falla_lenta_ms
        self._respaldo_hasta_ms: int | None = None
        self._sonda_en_curso = False
        self._hilo_sonda: threading.Thread | None = None
        self._candado_respaldo = threading.Lock()
        self._candado_contadores = threading.Lock()
        # El tope de la caché: se aplica al arrancar y, desde ahí, mientras se guarda (`_guardar`): un Núcleo que lleva
        # días arriba también poda.
        self.max_cache_bytes = max_cache_bytes or None
        self.podas = 0
        self.audios_podados = 0
        self._ultima_poda_ms: int | None = None
        self._candado_poda = threading.Lock()
        if self.max_cache_bytes and podar_al_iniciar:
            self._podar()

    def _contar(self, nombre: str) -> None:
        with self._candado_contadores:
            setattr(self, nombre, getattr(self, nombre) + 1)

    def _podar(self) -> None:
        """Poda la caché hasta su tope, sin tocar lo usado en la última hora. Una sola poda a la vez."""
        if not self._candado_poda.acquire(blocking=False):
            return
        try:
            self._ultima_poda_ms = self.reloj.ahora()
            borrados = self.cache.podar(self.max_cache_bytes, proteger_s=CACHE_PROTEGIDO_S)
            self.podas += 1
            self.audios_podados += borrados
        finally:
            self._candado_poda.release()

    def _quizas_podar(self) -> None:
        """Después de guardar un audio: poda si la caché pasó su tope por más del 10 % o si hace una hora que no se poda."""
        if not self.max_cache_bytes:
            return
        ahora = self.reloj.ahora()
        ultima = self._ultima_poda_ms
        if ultima is not None and ahora - ultima < PODA_MIN_ENTRE_DOS_MS:
            return
        pasada = self.cache.bytes_totales() > self.max_cache_bytes * CACHE_HOLGURA
        if pasada or ultima is None or ahora - ultima >= PODA_CADA_MS:
            self._podar()

    def _guardar(self, tipo: str, k: str, audio, **meta) -> None:
        self.cache.guardar(tipo, k, audio, **meta)
        self._quizas_podar()

    @property
    def respaldo_es_murmullo(self) -> bool:
        """El respaldo es el murmullo de pruebas (no se entiende lo que dice): pasa cuando no hay espeak-ng."""
        return self.respaldo is not None and self.respaldo.huella.startswith("local:murmullo")

    def _en_respaldo(self) -> bool:
        """¿Sigue abierto el interruptor? Ventana vigente o sonda en curso: no se llama en primer plano."""
        with self._candado_respaldo:
            return self._sonda_en_curso or (
                self._respaldo_hasta_ms is not None and self.reloj.ahora() < self._respaldo_hasta_ms)

    def _abrir_respaldo(self) -> None:
        with self._candado_respaldo:
            self._respaldo_hasta_ms = self.reloj.ahora() + self.respaldo_ventana_ms

    def _cerrar_respaldo(self) -> None:
        with self._candado_respaldo:
            self._respaldo_hasta_ms = None

    def _quizas_sondear(self, hablado: str, k: str) -> bool:
        """Al vencer la ventana, arranca UNA sonda en un hilo aparte y regresa True. La línea que la
        dispara sale del respaldo: si el proveedor sigue colgado, la sonda se cuelga en su hilo, no
        sobre una línea en vivo. Con una sonda ya en curso no se arranca otra."""
        with self._candado_respaldo:
            if (self._sonda_en_curso or self._respaldo_hasta_ms is None
                    or self.reloj.ahora() < self._respaldo_hasta_ms):
                return False
            self._sonda_en_curso = True
        hilo = threading.Thread(target=self._sondear, args=(hablado, k), daemon=True, name="sonda-voz")
        self._hilo_sonda = hilo
        hilo.start()
        return True

    def _sondear(self, hablado: str, k: str) -> None:
        """La sonda del hilo aparte: pide la línea al proveedor y solo si responde cierra la ventana
        (y deja esa línea guardada en su caché). Si falla, abre otra ventana completa."""
        try:
            audio = self.sintetizador.sintetizar(hablado)
        except VozNoDisponible:
            self._contar("caidas_del_proveedor")
            with self._candado_respaldo:
                self._sonda_en_curso = False
                self._respaldo_hasta_ms = self.reloj.ahora() + self.respaldo_ventana_ms
            return
        except Exception:                       # lo que sea: la sonda termina y la ventana se reabre
            with self._candado_respaldo:
                self._sonda_en_curso = False
                self._respaldo_hasta_ms = self.reloj.ahora() + self.respaldo_ventana_ms
            return
        self._contar("llamadas_al_proveedor")
        self._guardar("limpio", k, audio, proveedor=self.sintetizador.nombre, caracteres=len(hablado),
                      creado_en=self.reloj.ahora())
        with self._candado_respaldo:
            self._sonda_en_curso = False
            self._respaldo_hasta_ms = None

    # ── lo que dice ───────────────────────────────────────────────

    @property
    def de_pruebas(self) -> bool:
        return self.sintetizador.de_pruebas

    def estado(self) -> dict:
        return {"proveedor": self.sintetizador.nombre, "de_pruebas": self.de_pruebas, "motivo": self.motivo,
                "ffmpeg": hay_ffmpeg(),
                "llamadas_al_proveedor": self.llamadas_al_proveedor, "aciertos_de_cache": self.aciertos,
                "respaldo": self.respaldo.nombre if self.respaldo else None,
                "respaldo_activo": self._en_respaldo(),
                "sonda_en_curso": self._sonda_en_curso,
                "respaldo_murmullo": self.respaldo_es_murmullo,
                "caidas_del_proveedor": self.caidas_del_proveedor,
                "lineas_con_respaldo": self.lineas_con_respaldo,
                "cache": {**self.cache.estadisticas(), "tope_bytes": self.max_cache_bytes, "podas": self.podas,
                          "audios_podados": self.audios_podados}}

    def pronunciar(self, texto: str) -> str:
        """Lo que realmente se le manda a la voz: espacios limpios y las pronunciaciones del personaje."""
        texto = " ".join(texto.split())
        if not letras(texto):
            raise Rechazado("voz_texto_invalido", "no hay nada que decir: el texto no trae letras ni números")
        if len(texto) > MAX_TEXTO:
            raise Rechazado("voz_texto_invalido", f"el texto pasa de {MAX_TEXTO} caracteres")
        for patron, como_se_dice in self._pronunciaciones:
            texto = patron.sub(lambda _, c=como_se_dice: c, texto)   # tal cual: una «\1» del yaml no es una referencia
        return texto

    def audio(self, texto: str, filtro: str | None = None, parametros: dict | None = None) -> Dicho:
        hablado = self.pronunciar(texto)
        completos = filtros.revisar(filtro, parametros) if filtro else None
        k_limpio = _cache.clave(v=1, voz=self.sintetizador.huella, texto=hablado)
        if not filtro:
            audio, desde_cache, quien, k_usada = self._limpio(k_limpio, hablado)
            return Dicho(audio, quien.nombre, quien.de_pruebas, desde_cache, None, k_usada,
                         de_respaldo=quien is self.respaldo and self.respaldo is not None)
        k_fx = _cache.clave(v=1, limpio=k_limpio, filtro=filtro, parametros=completos, fx=filtros.FX_VERSION)
        with self._candado(k_fx):
            ya = self.cache.leer("fx", k_fx)
            if ya is not None:
                self._contar("aciertos")
                return Dicho(ya, self.sintetizador.nombre, self.de_pruebas, True, filtro, k_fx)
        limpio, desde_cache, quien, k_usada = self._limpio(k_limpio, hablado)
        de_respaldo = self.respaldo is not None and quien is self.respaldo
        if de_respaldo:
            # La clave «fx» cuelga de la clave limpia que de verdad se usó: un fx hecho con la voz de
            # respaldo nunca se sirve como si fuera de la voz real, ni al revés.
            k_fx = _cache.clave(v=1, limpio=k_usada, filtro=filtro, parametros=completos, fx=filtros.FX_VERSION)
            with self._candado(k_fx):
                ya = self.cache.leer("fx", k_fx)
                if ya is not None:
                    self._contar("aciertos")
                    return Dicho(ya, quien.nombre, quien.de_pruebas, True, filtro, k_fx, de_respaldo=True)
        with self._candado(k_fx):
            # Otra vez la caché dentro del candado final: dos peticiones idénticas a la vez no
            # aplican el filtro dos veces; la segunda encuentra lo que la primera guardó.
            ya = self.cache.leer("fx", k_fx)
            if ya is not None:
                self._contar("aciertos")
                return Dicho(ya, quien.nombre, quien.de_pruebas, True, filtro, k_fx,
                             de_respaldo=de_respaldo)
            final = filtros.aplicar(limpio, filtro, completos)
            self._guardar("fx", k_fx, final, filtro=filtro, caracteres=len(hablado))
            return Dicho(final, quien.nombre, quien.de_pruebas, desde_cache, filtro, k_fx,
                         de_respaldo=de_respaldo)

    def precalentar(self, textos: list[tuple[str, str | None, dict | None]]) -> int:
        """Deja listos estos audios (texto, filtro, parámetros). Regresa cuántos tuvo que sintetizar."""
        antes = self.llamadas_al_proveedor
        for texto, filtro, parametros in textos:
            self.audio(texto, filtro, parametros)
        return self.llamadas_al_proveedor - antes

    # ── por dentro ────────────────────────────────────────────────

    def _candado(self, k: str) -> threading.Lock:
        with self._maestro:
            return self._candados.setdefault(k, threading.Lock())

    def _limpio(self, k: str, hablado: str) -> tuple[Audio, bool, Sintetizador, str]:
        """El audio limpio, quién lo hizo y con qué clave quedó guardado. Si el proveedor cae y hay
        respaldo, la línea sale con la voz local: se guarda con la clave del respaldo, nunca con la
        del proveedor, así que al volver el proveedor la línea se le pide a él otra vez."""
        with self._candado(k):
            ya = self.cache.leer("limpio", k)
            if ya is not None:
                self._contar("aciertos")
                return ya, True, self.sintetizador, k
            if self.respaldo is not None and (self._quizas_sondear(hablado, k) or self._en_respaldo()):
                # La ventana sigue (o venció y la sonda va en su hilo): la línea sale del respaldo
                # sin llamar al proveedor caído en primer plano.
                return self._con_respaldo(hablado)
            antes = self.reloj.ahora()
            try:
                audio = self.sintetizador.sintetizar(hablado)
            except VozNoDisponible:
                if self.respaldo is None:
                    raise
                self._contar("caidas_del_proveedor")
                if self.reloj.ahora() - antes >= self.respaldo_tras_falla_lenta_ms:
                    # La falla fue lenta (el proveedor colgado que quema sus reintentos): se abre
                    # la ventana y las próximas líneas salen del respaldo sin pagar otra espera
                    # que pasa del timeout del cliente. Al vencer, se sondea en un hilo aparte.
                    self._abrir_respaldo()
                return self._con_respaldo(hablado)
            self._cerrar_respaldo()
            self._contar("llamadas_al_proveedor")
            self._guardar("limpio", k, audio, proveedor=self.sintetizador.nombre, caracteres=len(hablado),
                          creado_en=self.reloj.ahora())
            return audio, False, self.sintetizador, k

    def _con_respaldo(self, hablado: str) -> tuple[Audio, bool, Sintetizador, str]:
        respaldo = self.respaldo
        assert respaldo is not None
        k = _cache.clave(v=1, voz=respaldo.huella, texto=hablado)
        ya = self.cache.leer("limpio", k)
        self._contar("lineas_con_respaldo")
        if ya is not None:
            self._contar("aciertos")
            return ya, True, respaldo, k
        audio = respaldo.sintetizar(hablado)      # si también cae la local, la línea falla como siempre
        self._guardar("limpio", k, audio, proveedor=respaldo.nombre, caracteres=len(hablado),
                      creado_en=self.reloj.ahora())
        return audio, False, respaldo, k


# ── qué voz le toca a cada personaje ─────────────────────────────

def leer_yaml(ruta: Path) -> dict:
    if not ruta.is_file():
        return {}
    with ruta.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def elegir_sintetizador(config, secretos_personaje: dict, datos: Path, idioma: str,
                        entorno: dict | None = None) -> tuple[Sintetizador, str]:
    """ElevenLabs si hay key y voz; si no, la local. Regresa también el porqué, para decirlo en voz alta.

    La key vive en `datos/secretos/elevenlabs.yaml` (`api_key`) o en `ELEVENLABS_API_KEY`; el id de la voz,
    en el secreto del personaje que dice `voz.secreto_voz_id`. `VTSHOW_VOZ=local` fuerza la local aunque
    haya key: para probar en la PC sin gastar créditos.
    """
    entorno = os.environ if entorno is None else entorno
    if (entorno.get("VTSHOW_VOZ") or "").lower() == "local":
        return crear_local(idioma, entorno.get("VTSHOW_VOZ_LOCAL", "auto")), "VTSHOW_VOZ=local"
    if config.proveedor == "local":
        return crear_local(idioma, entorno.get("VTSHOW_VOZ_LOCAL", "auto")), "el personaje pide la voz local"
    api_key = entorno.get("ELEVENLABS_API_KEY") or leer_yaml(datos / "secretos" / "elevenlabs.yaml").get("api_key")
    voz_id = secretos_personaje.get(config.secreto_voz_id)
    faltan = [n for n, v in (("la key de ElevenLabs", api_key), (f"«{config.secreto_voz_id}» del personaje", voz_id)) if not v]
    if faltan:
        return (crear_local(idioma, entorno.get("VTSHOW_VOZ_LOCAL", "auto")),
                f"voz de pruebas: falta {' y '.join(faltan)} en los secretos")
    if not hay_ffmpeg():
        return (crear_local(idioma, entorno.get("VTSHOW_VOZ_LOCAL", "auto")),
                "voz de pruebas: falta ffmpeg para decodificar el MP3 de ElevenLabs")
    ajustes = None
    if config.ajustes:
        a = config.ajustes
        ajustes = {"stability": a.estabilidad, "similarity_boost": a.similitud, "style": a.estilo,
                   "use_speaker_boost": a.potenciar_hablante, "speed": a.velocidad}
    return ElevenLabs(str(api_key), str(voz_id), config.modelo or "flash", idioma, ajustes=ajustes), "ElevenLabs"


def tope_de_cache(config, entorno: dict | None = None) -> int | None:
    """Bytes que puede pesar la caché de audio: `VTSHOW_VOZ_CACHE_MAX_MB`, si no `voz.cache_max_mb` del personaje, si
    no 2 GB. 0 en cualquiera de los dos es «sin tope» (a propósito). Una variable que no es un número entero se
    rechaza con un error claro: un tope mal escrito no puede quedar en silencio como «sin tope»."""
    entorno = os.environ if entorno is None else entorno
    crudo = (entorno.get("VTSHOW_VOZ_CACHE_MAX_MB") or "").strip()
    if crudo:
        try:
            mb = int(crudo)
            if mb < 0:
                raise ValueError
        except ValueError:
            raise ValueError(f"VTSHOW_VOZ_CACHE_MAX_MB={crudo!r}: tiene que ser un número entero de megabytes (0 = sin tope)") from None
    else:
        mb = config.cache_max_mb
    return mb * 1024 * 1024 or None


def crear_servicio(config, secretos_personaje: dict, datos: Path, idioma: str, slug: str,
                   entorno: dict | None = None, **kw) -> ServicioVoz:
    sintetizador, motivo = elegir_sintetizador(config, secretos_personaje, datos, idioma, entorno)
    if "max_cache_bytes" not in kw:
        kw["max_cache_bytes"] = tope_de_cache(config, entorno)
    respaldo = kw.pop("respaldo", None)
    if respaldo is None and not sintetizador.de_pruebas:
        # Con la voz real, la local queda de respaldo (decisión del manager, #23): si el proveedor cae
        # a media transmisión, las líneas suenan con ella en vez de quedarse mudas. El respaldo tiene
        # que ser voz que se entienda: se pide espeak expresamente (con «auto», crear_local caería
        # en silencio al murmullo si no hay espeak); si no hay espeak, el murmullo queda, pero el
        # servicio lo dice en su estado y la API levanta otra alarma cuando suena.
        preferido = (entorno or os.environ).get("VTSHOW_VOZ_LOCAL", "auto")
        try:
            respaldo = crear_local(idioma, "espeak" if preferido == "auto" else preferido)
        except VozNoDisponible:
            try:
                respaldo = crear_local(idioma, "murmullo")
            except VozNoDisponible:
                respaldo = None
    return ServicioVoz(sintetizador, datos / "voz" / slug, pronunciaciones=config.pronunciaciones, motivo=motivo,
                       respaldo=respaldo, **kw)
