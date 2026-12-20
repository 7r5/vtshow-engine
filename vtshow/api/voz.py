"""Rutas de la voz: el Núcleo sintetiza (y guarda en caché) y quien reproduce recibe el audio listo.

Alcance `voz`. La key de ElevenLabs y el id de la voz nunca salen de aquí: el cliente pide texto y
recibe un WAV. Cada respuesta dice qué voz la hizo (`X-Vtshow-Voz`) y si es la de pruebas.

`precalentar` también la usa el Cerebro (alcance `voz_precalentar`, solo esa ruta): deja el audio en la caché
antes de que el Conductor llegue a la línea. Como es dinero que se gasta por adelantado, quien no es el Conductor
tiene un tope duro de letras por hora (`voz.precalentar_max_caracteres_hora` del personaje): lo que pasa del tope
no se sintetiza y la respuesta dice cuántas se omitieron; esas líneas se sintetizan al decirlas, como siempre.
"""
from __future__ import annotations

import hashlib
import threading
from collections import deque
from typing import Callable

from fastapi import Depends, FastAPI
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..nucleo.app import Nucleo, leer_secretos
from ..nucleo.personaje import NucleoPersonaje
from ..reloj import HORA
from ..voz.proveedores import MAX_TEXTO
from ..voz.servicio import ServicioVoz, crear_servicio


class LineaIn(BaseModel):
    texto: str = Field(min_length=1, max_length=MAX_TEXTO)
    filtro: str | None = Field(None, max_length=40)
    filtro_parametros: dict | None = None


class PrecalentarIn(BaseModel):
    lineas: list[LineaIn] = Field(min_length=1, max_length=20)


class TopePorHora:
    """Letras por hora que se le permiten a quien solo precalienta. Ventana corrida de una hora, en memoria: reiniciar
    el Núcleo la borra, y está bien (el Cerebro lleva su propia cuenta y el tope solo es la segunda cerradura)."""

    def __init__(self, reloj, maximo: int):
        self.reloj = reloj
        self.maximo = maximo
        self._usadas: deque[tuple[int, int]] = deque()          # (cuándo, letras)
        self._candado = threading.Lock()

    def admitir(self, largos: list[int]) -> int:
        """Cuántas de estas líneas (por su largo, en orden) caben ahora; las que admite quedan contadas. Se detiene en
        la primera que no cabe: lo que se omite es siempre lo más nuevo, nunca una del medio."""
        with self._candado:
            ahora = self.reloj.ahora()
            while self._usadas and ahora - self._usadas[0][0] >= HORA:
                self._usadas.popleft()
            gastado = sum(n for _, n in self._usadas)
            admitidas = 0
            for n in largos:
                if gastado + n > self.maximo:
                    break
                gastado += n
                self._usadas.append((ahora, n))
                admitidas += 1
            return admitidas


def registrar_voz(app: FastAPI, nucleo: Nucleo, voz_: Callable, precalentar_: Callable) -> dict[str, ServicioVoz]:
    """Agrega las rutas de voz. `app.state.voces` guarda un servicio por personaje: las pruebas ponen ahí el suyo.

    `voz_` deja entrar a quien tenga `voz`; `precalentar_`, a quien tenga `voz` o `voz_precalentar` (y dice quién es)."""
    voces: dict[str, ServicioVoz] = {}
    topes: dict[str, TopePorHora] = {}
    app.state.voces = voces
    app.state.topes_precalentar = topes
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
        s = servicio(p)
        dicho = s.audio(cuerpo.texto, cuerpo.filtro, cuerpo.filtro_parametros)
        if dicho.de_respaldo:
            if s.respaldo_es_murmullo:
                p.salud.alarma("voz", "aviso", "el proveedor de voz cayó y el respaldo es el murmullo de "
                               "pruebas, que no se entiende: instala espeak-ng para un respaldo de verdad",
                               clave="voz_respaldo_murmullo")
            else:
                p.salud.alarma("voz", "aviso", "el proveedor de voz cayó: las líneas están sonando con la voz "
                               "local de respaldo hasta que vuelva", clave="voz_en_respaldo")
        elif not dicho.desde_cache:
            # Una línea fresca del proveedor real: la caída terminó. Se resuelven las alarmas del
            # respaldo para que la próxima caída vuelva a avisar (la clave queda libre), solo si
            # hay alguna abierta: resolver sin alarma abierta era un UPDATE por línea sana.
            for clave_alarma in ("voz_en_respaldo", "voz_respaldo_murmullo"):
                if p.salud.alarma_abierta(clave_alarma):
                    p.salud.resolver(clave_alarma)
        wav = dicho.a_wav()
        return Response(wav, media_type="audio/wav", headers={
            "X-Vtshow-Voz": dicho.proveedor, "X-Vtshow-De-Pruebas": "1" if dicho.de_pruebas else "0",
            "X-Vtshow-De-Respaldo": "1" if dicho.de_respaldo else "0",
            "X-Vtshow-Cache": "acierto" if dicho.desde_cache else "fallo", "X-Vtshow-Clave": dicho.clave,
            "X-Vtshow-Duracion-Ms": str(dicho.duracion_ms), "X-Vtshow-Sha256": hashlib.sha256(wav).hexdigest()})

    def tope(p: NucleoPersonaje) -> TopePorHora:
        with candado:
            if p.slug not in topes:
                topes[p.slug] = TopePorHora(nucleo.reloj, p.paquete.personaje.voz.precalentar_max_caracteres_hora)
            return topes[p.slug]

    @app.post(P + "/precalentar")
    def precalentar(cuerpo: PrecalentarIn, quien=Depends(precalentar_)):
        p, cred = quien
        lineas = [(l.texto, l.filtro, l.filtro_parametros) for l in cuerpo.lineas]
        omitidas = 0
        if not cred.puede("voz", p.slug):                              # no es el Conductor: tiene tope duro
            admitidas = tope(p).admitir([len(" ".join(t.split())) for t, _, _ in lineas])
            lineas, omitidas = lineas[:admitidas], len(lineas) - admitidas
            if omitidas:
                p.salud.alarma("voz", "aviso", "se alcanzó el tope de letras por hora para precalentar la voz: las "
                               "líneas de más se sintetizan al decirlas (suenan igual, un poco más tarde)",
                               clave="voz_tope_precalentar")
        return {"sintetizadas": servicio(p).precalentar(lineas) if lineas else 0, "omitidas": omitidas}

    @app.get(P + "/estado")
    def estado(p: NucleoPersonaje = Depends(voz_)):
        return servicio(p).estado()

    return voces
