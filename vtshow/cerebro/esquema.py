"""Los formatos de salida estructurada del LLM (JSON estricto).

Solo se usan las palabras de JSON Schema que OpenAI documenta para `strict: true`: objetos con todos sus
campos requeridos y `additionalProperties: false`, nulos con la unión de tipos y `enum`. Todo lo demás (largos,
frecuencias, parecidos) lo revisa el Núcleo en código: un esquema no es una regla del show.
"""
from __future__ import annotations

ACCIONES = ("hablar", "texto", "callar")
NOMBRE_TURNO = "turno_del_cerebro"
NOMBRE_REDACCION = "redaccion_del_cerebro"


def esquema_turno(emociones: list[str], enlaces: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["accion", "texto", "emocion", "tarjeta", "atiende", "ignora", "continua", "enlace"],
        "properties": {
            "accion": {"type": "string", "enum": list(ACCIONES)},
            "texto": {"type": ["string", "null"]},
            "emocion": {"type": ["string", "null"], "enum": [*emociones, None]},
            "tarjeta": {"type": ["string", "null"]},
            "atiende": {"type": "array", "items": {"type": "integer"}},
            "ignora": {"type": "array", "items": {"type": "integer"}},
            "continua": {"type": ["integer", "null"]},
            "enlace": {"type": ["string", "null"], "enum": [*enlaces, None]},
        },
    }


def esquema_redaccion() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["texto"],
        "properties": {"texto": {"type": "string"}},
    }


def estricto_valido(esquema: dict) -> list[str]:
    """Lo que el modo estricto exige y se puede revisar sin llamar a nadie. Lista vacía = bien."""
    problemas: list[str] = []

    def revisar(nodo, ruta):
        if not isinstance(nodo, dict):
            return
        if nodo.get("type") == "object" or "properties" in nodo:
            props = nodo.get("properties", {})
            if nodo.get("additionalProperties") is not False:
                problemas.append(f"{ruta}: falta additionalProperties: false")
            if sorted(nodo.get("required", [])) != sorted(props):
                problemas.append(f"{ruta}: todos los campos deben ir en required")
            for nombre, hijo in props.items():
                revisar(hijo, f"{ruta}.{nombre}")
        if "items" in nodo:
            revisar(nodo["items"], f"{ruta}[]")
        if "enum" in nodo and isinstance(nodo.get("type"), list) and "null" in nodo["type"] and None not in nodo["enum"]:
            problemas.append(f"{ruta}: un enum que acepta null debe incluir null")

    revisar(esquema, "$")
    return problemas
