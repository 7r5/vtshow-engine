"""Redacciones: lo que el Cerebro escribe en el momento, nunca frases exactas.

Una receta dice QUÉ decir, no las palabras:

    improvisar: comenta en una frase corta la canción {titulo} que acabas de cantar [respaldo: @comentario_cancion]

y las saludos o alertas que no son receta toman su descripción de
`biblia.yaml` (`improvisar.descripciones`). Al encolar la tarea se crea la
redacción pendiente; el Cerebro la ve en su contexto (y en GET /redacciones),
escribe la línea con la personalidad de la Biblia y la entrega. El Núcleo la
revisa igual que cualquier línea (filtro, formato, largo, que no se repita) y
además que traiga los nombres que no pueden faltar («Gracias por la sub,
Pedrito» sin «Pedrito» no sirve).

La línea se usa en el instante en que la voz llega a ese paso. Si para
entonces no llegó, suena el respaldo (una frase de frases.yaml) y la redacción
queda «tarde»: nunca hay silencio por el LLM. Cuando la voz está libre y la
redacción es lo primero que se va a decir, la fila la espera unos segundos
(`improvisar.gracia_s`) antes de rendirse al respaldo.
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from ..db import a_json, de_json
from ..errores import Rechazado
from ..personajes.biblia import normalizar
from ..reloj import SEGUNDO

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

ESTADOS_VIVOS = ("pendiente", "tomada", "sonando")
ESTADOS_FINALES = ("hecha", "fallida", "caducada", "cancelada", "interrumpida")


def gracia_ms(p: "NucleoPersonaje") -> int:
    return int(p.paquete.biblia.config.improvisar.gracia_s * SEGUNDO)


def crear(p: "NucleoPersonaje", *, clave: str, tarea_id: int, tipo: str, descripcion: str, respaldo: str,
          debe_incluir: list[str] | None = None, emocion: str | None = None, espera_ms: int | None = None,
          largo_maximo: int | None = None) -> int:
    """Pide una línea al Cerebro. Idempotente por clave."""
    ahora = p.reloj.ahora()
    espera = gracia_ms(p) if espera_ms is None else espera_ms
    p.db.ejecutar(
        "INSERT INTO redacciones (clave, tarea_id, tipo, descripcion, debe_incluir, emocion, largo_maximo, respaldo, "
        " creada_en, espera_hasta) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (clave) DO NOTHING",
        (clave, tarea_id, tipo, descripcion, a_json([n for n in (debe_incluir or []) if n]), emocion, largo_maximo,
         respaldo, ahora, ahora + espera))
    p.fila.avisador.notificar()
    return p.db.valor("SELECT id FROM redacciones WHERE clave = ?", (clave,))


def descripcion_para(p: "NucleoPersonaje", tipo: str, variables: dict) -> str | None:
    """La descripción configurada para un tipo que no es receta (saludo, bits, follow…), o None."""
    plantilla = p.paquete.biblia.config.improvisar.descripciones.get(tipo)
    if not plantilla:
        return None
    try:
        return plantilla.format(**variables)
    except (KeyError, IndexError):
        return None


def encolar_linea(p: "NucleoPersonaje", *, tipo_redaccion: str, variables: dict, debe_incluir: list[str],
                  texto: str, payload: dict | None = None, improvisar: bool = True, **encolar) -> int:
    """Encola una línea simple con `texto` como respaldo y, si hay descripción, pide al Cerebro la suya."""
    descripcion = descripcion_para(p, tipo_redaccion, variables) if improvisar else None
    clave_r = f"{encolar['clave']}#r"
    with p.db.tx():
        payload = {**(payload or {})}
        if descripcion:
            payload["redaccion"] = clave_r
        tarea_id = p.fila.encolar(texto=texto, payload=payload, **encolar)
        if descripcion:
            crear(p, clave=clave_r, tarea_id=tarea_id, tipo=tipo_redaccion, descripcion=descripcion,
                  respaldo=texto, debe_incluir=debe_incluir, emocion=payload.get("emocion"))
    return tarea_id


def obsoletar(p: "NucleoPersonaje", tarea_id: int) -> None:
    p.db.ejecutar("UPDATE redacciones SET estado = 'obsoleta', resuelta_en = ? WHERE tarea_id = ? "
                  "AND estado IN ('pendiente','lista')", (p.reloj.ahora(), tarea_id))


def rehacer(p: "NucleoPersonaje", tarea_id: int, *, clave: str, tipo: str, variables: dict, debe_incluir: list[str],
            respaldo: str, emocion: str | None) -> str | None:
    """Cuando cambia lo que hay que decir (un saludo que suma nombres): la anterior queda obsoleta."""
    obsoletar(p, tarea_id)
    descripcion = descripcion_para(p, tipo, variables)
    if not descripcion:
        return None
    crear(p, clave=clave, tarea_id=tarea_id, tipo=tipo, descripcion=descripcion, respaldo=respaldo,
          debe_incluir=debe_incluir, emocion=emocion)
    return clave


# ── lo que ve el Cerebro ──────────────────────────────────────────

def pendientes(p: "NucleoPersonaje") -> list[dict]:
    """Redacciones por escribir, de tareas vivas, en el orden en que la voz las va a necesitar."""
    s = p.fila.sesion_activa()
    if s is None:
        return []
    ahora = p.reloj.ahora()
    biblia = p.paquete.biblia
    salida = []
    for r in p.db.todos(
            "SELECT r.* FROM redacciones r JOIN tareas t ON t.id = r.tarea_id "
            "WHERE r.estado = 'pendiente' AND t.sesion_id = ? AND t.estado IN ('pendiente','tomada','sonando') "
            "ORDER BY t.prioridad, t.encolada_en, r.espera_hasta, r.id", (s["id"],)):
        situacion = biblia.situacion(r["descripcion"], tipo=r["tipo"], evento=r["tipo"])
        salida.append({
            "id": r["id"], "tipo": r["tipo"], "descripcion": r["descripcion"],
            "debe_incluir": de_json(r["debe_incluir"], []), "emocion": r["emocion"],
            "largo_maximo": r["largo_maximo"] or biblia.config.salida.largo_maximo,
            "urgente_en_ms": max(r["espera_hasta"] - ahora, 0), "intentos": r["intentos"],
            "ultimo_rechazo": r["motivo"], "tarjeta": situacion["tarjeta"], "ejemplos": situacion["ejemplos"],
        })
    return salida


def esperar(p: "NucleoPersonaje", espera_ms: int) -> list[dict]:
    """Long-poll para el Cerebro: regresa en cuanto haya algo que escribir (reloj real)."""
    limite = time.monotonic() + max(espera_ms, 0) / 1000
    while True:
        version = p.fila.avisador.version
        lista = pendientes(p)
        restante = limite - time.monotonic()
        if lista or restante <= 0:
            return lista
        p.fila.avisador.esperar(version, min(restante, 1.0))


# ── entregar ──────────────────────────────────────────────────────

def cumplir(p: "NucleoPersonaje", redaccion_id: int, *, texto: str, intento: int = 1) -> dict:
    from . import cerebro
    r = p.db.uno("SELECT r.*, t.sesion_id, t.estado AS estado_tarea FROM redacciones r "
                 "JOIN tareas t ON t.id = r.tarea_id WHERE r.id = ?", (redaccion_id,))
    if r is None:
        raise Rechazado("redaccion_inexistente", f"no existe la redacción {redaccion_id}")
    if r["estado"] != "pendiente" or r["estado_tarea"] in ESTADOS_FINALES:
        estado = r["estado"] if r["estado"] != "pendiente" else "obsoleta"
        raise Rechazado("redaccion_cerrada", f"la redacción ya está «{estado}»: llegó tarde o ya no hace falta")
    s = p.fila.sesion_activa()
    if s is None or s["id"] != r["sesion_id"] or s["estado"] not in ("en_vivo", "cierre"):
        raise Rechazado("sin_sesion_en_vivo", "solo se redacta durante el show")
    texto = (texto or "").strip()
    p.db.ejecutar("UPDATE redacciones SET intentos = intentos + 1 WHERE id = ?", (redaccion_id,))
    try:
        if not texto:
            raise Rechazado("sin_texto", "la redacción no trae texto")
        faltan = [n for n in de_json(r["debe_incluir"], []) if normalizar(n) not in normalizar(texto)]
        if faltan:
            raise Rechazado("falta_nombre", f"tiene que decir {', '.join(faltan)}: es por su nombre")
        cerebro.revisar_linea(p, texto, emocion=r["emocion"], sesion_id=r["sesion_id"], largo_maximo=r["largo_maximo"])
        fallas = cerebro.fallas_de_estilo(p, texto, r["sesion_id"], [])
        if fallas and intento < 2:
            raise Rechazado("estilo", "; ".join(fallas))
    except Rechazado as e:
        p.db.ejecutar("UPDATE redacciones SET motivo = ? WHERE id = ?", (f"{e.codigo}: {e.detalle}", redaccion_id))
        raise
    cur = p.db.ejecutar("UPDATE redacciones SET estado = 'lista', texto = ?, motivo = NULL, resuelta_en = ? "
                        "WHERE id = ? AND estado = 'pendiente'", (texto, p.reloj.ahora(), redaccion_id))
    if cur.rowcount == 0:
        raise Rechazado("redaccion_cerrada", "la voz llegó a ese paso antes; sonó el respaldo")
    p.salud.latido("cerebro", f"redactó {redaccion_id}")
    p.fila.avisador.notificar()
    return {"redaccion_id": redaccion_id, "estado": "lista"}
