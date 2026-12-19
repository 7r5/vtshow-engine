"""Dobles de la voz para las pruebas: una voz de tono conocido y un ElevenLabs falso por HTTP."""
from __future__ import annotations

import json
import subprocess

import httpx
import numpy as np

from vtshow.errores import VozNoDisponible
from vtshow.voz.audio import FRECUENCIA, FRECUENCIA_ELEVENLABS, Audio

LLAVE = "sk_llave-secreta-de-prueba-0123456789"
VOZ_ID = "voz-id-secreto-de-prueba"


def onda(ms: int, hz: float = 200.0, nivel: float = 0.25, frecuencia: int = FRECUENCIA) -> Audio:
    """Una vocal sostenida: tono con armónicos de amplitud 1/k, de frecuencia y duración conocidas."""
    t = np.arange(round(ms * frecuencia / 1000)) / frecuencia
    x = sum(np.sin(2 * np.pi * hz * k * t) / k for k in range(1, 6))
    return Audio.desde_float((nivel * x).astype(np.float32), frecuencia)


def frecuencia_dominante(audio: Audio, desde_ms: int = 300, hasta_ms: int | None = None) -> float:
    x = audio.a_float()
    hasta = len(x) if hasta_ms is None else int(hasta_ms * audio.frecuencia / 1000)
    x = x[int(desde_ms * audio.frecuencia / 1000):hasta]
    espectro = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    frecuencias = np.fft.rfftfreq(len(x), 1 / audio.frecuencia)
    zona = (frecuencias > 30) & (frecuencias < 450)
    return float(frecuencias[zona][np.argmax(espectro[zona])])


class VozDeTono:
    """Un sintetizador de prueba: dice cada frase con una onda de 65 ms por letra y cuenta lo que le piden."""
    nombre = "elevenlabs"
    de_pruebas = False
    huella = "doble:1"

    def __init__(self, ms_por_letra: int = 65, hz: float = 200.0, fallas: int = 0, nombre: str = "elevenlabs",
                 de_pruebas: bool = False):
        self.ms_por_letra, self.hz, self.fallas = ms_por_letra, hz, fallas
        self.nombre, self.de_pruebas = nombre, de_pruebas
        self.textos: list[str] = []

    def sintetizar(self, texto: str) -> Audio:
        self.textos.append(texto)
        if self.fallas:
            self.fallas -= 1
            raise VozNoDisponible("voz_proveedor_caido", "el doble está caído")
        return onda(self.ms_por_letra * sum(c.isalnum() for c in texto), self.hz)


def mp3_de(audio: Audio) -> bytes:
    """El audio como lo entrega ElevenLabs desde el #22: MP3 de 44.1 kHz a 128 kbps, codificado con ffmpeg."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "wav", "-i", "pipe:0", "-codec:a", "libmp3lame",
                        "-b:a", "128k", "-f", "mp3", "pipe:1"],
                       input=audio.a_wav(), capture_output=True, timeout=30)
    assert r.returncode == 0 and r.stdout, f"ffmpeg no codificó el MP3 del doble: {r.stderr[:200]}"
    return r.stdout


def elevenlabs_falso(respuestas=None, ms_por_letra: int = 65):
    """Un ElevenLabs por HTTP. `respuestas`: lista de códigos HTTP, de audios (bytes MP3) o de excepciones; lo que
    sobre contesta bien, con un MP3 de la onda de siempre a 44.1 kHz. Regresa (cliente httpx, peticiones)."""
    pendientes = list(respuestas or [])
    recibidas: list[httpx.Request] = []

    def manejar(peticion: httpx.Request) -> httpx.Response:
        recibidas.append(peticion)
        if pendientes:
            r = pendientes.pop(0)
            if isinstance(r, Exception):
                raise r
            if isinstance(r, int):
                return httpx.Response(r, json={"detail": {"status": "quota_exceeded"}})
            return httpx.Response(200, content=r, headers={"content-type": "audio/mpeg"})
        texto = json.loads(peticion.content)["text"]
        letras = sum(c.isalnum() for c in texto)
        return httpx.Response(200, content=mp3_de(onda(ms_por_letra * letras, frecuencia=FRECUENCIA_ELEVENLABS)),
                              headers={"content-type": "audio/mpeg"})

    return httpx.Client(transport=httpx.MockTransport(manejar)), recibidas
