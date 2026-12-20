"""La fila: una sola voz, una tarea a la vez, por prioridad.

Prioridades: 0 subs y alertas de dinero · 1 saludos · 2 órdenes del manager y
canciones «ya» · 3 canciones · 4 secciones · 5 chat.

El Conductor toma una tarea con lease de 15 s y late cada 5 s. Si muere, el
lease vence, la tarea vuelve a la fila y se retoma en el paso donde quedó.
Cerrar una tarea es atómico: la tarea, las líneas dichas, los mensajes
atendidos y los saludos dados se guardan juntos o no se guarda nada.

Redacciones (líneas que escribe el Cerebro, ver nucleo/redacciones.py): la
línea se pone en la tarea justo cuando la voz llega a ella; si no llegó, se
dice el respaldo. Si lo primero que diría la mejor tarea es una redacción
recién pedida, la fila espera unos segundos (sin tomar otra tarea en su
lugar: el orden de prioridades no cambia) antes de rendirse al respaldo.
"""
from __future__ import annotations

import hashlib
import threading
import time
import unicodedata
from typing import Callable

from ..db import Base, a_json, de_json
from ..errores import InvarianteRota, NoEncontrado
from ..recetas import PasoDef
from ..reloj import Reloj, SEGUNDO
from .salud import Salud

LEASE_MS = 15 * SEGUNDO
# Lo que sigue de una receta que cedió la voz (p. ej. el comentario tras la canción):
# va después de lo urgente que esperaba (subs, bits, donaciones), antes de saludos y canciones.
PRIORIDAD_SEGUIMIENTO = 0
CADUCIDAD_SEGUIMIENTO_MS = 5 * 60 * SEGUNDO
ESTADOS_SESION_CON_VOZ = ("en_vivo", "cierre")
ORIGENES_ORDENES = ("manager", "sistema", "alerta", "receta")


def normalizar(texto: str) -> str:
    sin_acentos = unicodedata.normalize("NFKD", texto)
    sin_acentos = "".join(c for c in sin_acentos if not unicodedata.combining(c))
    return " ".join(sin_acentos.casefold().split())


def huella(texto: str) -> str:
    return hashlib.sha256(normalizar(texto).encode("utf-8")).hexdigest()[:32]


class Avisador:
    """Despierta a quien espera en `tomar_esperando` cuando entra algo a la fila."""

    def __init__(self):
        self._cond = threading.Condition()
        self._version = 0

    @property
    def version(self) -> int:
        return self._version

    def notificar(self) -> None:
        with self._cond:
            self._version += 1
            self._cond.notify_all()

    def esperar(self, version_vista: int, timeout_s: float) -> None:
        with self._cond:
            self._cond.wait_for(lambda: self._version != version_vista, timeout=timeout_s)


class Fila:
    def __init__(self, db: Base, reloj: Reloj, salud: Salud, avisador: Avisador | None = None,
                 componer_saludo: Callable[[list[str], int], str] | None = None,
                 al_paso_chat: Callable[[dict, dict], None] | None = None,
                 tras_decir: Callable[[dict, list[str], dict], None] | None = None):
        self.db = db
        self.reloj = reloj
        self.salud = salud
        self.avisador = avisador or Avisador()
        self.componer_saludo = componer_saludo
        self.al_paso_chat = al_paso_chat      # deja el mensaje del paso `chat` en la bandeja del chat
        self.tras_decir = tras_decir          # links que se pegan cuando una línea ya se dijo

    # ── sesión e interruptores ────────────────────────────────────

    def sesion_activa(self) -> dict | None:
        fila = self.db.uno(
            "SELECT * FROM sesiones WHERE estado IN ('preflight','espera','en_vivo','cierre')")
        return dict(fila) if fila else None

    def sesion_con_voz(self) -> dict | None:
        s = self.sesion_activa()
        return s if s and s["estado"] in ESTADOS_SESION_CON_VOZ else None

    def interruptores_vigentes(self) -> set[str]:
        ahora = self.reloj.ahora()
        filas = self.db.todos(
            "SELECT DISTINCT nombre FROM interruptores "
            "WHERE revocado_en IS NULL AND desde <= ? AND caduca_en > ?", (ahora, ahora))
        return {f["nombre"] for f in filas}

    # ── encolar ───────────────────────────────────────────────────

    def encolar(self, *, tipo: str, prioridad: int, origen: str, clave: str, texto: str | None = None,
                receta: str | None = None, pasos: list[PasoDef] | None = None, cancion_id: int | None = None,
                comando_id: int | None = None, payload: dict | None = None, caduca_en: int | None = None,
                sesion_id: int | None = None) -> int:
        """Encola una tarea. Con la misma clave, regresa la tarea existente (idempotente)."""
        ahora = self.reloj.ahora()
        with self.db.tx():
            if sesion_id is None:
                s = self.sesion_activa()
                if s is None:
                    raise InvarianteRota("sin_sesion_activa", "no hay una sesión de stream activa")
                sesion_id = s["id"]
            cur = self.db.ejecutar(
                "INSERT INTO tareas (sesion_id, tipo, prioridad, origen, clave_idempotencia, texto, receta, "
                " cancion_id, comando_id, payload, caduca_en, encolada_en) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (clave_idempotencia) DO NOTHING",
                (sesion_id, tipo, prioridad, origen, clave, texto, receta, cancion_id, comando_id,
                 a_json(payload or {}), caduca_en, ahora))
            if cur.rowcount == 0:
                return self.db.valor("SELECT id FROM tareas WHERE clave_idempotencia = ?", (clave,))
            tarea_id = cur.lastrowid
            for n, p in enumerate(pasos or [], start=1):
                self.db.ejecutar(
                    "INSERT INTO pasos (tarea_id, n, tipo, texto, parametros, obligatorio, max_intentos) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (tarea_id, n, p.tipo, p.texto, a_json(p.parametros), int(p.obligatorio), p.max_intentos))
        self.avisador.notificar()
        return tarea_id

    # ── tomar ─────────────────────────────────────────────────────

    def tomar(self, dueno: str) -> dict | None:
        """Toma la mejor tarea vigente. None si no hay, si hay un freno o si la voz está ocupada."""
        ahora = self.reloj.ahora()
        self.salud.latido("conductor", "sondeando la fila")
        with self.db.tx():
            s = self.sesion_con_voz()
            if s is None:
                return None
            self._caducar(s["id"], ahora)
            frenos = self.interruptores_vigentes()
            if frenos & {"silencio", "pausa_fila"}:
                return None
            if self.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND estado IN ('tomada','sonando')",
                           (s["id"],)):
                return None
            filtro = ""
            if "solo_ordenes" in frenos:
                filtro = " AND origen IN (" + ",".join(f"'{o}'" for o in ORIGENES_ORDENES) + ")"
            if s["estado"] == "en_vivo" and s.get("abierta_en") is not None and self.db.uno(
                    "SELECT 1 FROM tareas WHERE sesion_id = ? AND clave_idempotencia = ? "
                    "AND estado = 'pendiente'", (s["id"], f"apertura-{s['id']}")):
                # Recién abierto: mientras `apertura-{id}` no termine, solo
                # se sirve ella. Lo encolado durante la espera (una alerta de
                # sub es prioridad 0 y la apertura es 4) no puede sonar antes
                # que la apertura: la primera voz al abrir es la apertura, no
                # un «gracias por la sub» con la escena todavía en ESPERA
                # (review de #104).
                filtro += f" AND clave_idempotencia = 'apertura-{s['id']}'"
            if s["estado"] == "en_vivo" and s.get("espera_al_aire_en") is not None and s.get("abierta_en") is None:
                # Al aire en la escena de espera, pero el show aún no abrió
                # (#27): el Conductor solo puede tomar la tarea que pone la
                # escena ESPERA. Saludos, alertas y líneas del Cerebro esperan
                # a la apertura, para que no se gasten antes de abrir ni una
                # tarea interrumpida devuelva la escena a EN VIVO a destiempo
                # (review de #104).
                filtro += f" AND clave_idempotencia = 'espera-{s['id']}'"
            fila = self.db.uno(
                "SELECT id, payload, tomada_en FROM tareas WHERE sesion_id = ? AND estado = 'pendiente'" + filtro +
                " ORDER BY prioridad, encolada_en, id LIMIT 1", (s["id"],))
            if fila is None:
                return None
            payload = de_json(fila["payload"], {})
            if fila["tomada_en"] is None and self._esperando_redaccion(fila["id"], payload, ahora):
                return None
            self.db.ejecutar(
                "UPDATE tareas SET estado = 'tomada', lease_dueno = ?, lease_hasta = ?, tomada_en = ?, "
                "intentos = intentos + 1 WHERE id = ?",
                (dueno, ahora + LEASE_MS, ahora, fila["id"]))
            if payload.get("redaccion"):
                texto = self._usar_redaccion(payload["redaccion"], ahora)
                if texto:
                    self.db.ejecutar("UPDATE tareas SET texto = ? WHERE id = ?", (texto, fila["id"]))
            return self.detalle(fila["id"])

    # ── redacciones ───────────────────────────────────────────────

    def _esperando_redaccion(self, tarea_id: int, payload: dict, ahora: int) -> bool:
        """¿Lo primero que dirá esta tarea es una redacción que el Cerebro aún puede entregar a tiempo?"""
        clave = payload.get("redaccion")
        if clave is None:
            primero = self.db.uno("SELECT parametros FROM pasos WHERE tarea_id = ? AND tipo = 'decir' "
                                  "ORDER BY n LIMIT 1", (tarea_id,))
            clave = de_json(primero["parametros"], {}).get("redaccion") if primero else None
        if clave is None:
            return False
        return bool(self.db.uno("SELECT 1 FROM redacciones WHERE clave = ? AND estado = 'pendiente' "
                                "AND espera_hasta > ?", (clave, ahora)))

    def _usar_redaccion(self, clave: str, ahora: int) -> str | None:
        """La línea del Cerebro si ya llegó; si no, la redacción queda «tarde» y se dice el respaldo."""
        r = self.db.uno("SELECT id, estado, texto FROM redacciones WHERE clave = ?", (clave,))
        if r is None:
            return None
        if r["estado"] == "lista":
            self.db.ejecutar("UPDATE redacciones SET estado = 'usada', resuelta_en = ? WHERE id = ?", (ahora, r["id"]))
            return r["texto"]
        if r["estado"] == "pendiente":
            self.db.ejecutar("UPDATE redacciones SET estado = 'tarde', resuelta_en = ? WHERE id = ?", (ahora, r["id"]))
        return None

    def _obsoletas(self, ahora: int) -> int:
        cur = self.db.ejecutar(
            "UPDATE redacciones SET estado = 'obsoleta', resuelta_en = ? WHERE estado IN ('pendiente','lista') "
            "AND tarea_id IN (SELECT id FROM tareas WHERE estado IN "
            "('hecha','fallida','caducada','cancelada','interrumpida'))", (ahora,))
        return cur.rowcount

    def tomar_esperando(self, dueno: str, espera_ms: int) -> dict | None:
        """Long-poll: espera hasta `espera_ms` a que haya algo que tomar (reloj real)."""
        limite = time.monotonic() + max(espera_ms, 0) / 1000
        while True:
            version = self.avisador.version
            tarea = self.tomar(dueno)
            if tarea is not None:
                return tarea
            restante = limite - time.monotonic()
            if restante <= 0:
                return None
            # Revisa al menos cada segundo: caducidades e interruptores vencen solos.
            self.avisador.esperar(version, min(restante, 1.0))

    # ── lectura ───────────────────────────────────────────────────

    def detalle(self, tarea_id: int) -> dict:
        t = self.db.uno("SELECT * FROM tareas WHERE id = ?", (tarea_id,))
        if t is None:
            raise NoEncontrado("tarea", f"no existe la tarea {tarea_id}")
        tarea = dict(t)
        tarea["payload"] = de_json(tarea["payload"], {})
        tarea["pasos"] = [self._paso_dict(p) for p in self.db.todos(
            "SELECT * FROM pasos WHERE tarea_id = ? ORDER BY n", (tarea_id,))]
        return tarea

    @staticmethod
    def _paso_dict(p) -> dict:
        d = dict(p)
        d["parametros"] = de_json(d["parametros"], {})
        d["verificacion"] = de_json(d["verificacion"])
        d["obligatorio"] = bool(d["obligatorio"])
        return d

    def _paso(self, tarea_id: int, n: int) -> dict:
        p = self.db.uno("SELECT * FROM pasos WHERE tarea_id = ? AND n = ?", (tarea_id, n))
        if p is None:
            raise NoEncontrado("paso", f"la tarea {tarea_id} no tiene paso {n}")
        return self._paso_dict(p)

    def _propia(self, tarea_id: int, dueno: str) -> dict:
        t = self.db.uno("SELECT * FROM tareas WHERE id = ?", (tarea_id,))
        if t is None:
            raise NoEncontrado("tarea", f"no existe la tarea {tarea_id}")
        if t["estado"] not in ("tomada", "sonando"):
            raise InvarianteRota("tarea_no_en_curso", f"la tarea {tarea_id} está {t['estado']}")
        if t["lease_dueno"] != dueno:
            raise InvarianteRota("tarea_ajena", f"la tarea {tarea_id} la tiene {t['lease_dueno']}")
        return dict(t)

    # ── avance ────────────────────────────────────────────────────

    def latido(self, tarea_id: int, dueno: str) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            t = self.db.uno("SELECT estado, lease_dueno FROM tareas WHERE id = ?", (tarea_id,))
            if t is None:
                raise NoEncontrado("tarea", f"no existe la tarea {tarea_id}")
            if t["estado"] not in ("tomada", "sonando") or t["lease_dueno"] != dueno:
                return {"continuar": False, "estado": t["estado"]}
            self.db.ejecutar("UPDATE tareas SET lease_hasta = ? WHERE id = ?", (ahora + LEASE_MS, tarea_id))
        self.salud.latido("conductor", f"tarea {tarea_id}")
        return {"continuar": True, "estado": t["estado"]}

    def marcar_sonando(self, tarea_id: int, dueno: str) -> None:
        ahora = self.reloj.ahora()
        with self.db.tx():
            self._propia(tarea_id, dueno)
            self.db.ejecutar(
                "UPDATE tareas SET estado = 'sonando', sonando_en = COALESCE(sonando_en, ?), lease_hasta = ? "
                "WHERE id = ?", (ahora, ahora + LEASE_MS, tarea_id))

    def paso_empezar(self, tarea_id: int, n: int, dueno: str) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            tarea = self._propia(tarea_id, dueno)
            p = self._paso(tarea_id, n)
            if p["estado"] == "pendiente":
                self.db.ejecutar(
                    "UPDATE pasos SET estado = 'en_curso', empezado_en = ?, intentos = intentos + 1 "
                    "WHERE tarea_id = ? AND n = ?", (ahora, tarea_id, n))
                if p["tipo"] == "saludar_llegados":
                    self._preparar_saludo_de_llegados(tarea, n)
                if p["tipo"] == "chat" and self.al_paso_chat is not None:
                    self.al_paso_chat(tarea, p)
                if p["tipo"] == "decir" and p["parametros"].get("redaccion"):
                    texto = self._usar_redaccion(p["parametros"]["redaccion"], ahora)
                    if texto:
                        self.db.ejecutar("UPDATE pasos SET texto = ? WHERE tarea_id = ? AND n = ?",
                                         (texto, tarea_id, n))
            return self._paso(tarea_id, n)

    def _preparar_saludo_de_llegados(self, tarea: dict, n: int) -> None:
        """Toma a quienes llegaron y aún no tienen un saludo en curso, y escribe su saludo."""
        sesion_id = tarea["sesion_id"]
        filas = self.db.todos(
            "SELECT l.id, p.nombre_publico, l.saludo_tarea_id FROM llegadas l "
            "JOIN personas p ON p.id = l.persona_id "
            "LEFT JOIN tareas t ON t.id = l.saludo_tarea_id "
            "WHERE l.sesion_id = ? AND l.saludada_en IS NULL "
            "AND (l.saludo_tarea_id IS NULL OR t.estado = 'pendiente') "
            "ORDER BY l.llego_en LIMIT 8", (sesion_id,))
        if not filas or self.componer_saludo is None:
            return
        anteriores = {f["saludo_tarea_id"] for f in filas if f["saludo_tarea_id"]}
        for f in filas:
            self.db.ejecutar("UPDATE llegadas SET saludo_tarea_id = ? WHERE id = ?", (tarea["id"], f["id"]))
        texto = self.componer_saludo([f["nombre_publico"] for f in filas], tarea["id"])
        self.db.ejecutar("UPDATE pasos SET texto = ? WHERE tarea_id = ? AND n = ?", (texto, tarea["id"], n))
        # Un saludo pendiente que se quedó sin nombres ya no tiene a quién saludar.
        for anterior in anteriores:
            if not self.db.uno("SELECT 1 FROM llegadas WHERE saludo_tarea_id = ?", (anterior,)):
                self.db.ejecutar(
                    "UPDATE tareas SET estado = 'cancelada', terminada_en = ? WHERE id = ? AND estado = 'pendiente'",
                    (self.reloj.ahora(), anterior))

    def paso_verificar(self, tarea_id: int, n: int, dueno: str, evidencia: dict) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            self._propia(tarea_id, dueno)
            p = self._paso(tarea_id, n)
            if p["estado"] in ("hecho", "saltado"):
                return p
            if p["estado"] not in ("en_curso", "verificando"):
                raise InvarianteRota("paso_no_empezado", f"el paso {n} está {p['estado']}")
            self.db.ejecutar(
                "UPDATE pasos SET estado = 'hecho', verificacion = ?, terminado_en = ? WHERE tarea_id = ? AND n = ?",
                (a_json(evidencia or {"ok": True}), ahora, tarea_id, n))
            self.db.ejecutar("UPDATE tareas SET lease_hasta = ? WHERE id = ?", (ahora + LEASE_MS, tarea_id))
            return self._paso(tarea_id, n)

    def paso_saltar(self, tarea_id: int, n: int, dueno: str, motivo: str) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            self._propia(tarea_id, dueno)
            self.db.ejecutar(
                "UPDATE pasos SET estado = 'saltado', verificacion = ?, terminado_en = ? WHERE tarea_id = ? AND n = ?",
                (a_json({"saltado": motivo}), ahora, tarea_id, n))
            return self._paso(tarea_id, n)

    def paso_fallar(self, tarea_id: int, n: int, dueno: str, error: str) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            self._propia(tarea_id, dueno)
            self.db.ejecutar(
                "UPDATE pasos SET estado = 'fallido', verificacion = ?, terminado_en = ? WHERE tarea_id = ? AND n = ?",
                (a_json({"error": error}), ahora, tarea_id, n))
            self.db.ejecutar(
                "UPDATE tareas SET estado = 'fallida', error = ?, terminada_en = ? WHERE id = ?",
                (f"paso {n}: {error}", ahora, tarea_id))
            self.salud.alarma("fila", "critica", f"la tarea {tarea_id} falló en el paso {n}: {error}")
            self._obsoletas(ahora)
        self.avisador.notificar()
        return self.detalle(tarea_id)

    def terminar(self, tarea_id: int, dueno: str) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            tarea = self._propia(tarea_id, dueno)
            self.db.ejecutar("UPDATE tareas SET estado = 'hecha', terminada_en = ? WHERE id = ?", (ahora, tarea_id))
            pasos = self.db.todos("SELECT tipo, texto, estado FROM pasos WHERE tarea_id = ? ORDER BY n", (tarea_id,))
            if pasos:
                dichas = [p["texto"] for p in pasos
                          if p["tipo"] in ("decir", "saludar_llegados") and p["estado"] == "hecho" and p["texto"]]
            else:
                dichas = [tarea["texto"]] if tarea["texto"] else []
            for texto in dichas:
                self.db.ejecutar(
                    "INSERT INTO lineas_dichas (sesion_id, tarea_id, texto, huella, dicha_en) VALUES (?, ?, ?, ?, ?)",
                    (tarea["sesion_id"], tarea_id, texto, huella(texto), ahora))
            self.db.ejecutar(
                "UPDATE interacciones SET estado_atencion = 'atendido' "
                "WHERE atendida_por_tarea = ? AND estado_atencion IN ('nuevo','leido')", (tarea_id,))
            self.db.ejecutar(
                "UPDATE llegadas SET saludada_en = ? WHERE saludo_tarea_id = ? AND saludada_en IS NULL",
                (ahora, tarea_id))
            if tarea["cancion_id"]:
                self.db.ejecutar(
                    "UPDATE pedidos_cancion SET estado = 'cantada', actualizado_en = ? "
                    "WHERE cancion_id = ? AND estado = 'lista'", (ahora, tarea["cancion_id"]))
                self.db.ejecutar("UPDATE canciones SET es_nueva = 0 WHERE id = ?", (tarea["cancion_id"],))
            payload = de_json(tarea["payload"], {})
            if self.tras_decir is not None and dichas:
                self.tras_decir(tarea, dichas, payload)
            for pid in payload.get("pendientes_cierre", []):
                self.db.ejecutar("UPDATE pendientes_cierre SET estado = 'dicho' WHERE id = ?", (pid,))
            seguimiento = payload.get("seguimiento")
            if seguimiento:
                # Se encola al terminar, así lo urgente que llegó durante la tarea va primero.
                sigue = self.encolar(tipo="seccion", prioridad=PRIORIDAD_SEGUIMIENTO, origen="receta",
                                     clave=f"{tarea['clave_idempotencia']}-sigue", receta=seguimiento["receta"],
                                     pasos=[PasoDef(**d) for d in seguimiento["pasos"]], sesion_id=tarea["sesion_id"],
                                     payload={"sigue_de": tarea_id}, caduca_en=ahora + CADUCIDAD_SEGUIMIENTO_MS)
                # Sus redacciones (pedidas al encolar la canción) ahora las dirá la tarea que sigue.
                for d in seguimiento["pasos"]:
                    clave = d.get("parametros", {}).get("redaccion")
                    if clave:
                        self.db.ejecutar("UPDATE redacciones SET tarea_id = ? WHERE clave = ?", (sigue, clave))
            self._obsoletas(ahora)
        self.salud.latido("conductor", f"terminó {tarea_id}")
        self.avisador.notificar()
        return self.detalle(tarea_id)

    def fallar(self, tarea_id: int, dueno: str, error: str) -> dict:
        ahora = self.reloj.ahora()
        with self.db.tx():
            self._propia(tarea_id, dueno)
            self.db.ejecutar("UPDATE tareas SET estado = 'fallida', error = ?, terminada_en = ? WHERE id = ?",
                             (error, ahora, tarea_id))
            self.salud.alarma("fila", "critica", f"la tarea {tarea_id} falló: {error}")
            self._obsoletas(ahora)
        self.avisador.notificar()
        return self.detalle(tarea_id)

    # ── control ───────────────────────────────────────────────────

    def en_curso(self) -> dict | None:
        s = self.sesion_activa()
        if s is None:
            return None
        fila = self.db.uno("SELECT id FROM tareas WHERE sesion_id = ? AND estado IN ('tomada','sonando')", (s["id"],))
        return self.detalle(fila["id"]) if fila else None

    def interrumpir(self, tarea_id: int, motivo: str) -> bool:
        ahora = self.reloj.ahora()
        cur = self.db.ejecutar(
            "UPDATE tareas SET estado = 'interrumpida', error = ?, terminada_en = ? "
            "WHERE id = ? AND estado IN ('tomada','sonando')", (motivo, ahora, tarea_id))
        if cur.rowcount:
            self._obsoletas(ahora)
            self.avisador.notificar()
        return bool(cur.rowcount)

    def cancelar_pendientes(self, sesion_id: int, motivo: str, *, tipos: tuple[str, ...] | None = None,
                            origenes: tuple[str, ...] | None = None, excepto: tuple[int, ...] = ()) -> int:
        condiciones = ["sesion_id = ?", "estado = 'pendiente'"]
        params: list = [sesion_id]
        if tipos:
            condiciones.append("tipo IN (" + ",".join("?" * len(tipos)) + ")")
            params.extend(tipos)
        if origenes:
            condiciones.append("origen IN (" + ",".join("?" * len(origenes)) + ")")
            params.extend(origenes)
        if excepto:
            condiciones.append("id NOT IN (" + ",".join("?" * len(excepto)) + ")")
            params.extend(excepto)
        cur = self.db.ejecutar(
            "UPDATE tareas SET estado = 'cancelada', error = ?, terminada_en = ? WHERE " + " AND ".join(condiciones),
            (motivo, self.reloj.ahora(), *params))
        if cur.rowcount:
            self._obsoletas(self.reloj.ahora())
        return cur.rowcount

    def _caducar(self, sesion_id: int, ahora: int) -> int:
        vencidas = [f["id"] for f in self.db.todos(
            "SELECT id FROM tareas WHERE sesion_id = ? AND estado = 'pendiente' "
            "AND caduca_en IS NOT NULL AND caduca_en <= ?", (sesion_id, ahora))]
        for tid in vencidas:
            self.db.ejecutar("UPDATE tareas SET estado = 'caducada', terminada_en = ? WHERE id = ?", (ahora, tid))
            # Quien esperaba un saludo que caducó queda libre para el siguiente saludo.
            self.db.ejecutar("UPDATE llegadas SET saludo_tarea_id = NULL WHERE saludo_tarea_id = ? "
                             "AND saludada_en IS NULL", (tid,))
        if vencidas:
            self._obsoletas(ahora)
        return len(vencidas)

    def recuperar(self) -> int:
        """Devuelve a la fila las tareas cuyo Conductor dejó de latir."""
        ahora = self.reloj.ahora()
        cambios = 0
        with self.db.tx():
            for v in self.db.todos(
                    "SELECT id, intentos, max_intentos, lease_dueno FROM tareas "
                    "WHERE estado IN ('tomada','sonando') AND lease_hasta < ?", (ahora,)):
                if v["intentos"] < v["max_intentos"]:
                    self.db.ejecutar(
                        "UPDATE tareas SET estado = 'pendiente', lease_dueno = NULL, lease_hasta = NULL WHERE id = ?",
                        (v["id"],))
                    self.salud.alarma("fila", "aviso",
                                      f"{v['lease_dueno']} dejó de latir; la tarea {v['id']} vuelve a la fila")
                else:
                    self.db.ejecutar(
                        "UPDATE tareas SET estado = 'fallida', error = 'lease vencido sin reintentos', "
                        "terminada_en = ? WHERE id = ?", (ahora, v["id"]))
                    self.salud.alarma("fila", "critica", f"la tarea {v['id']} agotó sus reintentos")
                cambios += 1
            s = self.sesion_con_voz()
            if s:
                cambios += self._caducar(s["id"], ahora)
            self._obsoletas(ahora)
        if cambios:
            self.avisador.notificar()
        return cambios
