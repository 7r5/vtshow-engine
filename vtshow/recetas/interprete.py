"""Recetas en Markdown: la fuente de verdad de cada sección del show.

Formato (una lista numerada; todo lo demás es comentario libre):

    # Canción

    1. decir: @presentacion_cancion
    2. escena: CANTO
    3. reproducir_medio: {archivo}
    4. expresion: feliz
    5. celebracion
    6. escena: EN_VIVO
    7. decir: @comentario_cancion (opcional)

- `decir: @clave` toma una frase de frases.yaml; `decir: "texto {variable}"`
  usa el texto literal. En ambos casos el texto queda ESCRITO al encolar:
  ningún paso le pide al LLM que lo invente en vivo.
- `(opcional)` al final permite saltar el paso si no se logra.
- `pendientes_cierre` se expande en un `decir` por cada encargo de la despedida.
- `saludar_llegados` dice los nombres de quienes llegaron y no tienen saludo.
"""
from __future__ import annotations

import hashlib
import re
import string
from dataclasses import dataclass, field
from pathlib import Path

TIPOS = {
    "decir", "esperar_fin_audio", "escena", "reproducir_medio", "expresion",
    "celebracion", "saludar_llegados", "pausa",
}
DIRECTIVAS = {"pendientes_cierre"}
CON_ARGUMENTO = {"decir", "escena", "reproducir_medio", "expresion", "pausa"}

_ITEM = re.compile(r"^\s*(\d+)[.)]\s+(.*?)\s*$")
_OPCIONAL = re.compile(r"\s*\((opcional)\)\s*$", re.IGNORECASE)
_DURACION = re.compile(r"^(\d+(?:\.\d+)?)\s*(ms|s)$")


class RecetaInvalida(ValueError):
    pass


@dataclass(frozen=True)
class PasoReceta:
    """Un paso tal como está escrito en la receta, antes de resolver variables."""
    tipo: str
    argumento: str | None
    obligatorio: bool
    linea: int


@dataclass(frozen=True)
class Receta:
    nombre: str
    titulo: str
    pasos: tuple[PasoReceta, ...]


@dataclass
class PasoDef:
    """Un paso listo para la tabla `pasos`."""
    tipo: str
    texto: str | None = None
    parametros: dict = field(default_factory=dict)
    obligatorio: bool = True
    max_intentos: int = 3


def parsear(texto: str, nombre: str) -> Receta:
    titulo = nombre
    pasos: list[PasoReceta] = []
    esperado = 1
    for i, linea in enumerate(texto.splitlines(), start=1):
        if linea.startswith("# ") and titulo == nombre:
            titulo = linea[2:].strip()
            continue
        m = _ITEM.match(linea)
        if not m:
            continue
        numero, cuerpo = int(m.group(1)), m.group(2)
        if numero != esperado:
            raise RecetaInvalida(f"{nombre}:{i}: se esperaba el paso {esperado} y dice {numero}")
        esperado += 1
        obligatorio = True
        mo = _OPCIONAL.search(cuerpo)
        if mo:
            obligatorio = False
            cuerpo = cuerpo[: mo.start()].rstrip()
        if ":" in cuerpo:
            tipo, argumento = cuerpo.split(":", 1)
            tipo, argumento = tipo.strip().lower(), argumento.strip()
        else:
            tipo, argumento = cuerpo.strip().lower(), None
        if tipo not in TIPOS | DIRECTIVAS:
            raise RecetaInvalida(f"{nombre}:{i}: tipo de paso desconocido «{tipo}»")
        if tipo in CON_ARGUMENTO and not argumento:
            raise RecetaInvalida(f"{nombre}:{i}: «{tipo}» necesita un argumento")
        if tipo == "pausa" and not _DURACION.match(argumento or ""):
            raise RecetaInvalida(f"{nombre}:{i}: la pausa se escribe como «2s» o «500ms»")
        pasos.append(PasoReceta(tipo, argumento, obligatorio, i))
    if not pasos:
        raise RecetaInvalida(f"{nombre}: la receta no tiene pasos numerados")
    return Receta(nombre=nombre, titulo=titulo, pasos=tuple(pasos))


def cargar(ruta: Path) -> Receta:
    return parsear(ruta.read_text(encoding="utf-8"), ruta.stem)


def variables_de(plantilla: str) -> set[str]:
    return {campo for _, campo, _, _ in string.Formatter().parse(plantilla) if campo}


def _rellenar(plantilla: str, variables: dict, donde: str) -> str:
    faltan = variables_de(plantilla) - variables.keys()
    if faltan:
        raise RecetaInvalida(f"{donde}: faltan variables {sorted(faltan)}")
    return plantilla.format(**variables)


def elegir_frase(frases: dict[str, list[str]], clave: str, semilla: str) -> str:
    opciones = frases.get(clave)
    if not opciones:
        raise RecetaInvalida(f"no hay frases para «{clave}»")
    indice = int(hashlib.sha1(semilla.encode("utf-8")).hexdigest(), 16) % len(opciones)
    return opciones[indice]


def texto_de_decir(argumento: str, frases: dict[str, list[str]], variables: dict, semilla: str, donde: str) -> str:
    if argumento.startswith("@"):
        plantilla = elegir_frase(frases, argumento[1:], semilla)
    elif len(argumento) >= 2 and argumento[0] == argumento[-1] == '"':
        plantilla = argumento[1:-1]
    else:
        plantilla = argumento
    return _rellenar(plantilla, variables, donde)


def _ms(argumento: str) -> int:
    m = _DURACION.match(argumento)
    assert m
    valor, unidad = float(m.group(1)), m.group(2)
    return int(valor * (1000 if unidad == "s" else 1))


def materializar(receta: Receta, *, frases: dict[str, list[str]], variables: dict, semilla: str,
                 escenas: dict[str, str], pendientes_cierre: list[str] | None = None) -> list[PasoDef]:
    """Resuelve la receta a pasos con texto ya escrito. Falla al encolar, nunca al aire."""
    salida: list[PasoDef] = []
    for p in receta.pasos:
        donde = f"{receta.nombre}:{p.linea}"
        if p.tipo == "pendientes_cierre":
            for texto in pendientes_cierre or []:
                salida.append(PasoDef("decir", texto=texto, obligatorio=False))
            continue
        if p.tipo == "decir":
            texto = texto_de_decir(p.argumento or "", frases, variables, f"{semilla}:{p.linea}", donde)
            salida.append(PasoDef("decir", texto=texto, obligatorio=p.obligatorio))
        elif p.tipo == "escena":
            logica = p.argumento or ""
            if logica not in escenas:
                raise RecetaInvalida(f"{donde}: la escena «{logica}» no está en escenas.yaml")
            salida.append(PasoDef("escena", parametros={"logica": logica, "nombre": escenas[logica]},
                                  obligatorio=p.obligatorio))
        elif p.tipo == "reproducir_medio":
            archivo = _rellenar(p.argumento or "", variables, donde)
            parametros = {"archivo": archivo}
            if "duracion_ms" in variables:
                parametros["duracion_ms"] = variables["duracion_ms"]
            salida.append(PasoDef("reproducir_medio", parametros=parametros, obligatorio=p.obligatorio))
        elif p.tipo == "expresion":
            salida.append(PasoDef("expresion", parametros={"nombre": p.argumento}, obligatorio=p.obligatorio))
        elif p.tipo == "pausa":
            salida.append(PasoDef("pausa", parametros={"ms": _ms(p.argumento or "0s")}, obligatorio=p.obligatorio))
        else:  # celebracion, saludar_llegados, esperar_fin_audio
            salida.append(PasoDef(p.tipo, obligatorio=p.obligatorio))
    return salida


def validar(receta: Receta, *, frases: dict[str, list[str]], escenas: dict[str, str],
            expresiones: list[str]) -> list[str]:
    """Problemas que se pueden detectar sin encolar (para `vtshow validar`)."""
    problemas = []
    for p in receta.pasos:
        donde = f"{receta.nombre}:{p.linea}"
        if p.tipo == "escena" and p.argumento not in escenas:
            problemas.append(f"{donde}: la escena «{p.argumento}» no está en escenas.yaml")
        if p.tipo == "expresion" and p.argumento not in expresiones:
            problemas.append(f"{donde}: la expresión «{p.argumento}» no está en avatar.yaml")
        if p.tipo == "decir" and p.argumento and p.argumento.startswith("@"):
            if not frases.get(p.argumento[1:]):
                problemas.append(f"{donde}: no hay frases para «{p.argumento[1:]}»")
    return problemas
