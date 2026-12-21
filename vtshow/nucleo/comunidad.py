"""Comunidad: personas canónicas multi-red, interacciones, temas, cumpleaños y reglas.

Es el módulo que comparten el stream y Muse. Muse registra lo que pasa en
redes; la ingesta registra lo que pasa en vivo. La visibilidad de cada
interacción la decide el esquema a partir de su tipo: un DM es privado
aunque el cliente diga otra cosa.
"""
from __future__ import annotations

from datetime import datetime

from ..db import Base, a_json, de_json
from ..errores import InvarianteRota, NoEncontrado
from ..reloj import Reloj, DIA

TIPOS_PRIVADOS = ("dm", "whisper")
RETENCION_PRIVADA_MS = 30 * DIA
NOMBRE_OLVIDADA = "persona olvidada"     # lo que queda de una persona tras `olvidar()`; no vuelve al ranking


class Comunidad:
    def __init__(self, db: Base, reloj: Reloj, tz):
        self.db = db
        self.reloj = reloj
        self.tz = tz

    # ── personas e identidades ────────────────────────────────────

    def canonica(self, persona_id: int) -> int:
        vistos = set()
        actual = persona_id
        while True:
            fila = self.db.uno("SELECT fusionada_en FROM personas WHERE id = ?", (actual,))
            if fila is None:
                raise NoEncontrado("persona", f"no existe la persona {persona_id}")
            if fila["fusionada_en"] is None or actual in vistos:
                return actual
            vistos.add(actual)
            actual = fila["fusionada_en"]

    def crear_persona(self, nombre_publico: str, rol: str = "fan") -> int:
        ahora = self.reloj.ahora()
        cur = self.db.ejecutar(
            "INSERT INTO personas (nombre_publico, rol, desde, creada_en) VALUES (?, ?, ?, ?)",
            (nombre_publico.strip(), rol, ahora, ahora))
        return cur.lastrowid

    def identidad(self, red: str, id_plataforma: str, usuario: str | None, nombre: str | None = None,
                  persona_id: int | None = None) -> tuple[int, int]:
        """Encuentra o crea la identidad; regresa (identidad_id, persona canónica)."""
        with self.db.tx():
            fila = self.db.uno("SELECT id, persona_id, usuario FROM identidades WHERE red = ? AND id_plataforma = ?",
                               (red, id_plataforma))
            if fila:
                if usuario and usuario != fila["usuario"]:
                    self.db.ejecutar("UPDATE identidades SET usuario = ? WHERE id = ?", (usuario, fila["id"]))
                return fila["id"], self.canonica(fila["persona_id"])
            if persona_id is None:
                persona_id = self.crear_persona(nombre or usuario or id_plataforma)
            cur = self.db.ejecutar(
                "INSERT INTO identidades (persona_id, red, id_plataforma, usuario, creada_en) VALUES (?, ?, ?, ?, ?)",
                (persona_id, red, id_plataforma, usuario, self.reloj.ahora()))
            return cur.lastrowid, self.canonica(persona_id)

    def vincular(self, identidad_a: int, identidad_b: int, estado: str, evidencia: str,
                 decidido_por: str) -> None:
        a, b = sorted((identidad_a, identidad_b))
        if a == b:
            raise InvarianteRota("vinculo_consigo_misma", "una identidad no se vincula consigo misma")
        with self.db.tx():
            self.db.ejecutar(
                "INSERT INTO vinculos_identidad (identidad_a, identidad_b, estado, evidencia, decidido_por, creado_en) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (identidad_a, identidad_b) DO UPDATE SET "
                "estado = excluded.estado, evidencia = excluded.evidencia, decidido_por = excluded.decidido_por",
                (a, b, estado, evidencia, decidido_por, self.reloj.ahora()))
            if estado == "confirmado":
                pa = self.canonica(self.db.valor("SELECT persona_id FROM identidades WHERE id = ?", (a,)))
                pb = self.canonica(self.db.valor("SELECT persona_id FROM identidades WHERE id = ?", (b,)))
                if pa != pb:
                    self.fusionar(destino=min(pa, pb), origen=max(pa, pb))

    def fusionar(self, destino: int, origen: int) -> None:
        """Une dos personas: la de id menor (la más antigua) queda como canónica."""
        with self.db.tx():
            self.db.ejecutar("UPDATE identidades SET persona_id = ? WHERE persona_id = ?", (destino, origen))
            self.db.ejecutar("UPDATE OR IGNORE temas_fan SET persona_id = ? WHERE persona_id = ?", (destino, origen))
            self.db.ejecutar("DELETE FROM temas_fan WHERE persona_id = ?", (origen,))
            self.db.ejecutar("UPDATE reglas_fan SET persona_id = ? WHERE persona_id = ?", (destino, origen))
            self.db.ejecutar("UPDATE pendientes_fan SET persona_id = ? WHERE persona_id = ?", (destino, origen))
            self.db.ejecutar("UPDATE OR IGNORE pedidos_cancion SET persona_id = ? WHERE persona_id = ?", (destino, origen))
            if not self.db.uno("SELECT 1 FROM cumpleanos WHERE persona_id = ?", (destino,)):
                self.db.ejecutar("UPDATE cumpleanos SET persona_id = ? WHERE persona_id = ?", (destino, origen))
            # Una persona se saluda una vez por sesión: si ambas ya llegaron, queda la llegada más antigua.
            for l in self.db.todos("SELECT id, sesion_id FROM llegadas WHERE persona_id = ?", (origen,)):
                if self.db.uno("SELECT 1 FROM llegadas WHERE sesion_id = ? AND persona_id = ?", (l["sesion_id"], destino)):
                    self.db.ejecutar("DELETE FROM llegadas WHERE id = ? AND saludada_en IS NULL", (l["id"],))
                else:
                    self.db.ejecutar("UPDATE llegadas SET persona_id = ? WHERE id = ?", (destino, l["id"]))
            self.db.ejecutar("UPDATE personas SET fusionada_en = ? WHERE id = ?", (destino, origen))

    def persona(self, persona_id: int) -> dict:
        pid = self.canonica(persona_id)
        p = dict(self.db.uno("SELECT id, nombre_publico, rol, desde, notas_internas FROM personas WHERE id = ?", (pid,)))
        p["identidades"] = [dict(f) for f in self.db.todos(
            "SELECT id, red, id_plataforma, usuario FROM identidades WHERE persona_id = ?", (pid,))]
        p["temas"] = [f["tema"] for f in self.db.todos("SELECT tema FROM temas_fan WHERE persona_id = ?", (pid,))]
        c = self.db.uno("SELECT dia, mes FROM cumpleanos WHERE persona_id = ?", (pid,))
        p["cumpleanos"] = dict(c) if c else None
        p["reglas"] = self.reglas_vigentes(pid)
        r = self.db.uno("SELECT puntos, nivel FROM ranking WHERE persona_id = ?", (pid,))
        p["puntos"] = r["puntos"] if r else None
        p["nivel"] = r["nivel"] if r else None
        return p

    def buscar(self, texto: str, limite: int = 20) -> list[dict]:
        patron = f"%{texto.strip()}%"
        filas = self.db.todos(
            "SELECT DISTINCT p.id, p.nombre_publico, p.rol FROM personas p "
            "LEFT JOIN identidades i ON i.persona_id = p.id "
            "WHERE p.fusionada_en IS NULL AND (p.nombre_publico LIKE ? OR i.usuario LIKE ?) "
            "ORDER BY p.nombre_publico LIMIT ?", (patron, patron, limite))
        return [dict(f) for f in filas]

    def renombrar(self, persona_id: int, nombre_publico: str) -> None:
        self.db.ejecutar("UPDATE personas SET nombre_publico = ? WHERE id = ?",
                         (nombre_publico.strip(), self.canonica(persona_id)))

    def marcar_manager(self, persona_id: int, alias_publico: str) -> None:
        """El manager se registra como tal y al aire se le dice por su alias, nunca por su usuario."""
        self.db.ejecutar("UPDATE personas SET rol = 'manager', nombre_publico = ? WHERE id = ? "
                         "AND (rol <> 'manager' OR nombre_publico <> ?)",
                         (alias_publico, self.canonica(persona_id), alias_publico))

    def poner_rol(self, persona_id: int, rol: str) -> None:
        self.db.ejecutar("UPDATE personas SET rol = ? WHERE id = ?", (rol, self.canonica(persona_id)))

    # ── interacciones ─────────────────────────────────────────────

    def registrar_interaccion(self, *, identidad_id: int, red: str, mensaje_id: str, tipo: str,
                              texto: str | None, registrada_por: str, ocurrio_en: int | None = None,
                              sesion_id: int | None = None, url: str | None = None, hilo_ref: str | None = None,
                              restringida: bool = False, clasificacion: str | None = None,
                              es_emote: bool = False) -> tuple[int, bool]:
        """Idempotente por (red, mensaje_id). Regresa (id, es_nueva)."""
        ahora = self.reloj.ahora()
        ocurrio = ocurrio_en or ahora
        borrar = ocurrio + RETENCION_PRIVADA_MS if tipo in TIPOS_PRIVADOS and texto else None
        cur = self.db.ejecutar(
            "INSERT INTO interacciones (identidad_id, red, mensaje_id, tipo, restringida, texto, url, hilo_ref, "
            " sesion_id, clasificacion, registrada_por, ocurrio_en, registrada_en, borrar_texto_en, es_emote) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (red, mensaje_id) DO NOTHING",
            (identidad_id, red, mensaje_id, tipo, int(restringida), texto, url, hilo_ref, sesion_id,
             clasificacion, registrada_por, ocurrio, ahora, borrar, int(es_emote)))
        if cur.rowcount == 0:
            return self.db.valor("SELECT id FROM interacciones WHERE red = ? AND mensaje_id = ?", (red, mensaje_id)), False
        return cur.lastrowid, True

    def restringir_interacciones_de(self, persona_id: int) -> int:
        """Aplica `no_recordar` a lo ya guardado: borra texto y url de las interacciones de la
        persona y las marca restringidas (la misma limpieza que `olvidar()` hace sobre las
        interacciones, sin borrar temas ni reglas). Regresa cuántas traían texto o url."""
        pid = self.canonica(persona_id)
        cur = self.db.ejecutar(
            "UPDATE interacciones SET texto = NULL, url = NULL, restringida = 1 "
            "WHERE identidad_id IN (SELECT id FROM identidades WHERE persona_id = ?) "
            "AND (texto IS NOT NULL OR url IS NOT NULL)", (pid,))
        return cur.rowcount

    def purgar_textos_vencidos(self) -> int:
        cur = self.db.ejecutar(
            "UPDATE interacciones SET texto = NULL WHERE texto IS NOT NULL AND borrar_texto_en IS NOT NULL "
            "AND borrar_texto_en <= ?", (self.reloj.ahora(),))
        return cur.rowcount

    # ── ranking ───────────────────────────────────────────────────

    def recalcular_ranking(self, cfg) -> int:
        """Recalcula el ranking entero con la fórmula del personaje (`cfg`, el
        `RankingYaml` de su `comunidad.yaml`); el motor solo ejecuta esos números.

        Espejo del ranking.py del sistema actual sobre las tablas de aquí, por
        persona canónica: cuentan como comentario solo los tipos que el
        personaje lista en su `comunidad.yaml` (`tipos_comentario`) y el chat,
        hasta el tope por sesión del personaje (`chat_tope_por_sesion`); las de
        tipo «respuesta_hilo» cuentan con su propio peso y los demás tipos no
        cuentan como comentario (decisión del manager, #122); un «post distinto»
        es una URL distinta en la misma red; un «día activo» es un día con
        interacciones en la zona horaria del personaje. Quedan fuera quien no
        sea fan y quien tenga vigente la regla «no_es_fan» (en el sistema actual:
        manager, equipo y la propia VTuber, por su rol). Determinista: con los
        mismos datos, la tabla queda igual. Regresa cuántos fans quedaron.
        """
        agg: dict[int, dict] = {}
        for f in self.db.todos(
                "SELECT idn.persona_id AS persona_id, i.tipo, i.red, i.url, i.ocurrio_en, i.clasificacion, i.sesion_id "
                "FROM interacciones i JOIN identidades idn ON idn.id = i.identidad_id"):
            pid = self.canonica(f["persona_id"])
            e = agg.setdefault(pid, {"comentarios": 0, "respuestas_hilo": 0, "posts": set(),
                                     "dias": set(), "positivos": 0, "negativos": 0,
                                     "chat_por_sesion": {}})
            if f["tipo"] == "respuesta_hilo":
                e["respuestas_hilo"] += 1
            elif f["tipo"] in cfg.tipos_comentario:
                e["comentarios"] += 1
            elif f["tipo"] == "chat":
                # El chat cuenta como comentario, pero con tope por sesión: sin
                # tope, diez mensajes en una sola sesión ya daban el nivel máximo.
                # El chat sin sesión (fuera de un stream) comparte un solo tope.
                vistos = e["chat_por_sesion"].get(f["sesion_id"], 0) + 1
                e["chat_por_sesion"][f["sesion_id"]] = vistos
                if vistos <= cfg.chat_tope_por_sesion:
                    e["comentarios"] += 1
            if f["url"]:
                e["posts"].add((f["red"], f["url"]))
            e["dias"].add(datetime.fromtimestamp(f["ocurrio_en"] / 1000, self.tz).date())
            if f["clasificacion"] == "positivo":
                e["positivos"] += 1
            elif f["clasificacion"] in cfg.negativos:
                e["negativos"] += 1
        ahora = self.reloj.ahora()
        with self.db.tx():
            self.db.ejecutar("DELETE FROM ranking")
            n = 0
            for pid in sorted(agg):
                p = self.db.uno("SELECT rol, nombre_publico FROM personas WHERE id = ?", (pid,))
                # Una persona olvidada no vuelve al ranking: `olvidar()` borró su fila y recalcularla
                # (sus interacciones siguen ahí, sin texto) deshacería el olvido.
                if (p is None or p["rol"] != "fan" or p["nombre_publico"] == NOMBRE_OLVIDADA
                        or self.tiene_regla(pid, "no_es_fan")):
                    continue
                e = agg[pid]
                puntos = cfg.calcular(comentarios=e["comentarios"], respuestas_hilo=e["respuestas_hilo"],
                                      posts_distintos=len(e["posts"]), dias_activos=len(e["dias"]),
                                      positivos=e["positivos"], negativos=e["negativos"])
                self.db.ejecutar(
                    "INSERT INTO ranking (persona_id, puntos, nivel, calculado_en) VALUES (?, ?, ?, ?)",
                    (pid, puntos, cfg.nivel_para(puntos), ahora))
                n += 1
        return n

    # ── lo que el personaje sabe de cada fan ──────────────────────

    def agregar_tema(self, persona_id: int, tema: str, fuente_interaccion_id: int) -> None:
        self.db.ejecutar(
            "INSERT INTO temas_fan (persona_id, tema, fuente_interaccion_id, creado_en) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (persona_id, tema) DO NOTHING",
            (self.canonica(persona_id), tema.strip(), fuente_interaccion_id, self.reloj.ahora()))

    def poner_cumpleanos(self, persona_id: int, dia: int, mes: int, fuente_interaccion_id: int | None = None) -> bool:
        """La primera fecha es definitiva. Regresa False si ya había una."""
        cur = self.db.ejecutar(
            "INSERT INTO cumpleanos (persona_id, dia, mes, fuente_interaccion_id, registrado_en) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (persona_id) DO NOTHING",
            (self.canonica(persona_id), dia, mes, fuente_interaccion_id, self.reloj.ahora()))
        return bool(cur.rowcount)

    def cumple_hoy(self, persona_id: int) -> bool:
        c = self.db.uno("SELECT dia, mes FROM cumpleanos WHERE persona_id = ?", (self.canonica(persona_id),))
        if c is None:
            return False
        hoy = datetime.fromtimestamp(self.reloj.ahora() / 1000, self.tz)
        return hoy.day == c["dia"] and hoy.month == c["mes"]

    def agregar_regla(self, persona_id: int, tipo: str, parametros: dict | None = None, *, secreta: bool = True,
                      creada_por: str = "muse", vigente_hasta: int | None = None) -> int:
        ahora = self.reloj.ahora()
        cur = self.db.ejecutar(
            "INSERT INTO reglas_fan (persona_id, tipo, parametros, secreta, vigente_desde, vigente_hasta, "
            " creada_por, creada_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (self.canonica(persona_id), tipo, a_json(parametros or {}), int(secreta), ahora, vigente_hasta,
             creada_por, ahora))
        return cur.lastrowid

    def reglas_vigentes(self, persona_id: int) -> list[dict]:
        ahora = self.reloj.ahora()
        filas = self.db.todos(
            "SELECT id, tipo, parametros, secreta FROM reglas_fan WHERE persona_id = ? AND vigente_desde <= ? "
            "AND (vigente_hasta IS NULL OR vigente_hasta > ?)", (self.canonica(persona_id), ahora, ahora))
        return [{"id": f["id"], "tipo": f["tipo"], "parametros": de_json(f["parametros"], {}),
                 "secreta": bool(f["secreta"])} for f in filas]

    def tiene_regla(self, persona_id: int, tipo: str) -> bool:
        return any(r["tipo"] == tipo for r in self.reglas_vigentes(persona_id))

    def agregar_pendiente(self, persona_id: int, tipo: str, descripcion: str, recordar_al_aire: bool = True) -> int:
        cur = self.db.ejecutar(
            "INSERT INTO pendientes_fan (persona_id, tipo, descripcion, recordar_al_aire, creado_en) "
            "VALUES (?, ?, ?, ?, ?)",
            (self.canonica(persona_id), tipo, descripcion, int(recordar_al_aire), self.reloj.ahora()))
        return cur.lastrowid

    def olvidar(self, persona_id: int) -> None:
        """Borra lo que se sabe de alguien; solo queda el registro mínimo de que se pidió."""
        pid = self.canonica(persona_id)
        with self.db.tx():
            self.db.ejecutar("DELETE FROM temas_fan WHERE persona_id = ?", (pid,))
            self.db.ejecutar("DELETE FROM cumpleanos WHERE persona_id = ?", (pid,))
            self.db.ejecutar("DELETE FROM reglas_fan WHERE persona_id = ?", (pid,))
            self.db.ejecutar("DELETE FROM ranking WHERE persona_id = ?", (pid,))
            self.db.ejecutar("UPDATE pendientes_fan SET estado = 'cancelado' WHERE persona_id = ? AND estado <> 'cumplido'", (pid,))
            self.db.ejecutar(
                "UPDATE interacciones SET texto = NULL, url = NULL, restringida = 1 "
                "WHERE identidad_id IN (SELECT id FROM identidades WHERE persona_id = ?)", (pid,))
            self.db.ejecutar("UPDATE personas SET nombre_publico = ?, notas_internas = NULL "
                             "WHERE id = ?", (NOMBRE_OLVIDADA, pid))
