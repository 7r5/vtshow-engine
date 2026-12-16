"""Pedidos de canción: del chat a la cocina y de la cocina a la fila, sin aprobaciones.

    alguien pide → acuse por su nombre → cocina (una a la vez, FIFO) →
    lista → tarea «Canción» con su receta → cantada.

Si la cocina no encuentra la canción, se le pide el link a esa persona por su
nombre y el pedido espera ese link (un solo link pendiente por persona).
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..errores import InvarianteRota, NoEncontrado
from ..recetas import elegir_frase
from ..reloj import MINUTO
from . import redacciones

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

_PEDIDO = re.compile(r"^\s*(?:!canci[oó]n|!song|c[aá]ntame|canta)\s+(.+?)\s*$", re.IGNORECASE)
_URL = re.compile(r"https?://\S+")
_DE = re.compile(r"^(.+?)\s+(?:de|by)\s+(.+)$", re.IGNORECASE)
_GUION = re.compile(r"^(.+?)\s+[-–]\s+(.+)$")

PRIORIDAD_COCINA_MANAGER = 1
PRIORIDAD_COCINA_CHAT = 5
CADUCIDAD_ACUSE_MS = 10 * MINUTO
PRIORIDAD_CANCION = {"ya": 2, "entre_bloques": 3, "al_cierre": 1}


def detectar(texto: str) -> str | None:
    m = _PEDIDO.match(texto or "")
    return m.group(1) if m else None


def partir(pedido: str) -> tuple[str, str | None]:
    """«Amor eterno de Rocío Dúrcal» → (título, artista). «Artista - Título» también."""
    limpio = _URL.sub("", pedido).strip()
    m = _DE.match(limpio)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = _GUION.match(limpio)
    if m:
        return m.group(2).strip(), m.group(1).strip()
    return limpio or "sin título", None


def _nombre(p: "NucleoPersonaje", persona_id: int | None) -> str:
    if persona_id is None:
        return "todos"
    fila = p.db.uno("SELECT nombre_publico FROM personas WHERE id = ?", (persona_id,))
    nombre = fila["nombre_publico"] if fila else ""
    return nombre if p.filtro.permite(nombre) else "el chat"


def _decir(p: "NucleoPersonaje", clave_frase: str, clave_tarea: str, interaccion_id: int | None, **variables) -> int | None:
    sesion = p.fila.sesion_con_voz()
    if sesion is None:
        return None
    texto = elegir_frase(p.paquete.frases, clave_frase, clave_tarea).format(**variables)
    nombre = variables.get("nombre")
    tarea_id = redacciones.encolar_linea(
        p, tipo_redaccion=clave_frase, variables=variables,
        debe_incluir=[nombre] if nombre and nombre not in ("todos", "el chat") else [], texto=texto,
        payload=p.voz_de("sistema"), tipo="linea", prioridad=2, origen="sistema", clave=clave_tarea,
        caduca_en=p.reloj.ahora() + CADUCIDAD_ACUSE_MS)
    if interaccion_id:
        p.db.ejecutar("UPDATE interacciones SET estado_atencion = 'leido', atendida_por_tarea = ? WHERE id = ?",
                      (tarea_id, interaccion_id))
    return tarea_id


def desde_chat(p: "NucleoPersonaje", *, persona_id: int, interaccion_id: int, texto: str) -> int | None:
    """Regresa el id del pedido si el mensaje era un pedido (o el link de uno pendiente)."""
    ahora = p.reloj.ahora()
    url = _URL.search(texto or "")
    espera = p.db.uno("SELECT id, cancion_id FROM pedidos_cancion WHERE persona_id = ? AND estado = 'espera_link'",
                      (persona_id,))
    if espera and url:
        with p.db.tx():
            p.db.ejecutar("UPDATE canciones SET fuente_url = ?, estado = 'en_cocina' WHERE id = ?",
                          (url.group(0), espera["cancion_id"]))
            p.db.ejecutar("UPDATE pedidos_cancion SET estado = 'en_produccion', actualizado_en = ? WHERE id = ?",
                          (ahora, espera["id"]))
        titulo = p.db.valor("SELECT titulo FROM canciones WHERE id = ?", (espera["cancion_id"],))
        _decir(p, "acuse_cancion", f"acuse-link-{espera['id']}", interaccion_id,
               nombre=_nombre(p, persona_id), titulo=titulo)
        p.cocina_encolar(espera["cancion_id"], PRIORIDAD_COCINA_CHAT)
        return espera["id"]

    pedido = detectar(texto)
    if pedido is None:
        return None
    titulo, artista = partir(pedido)
    with p.db.tx():
        cancion_id = p.db.ejecutar(
            "INSERT INTO canciones (titulo, artista, fuente_url, estado, creada_en) VALUES (?, ?, ?, 'en_cocina', ?)",
            (titulo, artista, url.group(0) if url else None, ahora)).lastrowid
        pedido_id = p.db.ejecutar(
            "INSERT INTO pedidos_cancion (persona_id, origen, texto_original, interaccion_id, cancion_id, estado, "
            " cuando, creado_en, actualizado_en) VALUES (?, 'chat', ?, ?, ?, 'en_produccion', 'entre_bloques', ?, ?)",
            (persona_id, texto, interaccion_id, cancion_id, ahora, ahora)).lastrowid
    _decir(p, "acuse_cancion", f"acuse-{pedido_id}", interaccion_id, nombre=_nombre(p, persona_id), titulo=titulo)
    p.cocina_encolar(cancion_id, PRIORIDAD_COCINA_CHAT)
    return pedido_id


def desde_manager(p: "NucleoPersonaje", *, titulo: str, artista: str | None, url: str | None, cuando: str,
                  comando_id: int | None) -> int:
    if cuando not in PRIORIDAD_CANCION:
        raise InvarianteRota("cuando_invalido", "cuando debe ser ya, entre_bloques o al_cierre")
    ahora = p.reloj.ahora()
    with p.db.tx():
        cancion_id = p.db.ejecutar(
            "INSERT INTO canciones (titulo, artista, fuente_url, estado, creada_en) VALUES (?, ?, ?, 'en_cocina', ?)",
            (titulo, artista, url, ahora)).lastrowid
        pedido_id = p.db.ejecutar(
            "INSERT INTO pedidos_cancion (origen, texto_original, comando_id, cancion_id, estado, cuando, creado_en, "
            " actualizado_en) VALUES ('manager', ?, ?, ?, 'en_produccion', ?, ?, ?)",
            (f"{titulo} — {artista or ''}".strip(" —"), comando_id, cancion_id, cuando, ahora, ahora)).lastrowid
    p.cocina_encolar(cancion_id, PRIORIDAD_COCINA_MANAGER)
    return pedido_id


def cancion_lista(p: "NucleoPersonaje", cancion_id: int, *, archivo_ref: str, sha256: str, duracion_ms: int,
                  bpm: float | None = None, desfase_ms: int | None = None) -> int | None:
    ahora = p.reloj.ahora()
    with p.db.tx():
        c = p.db.uno("SELECT estado FROM canciones WHERE id = ?", (cancion_id,))
        if c is None:
            raise NoEncontrado("cancion", f"no existe la canción {cancion_id}")
        if c["estado"] != "lista":
            p.db.ejecutar(
                "UPDATE canciones SET estado = 'lista', archivo_ref = ?, sha256 = ?, duracion_ms = ?, bpm = ?, "
                "desfase_ms = ?, lista_en = ? WHERE id = ?",
                (archivo_ref, sha256, duracion_ms, bpm, desfase_ms, ahora, cancion_id))
            p.db.ejecutar("UPDATE pedidos_cancion SET estado = 'lista', actualizado_en = ? "
                          "WHERE cancion_id = ? AND estado = 'en_produccion'", (ahora, cancion_id))
    pedido = p.db.uno("SELECT * FROM pedidos_cancion WHERE cancion_id = ? AND estado = 'lista' "
                      "ORDER BY creado_en LIMIT 1", (cancion_id,))
    if pedido and pedido["cuando"] != "al_cierre":
        return encolar_cancion(p, dict(pedido))
    return None


def cancion_no_encontrada(p: "NucleoPersonaje", cancion_id: int) -> None:
    ahora = p.reloj.ahora()
    pedido = p.db.uno("SELECT id, persona_id FROM pedidos_cancion WHERE cancion_id = ? AND estado = 'en_produccion'",
                      (cancion_id,))
    with p.db.tx():
        p.db.ejecutar("UPDATE canciones SET estado = 'espera_link' WHERE id = ?", (cancion_id,))
        if pedido is None:
            return
        if pedido["persona_id"] is None:
            p.db.ejecutar("UPDATE pedidos_cancion SET estado = 'descartada', actualizado_en = ? WHERE id = ?",
                          (ahora, pedido["id"]))
            p.salud.alarma("cocina", "aviso", f"no encontré la canción del pedido {pedido['id']}; mándame el link")
            return
        p.db.ejecutar("UPDATE pedidos_cancion SET estado = 'descartada', actualizado_en = ? "
                      "WHERE persona_id = ? AND estado = 'espera_link'", (ahora, pedido["persona_id"]))
        p.db.ejecutar("UPDATE pedidos_cancion SET estado = 'espera_link', actualizado_en = ? WHERE id = ?",
                      (ahora, pedido["id"]))
    if pedido["persona_id"] is not None:
        _decir(p, "pedir_link", f"pedir-link-{pedido['id']}-{ahora}", None, nombre=_nombre(p, pedido["persona_id"]))


def encolar_cancion(p: "NucleoPersonaje", pedido: dict) -> int | None:
    sesion = p.fila.sesion_con_voz()
    if sesion is None:
        return None  # se encola al abrir la siguiente sesión
    c = p.db.uno("SELECT * FROM canciones WHERE id = ?", (pedido["cancion_id"],))
    variables = {
        "titulo": c["titulo"], "artista": c["artista"] or "", "nombre": _nombre(p, pedido["persona_id"]),
        "archivo": c["archivo_ref"], "duracion_ms": c["duracion_ms"],
    }
    return p.encolar_receta("cancion", tipo="cancion", prioridad=PRIORIDAD_CANCION[pedido["cuando"]],
                            clave=f"cancion-{sesion['id']}-{c['id']}", variables=variables, cancion_id=c["id"],
                            payload={"pedido_id": pedido["id"]})


def encolar_listas(p: "NucleoPersonaje", *, al_cierre: bool = False) -> list[int]:
    filtro = "cuando = 'al_cierre'" if al_cierre else "cuando <> 'al_cierre'"
    tareas = []
    for pedido in p.db.todos(f"SELECT * FROM pedidos_cancion WHERE estado = 'lista' AND {filtro} ORDER BY creado_en"):
        tid = encolar_cancion(p, dict(pedido))
        if tid:
            tareas.append(tid)
    return tareas
