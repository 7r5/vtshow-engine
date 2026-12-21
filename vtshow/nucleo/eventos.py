"""Ingesta: lo que pasa en el chat se registra, y de ahí nacen saludos, pedidos y alertas.

Todo evento es idempotente por (red, mensaje_id): reenviar el mismo evento
no duplica nada. Un mensaje retenido por AutoMod se registra como
restringido (nunca sale al aire) y avisa al manager para que lo revise.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..errores import Rechazado
from ..recetas import elegir_frase
from . import pedidos, redacciones, saludos

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

TIPOS = {"chat", "llegada", "sub", "donacion", "bits", "canje", "automod_retenido", "follow", "raid"}
# Dinero primero (TOP 0); un follow es una alerta normal. La raid trae gente
# nueva de golpe (prioridad 2) y el canje de puntos es comunidad, como el follow.
PRIORIDAD_ALERTA = {"sub": 0, "donacion": 0, "bits": 0, "raid": 2, "follow": 3, "canje": 3}
TIPO_INTERACCION = {"chat": "chat", "sub": "sub", "donacion": "donacion", "bits": "bits", "canje": "canje",
                    "automod_retenido": "chat"}


@dataclass
class Evento:
    red: str
    tipo: str
    mensaje_id: str
    usuario_id: str
    usuario: str
    nombre: str | None = None
    texto: str | None = None
    ocurrio_en: int | None = None
    datos: dict = field(default_factory=dict)


def procesar(p: "NucleoPersonaje", ev: Evento) -> dict:
    if ev.tipo not in TIPOS:
        raise Rechazado("tipo_desconocido", f"tipo de evento desconocido: {ev.tipo}")
    p.salud.latido("ingesta", f"{ev.red}:{ev.tipo}")
    # Ignorar compara contra el `usuario`, contra el id (`usuario_id`) y
    # también contra el nombre visible — pero SOLO para ignorar. En YouTube
    # el `usuario` es el `channelId`, así que una lista con nombres
    # (`nightbot`, …) no filtraba nada por ahí; por el id sí filtra, y por
    # el nombre también vale aquí porque ignorar a un impostor que se
    # llame «Nightbot» no le da ningún privilegio (reconocer al manager,
    # en cambio, va solo por id).
    ignorados = {u.casefold() for u in p.paquete.limites.ignorar_usuarios}
    if (ev.usuario.casefold() in ignorados or ev.usuario_id.casefold() in ignorados
            or (ev.nombre is not None and ev.nombre.casefold() in ignorados)):
        return {"resultado": "ignorado"}

    identidad_id, persona_id = p.comunidad.identidad(ev.red, ev.usuario_id, ev.usuario, ev.nombre)
    manager = p.paquete.manager
    if manager.usuarios.get(ev.red, "").casefold() == ev.usuario.casefold():
        p.comunidad.marcar_manager(persona_id, manager.alias_publico)
    sesion = p.fila.sesion_activa()
    sesion_en_vivo = sesion if sesion and sesion["estado"] in ("en_vivo", "cierre") else None
    resultado: dict = {"persona_id": persona_id}

    interaccion_id, nueva = None, True
    if ev.tipo in TIPO_INTERACCION:
        interaccion_id, nueva = p.comunidad.registrar_interaccion(
            identidad_id=identidad_id, red=ev.red, mensaje_id=ev.mensaje_id, tipo=TIPO_INTERACCION[ev.tipo],
            texto=ev.texto, registrada_por="ingesta", ocurrio_en=ev.ocurrio_en,
            sesion_id=sesion["id"] if sesion else None, restringida=ev.tipo == "automod_retenido",
            es_emote=bool(ev.datos.get("es_emote")))
        resultado["interaccion_id"] = interaccion_id
        if not nueva:
            resultado["resultado"] = "duplicado"
            return resultado

    if ev.tipo == "automod_retenido":
        p.salud.alarma("ingesta", "aviso", f"AutoMod retuvo un mensaje de {ev.usuario}; revísalo en Twitch")
        resultado["resultado"] = "retenido"
        return resultado

    if sesion_en_vivo and ev.tipo in ("chat", "llegada", "sub", "donacion", "bits", "canje", "raid"):
        llegada = saludos.registrar_llegada(p, sesion_en_vivo["id"], persona_id, identidad_id, texto=ev.texto,
                                            interaccion_id=interaccion_id)
        resultado["llegada_id"] = llegada

    if p.comunidad.tiene_regla(persona_id, "tono_serio_y_escalar") and ev.tipo == "chat":
        p.salud.alarma("comunidad", "aviso", f"mensaje nuevo de una persona con escalamiento (persona {persona_id})")

    if ev.tipo == "chat" and interaccion_id and not ev.datos.get("es_emote"):
        pedido = pedidos.desde_chat(p, persona_id=persona_id, interaccion_id=interaccion_id, texto=ev.texto or "")
        if pedido:
            resultado["pedido_id"] = pedido

    if sesion_en_vivo and ev.tipo in ("sub", "donacion", "bits", "follow", "raid", "canje"):
        tarea_id = _alerta(p, ev, persona_id, interaccion_id)
        if tarea_id is not None:
            resultado["tarea_id"] = tarea_id
        if ev.tipo in ("donacion", "bits"):
            p.comunidad.agregar_pendiente(persona_id, "reconocimiento_siguiente_stream",
                                          "reconocer por nombre en el siguiente stream")
    resultado.setdefault("resultado", "registrado")
    return resultado


def _alerta(p: "NucleoPersonaje", ev: Evento, persona_id: int, interaccion_id: int | None) -> int | None:
    nombre = p.db.valor("SELECT nombre_publico FROM personas WHERE id = ?", (persona_id,)) or ev.usuario
    if not p.filtro.permite(nombre):
        nombre = "alguien muy especial"
    # Los cheers son un evento, no un mensaje: «<nombre> donó N bits», por nombre y en corto.
    prioridad = PRIORIDAD_ALERTA[ev.tipo]
    if ev.tipo == "sub" and "sub" in p.paquete.recetas:
        # Un regalo de subs NO es una sub suelta: quien regala no se
        # suscribió. Por eso tiene receta y frase de respaldo propias
        # (`sub_regalo`, con {nombre} y {cantidad} = el total regalado): la
        # frase `sub` no puede llevar {cantidad}, porque en una sub suelta
        # llega vacía y el respaldo sonaba «gracias por la sub» también para
        # un regalo de 5. Sin receta `sub_regalo`, el regalo cae a la de
        # `sub` con la cantidad en las variables, como antes.
        es_regalo = bool(ev.datos.get("es_regalo"))
        receta = "sub_regalo" if es_regalo and "sub_regalo" in p.paquete.recetas else "sub"
        variables = {"nombre": nombre,
                     "cantidad": ev.datos.get("cantidad", "") if es_regalo else ""}
        tarea_id = p.encolar_receta(receta, tipo="alerta", prioridad=prioridad, clave=f"alerta-{ev.red}-{ev.mensaje_id}",
                                    variables=variables, origen="alerta", payload=p.voz_de("alerta"))
    elif ev.tipo in ("raid", "canje") and not p.paquete.frases.get(ev.tipo):
        # Raids y canjes se agradecen por nombre (#33), pero un personaje sin
        # frases de ese tipo no puede inventarlas: el evento queda registrado
        # (y la llegada saludada) sin alerta hablada, no un error. Una lista
        # VACÍA (`raid: []`) cuenta como ausente: con `not in` pasaba como
        # «tiene frases» y `elegir_frase` lanzaba RecetaInvalida, tumbando
        # `bucle_entrada` (re-review del #106, 19:32).
        return None
    else:
        cantidad = ev.datos.get("cantidad", "")
        variables = {"nombre": nombre, "cantidad": cantidad}
        texto = elegir_frase(p.paquete.frases, ev.tipo, ev.mensaje_id).format(**variables)
        tarea_id = redacciones.encolar_linea(
            p, tipo_redaccion=ev.tipo, variables=variables, debe_incluir=[nombre], texto=texto,
            payload=p.voz_de("alerta"), tipo="alerta", prioridad=prioridad, origen="alerta",
            clave=f"alerta-{ev.red}-{ev.mensaje_id}")
    if interaccion_id:
        p.db.ejecutar("UPDATE interacciones SET estado_atencion = 'leido', atendida_por_tarea = ? WHERE id = ?",
                      (tarea_id, interaccion_id))
    return tarea_id
