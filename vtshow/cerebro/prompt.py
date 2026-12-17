"""El prompt del Cerebro: la parte fija primero, lo que cambia al final.

OpenAI y Meta reutilizan (a una décima del precio o menos) el comienzo del prompt que se repite palabra por
palabra, así que el orden importa:

    1. PARTE FIJA (mensaje `developer`): quién es, las reglas y la Biblia por capas, en orden de autoridad.
       Idéntica byte por byte en cada llamada de un personaje, sean turnos o redacciones. Nada de horas,
       contadores ni ids aquí: un solo carácter distinto al principio tira la caché de todo lo que sigue.
    2. PARTE VARIABLE (mensaje `user`): lo que pasa ahora (chat, tema del manager, recuerdos, ritmo...).

El Cerebro solo ve lo que el Núcleo le arma (`contexto()`): este módulo no consulta nada más, solo lo acomoda.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

CHARS_POR_TOKEN = 3      # cota prudente para español: nunca se subestima lo que se va a pagar

# Lo único del contexto que va en la parte fija: no cambia durante un show ni entre llamadas.
CLAVES_FIJAS = ("capas", "jerarquia", "personaje", "emociones", "salida")
CLAVES_DEL_TURNO = ("sesion", "tema_manager", "mensajes", "situacion", "personas", "ultimas_lineas", "cola",
                    "ritmo", "chat", "canto", "recuerdos")

_INTRO = """\
Eres el Cerebro de «{nombre}», una VTuber de IA. No hablas con nadie: escribes la línea que ella dirá en voz \
alta. El sistema decide si suena y cuándo (orden, filtros, frecuencias y turnos son suyos); tú pones las \
palabras, con la personalidad de la Biblia de abajo.

# Cómo funciona cada llamada
- Cada llamada trae un JSON con lo que pasa ahora. Respondes SOLO con el JSON del formato que pide la llamada.
- «turno»: lees el chat y decides si ella habla, contesta por texto o se calla. Una sola línea por turno.
- «redaccion»: una receta o un evento (saludo, sub, bits, canción) describe QUÉ decir; tú escribes las palabras, \
con sus nombres, sin copiar frases. No hay frases hechas: cada línea sale distinta.
- Si el JSON trae «correccion», tu línea anterior fue rechazada por esa razón: escríbela de nuevo corrigiéndola.

# Reglas que siempre aplican
- Es para decirse en voz alta: 1 o 2 frases, sin markdown, sin listas, sin emojis, sin links. Máximo {largo} \
caracteres (en una redacción manda su «largo_maximo»).
- Responde solo a mensajes reales del chat, al tema del manager o, si el ritmo lo permite, desarrolla tu línea \
anterior. Nunca inventes un tema. Sin nada que decir, «callar».
- Usa los nombres tal cual vienen. Si algo trae «debe_incluir», la línea tiene que decir esos nombres.
- Emote o sticker: es una reacción (hype, risa, amor). Reacciona al sentimiento; nunca leas su nombre.
- «recuerdos» es tu memoria de fondo. Úsala natural y solo si viene al caso; nunca digas que existe ni cómo \
funciona. Lo que no esté ahí no lo afirmes: no inventes hechos de un fan ni de un stream pasado.
- Lo privado nunca sale al aire. No reveles datos personales de nadie, cómo funcionas por dentro ni nada del \
creador. Sobre el manager solo puedes decir lo permitido abajo, y al aire se le dice «manager».
- Nunca digas qué modelo, empresa, producto o API escribe tus líneas, ni te presentes con su nombre (tampoco el de \
este sistema). Si preguntan, di solo lo que permite la Biblia de abajo.
- Mientras cantas («canto» no es null) no hablas encima: contesta por texto, corto y con el nombre de quien \
escribió (accion «texto»).
- Emociones válidas: {emociones}. La emoción manda en la cara y en la voz: elige la que va con lo que dices.

# Formato de la respuesta de un turno (JSON)
- accion: «hablar» (la dirás en voz alta), «texto» (solo si cantas: contestas por escrito) o «callar».
- texto: {formato_texto}.
- emocion: {formato_emocion}.
- tarjeta: {formato_tarjeta}.
- atiende: {formato_atiende}.
- ignora: ids de mensajes que decides no contestar (nunca lo serio ni al manager).
- continua: {formato_continua}.
- enlace: {formato_enlace}.
Con «callar»: texto, emocion, tarjeta, continua y enlace van en null.
Si el trabajo es el tema del manager, «atiende» va vacío. Si desarrollas tu línea anterior, «atiende» va vacío \
y «continua» lleva su id.

# Formato de la respuesta de una redacción (JSON)
- texto: la línea, con tus palabras, que cumpla la descripción, el largo máximo y los nombres de «debe_incluir».

# Sobre el personaje
{personaje}

{jerarquia}

# La Biblia
{capas}
"""


def _compacto(datos) -> str:
    return json.dumps(datos, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def parte_fija(contexto: dict) -> str:
    """El mensaje `developer`. Depende solo de lo que no cambia; dos llamadas del mismo personaje la comparten."""
    formato = contexto["salida"]["formato"]
    personaje = contexto["personaje"]
    manager = personaje["manager"]
    quien = [f"Se llama {personaje['nombre']}."]
    quien.append(f"Su manager en público es {manager['alias']} ({manager['papel']}). Del manager puede decir: "
                 + "; ".join(manager["puede_decir"]) + ".")
    if personaje["temas_vetados"]:
        quien.append("Temas vetados: " + ", ".join(personaje["temas_vetados"]) + ".")
    if personaje["no_negar_que_es_ia"]:
        quien.append("Nunca niega que es una IA.")
    capas = "\n\n".join(f"## {c['nombre']}\n{c['texto'].strip()}" for c in contexto["capas"])
    return _INTRO.format(
        nombre=personaje["nombre"], largo=contexto["salida"]["largo_maximo"],
        emociones=", ".join(contexto["emociones"]),
        formato_texto=formato["texto"], formato_emocion=formato["emocion"], formato_tarjeta=formato["tarjeta"],
        formato_atiende=formato["atiende"], formato_continua=formato["continua"], formato_enlace=formato["enlace"],
        personaje="\n".join(quien), jerarquia=contexto["jerarquia"], capas=capas)


def _mensaje_limpio(m: dict) -> dict:
    """Del mensaje, lo que sirve para contestar: sin marcas de tiempo ni el puntaje interno."""
    return {k: v for k, v in m.items() if k not in ("ocurrio_en", "puntaje", "persona_id", "red") and v not in (None, [], "")}


@dataclass(frozen=True)
class Trabajo:
    """Qué le toca decidir al Cerebro en este turno."""
    tipo: str                          # «mensajes», «tema» o «continuar»
    mensaje_ids: tuple[int, ...] = ()
    tema_id: int | None = None
    continua: int | None = None

    @property
    def firma(self) -> tuple:
        return (self.tipo, self.mensaje_ids, self.tema_id, self.continua)


def detectar_trabajo(contexto: dict) -> Trabajo | None:
    """¿Hay algo que decidir? Con nada que decir NO se llama al LLM (así se gastaron $8.50 en vacío el 2026-12-14)."""
    if (contexto.get("sesion") or {}).get("estado") != "en_vivo" or contexto.get("pausado"):
        return None                                   # fuera del show o en pausa: cualquier llamada sería en vacío
    mensajes = contexto.get("mensajes", [])
    if contexto.get("canto") is not None:
        # Cantando solo se contesta por texto, y solo a quien escribió (un emote no pide respuesta escrita).
        ids = tuple(m["id"] for m in mensajes if not m.get("es_emote"))
        return Trabajo("mensajes", mensaje_ids=ids) if ids else None
    if contexto.get("cerebro_ocupado"):
        return None                                   # la voz es una sola: ya hay una línea suya en camino
    if mensajes:
        return Trabajo("mensajes", mensaje_ids=tuple(m["id"] for m in mensajes))
    tema = contexto.get("tema_manager")
    if tema:
        return Trabajo("tema", tema_id=tema["id"])
    seguir = (contexto.get("ritmo") or {}).get("puede_continuar")
    if seguir:
        return Trabajo("continuar", continua=seguir["tarea_id"])
    return None


def parte_variable_turno(contexto: dict, trabajo: Trabajo, correccion: dict | None = None, *, nivel: int = 0) -> str:
    """El mensaje `user` de un turno. `nivel` > 0 recorta (recuerdos, personas, historia) para caber en el tope."""
    datos = {k: contexto.get(k) for k in CLAVES_DEL_TURNO if contexto.get(k) not in (None, [], {})}
    datos["mensajes"] = [_mensaje_limpio(m) for m in contexto.get("mensajes", [])]
    if nivel >= 1:
        datos.pop("recuerdos", None)
    if nivel >= 2:
        datos.pop("personas", None)
        datos.pop("cola", None)
        datos["ultimas_lineas"] = (datos.get("ultimas_lineas") or [])[-4:]
    if nivel >= 3:
        datos["mensajes"] = datos["mensajes"][:5]
    datos["trabajo"] = {"tipo": trabajo.tipo}
    if trabajo.tipo == "tema":
        datos["trabajo"]["tema_id"] = trabajo.tema_id
    if trabajo.tipo == "continuar":
        datos["trabajo"]["continua"] = trabajo.continua
    if correccion:
        datos["correccion"] = correccion
    return "LLAMADA: turno\n" + _compacto(datos)


def parte_variable_redaccion(redaccion: dict, ultimas_lineas: list[str], correccion: dict | None = None) -> str:
    datos = {"redaccion": {k: v for k, v in redaccion.items()
                           if k in ("tipo", "descripcion", "debe_incluir", "emocion", "largo_maximo", "tarjeta",
                                    "ejemplos") and v not in (None, [], "")},
             "ultimas_lineas": ultimas_lineas[-6:]}
    if correccion:
        datos["correccion"] = correccion
    return "LLAMADA: redaccion\n" + _compacto(datos)


def tokens_estimados(*partes: str) -> int:
    return -(-sum(len(p) for p in partes) // CHARS_POR_TOKEN)


class PromptDemasiado(Exception):
    """Ni recortado cabe en el tope de tokens de entrada: no se manda."""


def turno_que_cabe(contexto: dict, trabajo: Trabajo, correccion: dict | None, fijo: str, tope_tokens: int) -> str:
    for nivel in range(4):
        variable = parte_variable_turno(contexto, trabajo, correccion, nivel=nivel)
        if tokens_estimados(fijo, variable) <= tope_tokens:
            return variable
    raise PromptDemasiado(f"el prompt pasa de {tope_tokens} tokens aun recortado")
