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
    def reproducir(self, clave: str, texto: str, filtro: str | None = None,
                   filtro_parametros: dict | None = None) -> None:
        """Empieza a decir `texto` (sintetizado o de la caché), con su filtro de voz y sus parámetros
        (los de emociones.yaml: el adaptador no inventa cómo suena un filtro)."""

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

    # Música de fondo (saludo sonidero y otras mezclas en vivo).
    def musica_iniciar(self, clave: str, archivo: str, nivel: float) -> None:
        ...

    def musica_estado(self, clave: str) -> EstadoMedio:
        ...

    def musica_activa(self) -> bool:
        ...

    def volumen(self, nivel: float, ms: int) -> None:
        """Lleva la música a `nivel` (0 a 1) en `ms`, en rampa."""

    def volumen_actual(self) -> float | None:
        """El volumen leído del estado real, no el último pedido."""

    def musica_detener(self) -> None:
        ...

    # Canto: la canción como interpretación (ver vtshow/nucleo/canto.py). La escena ejecuta el
    # plan contra el reloj del audio; el Conductor lo vigila con lo que la escena reporta.
    def precargar(self, clave: str, plan: dict) -> None:
        """Baja y verifica la canción ANTES de que toque cantarla: así `cantar` no arranca en frío
        (la mezcla se descarga y se comprueba su SHA-256 mientras suena la presentación)."""

    def cantar(self, clave: str, plan: dict) -> None:
        """Empieza la canción del plan: mezcla al aire, boca, letra, expresiones y balanceo. La boca sigue la
        envolvente del plan (`boca`) con el cursor de la MISMA mezcla: no hay segunda reproducción que se desfase.
        Solo si el plan no la trae (`boca_por` «guia») se toca la voz guía aparte, que nunca sale al aire."""

    def canto_estado(self, clave: str) -> dict:
        """Leído del estado real: {estado: reproduciendo|terminado|desconocido, cursor_ms, linea (n en pantalla
        o None), expresion, boca (nivel 0–255 de la envolvente, o None), guia_al_aire (bool), deriva_ms (desfase del
        balanceo contra el ritmo)}."""

    def canto_cerrar(self, expresion_final: str | None) -> None:
        """Quita la letra, apaga la voz guía y regresa el avatar a su lugar (con `expresion_final` si viene)."""

    def canto_limpio(self) -> bool:
        """Sin letra en pantalla, sin voz guía y el avatar en su lugar."""


class Avatar(Protocol):
    def expresion(self, nombre: str) -> None:
        ...

    def actual(self) -> str | None:
        ...


class LLM(Protocol):
    def generar(self, contexto: dict) -> dict | None:
        """Regresa {"texto", "atiende": [ids], "ignora": [ids]} o None si no hay nada que decir."""
