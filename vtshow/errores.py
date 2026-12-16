"""Errores de dominio y traducción de las invariantes de SQLite.

Cuando la base rechaza una escritura, la API responde 409 con el nombre de
la regla rota (por ejemplo `una_cocina_viva`), nunca un 500.
"""
from __future__ import annotations

import re
import sqlite3


class ErrorVtshow(Exception):
    estado_http = 400

    def __init__(self, codigo: str, detalle: str = ""):
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)
        self.codigo = codigo
        self.detalle = detalle


class InvarianteRota(ErrorVtshow):
    """La base o una regla del dominio se negó (HTTP 409)."""
    estado_http = 409


class NoEncontrado(ErrorVtshow):
    estado_http = 404


class Rechazado(ErrorVtshow):
    """La petición es válida pero no se ejecuta: filtro, repetida, sin fuente... (HTTP 422)."""
    estado_http = 422


class SinPermiso(ErrorVtshow):
    estado_http = 403


class NoAutenticado(ErrorVtshow):
    estado_http = 401


class VozNoDisponible(ErrorVtshow):
    """La voz no pudo decir la línea: el proveedor cayó, rechazó la key o devolvió un audio cortado (HTTP 502).

    Nunca se rellena con otra voz ni con un audio a medias: la línea falla y el Conductor lo reporta.
    """
    estado_http = 502


# Orden importa: lo más específico primero.
_MAPA: list[tuple[str, str]] = [
    ("uq_una_cocina_viva", "una_cocina_viva"),
    ("uq_un_trabajo_por_cancion", "cancion_ya_en_cocina"),
    ("uq_un_turno_activo", "un_turno_activo"),
    ("uq_sesion_activa", "una_sesion_activa"),
    ("uq_una_tarea_en_curso", "una_tarea_en_curso"),
    ("uq_un_paso_en_curso", "un_paso_en_curso"),
    ("uq_un_link_pendiente_por_persona", "un_link_pendiente"),
    ("uq_alarmas_clave", "alarma_duplicada"),
    ("llegadas.sesion_id, llegadas.persona_id", "ya_llego"),
    ("tareas.clave_idempotencia", "tarea_duplicada"),
    ("comandos.clave_idempotencia", "comando_duplicado"),
    ("interacciones.red, interacciones.mensaje_id", "interaccion_duplicada"),
    ("identidades.red, identidades.id_plataforma", "identidad_duplicada"),
    ("turnos: se traslapa", "turno_traslapado"),
    ("no hay autorizacion", "turno_sin_autorizacion"),
    ("receta: los pasos se ejecutan en orden", "pasos_en_orden"),
    ("receta: no se puede cerrar", "tarea_con_pasos_pendientes"),
    ("privacidad:", "fuente_privada"),
    ("cumpleanos es inmutable", "cumpleanos_inmutable"),
    ("redaccion cerrada", "redaccion_cerrada"),
    ("uq_un_envio_por_red", "un_envio_por_red"),
    ("UNIQUE constraint failed: mensajes_chat.red", "un_envio_por_red"),
    ("mensajes_chat.clave_idempotencia", "chat_duplicado"),
    ("chat: solo se escribe", "chat_solo_al_aire"),
    ("letra: las l", "letra_en_orden"),
    ("redacciones.clave", "redaccion_duplicada"),
    ("FOREIGN KEY constraint failed", "referencia_invalida"),
]

_CHECK_NOMBRADO = re.compile(r"CHECK constraint failed: ([a-z_0-9]+)\s*$")


def codigo_de(error: sqlite3.IntegrityError) -> str:
    mensaje = str(error)
    for pista, codigo in _MAPA:
        if pista in mensaje:
            return codigo
    m = _CHECK_NOMBRADO.search(mensaje)
    if m:
        return m.group(1)
    return "invariante"


def traducir(error: sqlite3.IntegrityError) -> InvarianteRota:
    return InvarianteRota(codigo_de(error), str(error))
