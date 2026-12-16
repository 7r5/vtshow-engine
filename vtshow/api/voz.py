"""Rutas de la voz: el Núcleo sintetiza (y guarda en caché) y quien reproduce recibe el audio listo.

Alcance `voz`. La key de ElevenLabs y el id de la voz nunca salen de aquí: el cliente pide texto y
recibe un WAV. Cada respuesta dice qué voz la hizo (`X-Vtshow-Voz`) y si es la de pruebas.
"""
from __future__ import annotations

import hashlib
import threading
from typing import Callable

from fastapi import Depends, FastAPI
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..nucleo.app import Nucleo, leer_secretos
from ..nucleo.personaje import NucleoPersonaje
from ..voz.proveedores import MAX_TEXTO
from ..voz.servicio import ServicioVoz, crear_servicio


class LineaIn(BaseModel):
    texto: str = Field(min_length=1, max_length=MAX_TEXTO)
    filtro: str | None = Field(None, max_length=40)
    filtro_parametros: dict | None = None


class PrecalentarIn(BaseModel):
    lineas: list[LineaIn] = Field(min_length=1, max_length=20)


def registrar_voz(app: FastAPI, nucleo: Nucleo, voz_: Callable) -> dict[str, ServicioVoz]:
    """Agrega las rutas de voz. `app.state.voces` guarda un servicio por personaje: las pruebas ponen ahí el suyo."""
    voces: dict[str, ServicioVoz] = {}
    app.state.voces = voces
    candado = threading.Lock()
    P = "/v1/personajes/{slug}/voz"

    def servicio(p: NucleoPersonaje) -> ServicioVoz:
        with candado:
            if p.slug not in voces:
                paquete = p.paquete
                s = crear_servicio(paquete.personaje.voz, leer_secretos(nucleo.datos, p.slug), nucleo.datos,
                                   paquete.personaje.idioma, p.slug, reloj=nucleo.reloj)
                if s.de_pruebas and paquete.personaje.voz.proveedor != "local":
                    p.salud.alarma("voz", "aviso", f"está sonando la voz de pruebas: {s.motivo}", clave="voz_de_pruebas")
                voces[p.slug] = s
            return voces[p.slug]

    @app.post(P + "/audio")
    def audio(cuerpo: LineaIn, p: NucleoPersonaje = Depends(voz_)):
        dicho = servicio(p).audio(cuerpo.texto, cuerpo.filtro, cuerpo.filtro_parametros)
        wav = dicho.a_wav()
        return Response(wav, media_type="audio/wav", headers={
            "X-Vtshow-Voz": dicho.proveedor, "X-Vtshow-De-Pruebas": "1" if dicho.de_pruebas else "0",
            "X-Vtshow-Cache": "acierto" if dicho.desde_cache else "fallo", "X-Vtshow-Clave": dicho.clave,
            "X-Vtshow-Duracion-Ms": str(dicho.duracion_ms), "X-Vtshow-Sha256": hashlib.sha256(wav).hexdigest()})

    @app.post(P + "/precalentar")
    def precalentar(cuerpo: PrecalentarIn, p: NucleoPersonaje = Depends(voz_)):
        return {"sintetizadas": servicio(p).precalentar([(l.texto, l.filtro, l.filtro_parametros) for l in cuerpo.lineas])}

    @app.get(P + "/estado")
    def estado(p: NucleoPersonaje = Depends(voz_)):
        return servicio(p).estado()

    return voces
