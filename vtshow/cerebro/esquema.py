"""Los formatos de salida estructurada del LLM (JSON estricto).

Solo se usan las palabras de JSON Schema que OpenAI y Meta documentan para `strict: true`: objetos con todos sus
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


# Lo que Meta agrega a lo anterior para `strict: true` (dev.meta.ai, «structured output», 2026-12-16).
_META_NO_EN_LA_RAIZ = ("anyOf", "oneOf", "allOf", "enum", "not")
_META_NUNCA = ("allOf", "oneOf")
_META_PROFUNDIDAD, _META_ENUM, _META_CARACTERES = 10, 1000, 120_000


def estricto_valido_meta(esquema: dict) -> list[str]:
    """Lo que el modo estricto de Meta exige además de `estricto_valido`: la raíz es un objeto simple (sin anyOf,
    enum...), nunca allOf/oneOf, a lo más 10 niveles, 1 000 valores por enum y 120 000 caracteres."""
    import json
    problemas = list(estricto_valido(esquema))
    if esquema.get("type") != "object":
        problemas.append("$: la raíz debe ser un objeto")
    for palabra in _META_NO_EN_LA_RAIZ:
        if palabra in esquema:
            problemas.append(f"$: «{palabra}» no puede estar en la raíz")
    if len(json.dumps(esquema)) > _META_CARACTERES:
        problemas.append("el esquema pasa de 120 000 caracteres")

    def revisar(nodo, nivel, ruta):
        if isinstance(nodo, dict):
            if nivel > _META_PROFUNDIDAD:
                problemas.append(f"{ruta}: más de {_META_PROFUNDIDAD} niveles")
                return
            for palabra in _META_NUNCA:
                if palabra in nodo:
                    problemas.append(f"{ruta}: «{palabra}» no se admite")
            if isinstance(nodo.get("enum"), list) and len(nodo["enum"]) > _META_ENUM:
                problemas.append(f"{ruta}: un enum de más de {_META_ENUM} valores")
            for clave, hijo in nodo.items():
                revisar(hijo, nivel + (1 if clave in ("properties", "items") else 0), f"{ruta}.{clave}")
        elif isinstance(nodo, list):
            for i, hijo in enumerate(nodo):
                revisar(hijo, nivel, f"{ruta}[{i}]")

    revisar(esquema, 1, "$")
    return problemas


def anulables_con_anyof(nodo):
    """Copia del esquema donde «tipo o null» (`{"type": ["string", "null"], "enum": [..., null]}`) se escribe con
    `anyOf` (`{"anyOf": [{"type": "string", "enum": [...]}, {"type": "null"}]}`). Meta documenta que `anyOf` se admite
    bajo la raíz; la unión de tipos con null no la menciona. Dicen lo mismo, así que no cambia lo que acepta el modelo."""
    if isinstance(nodo, list):
        return [anulables_con_anyof(h) for h in nodo]
    if not isinstance(nodo, dict):
        return nodo
    copia = {k: (v if k == "enum" and isinstance(v, list) else anulables_con_anyof(v)) for k, v in nodo.items()}
    tipos = copia.get("type")
    if not (isinstance(tipos, list) and "null" in tipos):
        return copia
    rama = {k: v for k, v in copia.items() if k != "type"}
    otros = [t for t in tipos if t != "null"]
    rama["type"] = otros[0] if len(otros) == 1 else otros
    if isinstance(rama.get("enum"), list):
        rama["enum"] = [v for v in rama["enum"] if v is not None]
    return {"anyOf": [rama, {"type": "null"}]}
