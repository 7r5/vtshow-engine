"""Catálogo de comandos: lo que el manager pide, vía Muse o el panel.

Muse traduce lo que dice el manager a uno de estos comandos y responde con
el estado real que regresa el Núcleo. Cada comando lleva clave de
idempotencia (un reintento de Muse no duplica nada), el texto original y
queda auditado en la tabla `comandos`.

Riesgo bajo: se ejecuta. Medio: se ejecuta y Muse avisa. Alto: espera
confirmación explícita; la base no deja ejecutarlo sin ella.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time
from typing import TYPE_CHECKING, Any, Callable

from ..db import a_json, de_json
from ..errores import ErrorVtshow, InvarianteRota, NoEncontrado, Rechazado
from ..reloj import DIA, HORA, MINUTO, SEGUNDO
from . import pedidos

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

Manejador = Callable[["NucleoPersonaje", dict, int], dict]


@dataclass(frozen=True)
class Comando:
    nombre: str
    riesgo: str
    descripcion: str
    manejador: Manejador


def _texto(args: dict, campo: str = "texto") -> str:
    valor = args.get(campo)
    if not isinstance(valor, str) or not valor.strip():
        raise Rechazado("argumento_faltante", f"falta «{campo}»")
    return valor.strip()


def _entero(args: dict, campo: str, por_defecto: int | None = None, minimo: int = 1, maximo: int = 10**9) -> int:
    valor = args.get(campo, por_defecto)
    if valor is None:
        raise Rechazado("argumento_faltante", f"falta «{campo}»")
    try:
        valor = int(valor)
    except (TypeError, ValueError) as e:
        raise Rechazado("argumento_invalido", f"«{campo}» debe ser un número") from e
    if not minimo <= valor <= maximo:
        raise Rechazado("argumento_invalido", f"«{campo}» debe estar entre {minimo} y {maximo}")
    return valor


def _filtrar(p: "NucleoPersonaje", texto: str) -> None:
    veredicto = p.filtro.revisar(texto)
    if not veredicto.permitido:
        raise Rechazado("filtro_salida", veredicto.motivo or "bloqueado")


def _sesion(p: "NucleoPersonaje") -> dict:
    s = p.fila.sesion_activa()
    if s is None:
        raise InvarianteRota("sin_sesion_activa", "no hay un stream activo")
    return s


def _app(p: "NucleoPersonaje"):
    if p.app is None:
        raise InvarianteRota("sin_anfitrion", "este comando necesita el Núcleo completo")
    return p.app


def _hora_local(p: "NucleoPersonaje", texto: str) -> int:
    """«19:25» → hoy a esa hora en la zona del personaje. ISO completo también se acepta."""
    tz = p.paquete.tz
    try:
        if len(texto) <= 5 and ":" in texto:
            hh, mm = (int(x) for x in texto.split(":"))
            hoy = datetime.fromtimestamp(p.reloj.ahora() / 1000, tz).date()
            return int(datetime.combine(hoy, time(hh, mm), tz).timestamp() * 1000)
        momento = datetime.fromisoformat(texto)
        if momento.tzinfo is None:
            momento = momento.replace(tzinfo=tz)
        return int(momento.timestamp() * 1000)
    except ValueError as e:
        raise Rechazado("hora_invalida", f"no entiendo la hora «{texto}»; usa 19:25 o 2026-12-17T19:25") from e


# ── manejadores ───────────────────────────────────────────────────

def estado(p, args, cid):
    s = p.fila.sesion_activa()
    en_curso = p.fila.en_curso()
    pendientes = {}
    if s:
        for f in p.db.todos("SELECT tipo, COUNT(*) n FROM tareas WHERE sesion_id = ? AND estado = 'pendiente' "
                            "GROUP BY tipo", (s["id"],)):
            pendientes[f["tipo"]] = f["n"]
    cocina = p.app.anfitrion.cocina_resumen(p.slug) if p.app else None
    return {
        "sesion": {"id": s["id"], "estado": s["estado"]} if s else None,
        "en_curso": {"id": en_curso["id"], "tipo": en_curso["tipo"], "texto": en_curso["texto"],
                     "receta": en_curso["receta"]} if en_curso else None,
        "pendientes": pendientes,
        "frenos": sorted(p.fila.interruptores_vigentes()),
        "cocina": cocina,
        "alarmas_abiertas": len(p.salud.alarmas_abiertas()),
    }


def por_que_no_habla(p, args, cid):
    ahora = p.reloj.ahora()
    razones = []
    s = p.fila.sesion_activa()
    if s is None:
        razones.append("no hay un stream activo")
    elif s["estado"] not in ("en_vivo", "cierre"):
        razones.append(f"la sesión está en «{s['estado']}», todavía no al aire")
    for f in p.db.todos("SELECT nombre, autor, motivo, caduca_en FROM interruptores WHERE revocado_en IS NULL "
                        "AND desde <= ? AND caduca_en > ?", (ahora, ahora)):
        minutos = (f["caduca_en"] - ahora) // MINUTO
        razones.append(f"freno «{f['nombre']}» de {f['autor']} ({f['motivo']}); vence en {minutos} min")
    ultimo = p.salud.ultimo("conductor")
    if ultimo is None or ahora - ultimo > 60 * SEGUNDO:
        razones.append("el Conductor no da señales" + ("" if ultimo is None else f" desde hace {(ahora - ultimo) // SEGUNDO} s"))
    en_curso = p.fila.en_curso()
    if en_curso:
        razones.append(f"está ocupada con una tarea «{en_curso['tipo']}» ({en_curso['receta'] or 'línea'})")
    tareas = []
    if s:
        tareas = [dict(f) for f in p.db.todos(
            "SELECT id, tipo, prioridad, origen, estado, encolada_en, tomada_en, terminada_en, error FROM tareas "
            "WHERE sesion_id = ? ORDER BY id DESC LIMIT 10", (s["id"],))]
        sin_atender = p.db.valor("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? AND estado_atencion = 'nuevo' "
                                 "AND visibilidad = 'publica' AND restringida = 0 AND tipo = 'chat'", (s["id"],))
        pendientes = p.db.valor("SELECT COUNT(*) FROM tareas WHERE sesion_id = ? AND estado = 'pendiente'", (s["id"],))
        if not en_curso and not pendientes and not sin_atender:
            razones.append("la fila está vacía y no hay mensajes sin atender (no inventa temas)")
    return {"razones": razones or ["nada la detiene: debería estar hablando"], "ultimas_tareas": tareas}


def _voz_manager(p, args) -> dict:
    try:
        return p.voz_de("manager", args.get("emocion"))
    except InvarianteRota as e:
        raise Rechazado(e.codigo, e.detalle) from e


def decir(p, args, cid):
    texto = _texto(args)
    _filtrar(p, texto)
    tid = p.fila.encolar(tipo="linea", prioridad=2, origen="manager", clave=f"cmd-{cid}", texto=texto,
                         comando_id=cid, caduca_en=p.reloj.ahora() + 5 * MINUTO, payload=_voz_manager(p, args))
    return {"tarea_id": tid}


def reemplazar_linea(p, args, cid):
    texto = _texto(args)
    _filtrar(p, texto)
    s = _sesion(p)
    if args.get("tarea_id"):
        objetivo = p.db.uno("SELECT id, estado, tipo FROM tareas WHERE id = ? AND sesion_id = ?",
                            (int(args["tarea_id"]), s["id"]))
    else:
        objetivo = p.db.uno("SELECT id, estado, tipo FROM tareas WHERE sesion_id = ? AND tipo = 'linea' "
                            "AND estado IN ('pendiente','tomada','sonando') ORDER BY "
                            "CASE estado WHEN 'pendiente' THEN 1 ELSE 0 END, encolada_en DESC LIMIT 1", (s["id"],))
    if objetivo is None:
        raise Rechazado("sin_linea", "no hay una línea pendiente que reemplazar")
    if objetivo["estado"] != "pendiente":
        raise Rechazado("linea_ya_sonando", "esa línea ya está sonando; usa cortar_y_decir")
    p.db.ejecutar("UPDATE tareas SET texto = ?, comando_id = ? WHERE id = ? AND estado = 'pendiente'",
                  (texto, cid, objetivo["id"]))
    return {"tarea_id": objetivo["id"], "reemplazada": True}


def cortar_y_decir(p, args, cid):
    texto = _texto(args)
    _filtrar(p, texto)
    actual = p.fila.en_curso()
    if actual:
        p.fila.interrumpir(actual["id"], "el manager la cortó")
    tid = p.fila.encolar(tipo="linea", prioridad=0, origen="manager", clave=f"cmd-{cid}", texto=texto,
                         comando_id=cid, payload=_voz_manager(p, args))
    return {"interrumpida": actual["id"] if actual else None, "tarea_id": tid}


def evitar(p, args, cid):
    valor = _texto(args, "valor")
    tipo = args.get("tipo", "frase")
    if tipo not in ("frase", "tema", "afirmacion"):
        raise Rechazado("argumento_invalido", "tipo debe ser frase, tema o afirmacion")
    ahora = p.reloj.ahora()
    horas = args.get("horas")
    hasta = ahora + _entero(args, "horas", maximo=24 * 365) * HORA if horas else None
    rid = p.db.ejecutar(
        "INSERT INTO restricciones_salida (tipo, valor, motivo, creada_por, vigente_desde, vigente_hasta) "
        "VALUES (?, ?, ?, 'manager', ?, ?)", (tipo, valor, args.get("motivo"), ahora, hasta)).lastrowid
    return {"restriccion_id": rid}


def pedir_cancion(p, args, cid):
    return pedidos.pedido_del_manager(p, titulo=_texto(args, "titulo"), artista=args.get("artista"),
                                      url=args.get("url"), cuando=args.get("cuando", "entre_bloques"), comando_id=cid)


POR_QUE_NO_ESTA_LISTA = {"pedida": "todavía se está generando", "en_cocina": "todavía se está generando",
                         "espera_link": "no la encontré y espero el link", "fallida": "falló al generarse"}


def tocar_cancion(p, args, cid):
    """«Ponla»: solo canta una que ya está lista; si no lo está, lo dice y no manda nada a la cocina."""
    if args.get("cancion_id") is not None:
        cancion = p.db.uno("SELECT id, titulo, artista, estado FROM canciones WHERE id = ? AND estado <> 'descartada'",
                           (_entero(args, "cancion_id"),))
    else:
        cancion = next(iter(pedidos.buscar(p, _texto(args, "titulo"), args.get("artista"))), None)   # «lista» primero
    if cancion is None:
        raise Rechazado("cancion_desconocida", "esa no está en el repertorio; con pedir_cancion la genero")
    if cancion["estado"] != "lista":
        raise Rechazado("cancion_no_lista",
                        f"«{cancion['titulo']}» no está lista: {POR_QUE_NO_ESTA_LISTA[cancion['estado']]}")
    return pedidos.cantar_lista(p, dict(cancion), cuando=args.get("cuando", "entre_bloques"), comando_id=cid)


def saltar_cancion(p, args, cid):
    s = _sesion(p)
    actual = p.fila.en_curso()
    if actual and actual["tipo"] == "cancion":
        p.fila.interrumpir(actual["id"], "el manager la saltó")
        return {"interrumpida": actual["id"]}
    pendiente = p.db.uno("SELECT id FROM tareas WHERE sesion_id = ? AND tipo = 'cancion' AND estado = 'pendiente' "
                         "ORDER BY prioridad, encolada_en LIMIT 1", (s["id"],))
    if pendiente is None:
        raise Rechazado("sin_cancion", "no hay una canción sonando ni pendiente")
    p.db.ejecutar("UPDATE tareas SET estado = 'cancelada', error = 'el manager la saltó', terminada_en = ? "
                  "WHERE id = ?", (p.reloj.ahora(), pendiente["id"]))
    return {"cancelada": pendiente["id"]}


def borrar_cancion(p, args, cid):
    """«Borra esa canción»: se va con sus duplicados, no suena lo que estaba en fila y el chat no la revive."""
    titulo = _texto(args, "titulo")
    borradas = pedidos.borrar(p, titulo, args.get("artista"))
    for c in borradas:
        _app(p).anfitrion.cocina_cancelar(p.slug, c["id"])
    detalle = ("borrada: el chat ya no la puede pedir" if borradas else
               "no la tenía en el repertorio: queda bloqueada para el chat")
    return {"borradas": borradas, "detalle": detalle}


def genero_cancion(p, args, cid):
    """«Esa es ranchera», «la 12 empieza en rock y a los 2:10 se vuelve cumbia»."""
    from . import canto
    cancion_id = args.get("cancion_id")
    if cancion_id is None:
        titulo = _texto(args, "titulo")
        fila = p.db.uno("SELECT id FROM canciones WHERE titulo = ? COLLATE NOCASE AND estado <> 'descartada' "
                        "ORDER BY id DESC LIMIT 1", (titulo,))
        if fila is None:
            raise Rechazado("cancion_desconocida", f"no tengo una canción «{titulo}»")
        cancion_id = fila["id"]
    tramos = args.get("tramos") or []
    if not isinstance(tramos, list) or len(tramos) > MAX_TRAMOS or \
            any(not isinstance(t, dict) or "desde_ms" not in t or "genero" not in t for t in tramos):
        raise Rechazado("argumento_invalido", "«tramos» es una lista de {desde_ms, genero}")
    return canto.poner_genero(p, int(cancion_id), _texto(args, "genero"), tramos)


def destrabar_cocina(p, args, cid):
    """«La cocina se atoró: vuélvela a intentar» / «descártala». Solo el manager destraba una cocina."""
    app = _app(p)
    accion = _texto(args, "accion")
    trabajo_id = args.get("trabajo_id")
    if trabajo_id is None:
        fila = app.anfitrion.db.uno("SELECT id FROM trabajos_cocina WHERE estado = 'atorada' AND personaje_slug = ?",
                                    (p.slug,))
        if fila is None:
            raise Rechazado("sin_cocina_atorada", "no hay una cocina atorada")
        trabajo_id = fila["id"]
    t = app.anfitrion.trabajo(int(trabajo_id))
    if t["personaje_slug"] != p.slug:
        raise Rechazado("trabajo_ajeno", "ese trabajo es de otro personaje")
    r = app.anfitrion.cocina_destrabar(int(trabajo_id), accion)
    if accion == "descartar":
        p.db.ejecutar("UPDATE canciones SET estado = 'fallida' WHERE id = ? AND estado NOT IN ('lista','descartada')",
                      (t["cancion_ref"],))
    return {"trabajo_id": r["id"], "estado": r["estado"]}


MAX_TRAMOS = 8


def saludo_sonidero(p, args, cid):
    """Un tramo por cada párrafo del saludo (o una lista en «tramos»)."""
    para = _texto(args, "para")
    tramos = args.get("tramos")
    if tramos is None:
        tramos = [t.strip() for t in re.split(r"\n\s*\n", _texto(args, "texto")) if t.strip()]
    if not isinstance(tramos, list) or not tramos or not all(isinstance(t, str) and t.strip() for t in tramos):
        raise Rechazado("argumento_invalido", "«tramos» es una lista de textos, o «texto» con párrafos")
    if len(tramos) > MAX_TRAMOS:
        raise Rechazado("argumento_invalido", f"máximo {MAX_TRAMOS} tramos por saludo")
    for texto in [para, *tramos]:
        _filtrar(p, texto)
    if "sonidero" not in p.paquete.recetas:
        raise Rechazado("sin_receta", "el personaje no tiene la receta «sonidero»")
    _sesion(p)
    tid = p.encolar_receta("sonidero", tipo="seccion", prioridad=3, clave=f"cmd-{cid}", origen="manager",
                           variables={"nombre": para, "tramos": [t.strip() for t in tramos]},
                           payload={"comando": "saludo_sonidero", "para": para})
    return {"tarea_id": tid, "tramos": len(tramos)}


def mandar_al_chat(p, args, cid):
    """Escribe en el chat del stream: un texto del manager, o un link de chat.yaml («enlace»)."""
    from . import chat
    s = _sesion(p)
    if args.get("enlace"):
        clave = str(args["enlace"])
        if clave not in p.paquete.chat.enlaces:
            raise Rechazado("enlace_desconocido", f"«{clave}» no está en chat.yaml; hay: "
                                                  f"{', '.join(sorted(p.paquete.chat.enlaces)) or 'ninguno'}")
        ids = chat.encolar(p, texto=p.paquete.chat.texto_enlace(clave), origen="enlace", enlace=clave,
                           clave=f"cmd-{cid}", sesion_id=s["id"])
    else:
        ids = chat.encolar(p, texto=_texto(args), origen="manager", clave=f"cmd-{cid}", sesion_id=s["id"])
    return {"mensajes": ids, "redes": p.paquete.chat.redes}


def agregar_a_cierre(p, args, cid):
    texto = _texto(args)
    _filtrar(p, texto)
    s = _sesion(p)
    tipo = args.get("tipo", "decir")
    if tipo not in ("felicitar", "agradecer", "anunciar", "decir"):
        raise Rechazado("argumento_invalido", "tipo debe ser felicitar, agradecer, anunciar o decir")
    pid = p.db.ejecutar("INSERT INTO pendientes_cierre (sesion_id, tipo, texto, comando_id, creado_en) "
                        "VALUES (?, ?, ?, ?, ?)", (s["id"], tipo, texto, cid, p.reloj.ahora())).lastrowid
    return {"pendiente_id": pid}


def reprogramar_inicio(p, args, cid):
    nueva = _hora_local(p, _texto(args, "hora"))
    modo = args.get("modo", "al_aire_en_espera")
    fin = args.get("fin", "mantener")
    if modo not in ("al_aire_en_espera", "abrir_tarde") or fin not in ("mantener", "correr"):
        raise Rechazado("argumento_invalido", "modo: al_aire_en_espera|abrir_tarde; fin: mantener|correr")
    return _app(p).programador.reprogramar(p.slug, nueva, modo=modo, fin=fin)


def poner_tema(p, args, cid):
    tema = _texto(args, "tema")
    _filtrar(p, tema)
    s = p.fila.sesion_activa()
    ahora = p.reloj.ahora()
    p.db.ejecutar("UPDATE temas SET activo_hasta = ? WHERE nivel = 'manager' AND activo_hasta IS NULL", (ahora,))
    tid = p.db.ejecutar("INSERT INTO temas (sesion_id, nivel, tema, puesto_por, activo_desde) "
                        "VALUES (?, 'manager', ?, 'manager', ?)", (s["id"] if s else None, tema, ahora)).lastrowid
    return {"tema_id": tid}


def quitar_tema(p, args, cid):
    n = p.db.ejecutar("UPDATE temas SET activo_hasta = ? WHERE nivel = 'manager' AND activo_hasta IS NULL",
                      (p.reloj.ahora(),)).rowcount
    return {"quitados": n}


def _freno(p, nombre: str, minutos: int, motivo: str, cid: int) -> int:
    ahora = p.reloj.ahora()
    return p.db.ejecutar("INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) VALUES (?, ?, ?, ?, ?)",
                         (nombre, f"manager (comando {cid})", motivo, ahora, ahora + minutos * MINUTO)).lastrowid


def silenciar(p, args, cid):
    minutos = _entero(args, "minutos", por_defecto=10, maximo=24 * 60)
    fid = _freno(p, "silencio", minutos, args.get("motivo") or "pedido del manager", cid)
    actual = p.fila.en_curso()
    if actual:
        p.fila.interrumpir(actual["id"], "silencio pedido por el manager")
    return {"interruptor_id": fid, "vence_en_min": minutos}


def pausar(p, args, cid):
    que = args.get("que", "fila")
    nombre = {"fila": "pausa_fila", "cerebro": "pausa_cerebro", "solo_ordenes": "solo_ordenes"}.get(que)
    if nombre is None:
        raise Rechazado("argumento_invalido", "que debe ser fila, cerebro o solo_ordenes")
    minutos = _entero(args, "minutos", por_defecto=10, maximo=24 * 60)
    return {"interruptor_id": _freno(p, nombre, minutos, args.get("motivo") or "pedido del manager", cid),
            "vence_en_min": minutos}


def reanudar(p, args, cid):
    ahora = p.reloj.ahora()
    condicion, params = "", ()
    if args.get("nombre"):
        condicion, params = " AND nombre = ?", (args["nombre"],)
    n = p.db.ejecutar(f"UPDATE interruptores SET revocado_en = ?, revocado_por = ? WHERE revocado_en IS NULL "
                      f"AND caduca_en > ?{condicion}", (ahora, f"manager (comando {cid})", ahora, *params)).rowcount
    p.fila.avisador.notificar()
    return {"revocados": n}


def autorizar_autonomia(p, args, cid):
    ahora = p.reloj.ahora()
    if args.get("hasta"):
        hasta = _hora_local(p, str(args["hasta"]))
    else:
        hasta = ahora + _entero(args, "dias", por_defecto=7, maximo=30) * DIA
    aid = _app(p).anfitrion.autorizar(p.slug, desde=ahora, hasta=hasta, via=args.get("via", "muse"),
                                      comando_ref=str(cid))
    return {"autorizacion_id": aid, "hasta": hasta}


def revocar_autonomia(p, args, cid):
    return {"revocadas": _app(p).anfitrion.revocar(p.slug)}


def cortar_stream(p, args, cid):
    return _app(p).programador.cerrar_ahora(p.slug, motivo=args.get("motivo") or "el manager cortó el stream")


def vaciar_fila(p, args, cid):
    s = _sesion(p)
    return {"canceladas": p.fila.cancelar_pendientes(s["id"], "el manager vació la fila")}


def olvidar_persona(p, args, cid):
    pid = _entero(args, "persona_id")
    p.comunidad.olvidar(pid)
    return {"olvidada": pid}


CATALOGO: dict[str, Comando] = {c.nombre: c for c in [
    Comando("estado", "bajo", "cómo va el stream", estado),
    Comando("por_que_no_habla", "bajo", "por qué no ha hablado", por_que_no_habla),
    Comando("decir", "bajo", "di este texto tal cual", decir),
    Comando("reemplazar_linea", "bajo", "no digas eso, mejor di…", reemplazar_linea),
    Comando("cortar_y_decir", "medio", "córtala ya y di…", cortar_y_decir),
    Comando("evitar", "bajo", "no vuelvas a decir eso", evitar),
    Comando("pedir_cancion", "bajo", "produce esta canción y mándala", pedir_cancion),
    Comando("tocar_cancion", "bajo", "pon esa que ya tienes (no la generes)", tocar_cancion),
    Comando("saltar_cancion", "medio", "brinca esa canción", saltar_cancion),
    Comando("borrar_cancion", "medio", "borra esa canción y no la vuelvas a poner", borrar_cancion),
    Comando("destrabar_cocina", "medio", "la cocina se atoró: reintenta o descarta", destrabar_cocina),
    Comando("genero_cancion", "bajo", "esa canción es ranchera (o cambia de género a la mitad)", genero_cancion),
    Comando("agregar_a_cierre", "bajo", "al despedirte di…", agregar_a_cierre),
    Comando("saludo_sonidero", "bajo", "manda un saludo sonidero para…", saludo_sonidero),
    Comando("mandar_al_chat", "bajo", "pon en el chat…", mandar_al_chat),
    Comando("reprogramar_inicio", "medio", "retrasa el stream hasta…", reprogramar_inicio),
    Comando("poner_tema", "bajo", "hoy habla de…", poner_tema),
    Comando("quitar_tema", "bajo", "quita el tema", quitar_tema),
    Comando("silenciar", "medio", "cállate N minutos", silenciar),
    Comando("pausar", "medio", "pausa la fila o el Cerebro", pausar),
    Comando("reanudar", "bajo", "quita los frenos", reanudar),
    Comando("autorizar_autonomia", "alto", "autoriza los streams hasta…", autorizar_autonomia),
    Comando("revocar_autonomia", "bajo", "ya no abras sola", revocar_autonomia),
    Comando("cortar_stream", "alto", "corta el stream", cortar_stream),
    Comando("vaciar_fila", "medio", "borra todo lo pendiente", vaciar_fila),
    Comando("olvidar_persona", "alto", "olvida todo de esta persona", olvidar_persona),
]}

# Los argumentos que lee cada manejador, para quien traduce al manager (Muse,
# el servidor MCP). Una prueba revisa que coincidan con lo que el código lee.
ARGUMENTOS: dict[str, dict[str, str]] = {
    "estado": {},
    "por_que_no_habla": {},
    "decir": {"texto": "lo que dirá, tal cual", "emocion": "opcional: emoción de la voz"},
    "reemplazar_linea": {"texto": "lo que dirá en su lugar",
                         "tarea_id": "opcional: la línea a reemplazar; por defecto la última pendiente"},
    "cortar_y_decir": {"texto": "lo que dirá al cortar", "emocion": "opcional: emoción de la voz"},
    "evitar": {"valor": "la frase, tema o afirmación a evitar", "tipo": "frase (por defecto), tema o afirmacion",
               "horas": "opcional: por cuántas horas; sin él es permanente", "motivo": "opcional"},
    "pedir_cancion": {"titulo": "título de la canción", "artista": "opcional", "url": "opcional: link de la canción",
                      "cuando": "ya, entre_bloques (por defecto) o al_cierre"},
    "tocar_cancion": {"titulo": "título de la canción ya lista", "artista": "opcional",
                      "cancion_id": "o el id de la canción", "cuando": "ya, entre_bloques (por defecto) o al_cierre"},
    "saltar_cancion": {},
    "borrar_cancion": {"titulo": "título de la canción a borrar", "artista": "opcional: solo la de ese artista"},
    "destrabar_cocina": {"accion": "reintentar o descartar",
                         "trabajo_id": "opcional: por defecto la cocina atorada de este personaje"},
    "genero_cancion": {"genero": "género de la canción", "cancion_id": "la canción (o «titulo»)",
                       "titulo": "si no hay cancion_id: el título", "tramos": "opcional: lista de {desde_ms, genero}"},
    "agregar_a_cierre": {"texto": "lo que dirá al despedirse",
                         "tipo": "felicitar, agradecer, anunciar o decir (por defecto)"},
    "saludo_sonidero": {"para": "a quién va el saludo", "texto": "el saludo; un tramo por párrafo",
                        "tramos": "o la lista de tramos (máximo 8)"},
    "mandar_al_chat": {"texto": "lo que escribe en el chat", "enlace": "o la clave de un link de chat.yaml"},
    "reprogramar_inicio": {"hora": "19:25 o 2026-12-17T19:25, hora local del personaje",
                           "modo": "al_aire_en_espera (por defecto) o abrir_tarde", "fin": "mantener (por defecto) o correr"},
    "poner_tema": {"tema": "de qué habla hoy"},
    "quitar_tema": {},
    "silenciar": {"minutos": "10 por defecto, máximo 1440", "motivo": "opcional"},
    "pausar": {"que": "fila (por defecto), cerebro o solo_ordenes", "minutos": "10 por defecto, máximo 1440",
               "motivo": "opcional"},
    "reanudar": {"nombre": "opcional: solo ese freno; sin él quita todos"},
    "autorizar_autonomia": {"dias": "7 por defecto, máximo 30", "hasta": "o una fecha y hora local",
                            "via": "opcional: por dónde lo autorizó el manager"},
    "revocar_autonomia": {},
    "cortar_stream": {"motivo": "opcional"},
    "vaciar_fila": {},
    "olvidar_persona": {"persona_id": "la persona a olvidar"},
}


class Comandos:
    def __init__(self, p: "NucleoPersonaje"):
        self.p = p

    def recibir(self, *, clave: str, comando: str, args: dict | None = None, texto_original: str | None = None,
                autor: str = "manager_via_muse") -> dict:
        definicion = CATALOGO.get(comando)
        if definicion is None:
            raise Rechazado("comando_desconocido", f"no existe el comando «{comando}»")
        existente = self.p.db.uno("SELECT id FROM comandos WHERE clave_idempotencia = ?", (clave,))
        if existente:
            return self.obtener(existente["id"])
        cid = self.p.db.ejecutar(
            "INSERT INTO comandos (clave_idempotencia, autor, texto_original, comando, args, riesgo, estado, "
            " recibido_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (clave, autor, texto_original, comando, a_json(args or {}), definicion.riesgo,
             "esperando_confirmacion" if definicion.riesgo == "alto" else "recibido",
             self.p.reloj.ahora())).lastrowid
        if definicion.riesgo == "alto":
            return self.obtener(cid)
        return self._ejecutar(cid)

    def confirmar(self, comando_id: int) -> dict:
        fila = self.p.db.uno("SELECT estado FROM comandos WHERE id = ?", (comando_id,))
        if fila is None:
            raise NoEncontrado("comando", f"no existe el comando {comando_id}")
        if fila["estado"] != "esperando_confirmacion":
            return self.obtener(comando_id)
        self.p.db.ejecutar("UPDATE comandos SET confirmado_en = ? WHERE id = ?", (self.p.reloj.ahora(), comando_id))
        return self._ejecutar(comando_id)

    def _ejecutar(self, comando_id: int) -> dict:
        fila = self.p.db.uno("SELECT comando, args FROM comandos WHERE id = ?", (comando_id,))
        definicion = CATALOGO[fila["comando"]]
        self.p.db.ejecutar("UPDATE comandos SET estado = 'ejecutando' WHERE id = ?", (comando_id,))
        try:
            resultado: Any = definicion.manejador(self.p, de_json(fila["args"], {}), comando_id)
            estado_final = "hecho"
        except Rechazado as e:
            resultado, estado_final = {"codigo": e.codigo, "detalle": e.detalle}, "rechazado"
        except ErrorVtshow as e:
            resultado, estado_final = {"codigo": e.codigo, "detalle": e.detalle}, "fallido"
        self.p.db.ejecutar("UPDATE comandos SET estado = ?, resultado = ?, terminado_en = ? WHERE id = ?",
                           (estado_final, a_json(resultado), self.p.reloj.ahora(), comando_id))
        return self.obtener(comando_id)

    def obtener(self, comando_id: int) -> dict:
        fila = self.p.db.uno("SELECT * FROM comandos WHERE id = ?", (comando_id,))
        if fila is None:
            raise NoEncontrado("comando", f"no existe el comando {comando_id}")
        d = dict(fila)
        d["args"] = de_json(d["args"], {})
        d["resultado"] = de_json(d["resultado"])
        d["descripcion"] = CATALOGO[d["comando"]].descripcion
        return d
