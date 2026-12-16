"""Pedidos de canción: del chat a la cocina y de la cocina a la fila, sin aprobaciones.

    alguien pide → acuse por su nombre → cocina (una a la vez, FIFO) →
    lista → tarea «Canción» con su receta → cantada.

Se pide en lenguaje natural, como en el sistema actual (orden del manager,
2026-12-08): «quiero que cantes Amor eterno de Rocío Dúrcal», «¿te avientas
Pilates?», «me gustaría escuchar Eres mía». El «!» de los comandos viejos es
ruido: «!cancion X» sigue funcionando. La detección es determinista (palabras
de canto con frontera de palabra), así que funciona aunque el Cerebro no vea
el mensaje (ritmo concurrido) y se puede probar caso por caso. Lo que no es
pedido claro («me encanta cómo cantas», «canta una de Juan Gabriel») sigue al
Cerebro como plática, y ahí ella pregunta cuál.

Reglas del sistema actual: una canción que ya está en camino no se duplica
(«esa ya está en la fila»), la que ya cantó hoy no se repite, la que ya está
cocinada de otro día se canta sin volver a cocinarla; cada fan espera 5 min
entre pedidos y tiene a lo más 2 pendientes (el manager y el equipo no).

Si la cocina no encuentra la canción, se le pide el link a esa persona por su
nombre y el pedido espera ese link (un solo link pendiente por persona).
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..db import a_json
from ..errores import InvarianteRota, NoEncontrado
from ..personajes.biblia import normalizar
from ..recetas import elegir_frase
from ..reloj import MINUTO
from . import redacciones

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

_URL = re.compile(r"https?://\S+")
# Señales de pedido (sobre el texto normalizado: minúsculas, sin acentos). Gana la que aparece primero.
_SENALES = re.compile(
    r"(?<![a-z0-9])(?:"
    r"(?:quiero|quisiera|queremos|me gustaria|nos gustaria|podemos|puedo)\s+(?:escuchar|oir)"
    r"|te\s+(?:avientas|echas|sabes)|avientate|echate"
    r"|cantame|cantanos|cantate|cantala|cantarias|cantes|cantar|canta|cancion|song|cover|karaoke"
    r")(?![a-z0-9])")
# Lo que sigue a la señal y no es título.
_RELLENO_INICIAL = re.compile(r"^(?:\s*(?:por favor|porfa|plis|pls|xfa|tu|tú|me|nos|a mi|para mi|ahorita|"
                              r"la cancion de|la cancion|una cancion de|la de|el de|el tema de|esa de|la rola de|"
                              r"un cover de|cover de|karaoke de|de)\b[\s,:.-]*)+", re.IGNORECASE)
_RELLENO_FINAL = re.compile(r"[\s,.!¡?¿-]*(?:\b(?:por favor|porfa|plis|pls|xfa|porfis|si|sí|va|ok)\b"
                            r"[\s,.!¡?¿-]*)*$", re.IGNORECASE)
GENERICOS = {"algo", "lo que sea", "lo que quieras", "lo que tu quieras", "cualquiera", "una cancion", "una rola",
             "la que sea", "la que quieras", "nada", "otra", "otra vez", "de nuevo", "mas", "hoy", "ahorita",
             "bonito", "hermoso", "precioso", "bien", "muy bien", "padre", "chido", "genial", "increible",
             "mucho", "muy bonito", "tambien", "luego", "mas tarde", "en vivo", "conmigo", "juntos", "algo bonito"}
_SOLO_ARTISTA = re.compile(r"^(?:una|algo|alguna|algun|otra|las|los|cualquier)\b", re.IGNORECASE)
_COMENTARIO = re.compile(r"^(?:es|esta|estuvo|era|fue|quedo|que|bien|muy|super|tan|como|bonito|hermoso)\b",
                         re.IGNORECASE)
COOLDOWN_PEDIDO_MS = 5 * MINUTO
MAX_PENDIENTES_POR_FAN = 2
ROLES_SIN_LIMITE = ("manager", "equipo")
_DE = re.compile(r"^(.+?)\s+(?:de|by)\s+(.+)$", re.IGNORECASE)
_GUION = re.compile(r"^(.+?)\s+[-–]\s+(.+)$")

PRIORIDAD_COCINA_MANAGER = 1
PRIORIDAD_COCINA_CHAT = 5
CADUCIDAD_ACUSE_MS = 10 * MINUTO
PRIORIDAD_CANCION = {"ya": 2, "entre_bloques": 3, "al_cierre": 1}


def detectar(texto: str, nombre_personaje: str = "") -> str | None:
    """El pedido («Amor eterno de Rocío Dúrcal») si el mensaje pide una canción; si no, None.

    `nombre_personaje` es como le dicen en el chat: «cántame La Bikina, <nombre>» no lleva el nombre en el título.
    """
    original = re.sub(r"!(\w)", r"\1", (texto or "").strip())   # «!cancion» = «cancion»: el «!» es ruido
    if nombre_personaje:
        original = re.sub(rf"(?<!\w){re.escape(nombre_personaje)}(?!\w)", " ", original, flags=re.IGNORECASE)
    sin_url = _URL.sub(" ", original)
    normal = normalizar(sin_url)
    m = _SENALES.search(normal)
    if m is None:
        return None
    senal = m.group(0)
    if senal in ("cancion", "song") and not re.match(r"^\s*(?:cancion|song)\b", normal) and \
            not re.search(r"(?:pon|ponte|toca|quiero|quisiera|me gustaria)\s+(?:la |una |esta )?cancion", normal):
        return None   # «esa canción es hermosa» es plática sobre una canción, no un pedido
    if senal == "te sabes" and not normal.rstrip().endswith("?") and "?" not in sin_url:
        return None   # «te sabes» solo cuenta como pregunta-pedido: «¿te sabes Pilates?»
    # Lo que sigue a la señal, tomado del texto original (conserva mayúsculas y acentos).
    resto = _cortar_original(sin_url, normal, m.end())
    resto = resto.split("?")[0]
    resto = _RELLENO_INICIAL.sub("", resto)
    resto = _RELLENO_FINAL.sub("", resto).strip(" \"'«»“”:.,-")
    nresto = normalizar(resto)
    if not nresto or nresto in GENERICOS or _COMENTARIO.match(nresto) or _SOLO_ARTISTA.match(nresto):
        if _URL.search(original) and senal not in ("te sabes",):
            return _URL.search(original).group(0)   # «cántame esta» + link: el link es el pedido
        return None
    if len(nresto) > 80:
        return None   # un párrafo no es un título
    url = _URL.search(original)
    return f"{resto} {url.group(0)}" if url else resto


def _cortar_original(original: str, normal: str, fin_normal: int) -> str:
    """El texto original después de la posición `fin_normal` del normalizado (mismas palabras, otro formato)."""
    palabras_antes = len(normal[:fin_normal].split())
    partes = original.split()
    return " ".join(partes[palabras_antes:])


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

    pedido = detectar(texto, p.paquete.personaje.nombre_publico)
    if pedido is None:
        return None
    titulo, artista = partir(pedido)
    nombre = _nombre(p, persona_id)
    url_pedido = url.group(0) if url else None

    existente = None if url_pedido else _ya_conocida(p, titulo, artista)
    if existente is not None:
        en_camino = p.db.uno("SELECT id FROM pedidos_cancion WHERE cancion_id = ? AND estado IN "
                             "('recibido','espera_link','en_produccion','lista') ORDER BY creado_en LIMIT 1",
                             (existente["id"],))
        if en_camino:
            _decir(p, "cancion_ya_pedida", f"ya-pedida-{interaccion_id}", interaccion_id, nombre=nombre,
                   titulo=existente["titulo"])
            return en_camino["id"]
        if _cantada_hoy(p, existente["id"]):
            _decir(p, "cancion_ya_cantada", f"ya-cantada-{interaccion_id}", interaccion_id, nombre=nombre,
                   titulo=existente["titulo"])
            return None

    rol = p.db.valor("SELECT rol FROM personas WHERE id = ?", (p.comunidad.canonica(persona_id),))
    if rol not in ROLES_SIN_LIMITE:
        ultimo = p.db.valor("SELECT MAX(creado_en) FROM pedidos_cancion WHERE persona_id = ? AND origen = 'chat'",
                            (persona_id,))
        if ultimo is not None and ahora - ultimo < COOLDOWN_PEDIDO_MS:
            # En silencio, como el sistema actual: nada de promesas ni de regaños por cada mensaje.
            p.db.ejecutar("UPDATE interacciones SET estado_atencion = 'ignorado' WHERE id = ? "
                          "AND estado_atencion = 'nuevo'", (interaccion_id,))
            return None
        pendientes = p.db.valor("SELECT COUNT(*) FROM pedidos_cancion WHERE persona_id = ? AND estado IN "
                                "('recibido','espera_link','en_produccion','lista')", (persona_id,))
        if pendientes >= MAX_PENDIENTES_POR_FAN:
            _decir(p, "pedidos_de_mas", f"de-mas-{persona_id}-{ahora // (10 * MINUTO)}", interaccion_id,
                   nombre=nombre)
            return None

    with p.db.tx():
        if existente is not None and existente["estado"] == "lista":
            # Ya está cocinada de otro día: se canta sin volver a cocinarla.
            pedido_id = p.db.ejecutar(
                "INSERT INTO pedidos_cancion (persona_id, origen, texto_original, interaccion_id, cancion_id, estado, "
                " cuando, creado_en, actualizado_en) VALUES (?, 'chat', ?, ?, ?, 'lista', 'entre_bloques', ?, ?)",
                (persona_id, texto, interaccion_id, existente["id"], ahora, ahora)).lastrowid
        else:
            cancion_id = existente["id"] if existente is not None else p.db.ejecutar(
                "INSERT INTO canciones (titulo, artista, fuente_url, estado, creada_en) "
                "VALUES (?, ?, ?, 'en_cocina', ?)", (titulo, artista, url_pedido, ahora)).lastrowid
            pedido_id = p.db.ejecutar(
                "INSERT INTO pedidos_cancion (persona_id, origen, texto_original, interaccion_id, cancion_id, estado, "
                " cuando, creado_en, actualizado_en) VALUES (?, 'chat', ?, ?, ?, 'en_produccion', 'entre_bloques', "
                "?, ?)", (persona_id, texto, interaccion_id, cancion_id, ahora, ahora)).lastrowid
    _decir(p, "acuse_cancion", f"acuse-{pedido_id}", interaccion_id, nombre=nombre,
           titulo=existente["titulo"] if existente is not None else titulo)
    if existente is not None and existente["estado"] == "lista":
        encolar_cancion(p, dict(p.db.uno("SELECT * FROM pedidos_cancion WHERE id = ?", (pedido_id,))))
    elif existente is None or existente["estado"] != "en_cocina":
        if existente is not None:
            p.db.ejecutar("UPDATE canciones SET estado = 'en_cocina' WHERE id = ?", (existente["id"],))
        p.cocina_encolar(existente["id"] if existente is not None else cancion_id, PRIORIDAD_COCINA_CHAT)
    return pedido_id


def _ya_conocida(p: "NucleoPersonaje", titulo: str, artista: str | None) -> dict | None:
    """La canción si ya existe (en camino o cocinada): mismo título y, si se dio, mismo artista."""
    nt, na = normalizar(titulo), normalizar(artista or "")
    for c in p.db.todos("SELECT id, titulo, artista, estado FROM canciones WHERE estado IN "
                        "('pedida','en_cocina','espera_link','lista') ORDER BY (estado = 'lista') DESC, id DESC"):
        if normalizar(c["titulo"]) == nt and (not na or not c["artista"] or normalizar(c["artista"]) == na):
            return dict(c)
    return None


def _cantada_hoy(p: "NucleoPersonaje", cancion_id: int) -> bool:
    s = p.fila.sesion_con_voz()
    return bool(s and p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND cancion_id = ? AND tipo = 'cancion' "
                               "AND estado = 'hecha'", (s["id"], cancion_id)))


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
                  bpm: float | None = None, desfase_ms: int | None = None, guia_ref: str | None = None,
                  guia_sha256: str | None = None, genero: str | None = None, tramos: list[dict] | None = None,
                  letra: list[dict] | None = None, boca: dict | None = None,
                  genero_fuente: str = "cocina") -> int | None:
    """La cocina entregó: mezcla (al aire), voz guía y envolvente de la boca (solo mueven la boca), género,
    tramos y letra con tiempos. El género que puso el manager no se pisa nunca."""
    from . import canto
    ahora = p.reloj.ahora()
    with p.db.tx():
        c = p.db.uno("SELECT estado FROM canciones WHERE id = ?", (cancion_id,))
        if c is None:
            raise NoEncontrado("cancion", f"no existe la canción {cancion_id}")
        if c["estado"] != "lista":
            p.db.ejecutar(
                "UPDATE canciones SET estado = 'lista', archivo_ref = ?, sha256 = ?, duracion_ms = ?, bpm = ?, "
                "desfase_ms = ?, guia_ref = ?, guia_sha256 = ?, boca = ?, "
                "genero = CASE WHEN genero_fuente = 'manager' THEN genero ELSE COALESCE(?, genero) END, "
                "genero_fuente = CASE WHEN genero_fuente = 'manager' THEN genero_fuente "
                "WHEN ? IS NOT NULL THEN ? ELSE genero_fuente END, "
                "tramos = CASE WHEN genero_fuente = 'manager' OR ? IS NULL THEN tramos ELSE ? END, "
                "lista_en = ? WHERE id = ?",
                (archivo_ref, sha256, duracion_ms, bpm, desfase_ms, guia_ref, guia_sha256,
                 a_json(boca) if boca else None, genero, genero, genero_fuente,
                 a_json(tramos) if tramos else None, a_json(tramos) if tramos else None, ahora, cancion_id))
            if letra:
                canto.guardar_letra(p, cancion_id, letra)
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
