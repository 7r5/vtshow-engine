"""Quién convierte texto en voz: ElevenLabs (la voz real) y la voz local de pruebas.

Cada proveedor entrega un `Audio` completo o falla con `VozNoDisponible`. Nunca
entrega un audio cortado: lo que llega a medias se detecta y se reintenta, y si no
se logra, la línea falla (el Conductor lo reporta) en vez de sonar a medias.

La voz local es solo para probar sin keys: `espeak-ng` si está instalado y, si no, un
murmullo sintético que no necesita nada. Se nota que es de pruebas (`de_pruebas`).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np

from ..errores import Rechazado, VozNoDisponible
from ..reloj import Reloj, RelojReal
from .audio import FRECUENCIA, Audio, AudioInvalido, hay_ffmpeg

URL_ELEVENLABS = "https://api.elevenlabs.io"
# El formato aprobado por el manager (#22, comparación ciega del 2026-12-19): MP3 de 44.1 kHz a
# 128 kbps. Pesa ~3× menos que el PCM, cuesta lo mismo por carácter y no corta los agudos en
# ~11 kHz como el viejo `pcm_22050`. Llega como MP3 y se decodifica a PCM al entrar (`Audio.desde_mp3`).
FORMATO_ELEVENLABS = "mp3_44100_128"
MODELOS_ELEVENLABS = {"flash": "eleven_flash_v2_5", "turbo": "eleven_turbo_v2_5",
                      "multilingual": "eleven_multilingual_v2"}
# `language_code` solo lo aceptan estos modelos (multilingual_v2 lo rechaza).
_CON_IDIOMA = {"eleven_flash_v2_5", "eleven_turbo_v2_5"}
MS_MINIMOS_POR_LETRA = 30      # una voz que dice menos que esto por letra es un audio que llegó cortado
MAX_TEXTO = 2_000


class Sintetizador(Protocol):
    nombre: str          # "elevenlabs" | "local"
    de_pruebas: bool     # True: no es la voz del personaje, solo sirve para probar
    huella: str          # identifica proveedor, modelo y voz (sin secretos): entra en la clave de la caché

    def sintetizar(self, texto: str) -> Audio:
        ...


def letras(texto: str) -> int:
    return sum(1 for c in texto if c.isalnum())


def comprobar(audio: Audio, texto: str) -> Audio:
    """Un audio de proveedor solo se acepta si tiene voz y dura lo que una frase así debe durar."""
    if audio.pico == 0:
        raise VozNoDisponible("voz_silencio", "el proveedor regresó un audio en silencio")
    minimo = letras(texto) * MS_MINIMOS_POR_LETRA
    if audio.duracion_ms < minimo:
        raise VozNoDisponible("voz_audio_cortado",
                              f"el audio dura {audio.duracion_ms} ms y la frase pide al menos {minimo} ms")
    return audio


# ── ElevenLabs ────────────────────────────────────────────────────

class ElevenLabs:
    nombre = "elevenlabs"
    de_pruebas = False

    def __init__(self, api_key: str, voz_id: str, modelo: str = "flash", idioma: str = "es-MX", *,
                 ajustes: dict | None = None,
                 cliente: httpx.Client | None = None, url_base: str = URL_ELEVENLABS, intentos: int = 3,
                 esperas_ms: tuple[int, ...] = (500, 1500), reloj: Reloj | None = None, tiempo_max_s: float = 30.0):
        if not api_key or not voz_id:
            raise ValueError("ElevenLabs necesita su key y el id de la voz")
        self._api_key = api_key
        self._voz_id = voz_id
        self.modelo_id = MODELOS_ELEVENLABS.get(modelo, modelo)
        self.idioma = idioma.split("-")[0].lower()
        # `voice_settings` de la API; sin ellos vale lo que la voz trae guardado en ElevenLabs.
        self.ajustes = dict(ajustes) if ajustes else None
        self._cliente = cliente or httpx.Client(timeout=tiempo_max_s)
        self._url = url_base.rstrip("/")
        self.intentos = max(1, intentos)
        self.esperas_ms = esperas_ms
        self.reloj = reloj or RelojReal()
        # La huella cambia con la voz, el modelo, el formato o los ajustes; no deja ver el id de la voz.
        ajustes_json = json.dumps(self.ajustes, sort_keys=True)
        self.huella = "elevenlabs:" + hashlib.sha256(
            f"{voz_id}|{self.modelo_id}|{FORMATO_ELEVENLABS}|{self.idioma}|{ajustes_json}".encode()).hexdigest()[:16]

    def __repr__(self) -> str:
        return f"ElevenLabs(modelo={self.modelo_id!r})"

    def sintetizar(self, texto: str) -> Audio:
        if not hay_ffmpeg():
            # Sin ffmpeg el MP3 no se puede decodificar: fallar ANTES de pedir (y pagar) nada,
            # sin reintentos y sin disfrazarlo de «proveedor caído».
            raise VozNoDisponible("voz_sin_ffmpeg",
                                  "falta ffmpeg para decodificar el MP3 de ElevenLabs: instálalo y vuelve a intentarlo")
        cuerpo = {"text": texto, "model_id": self.modelo_id}
        if self.modelo_id in _CON_IDIOMA:
            cuerpo["language_code"] = self.idioma
        if self.ajustes:
            cuerpo["voice_settings"] = dict(self.ajustes)
        ultimo = "sin respuesta"
        for intento in range(1, self.intentos + 1):
            try:
                r = self._cliente.post(f"{self._url}/v1/text-to-speech/{self._voz_id}",
                                       params={"output_format": FORMATO_ELEVENLABS}, json=cuerpo,
                                       headers={"xi-api-key": self._api_key, "Accept": "audio/*"})
            except httpx.HTTPError as e:    # red caída, tiempo agotado, respuesta cortada a la mitad
                ultimo = f"{type(e).__name__}"
            else:
                if r.status_code == 200:
                    try:
                        return comprobar(Audio.desde_mp3(r.content), texto)
                    except (AudioInvalido, VozNoDisponible) as e:
                        ultimo = getattr(e, "codigo", "audio_invalido")
                elif r.status_code in (401, 403):
                    raise VozNoDisponible("voz_key_rechazada",
                                          f"ElevenLabs rechazó la key o la voz (HTTP {r.status_code}); revisa los secretos")
                elif r.status_code in (400, 404, 422):
                    raise VozNoDisponible("voz_proveedor_rechazo",
                                          f"ElevenLabs no aceptó la petición (HTTP {r.status_code}): {_motivo(r)}")
                else:                       # 429 y 5xx: vale la pena reintentar
                    ultimo = f"HTTP {r.status_code}"
            if intento < self.intentos:
                self.reloj.dormir(self.esperas_ms[min(intento - 1, len(self.esperas_ms) - 1)])
        raise VozNoDisponible("voz_proveedor_caido", f"ElevenLabs no respondió tras {self.intentos} intentos ({ultimo})")


def _motivo(r: httpx.Response) -> str:
    try:
        detalle = r.json().get("detail")
        if isinstance(detalle, dict):
            detalle = detalle.get("status") or detalle.get("message")
        return str(detalle)[:120]
    except (ValueError, AttributeError):
        return "sin detalle"


# ── voz local de pruebas ──────────────────────────────────────────

_VOCES_ESPEAK = {"es-mx": "es-419", "es-us": "es-419", "es-419": "es-419", "es-es": "es"}


def voz_espeak(idioma: str) -> str:
    return _VOCES_ESPEAK.get(idioma.lower(), idioma.lower())


class EspeakLocal:
    """`espeak-ng` (gratis, robótico, en cualquier sistema). Es la voz chafa que se entiende."""
    nombre = "local"
    de_pruebas = True

    def __init__(self, ejecutable: str, idioma: str = "es-MX", velocidad: int = 150, tiempo_max_s: float = 30.0):
        self.ejecutable, self.voz, self.velocidad, self.tiempo_max_s = ejecutable, voz_espeak(idioma), velocidad, tiempo_max_s
        self.huella = f"local:espeak:{self.voz}:{velocidad}"

    def sintetizar(self, texto: str) -> Audio:
        with tempfile.TemporaryDirectory() as carpeta:
            salida = Path(carpeta) / "voz.wav"
            try:
                subprocess.run([self.ejecutable, "--stdin", "-v", self.voz, "-s", str(self.velocidad), "-w", str(salida)],
                               input=texto.encode("utf-8"), capture_output=True, timeout=self.tiempo_max_s, check=True)
                return comprobar(Audio.desde_wav(salida.read_bytes()), texto)
            except (OSError, subprocess.SubprocessError, AudioInvalido) as e:
                raise VozNoDisponible("voz_local_fallo", f"espeak-ng no pudo decir la línea ({type(e).__name__})") from e


_VOCALES = {"a": 196.0, "e": 247.0, "i": 330.0, "o": 220.0, "u": 165.0}
_ACENTOS = str.maketrans("áéíóúüàèìòù", "aeiouuaeiou")


class Murmullo:
    """Lo mínimo que suena sin instalar nada: un murmullo por vocal y un soplido por consonante, al ritmo del texto.

    No se entiende lo que dice, y no pretende: sirve para probar que el audio se genera, dura lo que debe,
    pasa por los filtros y se reproduce completo. Es determinista: el mismo texto da siempre el mismo audio.
    """
    nombre = "local"
    de_pruebas = True
    huella = "local:murmullo:1"

    def sintetizar(self, texto: str) -> Audio:
        if not letras(texto):
            raise Rechazado("voz_texto_invalido", "no hay nada que decir: el texto no trae letras ni números")
        azar = np.random.default_rng(7)
        trozos: list[np.ndarray] = []
        for i, c in enumerate(texto.lower().translate(_ACENTOS)):
            if c in _VOCALES:
                trozos.append(self._tono(_VOCALES[c] * (1 + 0.12 * np.sin(i)), 85))
            elif c.isalpha():
                trozos.append(self._soplido(azar, 35))
            elif c.isdigit():
                trozos.append(self._tono(300.0, 70))
            elif c in ",;:":
                trozos.append(np.zeros(self._n(160), np.float32))
            elif c in ".!?…":
                trozos.append(np.zeros(self._n(300), np.float32))
            elif c.isspace():
                trozos.append(np.zeros(self._n(60), np.float32))
        return Audio.desde_float(np.concatenate(trozos), FRECUENCIA)

    @staticmethod
    def _n(ms: int) -> int:
        return round(ms * FRECUENCIA / 1000)

    def _tono(self, hz: float, ms: int) -> np.ndarray:
        t = np.arange(self._n(ms)) / FRECUENCIA
        onda = sum(np.sin(2 * np.pi * hz * k * t) / k for k in (1, 2, 3))
        return (0.3 * onda * np.hanning(len(t))).astype(np.float32)

    def _soplido(self, azar: np.random.Generator, ms: int) -> np.ndarray:
        n = self._n(ms)
        return (0.12 * azar.standard_normal(n) * np.hanning(n)).astype(np.float32)


def crear_local(idioma: str = "es-MX", preferido: str = "auto") -> Sintetizador:
    """`espeak-ng` si está y no se pidió otra cosa; si no, el murmullo."""
    if preferido not in ("auto", "espeak", "murmullo"):
        raise ValueError("la voz local es «auto», «espeak» o «murmullo»")
    if preferido != "murmullo":
        ejecutable = shutil.which("espeak-ng") or shutil.which("espeak")
        if ejecutable:
            return EspeakLocal(ejecutable, idioma)
        if preferido == "espeak":
            raise VozNoDisponible("voz_local_sin_espeak", "no encuentro espeak-ng en el PATH")
    return Murmullo()
