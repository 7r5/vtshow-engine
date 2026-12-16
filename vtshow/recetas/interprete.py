"""Recetas en Markdown: la fuente de verdad de cada sección del show.

Formato (una lista numerada; todo lo demás es comentario libre):

    # Canción

    1. improvisar: presenta la canción {titulo} de {artista} [respaldo: @presentacion_cancion]
    2. escena: CANTO
    3. cantar
    4. expresion: feliz
    5. celebracion (opcional)
    6. escena: EN_VIVO
    7. improvisar: comenta en una frase corta la canción [respaldo: @comentario_cancion]
    8. ceder

Pasos:

- `improvisar: comenta en corto la canción {titulo} [respaldo: @comentario_cancion]`
  describe QUÉ decir; las palabras las escribe el Cerebro en el momento, con
  la personalidad de la Biblia (ver nucleo/redacciones.py). `[incluir: {nombre}]`
  exige que diga esos nombres y `[largo: 80]` que no pase de esos caracteres.
  El respaldo es obligatorio: si el Cerebro no llega a tiempo, se dice esa
  frase y nunca hay silencio.
- `decir: @clave` toma una frase de frases.yaml; `decir: "texto {variable}"`
  usa el texto literal, siempre igual (para lo que tiene que ser exacto).
  `[voz: sonidera]` al final de `decir` o `improvisar` lo dice con esa
  emoción y su filtro de voz.
- `cantar` canta la canción de la tarea completa: mezcla al aire, voz guía solo
  para la boca, letra karaoke, expresiones por género y balanceo al ritmo (ver
  nucleo/canto.py). El Núcleo le pone su plan al encolar.
- `chat: "🎵 Sonando {titulo}"` (o `chat: @frase`) escribe eso en el chat del
  stream al llegar a ese paso; `enlace: instagram` pega un link de chat.yaml.
  La voz no espera a que salga: el mensaje queda en la bandeja del chat.
- `musica: pista.mp3` arranca la música de fondo en 0 % (o `al 50%`).
- `volumen: 70% en 1s` lleva la música a ese nivel en esa duración; el paso
  queda hecho cuando el volumen real leído coincide.
- `detener_musica` la apaga.
- `repetir: tramo en tramos` repite los pasos de la lista con guiones que va
  debajo (con sangría), una vez por cada elemento de `tramos`.
- `(opcional)` al final permite saltar el paso si no se logra.
- `ceder` marca hasta dónde la receta retiene la voz: al llegar ahí se dice
  primero lo urgente que esperaba (subs, bits, donaciones) y los pasos de
  después siguen como tarea aparte. En la canción va al terminar el canto.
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
    "decir", "improvisar", "esperar_fin_audio", "escena", "reproducir_medio", "expresion",
    "celebracion", "saludar_llegados", "pausa", "musica", "volumen", "detener_musica",
    "chat", "enlace", "cantar",
}
DIRECTIVAS = {"pendientes_cierre", "repetir", "ceder"}
CON_ARGUMENTO = {"decir", "improvisar", "chat", "enlace", "escena", "reproducir_medio", "expresion", "pausa", "musica", "volumen", "repetir"}

_ITEM = re.compile(r"^\s*(\d+)[.)]\s+(.*?)\s*$")
_SUBITEM = re.compile(r"^\s{2,}[-*]\s+(.*?)\s*$")
_OPCIONAL = re.compile(r"\s*\((opcional)\)\s*$", re.IGNORECASE)
_ETIQUETA = re.compile(r"\s*\[(voz|respaldo|incluir|largo):\s*([^\]]+?)\s*\]\s*$", re.IGNORECASE)
_EMOCION = re.compile(r"^[a-z0-9_]+$")
_DURACION = re.compile(r"^(\d+(?:\.\d+)?)\s*(ms|s)$")
_VOLUMEN = re.compile(r"^(\d{1,3})\s*%(?:\s+en\s+(\d+(?:\.\d+)?\s*(?:ms|s)))?$")
_MUSICA = re.compile(r"^(.+?)(?:\s+al\s+(\d{1,3})\s*%)?$")
_REPETIR = re.compile(r"^([a-z_][a-z0-9_]*)\s+en\s+([a-z_][a-z0-9_]*)$")


class RecetaInvalida(ValueError):
    pass


@dataclass(frozen=True)
class PasoReceta:
    """Un paso tal como está escrito en la receta, antes de resolver variables."""
    tipo: str
    argumento: str | None
    obligatorio: bool
    linea: int
    voz: str | None = None
    subpasos: tuple["PasoReceta", ...] = ()
    respaldo: str | None = None        # solo en «improvisar»
    incluir: str | None = None         # nombres que no pueden faltar, separados por comas
    largo: int | None = None           # caracteres máximos de lo improvisado («más corto»)


@dataclass(frozen=True)
class Receta:
    nombre: str
    titulo: str
    pasos: tuple[PasoReceta, ...]

    def todos_los_pasos(self):
        for p in self.pasos:
            yield p
            yield from p.subpasos


@dataclass
class PasoDef:
    """Un paso listo para la tabla `pasos`."""
    tipo: str
    texto: str | None = None
    parametros: dict = field(default_factory=dict)
    obligatorio: bool = True
    max_intentos: int = 3


def _ms(texto: str) -> int:
    m = _DURACION.match(texto.replace(" ", ""))
    assert m
    valor, unidad = float(m.group(1)), m.group(2)
    return int(valor * (1000 if unidad == "s" else 1))


def _cuerpo(cuerpo: str, linea: int, donde: str, dentro_de_repetir: bool = False) -> PasoReceta:
    obligatorio = True
    etiquetas: dict[str, str] = {}
    while True:  # «(opcional)» y las etiquetas [voz: …] [respaldo: …] [incluir: …] van al final, en cualquier orden
        mo = _OPCIONAL.search(cuerpo)
        if mo:
            obligatorio, cuerpo = False, cuerpo[: mo.start()].rstrip()
            continue
        me = _ETIQUETA.search(cuerpo)
        if me:
            nombre = me.group(1).lower()
            if nombre in etiquetas:
                raise RecetaInvalida(f"{donde}: [{nombre}: …] repetida")
            etiquetas[nombre], cuerpo = me.group(2).strip(), cuerpo[: me.start()].rstrip()
            continue
        break
    voz, respaldo, incluir = etiquetas.get("voz"), etiquetas.get("respaldo"), etiquetas.get("incluir")
    largo = None
    if "largo" in etiquetas:
        if not etiquetas["largo"].isdigit() or int(etiquetas["largo"]) < 20:
            raise RecetaInvalida(f"{donde}: [largo: …] va en caracteres, 20 o más (p. ej. [largo: 80])")
        largo = int(etiquetas["largo"])
    if voz:
        voz = voz.lower()
        if not _EMOCION.match(voz):
            raise RecetaInvalida(f"{donde}: la voz «{voz}» no es un nombre de emoción")
    if ":" in cuerpo:
        tipo, argumento = cuerpo.split(":", 1)
        tipo, argumento = tipo.strip().lower(), argumento.strip()
    else:
        tipo, argumento = cuerpo.strip().lower(), None
    if tipo not in TIPOS | DIRECTIVAS:
        raise RecetaInvalida(f"{donde}: tipo de paso desconocido «{tipo}»")
    if dentro_de_repetir and tipo in DIRECTIVAS:
        raise RecetaInvalida(f"{donde}: «{tipo}» no puede ir dentro de un «repetir»")
    if tipo in CON_ARGUMENTO and not argumento:
        raise RecetaInvalida(f"{donde}: «{tipo}» necesita un argumento")
    if voz and tipo not in ("decir", "improvisar"):
        raise RecetaInvalida(f"{donde}: [voz: …] solo aplica a «decir» e «improvisar»")
    if (respaldo or incluir or largo) and tipo != "improvisar":
        raise RecetaInvalida(f"{donde}: [respaldo: …], [incluir: …] y [largo: …] solo aplican a «improvisar»")
    if tipo == "improvisar" and not respaldo:
        raise RecetaInvalida(f"{donde}: «improvisar» necesita [respaldo: @clave]: si el Cerebro no llega a "
                             "tiempo, algo se tiene que decir")
    if tipo == "pausa" and not _DURACION.match((argumento or "").replace(" ", "")):
        raise RecetaInvalida(f"{donde}: la pausa se escribe como «2s» o «500ms»")
    if tipo == "volumen":
        m = _VOLUMEN.match(argumento or "")
        if not m or int(m.group(1)) > 100:
            raise RecetaInvalida(f"{donde}: el volumen se escribe como «70%» o «70% en 1s» (0 a 100)")
    if tipo == "musica":
        m = _MUSICA.match(argumento or "")
        if m and m.group(2) and int(m.group(2)) > 100:
            raise RecetaInvalida(f"{donde}: el volumen inicial va de 0% a 100%")
    if tipo == "repetir" and not _REPETIR.match(argumento or ""):
        raise RecetaInvalida(f"{donde}: «repetir» se escribe como «repetir: tramo en tramos»")
    return PasoReceta(tipo, argumento, obligatorio, linea, voz, respaldo=respaldo, incluir=incluir, largo=largo)


def parsear(texto: str, nombre: str) -> Receta:
    titulo = nombre
    pasos: list[PasoReceta] = []
    subpasos: dict[int, list[PasoReceta]] = {}
    esperado = 1
    for i, linea in enumerate(texto.splitlines(), start=1):
        if linea.startswith("# ") and titulo == nombre:
            titulo = linea[2:].strip()
            continue
        donde = f"{nombre}:{i}"
        sub = _SUBITEM.match(linea)
        if sub and pasos and pasos[-1].tipo == "repetir":
            subpasos[len(pasos) - 1].append(_cuerpo(sub.group(1), i, donde, dentro_de_repetir=True))
            continue
        m = _ITEM.match(linea)
        if not m:
            continue
        numero = int(m.group(1))
        if numero != esperado:
            raise RecetaInvalida(f"{donde}: se esperaba el paso {esperado} y dice {numero}")
        esperado += 1
        paso = _cuerpo(m.group(2), i, donde)
        pasos.append(paso)
        if paso.tipo == "repetir":
            subpasos[len(pasos) - 1] = []
    if sum(1 for p in pasos if p.tipo == "ceder") > 1:
        raise RecetaInvalida(f"{nombre}: una receta cede la voz una sola vez")
    for indice, lista in subpasos.items():
        if not lista:
            raise RecetaInvalida(f"{nombre}:{pasos[indice].linea}: «repetir» necesita pasos con guion debajo")
        p = pasos[indice]
        pasos[indice] = PasoReceta(p.tipo, p.argumento, p.obligatorio, p.linea, p.voz, tuple(lista),
                                   p.respaldo, p.incluir, p.largo)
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


def _un_paso(p: PasoReceta, *, frases, variables, semilla, escenas, donde, enlaces=None) -> PasoDef:
    if p.tipo == "chat":
        texto = texto_de_decir(p.argumento or "", frases, variables, f"{semilla}:{p.linea}", donde)
        return PasoDef("chat", texto=texto, obligatorio=p.obligatorio)
    if p.tipo == "enlace":
        clave = (p.argumento or "").strip()
        if enlaces is None or clave not in enlaces:
            raise RecetaInvalida(f"{donde}: el enlace «{clave}» no está en chat.yaml")
        return PasoDef("chat", texto=enlaces[clave], parametros={"enlace": clave}, obligatorio=p.obligatorio)
    if p.tipo == "improvisar":
        # Se guarda como «decir» con el respaldo escrito: la redacción del Cerebro lo reemplaza si llega a tiempo.
        respaldo = texto_de_decir(p.respaldo or "", frases, variables, f"{semilla}:{p.linea}", donde)
        parametros = {"improvisar": _rellenar(p.argumento or "", variables, donde),
                      "incluir": [_rellenar(x.strip(), variables, donde) for x in (p.incluir or "").split(",")
                                  if x.strip()]}
        if p.voz:
            parametros["emocion"] = p.voz
        if p.largo:
            parametros["largo_maximo"] = p.largo
        return PasoDef("decir", texto=respaldo, parametros=parametros, obligatorio=p.obligatorio)
    if p.tipo == "decir":
        texto = texto_de_decir(p.argumento or "", frases, variables, f"{semilla}:{p.linea}", donde)
        return PasoDef("decir", texto=texto, parametros={"emocion": p.voz} if p.voz else {}, obligatorio=p.obligatorio)
    if p.tipo == "escena":
        logica = p.argumento or ""
        if logica not in escenas:
            raise RecetaInvalida(f"{donde}: la escena «{logica}» no está en escenas.yaml")
        return PasoDef("escena", parametros={"logica": logica, "nombre": escenas[logica]}, obligatorio=p.obligatorio)
    if p.tipo == "cantar":
        # El plan de canto (mezcla, voz guía, letra, expresiones, balanceo) lo pone el Núcleo al encolar.
        return PasoDef("cantar", parametros={}, obligatorio=p.obligatorio)
    if p.tipo == "reproducir_medio":
        parametros = {"archivo": _rellenar(p.argumento or "", variables, donde)}
        if "duracion_ms" in variables:
            parametros["duracion_ms"] = variables["duracion_ms"]
        return PasoDef("reproducir_medio", parametros=parametros, obligatorio=p.obligatorio)
    if p.tipo == "expresion":
        return PasoDef("expresion", parametros={"nombre": p.argumento}, obligatorio=p.obligatorio)
    if p.tipo == "pausa":
        return PasoDef("pausa", parametros={"ms": _ms(p.argumento or "0s")}, obligatorio=p.obligatorio)
    if p.tipo == "musica":
        m = _MUSICA.match(p.argumento or "")
        return PasoDef("musica", parametros={"archivo": _rellenar(m.group(1), variables, donde),
                                             "nivel": int(m.group(2) or 0) / 100}, obligatorio=p.obligatorio)
    if p.tipo == "volumen":
        m = _VOLUMEN.match(p.argumento or "")
        return PasoDef("volumen", parametros={"nivel": int(m.group(1)) / 100,
                                              "ms": _ms(m.group(2)) if m.group(2) else 0}, obligatorio=p.obligatorio)
    return PasoDef(p.tipo, obligatorio=p.obligatorio)  # celebracion, saludar_llegados, esperar_fin_audio, detener_musica


def materializar(receta: Receta, *, frases: dict[str, list[str]], variables: dict, semilla: str,
                 escenas: dict[str, str], pendientes_cierre: list[str] | None = None,
                 enlaces: dict[str, str] | None = None) -> list[PasoDef]:
    """Resuelve la receta a pasos con texto ya escrito. Falla al encolar, nunca al aire."""
    salida: list[PasoDef] = []
    for p in receta.pasos:
        donde = f"{receta.nombre}:{p.linea}"
        if p.tipo == "pendientes_cierre":
            for texto in pendientes_cierre or []:
                salida.append(PasoDef("decir", texto=texto, obligatorio=False))
            continue
        if p.tipo == "ceder":
            salida.append(PasoDef("ceder"))  # marcador: encolar_receta parte la receta aquí
            continue
        if p.tipo == "repetir":
            variable, lista = _REPETIR.match(p.argumento or "").groups()
            elementos = variables.get(lista)
            if not isinstance(elementos, (list, tuple)):
                raise RecetaInvalida(f"{donde}: «{lista}» debe ser una lista para poder repetir")
            for i, elemento in enumerate(elementos):
                por_vuelta = {**variables, variable: elemento}
                for sp in p.subpasos:
                    salida.append(_un_paso(sp, frases=frases, variables=por_vuelta, semilla=f"{semilla}:{i}",
                                           escenas=escenas, donde=f"{receta.nombre}:{sp.linea}", enlaces=enlaces))
            continue
        salida.append(_un_paso(p, frases=frases, variables=variables, semilla=semilla, escenas=escenas, donde=donde,
                               enlaces=enlaces))
    return salida


def validar(receta: Receta, *, frases: dict[str, list[str]], escenas: dict[str, str],
            expresiones: list[str], enlaces: set[str] | None = None) -> list[str]:
    """Problemas que se pueden detectar sin encolar (para `vtshow validar`)."""
    problemas = []
    for p in receta.todos_los_pasos():
        donde = f"{receta.nombre}:{p.linea}"
        if p.tipo == "escena" and p.argumento not in escenas:
            problemas.append(f"{donde}: la escena «{p.argumento}» no está en escenas.yaml")
        if p.tipo == "expresion" and p.argumento not in expresiones:
            problemas.append(f"{donde}: la expresión «{p.argumento}» no está en avatar.yaml")
        if p.voz and p.voz not in expresiones:
            problemas.append(f"{donde}: la voz «{p.voz}» no es una emoción del personaje")
        if p.tipo == "enlace" and p.argumento not in (enlaces or set()):
            problemas.append(f"{donde}: el enlace «{p.argumento}» no está en chat.yaml")
        if p.tipo in ("decir", "chat") and p.argumento and p.argumento.startswith("@"):
            if not frases.get(p.argumento[1:]):
                problemas.append(f"{donde}: no hay frases para «{p.argumento[1:]}»")
        if p.tipo == "improvisar" and p.respaldo and p.respaldo.startswith("@"):
            if not frases.get(p.respaldo[1:]):
                problemas.append(f"{donde}: no hay frases de respaldo para «{p.respaldo[1:]}»")
    return problemas
