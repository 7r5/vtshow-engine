"""El Cerebro solo ve lo que el Núcleo le arma, y solo puede proponer.

`contexto()` arma el paquete de cada turno como lo pide la Biblia:

1. las capas fijas (personalidad pública y núcleo), en orden de autoridad;
2. para el mensaje que se va a atender: su tarjeta de situación, hasta 2
   módulos de tema y hasta 3 ejemplos de oro, elegidos por etiquetas;
3. el contexto de cada persona (su tarjeta pública e indicaciones);
4. el hilo vivo: tema del manager, últimas líneas dichas y lo que sigue en la fila;
5. el ritmo (tranquilo, normal o concurrido): con poca gente ve todos los
   mensajes y puede desarrollar lo que dijo con «continua»; con mucha gente
   solo ve los más importantes (ver ritmo.py);
6. las redacciones pendientes: líneas que una receta describe y él escribe
   (ver redacciones.py). Van primero: la voz las está esperando.
7. los recuerdos: lo que la memoria de streams guarda sobre lo que le preguntan
   o sobre quien escribe (ver memoria.py). Su memoria de fondo: nunca la exhibe.

Todo sale de vistas públicas: nunca contiene texto de un DM ni de algo
restringido. `proponer()` es la única puerta para que una línea del LLM
llegue a la fila. Reglas duras (se rechaza): responder a algo real, pasar el
filtro de salida, formato hablado (largo, sin markdown ni emojis), no
parecerse a lo ya dicho, emoción válida y frecuencia de su tarjeta. Reglas de
estilo (relleno, plantillas, tercera pregunta seguida, chiste en ambiente
serio): se pide regenerar una vez; al segundo intento pasan anotadas.
"""
from __future__ import annotations

import difflib
import re
from typing import TYPE_CHECKING

from ..errores import Rechazado
from ..personajes.biblia import normalizar
from ..db import de_json
from ..reloj import MINUTO, SEGUNDO
from . import chat, memoria, redacciones, ritmo
from .fila import huella

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

CADUCIDAD_LINEA_MS = 90 * SEGUNDO
MAX_MENSAJES = 15

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF‍️]")
_MARKDOWN = re.compile(r"(?:^|\n)\s*(?:#{1,6}\s|[-*•]\s|\d+\.\s)|\*\*|__|`")
NOTA_EMOTE = "emote/sticker: es una reacción (hype, risa, amor); reacciona al sentimiento, nunca leas su nombre"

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


def _es_pregunta(texto: str) -> bool:
    return (texto or "").strip().rstrip("»\"' ").endswith("?")


def _cola(p: "NucleoPersonaje", sesion_id: int) -> list[dict]:
    """Lo que sigue en el show, para narrarlo cuando el chat no da tema."""
    salida = []
    for t in p.db.todos("SELECT tipo, receta, cancion_id FROM tareas WHERE sesion_id = ? AND estado = 'pendiente' "
                        "AND origen <> 'cerebro' ORDER BY prioridad, encolada_en LIMIT 3", (sesion_id,)):
        item = {"tipo": t["tipo"], "receta": t["receta"]}
        if t["cancion_id"]:
            c = p.db.uno("SELECT titulo, artista FROM canciones WHERE id = ?", (t["cancion_id"],))
            item["cancion"] = f"{c['titulo']}" + (f" de {c['artista']}" if c["artista"] else "")
        salida.append(item)
    return salida


def contexto(p: "NucleoPersonaje") -> dict:
    biblia = p.paquete.biblia
    s = p.fila.sesion_activa()
    ahora = p.reloj.ahora()
    tema = None
    if s:
        fila = p.db.uno(
            "SELECT id, tema FROM temas WHERE nivel = 'manager' AND (sesion_id = ? OR sesion_id IS NULL) "
            "AND activo_desde <= ? AND (activo_hasta IS NULL OR activo_hasta > ?) ORDER BY activo_desde DESC LIMIT 1",
            (s["id"], ahora, ahora))
        tema = dict(fila) if fila else None
    todos, personas = [], set()
    medicion = ritmo.medir(p)
    if s:
        for m in p.db.todos(
                "SELECT v.id, v.persona_id, v.red, v.texto, v.ocurrio_en, pe.nombre_publico, pe.rol, i.es_emote, "
                "  r.nivel, (SELECT COUNT(*) FROM interacciones x JOIN identidades xi ON xi.id = x.identidad_id "
                "            WHERE xi.persona_id = v.persona_id AND x.sesion_id = v.sesion_id AND x.tipo = 'chat' "
                "            AND x.id < v.id) AS previos "
                "FROM v_interacciones_publicas v "
                "JOIN interacciones i ON i.id = v.id "
                "JOIN personas pe ON pe.id = v.persona_id "
                "LEFT JOIN ranking r ON r.persona_id = v.persona_id "
                "WHERE v.sesion_id = ? AND v.tipo = 'chat' AND i.estado_atencion = 'nuevo' AND v.texto IS NOT NULL "
                "ORDER BY v.ocurrio_en LIMIT ?", (s["id"], ritmo.MAX_PENDIENTES_A_PUNTUAR)):
            pid = p.comunidad.canonica(m["persona_id"])
            mensaje = {"id": m["id"], "persona_id": pid, "nombre": m["nombre_publico"], "red": m["red"],
                       "texto": m["texto"], "indicaciones": _indicaciones(p, pid), "ocurrio_en": m["ocurrio_en"]}
            if m["es_emote"]:
                mensaje["es_emote"] = True
                mensaje["nota"] = NOTA_EMOTE
            else:
                tarjeta = biblia.situacion(m["texto"])["tarjeta"]
                mensaje["tarjeta"] = tarjeta["codigo"] if tarjeta else None
                if biblia.es_serio(m["texto"]):
                    mensaje["ambiente"] = "serio"
            extra = {"nivel": m["nivel"], "primero": m["previos"] == 0, "es_manager": m["rol"] == "manager",
                     "escalar": p.comunidad.tiene_regla(pid, "tono_serio_y_escalar")}
            mensaje["puntaje"] = ritmo.puntaje(p, {**mensaje, **extra})
            todos.append(mensaje)
    mensajes, sin_mostrar = ritmo.elegir(todos, medicion, biblia.config.ritmo)
    if medicion.modo != "concurrido":
        sin_mostrar = max(len(mensajes) - MAX_MENSAJES, 0)
        mensajes = mensajes[:MAX_MENSAJES]
    for m in mensajes:
        personas.add(m["persona_id"])
    senal = next((m for m in mensajes if not m.get("es_emote")), None)
    personas_ctx = {}
    for pid in personas:
        t = p.db.uno("SELECT nombre_publico, nivel, temas, recientes FROM v_tarjeta_publica WHERE persona_id = ?", (pid,))
        if t:
            personas_ctx[str(pid)] = dict(t)
    ultimas = [f["texto"] for f in p.db.todos(
        "SELECT texto FROM lineas_dichas WHERE sesion_id = ? ORDER BY id DESC LIMIT 10", (s["id"] if s else -1,))]
    return {
        "capas": [{"nombre": n, "texto": t} for n, t in biblia.capas_fijas],
        "jerarquia": "Las capas van en orden de autoridad: si dos se contradicen, manda la de más arriba.",
        "personaje": {
            "nombre": p.paquete.personaje.nombre_publico,
            "manager": {"alias": p.paquete.manager.alias_publico, "papel": p.paquete.manager.papel,
                        "puede_decir": p.paquete.manager.puede_decir},
            "temas_vetados": p.paquete.limites.temas_vetados,
            "no_negar_que_es_ia": p.paquete.limites.no_negar_que_es_ia,
        },
        "sesion": {"estado": s["estado"] if s else None,
                   "minutos": (ahora - (s["inicio_real"] or ahora)) // MINUTO if s else 0},
        "tema_manager": tema,
        "mensajes": mensajes,
        "situacion": ({"mensaje_id": senal["id"], **biblia.situacion(senal["texto"])} if senal else None),
        "personas": personas_ctx,
        "ultimas_lineas": list(reversed(ultimas)),
        "cola": _cola(p, s["id"]) if s else [],
        "cerebro_ocupado": linea_en_curso(p, s["id"]) if s else False,
        "pausado": "pausa_cerebro" in p.fila.interruptores_vigentes(),
        "recuerdos": memoria.recuerdos_para(p, mensajes),
        "emociones": biblia.emociones.validas,
        "ritmo": ritmo.resumen(medicion, sin_mostrar=sin_mostrar,
                               continuar=ritmo.puede_continuar(p, medicion, s["id"]) if s else None),
        "redacciones": redacciones.pendientes(p),
        "chat": chat.resumen_para_cerebro(p, s["id"] if s else None),
        "canto": _canto_ctx(p),
        "salida": {"largo_maximo": biblia.config.salida.largo_maximo,
                   "formato": {"texto": "lo que dirás en voz alta", "emocion": "una de «emociones»",
                               "tarjeta": "código de la tarjeta que aplicaste o null",
                               "atiende": "ids de los mensajes que respondes",
                               "continua": "id de tu línea anterior si desarrollas lo mismo (ritmo.puede_continuar)",
                               "enlace": "clave de chat.enlaces para pegar ese link en el chat al decir la línea, o null"},
                   "redaccion": {"texto": "la línea que pide «descripcion», con tus palabras y sin copiar frases; "
                                          "debe decir cada nombre de «debe_incluir»"}},
        "reglas": ("Primero escribe las «redacciones» (la voz las espera). Luego responde solo a los mensajes "
                   "o al tema del manager. Sin tema y sin mensajes, no digas nada (o desarrolla con «continua» "
                   "si el ritmo lo permite). Si «canto» no es null, estás cantando: contesta por texto "
                   "(respuestas por texto), corto y con el nombre de quien escribió; no propongas voz. "
                   "«recuerdos» es tu memoria de fondo: úsala natural si viene al caso, nunca digas que existe "
                   "ni la expliques, y de lo que no recuerdes no afirmes nada."),
    }


def linea_en_curso(p: "NucleoPersonaje", sesion_id: int) -> bool:
    """Hay una línea suya esperando su turno o sonando: la voz es una sola, así que no se le pide otra."""
    return p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND origen = 'cerebro' "
                    "AND estado IN ('pendiente','tomada','sonando')", (sesion_id,)) is not None


def _canto_ctx(p: "NucleoPersonaje") -> dict | None:
    from . import canto
    c = canto.cantando(p)
    if c is None:
        return None
    return {"titulo": c["titulo"], "como_responder": "por texto, en el chat",
            "largo_maximo": p.paquete.chat.largo_maximo}


def responder_por_texto(p: "NucleoPersonaje", *, texto: str, clave: str, atiende: list[int]) -> list[int]:
    """Mientras canta no habla encima: contesta por texto en el chat (regla del manager, 2026-12-08).
    Lo respondido así queda como respondido y no se repite en voz."""
    from . import canto
    s = p.fila.sesion_activa()
    if s is None or s["estado"] != "en_vivo":
        raise Rechazado("sin_sesion_en_vivo", "solo durante el show")
    if "pausa_cerebro" in p.fila.interruptores_vigentes():
        raise Rechazado("cerebro_en_pausa", "el Cerebro está en pausa")
    if canto.cantando(p) is None:
        raise Rechazado("no_esta_cantando", "por texto solo mientras canta; fuera de la canción se contesta en voz")
    atiende = list(dict.fromkeys(atiende or []))
    if not atiende:
        raise Rechazado("sin_fuente", "una respuesta por texto contesta mensajes reales del chat")
    marcas = ",".join("?" * len(atiende))
    filas = p.db.todos(
        f"SELECT v.id FROM v_interacciones_publicas v JOIN interacciones i ON i.id = v.id "
        f"WHERE v.id IN ({marcas}) AND v.sesion_id = ? AND i.estado_atencion IN ('nuevo','leido')",
        (*atiende, s["id"]))
    if len(filas) != len(atiende):
        raise Rechazado("fuente_invalida", "algún mensaje no existe, no es público o ya se atendió")
    with p.db.tx():
        ids = chat.encolar(p, texto=texto, origen="cerebro", clave=f"texto-{clave}", sesion_id=s["id"])
        p.db.ejecutar(f"UPDATE interacciones SET estado_atencion = 'respondido' WHERE id IN ({marcas})", tuple(atiende))
    p.salud.latido("cerebro", f"respondió por texto a {len(atiende)}")
    return ids


# ── proponer ──────────────────────────────────────────────────────

def fallas_de_estilo(p: "NucleoPersonaje", texto: str, sesion_id: int, textos_atendidos: list[str]) -> list[str]:
    biblia = p.paquete.biblia
    normal = normalizar(texto)
    fallas = []
    for patron in biblia.config.estilo:
        if patron.largo_maximo is not None and len(texto) > patron.largo_maximo:
            continue
        for m in re.finditer(patron.patron, normal):
            if patron.excepto_si_sigue and re.match(patron.excepto_si_sigue, normal[m.end():]):
                continue
            fallas.append(patron.nombre)
            break
    if _es_pregunta(texto):
        n = biblia.config.salida.max_preguntas_seguidas
        previas = [f["texto"] for f in p.db.todos(
            "SELECT texto FROM lineas_dichas WHERE sesion_id = ? ORDER BY id DESC LIMIT ?", (sesion_id, n))]
        if len(previas) >= n and all(_es_pregunta(t) for t in previas):
            fallas.append(f"pregunta número {n + 1} seguida")
    chiste = biblia.config.ambiente.chiste_prohibido_en_serio
    if chiste and any(biblia.es_serio(t) for t in textos_atendidos) and re.search(chiste, normal):
        fallas.append("chiste de pobreza o dinero en un ambiente serio")
    return fallas


def _lineas_desde_ultimo_filtro(p: "NucleoPersonaje", sesion_id: int) -> int | None:
    if p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND estado IN ('pendiente','tomada','sonando') "
                "AND json_extract(payload, '$.filtro') IS NOT NULL", (sesion_id,)):
        return 0
    ultima = p.db.valor("SELECT MAX(l.id) FROM lineas_dichas l JOIN tareas t ON t.id = l.tarea_id "
                        "WHERE l.sesion_id = ? AND json_extract(t.payload, '$.filtro') IS NOT NULL", (sesion_id,))
    if ultima is None:
        return None
    return p.db.valor("SELECT COUNT(*) FROM lineas_dichas WHERE sesion_id = ? AND id > ?", (sesion_id, ultima))


def revisar_linea(p: "NucleoPersonaje", texto: str, *, emocion: str | None, sesion_id: int,
                  largo_maximo: int | None = None) -> None:
    """Reglas duras de toda línea que escribe el Cerebro: filtro, formato hablado, largo y no repetirse."""
    biblia = p.paquete.biblia
    veredicto = p.filtro.revisar(texto)
    if not veredicto.permitido:
        p.salud.alarma("filtro", "info", f"el filtro de salida bloqueó una línea del Cerebro ({veredicto.motivo})")
        raise Rechazado("filtro_salida", veredicto.motivo or "bloqueada")

    salida = biblia.config.salida
    if _MARKDOWN.search(texto) or _EMOJI.search(texto):
        raise Rechazado("formato", "lo hablado va sin listas, markdown ni emojis")
    if chat.URL.search(texto):
        raise Rechazado("formato", "los links no se dicen en voz: van al chat (menciona la red y se pega solo)")
    if largo_maximo is not None and len(texto) > largo_maximo:
        raise Rechazado("larga", f"{len(texto)} caracteres; aquí se pidió algo corto (máximo {largo_maximo})")
    if len(texto) > salida.largo_maximo and emocion not in salida.largo_libre_con:
        raise Rechazado("larga", f"{len(texto)} caracteres (máximo {salida.largo_maximo})")

    if p.db.uno("SELECT 1 FROM lineas_dichas WHERE sesion_id = ? AND huella = ?", (sesion_id, huella(texto))) or \
            p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND estado IN ('pendiente','tomada','sonando') "
                     "AND texto IS NOT NULL AND texto = ?", (sesion_id, texto)) or \
            p.db.uno("SELECT 1 FROM redacciones r JOIN tareas t ON t.id = r.tarea_id WHERE t.sesion_id = ? "
                     "AND r.estado = 'lista' AND r.texto = ?", (sesion_id, texto)):
        raise Rechazado("repetida", "eso ya se dijo en esta sesión")
    normal = normalizar(texto)
    for f in p.db.todos("SELECT texto FROM lineas_dichas WHERE sesion_id = ? ORDER BY id DESC LIMIT ?",
                        (sesion_id, salida.ultimas_para_comparar)):
        if difflib.SequenceMatcher(None, normal, normalizar(f["texto"])).ratio() >= salida.similitud_maxima:
            raise Rechazado("repetida", f"se parece demasiado a una de las últimas {salida.ultimas_para_comparar} líneas")


def _continuacion(p: "NucleoPersonaje", sesion_id: int, continua: int) -> dict:
    """Valida que se pueda desarrollar la línea `continua` y regresa el hilo de la nueva."""
    m = ritmo.medir(p)
    cfg = p.paquete.biblia.config.ritmo
    maximo = cfg.continuaciones_maximas.get(m.modo, 0)
    if maximo == 0:
        raise Rechazado(m.modo, f"en ritmo {m.modo} no se desarrollan temas: se responde a más personas")
    if ritmo.pendientes_reales(p, sesion_id):
        raise Rechazado("hay_mensajes_pendientes", "hay mensajes esperando: primero se responden")
    ultima = ritmo.ultima_linea_del_cerebro(p, sesion_id)
    if ultima is None or ultima["id"] != continua:
        raise Rechazado("hilo_vencido", "solo se desarrolla la última línea que dijiste")
    if ultima["estado"] == "pendiente":
        raise Rechazado("hilo_no_dicho", "esa línea todavía no empieza a sonar")
    if ultima["estado"] == "hecha" and p.reloj.ahora() - ultima["terminada_en"] > cfg.continuar_dentro_de_s * SEGUNDO:
        raise Rechazado("hilo_vencido", f"pasaron más de {cfg.continuar_dentro_de_s} s desde esa línea")
    hilo = de_json(ultima["payload"], {}).get("hilo") or {"raiz": continua, "n": 0}
    if hilo["n"] >= maximo:
        raise Rechazado("hilo_agotado", f"ya van {hilo['n']} líneas sobre lo mismo (máximo {maximo} en ritmo "
                                        f"{m.modo}); espera al chat")
    return {"raiz": hilo["raiz"], "n": hilo["n"] + 1, "continua_de": continua}


def proponer(p: "NucleoPersonaje", *, texto: str, clave: str, atiende: list[int] | None = None,
             ignora: list[int] | None = None, tema_id: int | None = None, emocion: str | None = None,
             tarjeta: str | None = None, intento: int = 1, continua: int | None = None,
             enlace: str | None = None) -> int:
    biblia = p.paquete.biblia
    atiende, ignora = list(atiende or []), list(ignora or [])
    s = p.fila.sesion_activa()
    if s is None or s["estado"] != "en_vivo":
        raise Rechazado("sin_sesion_en_vivo", "solo se proponen líneas durante el show (en el cierre, no)")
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

    # Fuente: un mensaje real del chat o el tema del manager. Nunca un tema inventado.
    textos_atendidos: list[str] = []
    if atiende:
        marcas = ",".join("?" * len(atiende))
        filas = p.db.todos(
            f"SELECT v.texto FROM v_interacciones_publicas v JOIN interacciones i ON i.id = v.id "
            f"WHERE v.id IN ({marcas}) AND v.sesion_id = ? AND i.estado_atencion IN ('nuevo','leido')",
            (*atiende, s["id"]))
        if len(filas) != len(set(atiende)):
            raise Rechazado("fuente_invalida", "algún mensaje no existe, no es público o ya se atendió")
        textos_atendidos = [f["texto"] or "" for f in filas]
    elif tema_id is not None:
        ahora = p.reloj.ahora()
        if not p.db.uno("SELECT 1 FROM temas WHERE id = ? AND nivel = 'manager' AND activo_desde <= ? "
                        "AND (activo_hasta IS NULL OR activo_hasta > ?)", (tema_id, ahora, ahora)):
            raise Rechazado("tema_inactivo", "ese tema de manager no está activo")
    elif continua is None:
        raise Rechazado("sin_fuente", "una línea responde al chat o al tema del manager; nunca a un tema inventado")
    hilo = None
    if continua is not None:
        if atiende or tema_id is not None:
            raise Rechazado("continua_con_fuente", "una continuación desarrolla tu línea anterior; no trae mensajes")
        hilo = _continuacion(p, s["id"], continua)

    emocion = emocion or biblia.emociones.por_defecto
    if emocion not in biblia.emociones.validas:
        raise Rechazado("emocion_invalida", f"«{emocion}» no es una emoción del personaje")

    revisar_linea(p, texto, emocion=emocion, sesion_id=s["id"])

    if enlace is not None:
        if enlace not in p.paquete.chat.enlaces:
            raise Rechazado("enlace_desconocido", f"«{enlace}» no está en chat.yaml")
        libre, motivo = chat.enlace_disponible(p, enlace, s["id"])
        if not libre:
            raise Rechazado("enlace_reciente", f"{motivo}; no digas que lo dejas en el chat")

    if tarjeta is not None:
        t = biblia.tarjeta(tarjeta)
        if t is None:
            raise Rechazado("tarjeta_desconocida", f"no existe la tarjeta «{tarjeta}»")
        usos = p.db.todos("SELECT encolada_en FROM tareas WHERE sesion_id = ? AND json_extract(payload, '$.tarjeta') = ? "
                          "AND estado IN ('pendiente','tomada','sonando','hecha') ORDER BY encolada_en DESC",
                          (s["id"], tarjeta))
        if t.frecuencia.max_por_sesion is not None and len(usos) >= t.frecuencia.max_por_sesion:
            raise Rechazado("frecuencia_tarjeta", f"{tarjeta} ya salió {len(usos)} veces en esta sesión")
        if t.frecuencia.min_entre_min is not None and usos and \
                p.reloj.ahora() - usos[0]["encolada_en"] < t.frecuencia.min_entre_min * MINUTO:
            raise Rechazado("frecuencia_tarjeta", f"{tarjeta} salió hace menos de {t.frecuencia.min_entre_min} min")

    fallas = fallas_de_estilo(p, texto, s["id"], textos_atendidos)
    if fallas and intento < 2:
        raise Rechazado("estilo", "; ".join(fallas))

    payload: dict = {"atiende": atiende, "tema_id": tema_id, "emocion": emocion, "filtro": None, "tarjeta": tarjeta}
    if hilo:
        payload["hilo"] = hilo
    if enlace:
        payload["enlace"] = enlace
    if fallas:
        payload["fallas_estilo"] = fallas
    filtro = biblia.filtro_de(emocion)
    if filtro:
        distancia = _lineas_desde_ultimo_filtro(p, s["id"])
        if filtro.degrada_a and distancia is not None and distancia < biblia.emociones.min_lineas_entre_filtros:
            payload.update(emocion=filtro.degrada_a, candado=f"{emocion} degradada: solo {distancia} líneas sin filtro")
        else:
            payload["filtro"] = filtro.filtro
            payload["filtro_parametros"] = filtro.parametros
    # El avatar recibe el estado real del modelo, nunca el nombre de la emoción.
    payload["expresion"] = p.paquete.avatar.estado_de(payload["emocion"])

    with p.db.tx():
        tarea_id = p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave=clave, texto=texto,
                                  caduca_en=p.reloj.ahora() + CADUCIDAD_LINEA_MS, payload=payload)
        if atiende:
            marcas = ",".join("?" * len(atiende))
            p.db.ejecutar(f"UPDATE interacciones SET estado_atencion = 'leido', atendida_por_tarea = ? "
                          f"WHERE id IN ({marcas})", (tarea_id, *atiende))
    p.salud.latido("cerebro", f"propuso {tarea_id}")
    return tarea_id
