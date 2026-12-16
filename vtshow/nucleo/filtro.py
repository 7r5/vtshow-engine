"""Filtro de salida: lo último que revisa una línea antes de encolarse.

Bloquea términos protegidos (nombres reales; viven en el archivo de secretos,
nunca en la base ni en el paquete), términos internos (cómo funciona el
personaje por dentro), restricciones vigentes («no vuelvas a decir eso»,
afirmaciones prohibidas) y datos personales evidentes (correos, teléfonos).

El motivo que regresa nunca repite el término bloqueado: un log o una
respuesta de la API no debe convertirse en la fuga.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Iterable

from .fila import normalizar

_CORREO = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_TELEFONO = re.compile(r"(?<!\w)(?:\+?\d[\s.-]?){8,}\d(?!\w)")


def _patron_palabra(termino: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(normalizar(termino)) + r"(?!\w)")


@dataclass(frozen=True)
class Veredicto:
    permitido: bool
    motivo: str | None = None


class FiltroSalida:
    def __init__(self, terminos_protegidos: Iterable[str] = (), terminos_internos: Iterable[str] = (),
                 restricciones: Callable[[], list[dict]] = lambda: []):
        self.terminos_protegidos = [t for t in terminos_protegidos if t and t.strip()]   # para quien debe cambiarlos
        self._protegidos = [_patron_palabra(t) for t in self.terminos_protegidos]
        self._internos = [_patron_palabra(t) for t in terminos_internos if t and t.strip()]
        self._restricciones = restricciones

    def revisar(self, texto: str) -> Veredicto:
        normal = normalizar(texto)
        if any(p.search(normal) for p in self._protegidos):
            return Veredicto(False, "termino_protegido")
        if any(p.search(normal) for p in self._internos):
            return Veredicto(False, "termino_interno")
        if _CORREO.search(texto) or _TELEFONO.search(texto):
            return Veredicto(False, "dato_personal")
        for r in self._restricciones():
            if r.get("patron"):
                try:
                    if re.search(r["patron"], normal, re.IGNORECASE):
                        return Veredicto(False, f"restriccion_{r['id']}")
                except re.error:
                    pass
            if _patron_palabra(r["valor"]).search(normal):
                return Veredicto(False, f"restriccion_{r['id']}")
        return Veredicto(True)

    def permite(self, texto: str) -> bool:
        return self.revisar(texto).permitido
