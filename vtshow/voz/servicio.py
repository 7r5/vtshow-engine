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
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..errores import Rechazado, VozNoDisponible
from ..reloj import Reloj, RelojReal
from . import cache as _cache
from . import filtros
from .audio import Audio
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


class ServicioVoz:
    def __init__(self, sintetizador: Sintetizador, carpeta_cache: Path | str, *,
                 pronunciaciones: dict[str, str] | None = None, motivo: str = "", reloj: Reloj | None = None,
                 max_cache_bytes: int | None = None, respaldo: Sintetizador | None = None):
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
        if max_cache_bytes:
            self.cache.podar(max_cache_bytes)

    # ── lo que dice ───────────────────────────────────────────────

    @property
    def de_pruebas(self) -> bool:
        return self.sintetizador.de_pruebas

    def estado(self) -> dict:
        return {"proveedor": self.sintetizador.nombre, "de_pruebas": self.de_pruebas, "motivo": self.motivo,
                "llamadas_al_proveedor": self.llamadas_al_proveedor, "aciertos_de_cache": self.aciertos,
                "respaldo": self.respaldo.nombre if self.respaldo else None,
                "caidas_del_proveedor": self.caidas_del_proveedor,
                "lineas_con_respaldo": self.lineas_con_respaldo,
                "cache": self.cache.estadisticas()}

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
                self.aciertos += 1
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
                    self.aciertos += 1
                    return Dicho(ya, quien.nombre, quien.de_pruebas, True, filtro, k_fx, de_respaldo=True)
        with self._candado(k_fx):
            final = filtros.aplicar(limpio, filtro, completos)
            self.cache.guardar("fx", k_fx, final, filtro=filtro, caracteres=len(hablado))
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
                self.aciertos += 1
                return ya, True, self.sintetizador, k
            try:
                audio = self.sintetizador.sintetizar(hablado)
            except VozNoDisponible:
                if self.respaldo is None:
                    raise
                self.caidas_del_proveedor += 1
                return self._con_respaldo(hablado)
            self.llamadas_al_proveedor += 1
            self.cache.guardar("limpio", k, audio, proveedor=self.sintetizador.nombre, caracteres=len(hablado),
                               creado_en=self.reloj.ahora())
            return audio, False, self.sintetizador, k

    def _con_respaldo(self, hablado: str) -> tuple[Audio, bool, Sintetizador, str]:
        respaldo = self.respaldo
        assert respaldo is not None
        k = _cache.clave(v=1, voz=respaldo.huella, texto=hablado)
        ya = self.cache.leer("limpio", k)
        self.lineas_con_respaldo += 1
        if ya is not None:
            self.aciertos += 1
            return ya, True, respaldo, k
        audio = respaldo.sintetizar(hablado)      # si también cae la local, la línea falla como siempre
        self.cache.guardar("limpio", k, audio, proveedor=respaldo.nombre, caracteres=len(hablado),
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
    ajustes = None
    if config.ajustes:
        a = config.ajustes
        ajustes = {"stability": a.estabilidad, "similarity_boost": a.similitud, "style": a.estilo,
                   "use_speaker_boost": a.potenciar_hablante, "speed": a.velocidad}
    return ElevenLabs(str(api_key), str(voz_id), config.modelo or "flash", idioma, ajustes=ajustes), "ElevenLabs"


def crear_servicio(config, secretos_personaje: dict, datos: Path, idioma: str, slug: str,
                   entorno: dict | None = None, **kw) -> ServicioVoz:
    sintetizador, motivo = elegir_sintetizador(config, secretos_personaje, datos, idioma, entorno)
    respaldo = None
    if not sintetizador.de_pruebas and "respaldo" not in kw:
        # Con la voz real, la local queda de respaldo (decisión del manager, #23): si el proveedor cae
        # a media transmisión, las líneas suenan con ella en vez de quedarse mudas.
        try:
            respaldo = crear_local(idioma, (entorno or os.environ).get("VTSHOW_VOZ_LOCAL", "auto"))
        except VozNoDisponible:
            respaldo = None
    return ServicioVoz(sintetizador, datos / "voz" / slug, pronunciaciones=config.pronunciaciones, motivo=motivo,
                       respaldo=respaldo, **kw)
