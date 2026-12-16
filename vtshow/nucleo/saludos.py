"""Saludos: a cada persona se le saluda una vez por sesión, por su nombre.

Cada llegada queda en la tabla `llegadas` (durable: un reinicio no repite ni
pierde saludos). Las llegadas se agrupan en un solo saludo pendiente de hasta
4 nombres: si alguien llega a media canción, su saludo espera detrás de la
canción y sale junto con los demás que llegaron, antes de la siguiente.

Las palabras del saludo las escribe el Cerebro en el momento (redacción con
la descripción de `biblia.yaml`, que exige decir cada nombre); la frase de
frases.yaml es el respaldo si no llega a tiempo. Con mucha gente
(ritmo concurrido) los saludos van directo con la frase, sin esperar.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..db import a_json, de_json
from ..recetas import elegir_frase
from ..reloj import MINUTO
from . import redacciones, ritmo

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

MAX_NOMBRES = 4
CADUCIDAD_SALUDO_MS = 15 * MINUTO
LARGO_MAXIMO_NOMBRE = 25


def _unir(nombres: list[str]) -> str:
    if len(nombres) == 1:
        return nombres[0]
    return ", ".join(nombres[:-1]) + " y " + nombres[-1]


def validos(p: "NucleoPersonaje", nombres: list[str]) -> list[str]:
    return [n for n in nombres if n and len(n) <= LARGO_MAXIMO_NOMBRE and p.filtro.permite(n)]


def _improvisar(p: "NucleoPersonaje") -> bool:
    return p.paquete.biblia.config.improvisar.saludos_en_concurrido or ritmo.medir(p).modo != "concurrido"


def componer(p: "NucleoPersonaje", nombres: list[str], semilla: int | str) -> str:
    """Escribe el saludo. Un nombre que el filtro no permite se omite: el saludo sale igual."""
    validos_ = validos(p, nombres)
    frases = p.paquete.frases
    if not validos_:
        return elegir_frase(frases, "saludo_generico", f"g{semilla}").format()
    if len(validos_) == 1:
        return elegir_frase(frases, "saludo_uno", f"u{semilla}").format(nombre=validos_[0])
    return elegir_frase(frases, "saludo_varios", f"v{semilla}").format(nombres=_unir(validos_))


def registrar_llegada(p: "NucleoPersonaje", sesion_id: int, persona_id: int, identidad_id: int) -> int | None:
    """Registra la llegada y la asigna a un saludo. None si ya había llegado en esta sesión."""
    persona = p.db.uno("SELECT nombre_publico, rol FROM personas WHERE id = ?", (persona_id,))
    if persona is None or persona["rol"] == "propia":
        return None
    ahora = p.reloj.ahora()
    with p.db.tx():
        cur = p.db.ejecutar(
            "INSERT INTO llegadas (sesion_id, persona_id, identidad_id, llego_en) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (sesion_id, persona_id) DO NOTHING", (sesion_id, persona_id, identidad_id, ahora))
        if cur.rowcount == 0:
            return None
        llegada_id = cur.lastrowid

        if p.comunidad.cumple_hoy(persona_id):
            nombre = persona["nombre_publico"]
            permitido = bool(validos(p, [nombre]))
            texto = elegir_frase(p.paquete.frases, "saludo_cumpleanos", f"c{sesion_id}:{persona_id}").format(
                nombre=nombre) if permitido else componer(p, [], llegada_id)
            tarea_id = redacciones.encolar_linea(
                p, tipo_redaccion="saludo_cumpleanos", variables={"nombre": nombre}, debe_incluir=[nombre],
                improvisar=permitido and _improvisar(p), texto=texto,
                payload={"personas": [persona_id], "cumpleanos": True, **p.voz_de("saludo")},
                tipo="saludo", prioridad=1, origen="sistema", clave=f"saludo-cumple-{sesion_id}-{persona_id}",
                sesion_id=sesion_id, caduca_en=ahora + CADUCIDAD_SALUDO_MS)
        else:
            tarea_id = _agrupar(p, sesion_id, persona_id, llegada_id, ahora)
        p.db.ejecutar("UPDATE llegadas SET saludo_tarea_id = ? WHERE id = ?", (tarea_id, llegada_id))
    p.fila.avisador.notificar()
    return llegada_id


def _agrupar(p: "NucleoPersonaje", sesion_id: int, persona_id: int, llegada_id: int, ahora: int) -> int:
    abierta = p.db.uno(
        "SELECT id, payload, clave_idempotencia FROM tareas WHERE sesion_id = ? AND tipo = 'saludo' "
        "AND estado = 'pendiente' AND json_extract(payload, '$.grupo') = 1 ORDER BY encolada_en DESC LIMIT 1",
        (sesion_id,))
    if abierta:
        payload = de_json(abierta["payload"], {})
        if len(payload.get("personas", [])) < MAX_NOMBRES:
            payload["personas"].append(persona_id)
            nombres = validos(p, _nombres(p, payload["personas"]))
            texto = componer(p, nombres, abierta["id"])
            # Cambió a quién se saluda: la redacción anterior ya no sirve y se pide otra con todos los nombres.
            payload.pop("redaccion", None)
            if nombres and _improvisar(p):
                clave = redacciones.rehacer(
                    p, abierta["id"], clave=f"{abierta['clave_idempotencia']}#r{len(payload['personas'])}",
                    tipo="saludo", variables={"nombres": _unir(nombres), "nombre": nombres[0]},
                    debe_incluir=nombres, respaldo=texto, emocion=payload.get("emocion"))
                if clave:
                    payload["redaccion"] = clave
            else:
                redacciones.obsoletar(p, abierta["id"])
            p.db.ejecutar("UPDATE tareas SET texto = ?, payload = ? WHERE id = ?",
                          (texto, a_json(payload), abierta["id"]))
            return abierta["id"]
    nombres = validos(p, _nombres(p, [persona_id]))
    texto = componer(p, nombres, llegada_id)
    return redacciones.encolar_linea(
        p, tipo_redaccion="saludo", variables={"nombres": _unir(nombres) if nombres else "", "nombre":
                                               nombres[0] if nombres else ""},
        debe_incluir=nombres, improvisar=bool(nombres) and _improvisar(p), texto=texto,
        payload={"grupo": 1, "personas": [persona_id], **p.voz_de("saludo")},
        tipo="saludo", prioridad=1, origen="sistema", clave=f"saludo-{sesion_id}-{llegada_id}", sesion_id=sesion_id,
        caduca_en=ahora + CADUCIDAD_SALUDO_MS)


def _nombres(p: "NucleoPersonaje", personas: list[int]) -> list[str]:
    nombres = []
    for pid in personas:
        fila = p.db.uno("SELECT nombre_publico FROM personas WHERE id = ?", (pid,))
        if fila:
            nombres.append(fila["nombre_publico"])
    return nombres
