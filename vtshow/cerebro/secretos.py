"""La API key de OpenAI: viene de los secretos del NAS y no sale de ahí.

    datos/secretos/openai.yaml        api_key: sk-...        (o el archivo de OPENAI_API_KEY_FILE)

Nunca en el repo, nunca en una variable de entorno (se ven con `docker inspect`), nunca en un log, una
alarma, un error ni la base. La `Llave` no se deja imprimir; `ocultar()` limpia cualquier texto que
pudiera llevarla (el mensaje de un 401 de OpenAI trae un pedazo de la key).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping

import yaml

from ..nucleo.consumo import LLAVE as PATRON_DE_LLAVE

ARCHIVO = "openai.yaml"
MARCA = "«key»"


class SinLlave(RuntimeError):
    """No hay API key (o no se puede leer). El mensaje dice dónde ponerla, nunca su valor."""


class Llave:
    __slots__ = ("_valor",)

    def __init__(self, valor: str):
        valor = (valor or "").strip()
        if not valor or re.search(r"\s", valor):
            raise SinLlave("la API key está vacía o trae espacios")
        object.__setattr__(self, "_valor", valor)

    def valor(self) -> str:
        return self._valor

    def encabezado(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._valor}"}

    def __repr__(self) -> str:
        return "Llave(<oculta>)"

    __str__ = __repr__

    def __setattr__(self, nombre, valor):
        raise AttributeError("la llave no se modifica")

    def __reduce__(self):
        raise TypeError("la llave no se serializa")

    def __eq__(self, otra) -> bool:
        return isinstance(otra, Llave) and otra._valor == self._valor

    def __hash__(self) -> int:
        return hash(("llave", len(self._valor)))


def ocultar(texto: str, llave: "Llave | None" = None) -> str:
    """Lo que sea que parezca una key de OpenAI, y la key conocida tal cual, queda como «key»."""
    texto = texto or ""
    if llave is not None:
        texto = texto.replace(llave.valor(), MARCA)
    return PATRON_DE_LLAVE.sub(MARCA, texto)


def ruta_de_llave(datos: Path, entorno: Mapping[str, str] | None = None) -> Path:
    entorno = os.environ if entorno is None else entorno
    return Path(entorno.get("OPENAI_API_KEY_FILE") or Path(datos) / "secretos" / ARCHIVO)


def cargar_llave(datos: Path, entorno: Mapping[str, str] | None = None) -> Llave:
    ruta = ruta_de_llave(datos, entorno)
    if not ruta.is_file():
        raise SinLlave(f"falta la API key de OpenAI: ponla en {ruta} (`vtshow cerebro llave`) y no en el repo")
    try:
        texto = ruta.read_text(encoding="utf-8")
    except OSError as e:
        raise SinLlave(f"no puedo leer {ruta}: {e.strerror}") from None
    try:
        contenido = yaml.safe_load(texto)
    except yaml.YAMLError:
        contenido = None
    valor = contenido.get("api_key") if isinstance(contenido, dict) else (texto if "\n" not in texto.strip() else None)
    if not isinstance(valor, str):
        raise SinLlave(f"{ruta} debe tener una línea `api_key: sk-...`")
    return Llave(valor)


def guardar_llave(datos: Path, valor: str) -> Path:
    """Escribe la key en los secretos del NAS, solo para su dueño. Es lo que usa `vtshow cerebro llave`."""
    llave = Llave(valor)
    ruta = Path(datos) / "secretos" / ARCHIVO
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.touch(mode=0o600, exist_ok=True)
    ruta.chmod(0o600)
    ruta.write_text(yaml.safe_dump({"api_key": llave.valor()}), encoding="utf-8")
    return ruta


class FiltroDeLog:
    """Último seguro: si una key llegara a un log por un camino que no previ, se tacha antes de escribirse."""

    def __init__(self, llave: Llave | None = None):
        self.llave = llave

    def filter(self, registro) -> bool:
        registro.msg = ocultar(registro.getMessage(), self.llave)
        registro.args = ()
        if registro.exc_info:                      # el rastro de una excepción también puede traerla
            import traceback
            registro.msg += "\n" + ocultar("".join(traceback.format_exception(*registro.exc_info)), self.llave)
            registro.exc_info = None
        return True
