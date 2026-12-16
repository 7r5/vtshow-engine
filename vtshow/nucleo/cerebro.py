"""El Cerebro solo ve lo que el Núcleo le arma, y solo puede proponer.

`contexto()` se construye desde vistas públicas: nunca contiene texto de un DM
ni de una interacción restringida. `proponer()` es la única puerta para que
una línea del LLM llegue a la fila, y exige:

- que responda a mensajes reales del chat o al tema que puso el manager
  (no existen los temas inventados);
- que pase el filtro de salida;
- que no repita algo ya dicho en la sesión.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..errores import Rechazado
from ..reloj import SEGUNDO, MINUTO
from .fila import huella

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

CADUCIDAD_LINEA_MS = 90 * SEGUNDO
MAX_MENSAJES = 15

_INDICACIONES = {
    "no_recordar": lambda prm: f"no menciones {prm.get('tema', 'ese tema')} salvo que la persona lo traiga",
    "ignorar_tema": lambda prm: (f"si el mensaje trata de {prm.get('tema', 'ese tema')}, no lo respondas "
                                 "y ponlo en «ignora»; nunca expliques por qué"),
    "tono_serio_y_escalar": lambda prm: "tono serio y cuidadoso, sin bromas ni coqueteo",
    "no_es_fan": lambda prm: "no es fan: es del equipo o de otro canal; trátala como colega",
}


def _indicaciones(p: "NucleoPersonaje", persona_id: int) -> list[str]:
    salida = []
    for regla in p.comunidad.reglas_vigentes(persona_id):
        fabrica = _INDICACIONES.get(regla["tipo"])
        if fabrica:
            salida.append(fabrica(regla["parametros"]))
    return salida


def contexto(p: "NucleoPersonaje") -> dict:
    s = p.fila.sesion_activa()
    ahora = p.reloj.ahora()
    tema = None
    if s:
        fila = p.db.uno(
            "SELECT id, tema FROM temas WHERE nivel = 'manager' AND (sesion_id = ? OR sesion_id IS NULL) "
            "AND activo_desde <= ? AND (activo_hasta IS NULL OR activo_hasta > ?) ORDER BY activo_desde DESC LIMIT 1",
            (s["id"], ahora, ahora))
        tema = dict(fila) if fila else None
    mensajes = []
    personas = set()
    if s:
        for m in p.db.todos(
                "SELECT v.id, v.persona_id, v.red, v.texto, v.ocurrio_en, pe.nombre_publico "
                "FROM v_interacciones_publicas v "
                "JOIN interacciones i ON i.id = v.id "
                "JOIN personas pe ON pe.id = v.persona_id "
                "WHERE v.sesion_id = ? AND v.tipo = 'chat' AND i.estado_atencion = 'nuevo' AND v.texto IS NOT NULL "
                "ORDER BY v.ocurrio_en LIMIT ?", (s["id"], MAX_MENSAJES)):
            pid = p.comunidad.canonica(m["persona_id"])
            personas.add(pid)
            mensajes.append({"id": m["id"], "persona_id": pid, "nombre": m["nombre_publico"], "red": m["red"],
                             "texto": m["texto"], "indicaciones": _indicaciones(p, pid)})
    tarjetas = {}
    for pid in personas:
        t = p.db.uno("SELECT nombre_publico, nivel, temas, recientes FROM v_tarjeta_publica WHERE persona_id = ?", (pid,))
        if t:
            tarjetas[str(pid)] = dict(t)
    ultimas = [f["texto"] for f in p.db.todos(
        "SELECT texto FROM lineas_dichas WHERE sesion_id = ? ORDER BY dicha_en DESC LIMIT 10",
        (s["id"] if s else -1,))]
    return {
        "personaje": {
            "nombre": p.paquete.personaje.nombre_publico,
            "personalidad": p.paquete.personalidad,
            "manager": {"alias": p.paquete.manager.alias_publico, "papel": p.paquete.manager.papel,
                        "puede_decir": p.paquete.manager.puede_decir},
            "temas_vetados": p.paquete.limites.temas_vetados,
            "no_negar_que_es_ia": p.paquete.limites.no_negar_que_es_ia,
        },
        "sesion": {"estado": s["estado"] if s else None,
                   "minutos": (ahora - (s["inicio_real"] or ahora)) // MINUTO if s else 0},
        "tema_manager": tema,
        "mensajes": mensajes,
        "tarjetas": tarjetas,
        "ultimas_lineas": list(reversed(ultimas)),
        "reglas": "Responde solo a los mensajes o al tema del manager. Sin tema y sin mensajes, no digas nada.",
    }


def proponer(p: "NucleoPersonaje", *, texto: str, clave: str, atiende: list[int] | None = None,
             ignora: list[int] | None = None, tema_id: int | None = None) -> int:
    atiende, ignora = list(atiende or []), list(ignora or [])
    s = p.fila.sesion_activa()
    if s is None or s["estado"] != "en_vivo":
        raise Rechazado("sin_sesion_en_vivo", "solo se proponen líneas durante el show")
    if "pausa_cerebro" in p.fila.interruptores_vigentes():
        raise Rechazado("cerebro_en_pausa", "el Cerebro está en pausa")
    if ignora:
        marcas = ",".join("?" * len(ignora))
        p.db.ejecutar(f"UPDATE interacciones SET estado_atencion = 'ignorado' WHERE id IN ({marcas}) "
                      "AND sesion_id = ?", (*ignora, s["id"]))
    texto = (texto or "").strip()
    if not texto:
        if ignora:
            return 0
        raise Rechazado("sin_texto", "la propuesta no trae texto")

    if atiende:
        marcas = ",".join("?" * len(atiende))
        validos = p.db.valor(
            f"SELECT COUNT(*) FROM v_interacciones_publicas v JOIN interacciones i ON i.id = v.id "
            f"WHERE v.id IN ({marcas}) AND v.sesion_id = ? AND i.estado_atencion IN ('nuevo','leido')",
            (*atiende, s["id"]))
        if validos != len(set(atiende)):
            raise Rechazado("fuente_invalida", "algún mensaje no existe, no es público o ya se atendió")
    elif tema_id is not None:
        ahora = p.reloj.ahora()
        if not p.db.uno("SELECT 1 FROM temas WHERE id = ? AND nivel = 'manager' AND activo_desde <= ? "
                        "AND (activo_hasta IS NULL OR activo_hasta > ?)", (tema_id, ahora, ahora)):
            raise Rechazado("tema_inactivo", "ese tema de manager no está activo")
    else:
        raise Rechazado("sin_fuente", "una línea responde al chat o al tema del manager; nunca a un tema inventado")

    veredicto = p.filtro.revisar(texto)
    if not veredicto.permitido:
        p.salud.alarma("filtro", "info", f"el filtro de salida bloqueó una propuesta ({veredicto.motivo})")
        raise Rechazado("filtro_salida", veredicto.motivo or "bloqueada")

    marca = huella(texto)
    if p.db.uno("SELECT 1 FROM lineas_dichas WHERE sesion_id = ? AND huella = ?", (s["id"], marca)) or \
            p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND estado IN ('pendiente','tomada','sonando') "
                     "AND texto IS NOT NULL AND texto = ?", (s["id"], texto)):
        raise Rechazado("repetida", "eso ya se dijo en esta sesión")

    with p.db.tx():
        tarea_id = p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave=clave, texto=texto,
                                  caduca_en=p.reloj.ahora() + CADUCIDAD_LINEA_MS,
                                  payload={"atiende": atiende, "tema_id": tema_id})
        if atiende:
            marcas = ",".join("?" * len(atiende))
            p.db.ejecutar(f"UPDATE interacciones SET estado_atencion = 'leido', atendida_por_tarea = ? "
                          f"WHERE id IN ({marcas})", (tarea_id, *atiende))
    p.salud.latido("cerebro", f"propuso {tarea_id}")
    return tarea_id
