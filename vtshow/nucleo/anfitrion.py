"""Anfitrión: lo que es de la máquina y no de un personaje.

Personajes registrados, turnos (un stream a la vez), autorizaciones de
autonomía del manager y la cocina de canciones, que compite por la misma CPU
y por eso es una sola para todos.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..db import Base, a_json, migrar
from ..errores import InvarianteRota, NoEncontrado
from ..personajes.paquete import DIAS
from ..reloj import Reloj, MINUTO, SEGUNDO
from .salud import Notificador, Salud

COCINA_LEASE_MS = 60 * SEGUNDO
MARGEN_TURNO_MS = 15 * MINUTO
# Cuánto puede seguir en «cierre» una sesión cortada antes de que el Programador la
# termine por el tope: es el mismo valor que `programador.CIERRE_MAXIMO_MS` (la
# suspensión del turno dura eso desde el corte; una prueba vigila que no se separen).
CORTE_CIERRE_MAXIMO_MS = 15 * MINUTO


class Anfitrion:
    def __init__(self, db: Base, reloj: Reloj, notificador: Notificador | None = None):
        self.db = db
        self.reloj = reloj
        self.salud = Salud(db, reloj, notificador, prefijo="anfitrion")

    @classmethod
    def abrir(cls, ruta: Path | str, reloj: Reloj, notificador: Notificador | None = None) -> "Anfitrion":
        db = Base(ruta)
        migrar(db, "anfitrion", reloj.ahora())
        return cls(db, reloj, notificador)

    # ── personajes ────────────────────────────────────────────────

    def registrar_personaje(self, slug: str, ruta_datos: str, zona_horaria: str) -> None:
        self.db.ejecutar(
            "INSERT INTO personajes (slug, ruta_datos, zona_horaria, creado_en) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (slug) DO UPDATE SET ruta_datos = excluded.ruta_datos, zona_horaria = excluded.zona_horaria, "
            "activo = 1", (slug, ruta_datos, zona_horaria, self.reloj.ahora()))

    def personajes_activos(self) -> list[dict]:
        return [dict(f) for f in self.db.todos("SELECT * FROM personajes WHERE activo = 1 ORDER BY slug")]

    # ── turnos ────────────────────────────────────────────────────

    def programar_turno(self, slug: str, inicio: int, fin: int, margen_ms: int = MARGEN_TURNO_MS) -> int:
        return self.db.ejecutar(
            "INSERT INTO turnos (personaje_slug, inicio, fin, margen_ms, creado_en) VALUES (?, ?, ?, ?, ?)",
            (slug, inicio, fin, margen_ms, self.reloj.ahora())).lastrowid

    def turno(self, turno_id: int) -> dict:
        fila = self.db.uno("SELECT * FROM turnos WHERE id = ?", (turno_id,))
        if fila is None:
            raise NoEncontrado("turno", f"no existe el turno {turno_id}")
        return dict(fila)

    def turnos(self, slug: str | None = None, desde: int | None = None) -> list[dict]:
        condiciones, params = [], []
        if slug:
            condiciones.append("personaje_slug = ?")
            params.append(slug)
        if desde is not None:
            condiciones.append("fin >= ?")
            params.append(desde)
        where = ("WHERE " + " AND ".join(condiciones)) if condiciones else ""
        return [dict(f) for f in self.db.todos(f"SELECT * FROM turnos {where} ORDER BY inicio", tuple(params))]

    def poner_estado_turno(self, turno_id: int, estado: str, motivo: str | None = None) -> None:
        self.db.ejecutar("UPDATE turnos SET estado = ?, motivo = COALESCE(?, motivo) WHERE id = ?",
                         (estado, motivo, turno_id))

    def mover_turno(self, turno_id: int, inicio: int, fin: int, *, modo_inicio: str | None = None,
                    aire_desde: int | None = None, inicio_original: int | None = None) -> None:
        # `inicio_original` solo se fija la primera vez: COALESCE conserva el
        # que ya hubiera si el llamador no pasa uno nuevo.
        self.db.ejecutar("UPDATE turnos SET inicio = ?, fin = ?, modo_inicio = ?, aire_desde = ?, "
                         "inicio_original = COALESCE(?, inicio_original) WHERE id = ?",
                         (inicio, fin, modo_inicio, aire_desde, inicio_original, turno_id))

    def generar_turnos(self, slug: str, horarios: list, zona_horaria: str, dias: int = 7) -> list[int]:
        """Crea los turnos de los próximos `dias` días según el horario del personaje (idempotente)."""
        tz = ZoneInfo(zona_horaria)
        ahora = self.reloj.ahora()
        hoy = datetime.fromtimestamp(ahora / 1000, tz).date()
        creados = []
        for extra in range(dias + 1):
            dia = hoy + timedelta(days=extra)
            for h in horarios:
                if DIAS[dia.weekday()] != h.dia:
                    continue
                hi, mi = (int(x) for x in h.inicio.split(":"))
                hf, mf = (int(x) for x in h.fin.split(":"))
                inicio = int(datetime.combine(dia, time(hi, mi), tz).timestamp() * 1000)
                fin_dt = datetime.combine(dia, time(hf, mf), tz)
                if fin_dt.timestamp() * 1000 <= inicio:
                    fin_dt += timedelta(days=1)
                fin = int(fin_dt.timestamp() * 1000)
                if fin <= ahora:
                    continue
                if self.db.uno("SELECT 1 FROM turnos WHERE personaje_slug = ? AND inicio = ?", (slug, inicio)):
                    continue
                try:
                    creados.append(self.programar_turno(slug, inicio, fin))
                except InvarianteRota as e:
                    if e.codigo != "turno_traslapado":
                        raise
                    self.salud.alarma("programador", "aviso",
                                      f"el horario de {slug} del {dia.isoformat()} {h.inicio} choca con otro turno",
                                      clave=f"traslape-{slug}-{inicio}")
        return creados

    # ── autorizaciones ────────────────────────────────────────────

    def autorizar(self, slug: str, *, desde: int, hasta: int, via: str = "muse", comando_ref: str | None = None) -> int:
        return self.db.ejecutar(
            "INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, comando_ref, "
            " otorgada_en) VALUES (?, 'autonomia', ?, ?, 'manager', ?, ?, ?)",
            (slug, desde, hasta, via, comando_ref, self.reloj.ahora())).lastrowid

    def revocar(self, slug: str) -> int:
        return self.db.ejecutar("UPDATE autorizaciones SET revocada_en = ? WHERE personaje_slug = ? "
                                "AND revocada_en IS NULL AND hasta > ?",
                                (self.reloj.ahora(), slug, self.reloj.ahora())).rowcount

    def suspender_turno(self, slug: str, inicio: int, fin: int, motivo: str | None = None,
                        aire_desde: int | None = None) -> int:
        """Suspende SOLO el turno [inicio, fin): es lo que hace un corte del manager (issue #47).

        Revocar la autorización entera apagaba la semana completa (autorizar da 7 días por
        defecto): tras un corte, el Programador ya no abría los turnos siguientes. Aquí cada
        autorización vigente que traslapa el turno se parte en dos —lo de antes del turno y
        lo de después— y el turno queda registrado en `suspensiones_turno`. Devuelve cuántas
        autorizaciones se partieron.

        La suspensión es además la señal explícita del corte: `suspension_actual` la distingue
        de «no hay autorización» y de un fallo de red, para que quien vigile la autorización
        (el relé de Twitch, PR #103) corte de inmediato en vez de contar negativas.

        La suspensión y el hueco en la autorización duran hasta que la SESIÓN termina, no
        hasta el fin programado del turno: `max(fin, corte + CORTE_CIERRE_MAXIMO_MS)`. Con
        un corte a un minuto del fin, si el hueco acabara en `fin`, el tramo de después
        volvería a cubrir el instante al pasar el fin —con la sesión aún en «cierre»— y
        el relé no cortaría nunca (re-review del #112).

        Con `aire_desde` (un turno reprogramado con «al_aire_en_espera», #27) el stream
        ya está al aire ANTES del inicio programado, en la escena de espera: la suspensión
        y el hueco empiezan cuando salió al aire —`min(aire_desde, inicio)`, o en el
        instante del corte si es anterior—, no en `inicio`. Si empezaran en `inicio`, el
        tramo de autorización de antes seguiría cubriendo la ventana al aire y un corte
        pedido en plena espera no cortaría nunca la salida (re-review del #112 sobre
        9ffe9d5)."""
        ahora = self.reloj.ahora()
        desde_suspension = inicio
        if aire_desde is not None:
            desde_suspension = min(aire_desde, inicio, ahora)
        fin_suspension = max(fin, ahora + CORTE_CIERRE_MAXIMO_MS)
        partidas = 0
        with self.db.tx():
            vigentes = self.db.todos(
                "SELECT * FROM autorizaciones WHERE personaje_slug = ? AND tipo = 'autonomia' "
                "AND revocada_en IS NULL AND desde < ? AND hasta > ?", (slug, fin, desde_suspension))
            for a in vigentes:
                self.db.ejecutar("UPDATE autorizaciones SET revocada_en = ? WHERE id = ?", (ahora, a["id"]))
                for desde, hasta in ((a["desde"], desde_suspension), (fin_suspension, a["hasta"])):
                    if hasta > desde:
                        self.db.ejecutar(
                            "INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, "
                            "comando_ref, otorgada_en) VALUES (?, 'autonomia', ?, ?, 'manager', ?, ?, ?)",
                            (slug, desde, hasta, a["via"], a["comando_ref"], ahora))
                partidas += 1
            self.db.ejecutar(
                "INSERT INTO suspensiones_turno (personaje_slug, desde, hasta, creada_en, motivo) "
                "VALUES (?, ?, ?, ?, ?)", (slug, desde_suspension, fin_suspension, ahora, motivo))
        return partidas

    def suspension_de_turno(self, slug: str, inicio: int, fin: int) -> dict | None:
        """La suspensión registrada para el turno [inicio, fin), si ese turno se cortó.

        Su `creada_en` es el instante del corte: es la fuente en base de los topes del
        corte, así que sobreviven a un reinicio del Núcleo a media despedida. La suspensión
        guardada puede durar MÁS que el turno (hasta que la sesión termine de cerrar) y,
        con «al_aire_en_espera», puede empezar ANTES (en `aire_desde`), por eso se busca
        la que cubre el turno —`desde` no posterior a su inicio y `hasta` que cubra su
        fin—, no por igualdad."""
        fila = self.db.uno(
            "SELECT * FROM suspensiones_turno WHERE personaje_slug = ? AND desde <= ? AND hasta >= ? "
            "ORDER BY creada_en DESC LIMIT 1", (slug, inicio, fin))
        return dict(fila) if fila else None

    def suspension_actual(self, slug: str, ahora: int | None = None) -> dict | None:
        """La suspensión de turno que cubre este instante, si el manager cortó este turno.

        Es la consulta del corte explícito: no nula = «revocada/cortada a propósito», a
        diferencia de que simplemente no haya autorización vigente (vencida o nunca dada)."""
        ahora = self.reloj.ahora() if ahora is None else ahora
        fila = self.db.uno(
            "SELECT * FROM suspensiones_turno WHERE personaje_slug = ? AND desde <= ? AND hasta > ? "
            "ORDER BY creada_en DESC LIMIT 1", (slug, ahora, ahora))
        return dict(fila) if fila else None

    def estado_autonomia(self, slug: str, ahora: int | None = None) -> dict:
        """El estado de autonomía de ESTE personaje en este instante: lo que el relé de
        Twitch vigila para salir y seguir saliendo (PR #103, issue #96).

        `vigente`/`hasta` salen de la autorización que cubre el instante. `cortada` es la
        parte de este PR (#112): la señal explícita de que el manager cortó este turno
        (hay una suspensión vigente), que se distingue de «sin autorización» (vencida o
        nunca dada) y de un fallo de red. Es el estado que el endpoint `GET /autonomia`
        (de #103, ya en main) expone: su respuesta suma `cortada` desde aquí para que el
        vigilante corte en esa misma revisión en vez de contar negativas (re-review
        del #112; #47 no se cierra sin eso)."""
        ahora = self.reloj.ahora() if ahora is None else ahora
        a = self.autorizacion_actual(slug, ahora)
        cortada = self.suspension_actual(slug, ahora) is not None
        # Con el corte justo en el inicio del turno, el tramo de autorización previo al
        # turno todavía «cubre» ese instante por su borde (hasta >= ahora): vigente y
        # cortada salían True a la vez. La suspensión manda: cortada => no vigente
        # (re-review de Claudio sobre 8b10f31).
        return {"vigente": a is not None and not cortada,
                "hasta": a["hasta"] if a else None,
                "cortada": cortada}

    def autorizacion_vigente(self, slug: str, inicio: int, fin: int) -> bool:
        return bool(self.db.uno(
            "SELECT 1 FROM autorizaciones WHERE personaje_slug = ? AND tipo = 'autonomia' AND revocada_en IS NULL "
            "AND desde <= ? AND hasta >= ?", (slug, inicio, fin)))

    def autorizacion_actual(self, slug: str, ahora: int | None = None) -> dict | None:
        """La autorización de autonomía que cubre este instante para ESTE personaje, si la hay:
        no revocada y con `desde <= ahora <= hasta`. Es la consulta que hace el pod (issue #96)
        antes de salir a Twitch y mientras transmite, para cortar si se revoca o vence."""
        ahora = self.reloj.ahora() if ahora is None else ahora
        fila = self.db.uno(
            "SELECT * FROM autorizaciones WHERE personaje_slug = ? AND tipo = 'autonomia' AND revocada_en IS NULL "
            "AND desde <= ? AND hasta >= ? ORDER BY hasta DESC LIMIT 1", (slug, ahora, ahora))
        return dict(fila) if fila else None

    # ── cocina ────────────────────────────────────────────────────

    def cocina_encolar(self, slug: str, cancion_ref: int, prioridad: int = 5) -> int:
        self.db.ejecutar(
            "INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, prioridad, creado_en) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (personaje_slug, cancion_ref) WHERE estado IN ('pendiente','cocinando','verificando',"
            "'atorada','lista') DO UPDATE SET prioridad = MIN(prioridad, excluded.prioridad)",   # manager antes que chat
            (slug, cancion_ref, prioridad, self.reloj.ahora()))
        return self.db.valor(
            "SELECT id FROM trabajos_cocina WHERE personaje_slug = ? AND cancion_ref = ? "
            "AND estado IN ('pendiente','cocinando','verificando','atorada','lista')", (slug, cancion_ref))

    def cocina_cancelar(self, slug: str, cancion_ref: int) -> None:
        """La canción se borró: lo que aún no se empezó a cocinar ya no se cocina."""
        self.db.ejecutar("UPDATE trabajos_cocina SET estado = 'cancelada', terminado_en = ? "
                         "WHERE personaje_slug = ? AND cancion_ref = ? AND estado = 'pendiente'",
                         (self.reloj.ahora(), slug, cancion_ref))

    def trabajo(self, trabajo_id: int) -> dict:
        fila = self.db.uno("SELECT * FROM trabajos_cocina WHERE id = ?", (trabajo_id,))
        if fila is None:
            raise NoEncontrado("trabajo", f"no existe el trabajo de cocina {trabajo_id}")
        return dict(fila)

    def cocina_tomar(self, dueno: str) -> dict | None:
        """El siguiente trabajo, si no hay otra cocina viva (ni atorada). La base garantiza una a la vez."""
        ahora = self.reloj.ahora()
        with self.db.tx():
            if self.db.uno("SELECT 1 FROM trabajos_cocina WHERE estado IN ('cocinando','verificando','atorada')"):
                return None
            fila = self.db.uno("SELECT id FROM trabajos_cocina WHERE estado = 'pendiente' "
                               "ORDER BY prioridad, creado_en, id LIMIT 1")
            if fila is None:
                return None
            try:
                self.db.ejecutar(
                    "UPDATE trabajos_cocina SET estado = 'cocinando', lease_dueno = ?, lease_hasta = ?, "
                    "empezado_en = COALESCE(empezado_en, ?), intentos = intentos + 1 WHERE id = ?",
                    (dueno, ahora + COCINA_LEASE_MS, ahora, fila["id"]))
            except InvarianteRota as e:
                if e.codigo == "una_cocina_viva":
                    return None
                raise
        self.salud.latido("cocina", f"tomó {fila['id']}")
        return self.trabajo(fila["id"])

    def _trabajo_propio(self, trabajo_id: int, dueno: str) -> dict:
        t = self.trabajo(trabajo_id)
        if t["estado"] not in ("cocinando", "verificando", "atorada"):
            raise InvarianteRota("trabajo_no_en_curso", f"el trabajo {trabajo_id} está {t['estado']}")
        if t["lease_dueno"] != dueno:
            raise InvarianteRota("trabajo_ajeno", f"el trabajo {trabajo_id} lo tiene {t['lease_dueno']}")
        return t

    def cocina_latido(self, trabajo_id: int, dueno: str, fase: str | None = None) -> dict:
        with self.db.tx():
            try:
                t = self._trabajo_propio(trabajo_id, dueno)
            except InvarianteRota:
                return {"continuar": False}
            estado = "verificando" if fase == "verificando" else ("cocinando" if t["estado"] == "atorada" else None)
            self.db.ejecutar("UPDATE trabajos_cocina SET lease_hasta = ?, estado = COALESCE(?, estado), "
                             "error = CASE WHEN estado = 'atorada' THEN NULL ELSE error END WHERE id = ?",
                             (self.reloj.ahora() + COCINA_LEASE_MS, estado, trabajo_id))
        if t["estado"] == "atorada":
            self.salud.resolver(f"cocina-atorada-{trabajo_id}")
            self.salud.alarma("cocina", "aviso", f"la cocina del trabajo {trabajo_id} volvió a latir y sigue")
        self.salud.latido("cocina", f"cocinando {trabajo_id}")
        return {"continuar": True}

    def cocina_cerrar(self, trabajo_id: int, dueno: str, *, ok: bool, archivo_ref: str | None = None,
                      sha256: str | None = None, error: str | None = None, resultado: dict | None = None) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            self._trabajo_propio(trabajo_id, dueno)
            if ok:
                self.db.ejecutar(
                    "UPDATE trabajos_cocina SET estado = 'lista', archivo_ref = ?, sha256 = ?, resultado = ?, "
                    "terminado_en = ? WHERE id = ?", (archivo_ref, sha256, a_json(resultado or {}), ahora, trabajo_id))
            else:
                self.db.ejecutar(
                    "UPDATE trabajos_cocina SET estado = 'fallida', error = ?, resultado = ?, terminado_en = ? "
                    "WHERE id = ?", (error or "sin detalle", a_json(resultado or {}), ahora, trabajo_id))
        self.salud.latido("cocina", f"cerró {trabajo_id}")
        return self.trabajo(trabajo_id)

    def cocina_recuperar(self) -> int:
        """Una cocina que dejó de latir queda ATORADA: no se reintenta sola (su proceso puede seguir vivo
        en la PC) y nadie más cocina hasta que vuelva a latir o el manager la destrabe."""
        ahora = self.reloj.ahora()
        n = 0
        with self.db.tx():
            for t in self.db.todos("SELECT id, cancion_ref, personaje_slug FROM trabajos_cocina "
                                   "WHERE estado IN ('cocinando','verificando') AND lease_hasta < ?", (ahora,)):
                self.db.ejecutar("UPDATE trabajos_cocina SET estado = 'atorada', error = 'la cocina dejó de latir' "
                                 "WHERE id = ?", (t["id"],))
                self.salud.alarma("cocina", "critica",
                                  f"la cocina dejó de latir con el trabajo {t['id']} ({t['personaje_slug']}, canción "
                                  f"{t['cancion_ref']}): nadie más cocina hasta que vuelva o el manager la destrabe",
                                  clave=f"cocina-atorada-{t['id']}")
                n += 1
        return n

    def cocina_destrabar(self, trabajo_id: int, accion: str) -> dict:
        """Decisión del manager sobre una cocina atorada: «reintentar» (vuelve a la fila) o «descartar»."""
        if accion not in ("reintentar", "descartar"):
            raise InvarianteRota("accion_invalida", "la acción es «reintentar» o «descartar»")
        with self.db.tx():
            t = self.trabajo(trabajo_id)
            if t["estado"] != "atorada":
                raise InvarianteRota("cocina_no_atorada", f"el trabajo {trabajo_id} está {t['estado']}, no atorado")
            if accion == "reintentar":
                self.db.ejecutar("UPDATE trabajos_cocina SET estado = 'pendiente', lease_dueno = NULL, "
                                 "lease_hasta = NULL, error = NULL WHERE id = ?", (trabajo_id,))
            else:
                self.db.ejecutar("UPDATE trabajos_cocina SET estado = 'fallida', error = 'descartada por el manager', "
                                 "terminado_en = ? WHERE id = ?", (self.reloj.ahora(), trabajo_id))
        self.salud.resolver(f"cocina-atorada-{trabajo_id}")
        return self.trabajo(trabajo_id)

    def cocina_resumen(self, slug: str | None = None) -> dict:
        condicion, params = ("WHERE personaje_slug = ?", (slug,)) if slug else ("", ())
        conteo = {f["estado"]: f["n"] for f in self.db.todos(
            f"SELECT estado, COUNT(*) n FROM trabajos_cocina {condicion} GROUP BY estado", params)}
        viva = self.db.uno("SELECT id, personaje_slug, cancion_ref, empezado_en, estado FROM trabajos_cocina "
                           "WHERE estado IN ('cocinando','verificando','atorada')")
        return {"por_estado": conteo, "cocinando": dict(viva) if viva else None}
