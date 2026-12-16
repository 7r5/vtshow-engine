"""Puertos: lo único que el motor sabe del mundo exterior.

Cada puerto tiene un adaptador real (OBS, pod web, ElevenLabs, OpenAI) y uno
falso para pruebas. Cambiar OBS por el pod, o un LLM por otro, es cambiar de
adaptador sin tocar el resto.

Todas las acciones llevan una `clave` estable por paso (p. ej. «t12p3»), para
que un Conductor que reinicia pueda preguntar si algo YA ocurrió en el mundo
real antes de repetirlo.
"""
from __future__ import annotations

from typing import Literal, Protocol

EstadoAudio = Literal["sonando", "terminado", "desconocido"]
EstadoMedio = Literal["reproduciendo", "terminado", "desconocido"]


class Voz(Protocol):
    def reproducir(self, clave: str, texto: str, filtro: str | None = None) -> None:
        """Empieza a decir `texto` (sintetizado o de la caché), con su filtro de voz si lo trae."""

    def estado(self, clave: str) -> EstadoAudio:
        ...

    def detener(self) -> None:
        ...


class Escena(Protocol):
    def cambiar(self, nombre: str) -> None:
        ...

    def actual(self) -> str | None:
        """La escena activa leída del estado real, no la última pedida."""

    def reproducir_medio(self, clave: str, archivo: str) -> None:
        ...

    def estado_medio(self, clave: str) -> EstadoMedio:
        ...

    def detener_medio(self) -> None:
        ...

    def efecto(self, clave: str, nombre: str) -> None:
        ...

    def efecto_lanzado(self, clave: str) -> bool:
        ...


class Avatar(Protocol):
    def expresion(self, nombre: str) -> None:
        ...

    def actual(self) -> str | None:
        ...


class LLM(Protocol):
    def generar(self, contexto: dict) -> dict | None:
        """Regresa {"texto", "atiende": [ids], "ignora": [ids]} o None si no hay nada que decir."""
