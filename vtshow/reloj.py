"""El reloj siempre se inyecta: nadie llama a time.time() fuera de aquí.

RelojReal es el de producción. RelojFalso permite simular horas de show en
segundos: al dormir, dispara en orden los eventos programados, así que un
mensaje del chat llega a mitad de una canción igual que en vivo.
"""
from __future__ import annotations

import heapq
import itertools
import time
from typing import Callable, Protocol

SEGUNDO = 1_000
MINUTO = 60 * SEGUNDO
HORA = 60 * MINUTO
DIA = 24 * HORA


class Reloj(Protocol):
    def ahora(self) -> int:
        """Milisegundos desde epoch, UTC."""

    def dormir(self, ms: int) -> None:
        ...


class RelojReal:
    def ahora(self) -> int:
        return int(time.time() * 1000)

    def dormir(self, ms: int) -> None:
        time.sleep(max(ms, 0) / 1000)


class RelojFalso:
    """Reloj de simulación con agenda de eventos."""

    def __init__(self, inicio: int = 1_766_000_000_000):
        self._t = inicio
        self._agenda: list[tuple[int, int, Callable[[], None]]] = []
        self._seq = itertools.count()
        self._disparando = False

    def ahora(self) -> int:
        return self._t

    def en(self, momento: int, fn: Callable[[], None]) -> None:
        """Programa fn para el instante absoluto `momento`."""
        heapq.heappush(self._agenda, (momento, next(self._seq), fn))

    def dentro_de(self, ms: int, fn: Callable[[], None]) -> None:
        self.en(self._t + ms, fn)

    def cada(self, intervalo: int, fn: Callable[[], None], desde: int | None = None,
             hasta: int | None = None) -> None:
        """Programa fn cada `intervalo` ms. Si fn regresa False, se detiene."""
        primero = self._t + intervalo if desde is None else desde

        def disparo(momento=primero):
            if hasta is not None and momento > hasta:
                return
            seguir = fn()
            if seguir is not False:
                self.en(momento + intervalo, lambda m=momento + intervalo: disparo(m))

        self.en(primero, disparo)

    def avanzar(self, ms: int) -> None:
        if self._disparando:
            # Un evento que duerme dentro de otro evento solo mueve el reloj.
            self._t += max(ms, 0)
            return
        fin = self._t + max(ms, 0)
        while self._agenda and self._agenda[0][0] <= fin:
            momento, _, fn = heapq.heappop(self._agenda)
            self._t = max(self._t, momento)
            self._disparando = True
            try:
                fn()
            finally:
                self._disparando = False
        self._t = max(self._t, fin)

    def dormir(self, ms: int) -> None:
        self.avanzar(ms)

    def pendientes(self) -> int:
        return len(self._agenda)
