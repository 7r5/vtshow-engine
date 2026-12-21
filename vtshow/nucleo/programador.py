"""Programador: abre y cierra los streams solo, a la hora, con autorización.

Cada `tick()` (cada 2 s en producción):

1. Recupera leases vencidos de la fila y de la cocina.
2. Genera los turnos de la semana desde el horario de cada personaje.
3. 10 min antes de cada turno: si hay autorización vigente del manager,
   abre la sesión y corre el preflight; si no, alarma y no abre.
4. A la hora de inicio: al aire (apertura + canciones listas). Al aire, deja
   ir los mensajes que esperaron más de lo que permite el ritmo (ritmo.py).
5. A la hora de fin: cierre (canciones «al cierre», encargos, despedida).
6. Cuando termina el cierre: sesión terminada y resumen post-stream.
7. Si el manager reprogramó el inicio con «al_aire_en_espera» (#27): a la
   hora que el público ya esperaba, la sesión sale al aire en la escena de
   espera, y la apertura de verdad (receta de apertura y canciones listas)
   llega a la hora nueva. Con «abrir_tarde» no sale nada hasta la hora nueva.

El cierre también se vigila (issue #47): mientras la sesión está en «cierre» la
salud se sigue revisando, así que un Conductor que muere a media despedida
alarma igual que en vivo, y una despedida que no termina en CORTE_ALARMA_MS
levanta su propia alarma en vez de esperar en silencio al tope de 15 min.

Un corte del manager no es un fin programado: salta las canciones de cierre,
interrumpe lo que suena, suspende solo ese turno (la autorización de la semana
se parte alrededor del turno y el resto sigue vigente; el turno queda
registrado como suspensión explícita, que es la señal de «cortada» para el
relé que vigila la autorización) y sus topes se cuentan desde el corte, no
desde el fin programado. El instante del corte se lee de la base —el
`creada_en` de la suspensión del turno—, así que los topes sobreviven a un
reinicio del Núcleo a media despedida.
"""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Callable

from ..errores import InvarianteRota, Rechazado
from ..recetas import PasoDef
from ..reloj import MINUTO, SEGUNDO
from . import chat, pedidos, ritmo

if TYPE_CHECKING:
    from .app import Nucleo
    from .personaje import NucleoPersonaje

PREFLIGHT_ANTES_MS = 10 * MINUTO
CIERRE_MAXIMO_MS = 15 * MINUTO
CORTE_ALARMA_MS = 5 * MINUTO
REGENERAR_TURNOS_CADA_MS = 10 * MINUTO
UMBRALES_EN_VIVO = {"ingesta": 90 * SEGUNDO, "conductor": 60 * SEGUNDO}
ESTADOS_FINALES = ("hecha", "fallida", "caducada", "cancelada", "interrumpida")

Chequeo = Callable[["NucleoPersonaje"], str | None]


def chequeo_conductor_vivo(p: "NucleoPersonaje") -> str | None:
    ultimo = p.salud.ultimo("conductor")
    if ultimo is None or p.reloj.ahora() - ultimo > 2 * MINUTO:
        return "el Conductor (pod) no está sondeando la fila"
    return None


def chequeo_frenos_viejos(p: "NucleoPersonaje") -> str | None:
    """Un freno puesto antes del stream se revoca solo: nunca más un stop.txt olvidado."""
    ahora = p.reloj.ahora()
    viejos = p.db.todos("SELECT id, nombre, autor, motivo FROM interruptores WHERE revocado_en IS NULL "
                        "AND caduca_en > ?", (ahora,))
    for f in viejos:
        p.db.ejecutar("UPDATE interruptores SET revocado_en = ?, revocado_por = 'preflight' WHERE id = ?",
                      (ahora, f["id"]))
        p.salud.alarma("preflight", "aviso",
                       f"revoqué el freno «{f['nombre']}» de {f['autor']} ({f['motivo']}) puesto antes del stream")
    return None


CHEQUEOS_POR_DEFECTO: list[Chequeo] = [chequeo_frenos_viejos, chequeo_conductor_vivo]


class Programador:
    def __init__(self, app: "Nucleo", chequeos: list[Chequeo] | None = None,
                 umbrales: dict[str, int] | None = None):
        self.app = app
        self.chequeos = CHEQUEOS_POR_DEFECTO if chequeos is None else chequeos
        self.umbrales = UMBRALES_EN_VIVO if umbrales is None else umbrales
        self._ultima_generacion = -10**15
        self._cortes: dict[int, int] = {}   # sesion_id -> cuándo el manager cortó (los topes del corte cuentan desde ahí)

    @property
    def reloj(self):
        return self.app.reloj

    @property
    def anfitrion(self):
        return self.app.anfitrion

    # ── ciclo ─────────────────────────────────────────────────────

    def tick(self) -> None:
        ahora = self.reloj.ahora()
        self.anfitrion.cocina_recuperar()
        for p in self.app.personajes.values():
            p.recuperar()
        if ahora - self._ultima_generacion >= REGENERAR_TURNOS_CADA_MS:
            self._ultima_generacion = ahora
            for p in self.app.personajes.values():
                self.anfitrion.generar_turnos(p.slug, p.paquete.personaje.horarios, p.paquete.personaje.zona_horaria)
        self._abrir_turnos(ahora)
        self._cancelar_vencidos(ahora)
        for p in self.app.personajes.values():
            self._avanzar_sesion(p, ahora)
        self.anfitrion.salud.latido("programador")

    def _abrir_turnos(self, ahora: int) -> None:
        # Con `aire_desde` (reprogramar con «al_aire_en_espera», #27) el preflight
        # corre contra la primera de las dos horas: MIN(aire_desde, inicio).
        # Usar solo COALESCE(aire_desde, inicio) abría tarde al adelantar el
        # inicio, porque `aire_desde` guardaba la hora vieja, más tarde que la
        # nueva (review de #104).
        for t in self.anfitrion.db.todos(
                "SELECT * FROM turnos WHERE estado = 'programado' "
                "AND MIN(COALESCE(aire_desde, inicio), inicio) - ? <= ? AND fin > ? ORDER BY inicio",
                (PREFLIGHT_ANTES_MS, ahora, ahora)):
            p = self.app.personajes.get(t["personaje_slug"])
            if p is None:
                self.anfitrion.salud.alarma("programador", "critica", f"el turno {t['id']} es de un personaje sin cargar",
                                            clave=f"turno-{t['id']}-sin-personaje")
                continue
            if p.fila.sesion_activa():
                continue
            try:
                self.anfitrion.poner_estado_turno(t["id"], "preflight")
            except InvarianteRota as e:
                if e.codigo == "turno_sin_autorizacion":
                    hora = datetime.fromtimestamp(t["inicio"] / 1000, p.paquete.tz).strftime("%H:%M")
                    self.anfitrion.salud.alarma(
                        "programador", "critica",
                        f"el turno de {p.slug} de las {hora} no tiene autorización del manager; no abro",
                        clave=f"turno-{t['id']}-sin-autorizacion")
                    continue
                if e.codigo == "un_turno_activo":
                    continue
                raise
            sesion_id = p.abrir_sesion(turno_ref=t["id"], inicio=t["inicio"], fin=t["fin"],
                                       modo_inicio=t["modo_inicio"], aire_desde=t["aire_desde"])
            problemas = [m for m in (c(p) for c in self.chequeos) if m]
            if problemas:
                motivo = "; ".join(problemas)
                p.poner_estado_sesion(sesion_id, "abortada", motivo)
                self.anfitrion.poner_estado_turno(t["id"], "fallido", f"preflight: {motivo}")
                self.anfitrion.salud.alarma("programador", "critica", f"preflight de {p.slug} falló: {motivo}")
                continue
            p.poner_estado_sesion(sesion_id, "espera")

    def _cancelar_vencidos(self, ahora: int) -> None:
        self.anfitrion.db.ejecutar(
            "UPDATE turnos SET estado = 'cancelado', motivo = 'no se abrió a tiempo' "
            "WHERE estado = 'programado' AND fin <= ?", (ahora,))

    def _avanzar_sesion(self, p: "NucleoPersonaje", ahora: int) -> None:
        s = p.fila.sesion_activa()
        if s is None:
            return
        if s["estado"] == "espera":
            if (s["modo_inicio"] == "al_aire_en_espera" and s["aire_desde"] is not None
                    and s["aire_desde"] <= ahora < s["inicio_programado"]):
                self._al_aire_en_espera(p, s)
            elif ahora >= s["inicio_programado"]:
                self._al_aire(p, s)
        elif s["estado"] == "en_vivo":
            en_espera = s["espera_al_aire_en"] is not None and s["abierta_en"] is None
            if en_espera and ahora >= s["inicio_programado"]:
                self._abrir_de_verdad(p, s)
                en_espera = False
            if en_espera:
                # Al aire en la escena de espera, pero el show aún no abrió:
                # se detiene el trabajo del show (ritmo y, en la fila, todo lo
                # que no sea la tarea de espera) hasta que abra. La salud sí
                # se revisa antes de salir: el stream está al aire y un
                # Conductor caído durante la espera tiene que alarmar igual
                # (review de #104).
                p.salud.revisar(self.umbrales)
                return
            p.salud.revisar(self.umbrales)
            ritmo.depurar(p)
            if ahora >= s["fin_programado"]:
                self.iniciar_cierre(p, s["id"])
        elif s["estado"] == "cierre":
            # El corte se vigila como el resto del show: la salud se revisa también en cierre,
            # así un Conductor muerto a media despedida alarma por su latido igual que en vivo.
            p.salud.revisar(self.umbrales)
            cierre = p.db.uno("SELECT estado, encolada_en, tomada_en FROM tareas WHERE clave_idempotencia = ?",
                              (f"cierre-{s['id']}",))
            if cierre and cierre["estado"] in ESTADOS_FINALES:
                p.salud.resolver(f"corte-sin-terminar-{s['id']}")
            # Corte durante la espera al aire (ver `cerrar_ahora`): no hay
            # receta de cierre, solo la tarea que pone la escena DESPEDIDA;
            # cuando esa tarea termina, la sesión termina.
            despedida = None
            if s["abierta_en"] is None:
                despedida = p.db.uno("SELECT estado FROM tareas WHERE clave_idempotencia = ?",
                                     (f"despedida-{s['id']}",))
            # El tope duro cuenta desde el corte si lo hubo; si no, desde el fin programado.
            corte_en = self._inicio_corte(p, s)
            tope_desde = corte_en if corte_en is not None else s["fin_programado"]
            if (cierre and cierre["estado"] in ESTADOS_FINALES) \
                    or (despedida and despedida["estado"] in ESTADOS_FINALES) \
                    or ahora >= tope_desde + CIERRE_MAXIMO_MS:
                self.terminar_sesion(p, s["id"], "fin del turno")
            elif cierre:
                # La alarma cuenta desde que la despedida se TOMA, no desde que se encola: en un
                # cierre normal las canciones de cierre suenan antes y no son un atasco. Solo en
                # un corte del manager (sin canciones de cierre de por medio) cuenta desde encolar.
                base_alarma = cierre["tomada_en"] or (cierre["encolada_en"] if corte_en is not None else None)
                if base_alarma is not None and ahora - base_alarma > CORTE_ALARMA_MS:
                    p.salud.alarma("programador", "critica",
                                   f"el corte de la sesión {s['id']} no se ha terminado de ejecutar: la despedida "
                                   f"sigue en «{cierre['estado']}» tras {CORTE_ALARMA_MS // MINUTO} min",
                                   clave=f"corte-sin-terminar-{s['id']}")

    def _inicio_corte(self, p: "NucleoPersonaje", s: dict) -> int | None:
        """Cuándo cortó el manager esta sesión, o None si el cierre es el programado.

        La memoria (`_cortes`) es solo la vía rápida: la fuente es la base. Al cortar, el
        turno queda registrado en `suspensiones_turno` con su `creada_en`, y eso sigue ahí
        si el Núcleo se reinicia a media despedida (antes el tope de 15 min volvía a contar
        desde el fin programado tras un reinicio, porque el instante vivía solo en memoria)."""
        if s["id"] in self._cortes:
            return self._cortes[s["id"]]
        susp = self.anfitrion.suspension_de_turno(p.slug, s["inicio_programado"], s["fin_programado"])
        return susp["creada_en"] if susp else None

    # ── transiciones ──────────────────────────────────────────────

    def _al_aire(self, p: "NucleoPersonaje", s: dict) -> None:
        p.poner_estado_sesion(s["id"], "en_vivo")
        if s["turno_ref"]:
            self.anfitrion.poner_estado_turno(s["turno_ref"], "en_curso")
        self._abrir_de_verdad(p, s)

    def _al_aire_en_espera(self, p: "NucleoPersonaje", s: dict) -> None:
        """`reprogramar_inicio` con «al_aire_en_espera» (#27): a la hora que el
        público ya esperaba, el stream sale al aire en la escena de espera y
        ahí se queda hasta la hora nueva. La sesión queda «en_vivo» (la fila
        solo se sirve al aire) con `espera_al_aire_en` marcado, y el Conductor
        ejecuta el único paso encolado: poner la escena ESPERA. Ni apertura ni
        canciones listas todavía: eso llega a la hora nueva, en
        `_abrir_de_verdad`."""
        # La autorización tiene que cubrir desde `aire_desde`, no solo la
        # ventana nueva: salir en la escena de espera fuera de la
        # autorización sería salir al aire sin permiso (review de #104).
        if not self.anfitrion.autorizacion_vigente(p.slug, s["aire_desde"], s["fin_programado"]):
            self.anfitrion.salud.alarma(
                "programador", "critica",
                f"la autorización de {p.slug} no cubre la salida al aire en espera a la hora de siempre; "
                "no salgo hasta la hora nueva",
                clave=f"sesion-{s['id']}-sin-autorizacion-aire")
            return
        p.poner_estado_sesion(s["id"], "en_vivo")
        if s["turno_ref"]:
            self.anfitrion.poner_estado_turno(s["turno_ref"], "en_curso")
        p.db.ejecutar("UPDATE sesiones SET espera_al_aire_en = ? WHERE id = ?",
                      (self.reloj.ahora(), s["id"]))
        nombre = p.paquete.escenas["ESPERA"]
        p.fila.encolar(tipo="seccion", prioridad=4, origen="sistema", clave=f"espera-{s['id']}",
                       receta="espera",
                       pasos=[PasoDef("escena", parametros={"logica": "ESPERA", "nombre": nombre})],
                       sesion_id=s["id"])

    def _abrir_de_verdad(self, p: "NucleoPersonaje", s: dict) -> None:
        """La apertura del show: la receta de apertura (que pone EN VIVO) y las
        canciones ya listas. En una sesión normal corre al salir al aire; en
        una reprogramada con «al_aire_en_espera» corre a la hora nueva, cuando
        la sesión ya lleva un rato al aire en la escena de espera.

        «Ya se abrió» queda en `abierta_en`, explícito: un paquete sin receta
        de apertura es válido y también abre, aunque no exista ninguna tarea
        `apertura-{id}` que lo delate (review de #104)."""
        p.db.ejecutar("UPDATE sesiones SET abierta_en = COALESCE(abierta_en, ?) WHERE id = ?",
                      (self.reloj.ahora(), s["id"]))
        if "apertura" in p.paquete.recetas:
            p.encolar_receta("apertura", tipo="seccion", prioridad=4, clave=f"apertura-{s['id']}",
                             variables={}, sesion_id=s["id"])
        pedidos.encolar_listas(p)

    def iniciar_cierre(self, p: "NucleoPersonaje", sesion_id: int, *, corte: bool = False) -> None:
        s = p.sesion(sesion_id)
        p.poner_estado_sesion(sesion_id, "cierre")
        if s["turno_ref"]:
            self.anfitrion.poner_estado_turno(s["turno_ref"], "cerrando")
        p.fila.cancelar_pendientes(sesion_id, "cierre del stream", origenes=("cerebro",))
        p.fila.cancelar_pendientes(sesion_id, "no alcanzó el tiempo", tipos=("cancion", "seccion"))
        if corte:
            self._cortes[sesion_id] = self.reloj.ahora()
            # La salida se detiene con el corte: se suspende SOLO este turno (la autorización
            # de la semana se parte alrededor del turno y los demás turnos quedan autorizados;
            # revocar la autorización entera apagaba la semana completa). Lo que el relé
            # (PR #103) vigila para mandar a Twitch deja de cubrir este instante, y la
            # suspensión queda registrada como señal explícita de «cortada». Se interrumpe
            # lo que suena (su latido devuelve «no continuar» y el Conductor calla la voz).
            self.anfitrion.suspender_turno(p.slug, s["inicio_programado"], s["fin_programado"],
                                            motivo="corte del manager")
            en_curso = p.fila.en_curso()
            if en_curso:
                p.fila.interrumpir(en_curso["id"], "corte del manager")
            # Sin canciones de cierre: la despedida va primero, no tras minutos de canciones.
        else:
            pedidos.encolar_listas(p, al_cierre=True)
        encargos = p.db.todos("SELECT id, texto FROM pendientes_cierre WHERE sesion_id = ? AND estado = 'pendiente' "
                              "ORDER BY creado_en", (sesion_id,))
        p.encolar_receta("cierre", tipo="seccion", prioridad=2, clave=f"cierre-{sesion_id}",
                         variables={"proximo": p.paquete.proximo_stream(self.reloj.ahora())},
                         pendientes=[e["texto"] for e in encargos],
                         payload={"pendientes_cierre": [e["id"] for e in encargos]}, sesion_id=sesion_id)
        for e in encargos:
            p.db.ejecutar("UPDATE pendientes_cierre SET estado = 'incluido' WHERE id = ?", (e["id"],))

    def _limpiar_sesion(self, p: "NucleoPersonaje", sesion_id: int, motivo: str,
                        *, excepto: tuple[int, ...] = ()) -> None:
        """La limpieza de `terminar_sesion`, reusable: interrumpir lo que
        suena, cancelar lo pendiente (salvo `excepto`), cancelar los mensajes
        de chat encolados y dejar los encargos de cierre sin decir."""
        en_curso = p.fila.en_curso()
        if en_curso:
            p.fila.interrumpir(en_curso["id"], motivo)
        p.fila.cancelar_pendientes(sesion_id, motivo, excepto=excepto)
        chat.cancelar(p, sesion_id)
        p.db.ejecutar("UPDATE pendientes_cierre SET estado = 'no_dicho' WHERE sesion_id = ? "
                      "AND estado IN ('pendiente','incluido')", (sesion_id,))

    def terminar_sesion(self, p: "NucleoPersonaje", sesion_id: int, motivo: str) -> None:
        self._limpiar_sesion(p, sesion_id, "fin de la sesión")
        self._resumen(p, sesion_id)
        # Terminar la sesión resuelve la alarma del corte, también cuando se termina por el tope.
        p.salud.resolver(f"corte-sin-terminar-{sesion_id}")
        self._cortes.pop(sesion_id, None)
        s = p.sesion(sesion_id)
        p.poner_estado_sesion(sesion_id, "terminada", motivo)
        if s["turno_ref"]:
            self.anfitrion.poner_estado_turno(s["turno_ref"], "terminado")

    def _resumen(self, p: "NucleoPersonaje", sesion_id: int) -> None:
        cuenta = lambda sql: p.db.valor(sql, (sesion_id,))
        no_cantadas = [dict(f) for f in p.db.todos(
            "SELECT pc.id, c.titulo, pc.estado FROM pedidos_cancion pc JOIN canciones c ON c.id = pc.cancion_id "
            "WHERE pc.estado IN ('en_produccion','lista','espera_link')")]
        contenido = {
            "llegadas": cuenta("SELECT COUNT(*) FROM llegadas WHERE sesion_id = ?"),
            "saludadas": cuenta("SELECT COUNT(*) FROM llegadas WHERE sesion_id = ? AND saludada_en IS NOT NULL"),
            "mensajes": cuenta("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? AND tipo = 'chat'"),
            "mensajes_atendidos": cuenta("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? "
                                         "AND estado_atencion = 'atendido'"),
            "mensajes_sin_responder": cuenta("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? "
                                             "AND tipo = 'chat' AND estado_atencion = 'ignorado'"),
            "lineas_improvisadas": cuenta("SELECT COUNT(*) FROM redacciones r JOIN tareas t ON t.id = r.tarea_id "
                                          "WHERE t.sesion_id = ? AND r.estado = 'usada'"),
            "mensajes_al_chat": cuenta("SELECT COUNT(*) FROM mensajes_chat WHERE sesion_id = ? AND estado = 'enviado'"),
            "lineas_con_respaldo": cuenta("SELECT COUNT(*) FROM redacciones r JOIN tareas t ON t.id = r.tarea_id "
                                          "WHERE t.sesion_id = ? AND r.estado = 'tarde'"),
            "subs": cuenta("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? AND tipo = 'sub'"),
            "canciones_cantadas": cuenta("SELECT COUNT(*) FROM tareas WHERE sesion_id = ? AND tipo = 'cancion' "
                                         "AND estado = 'hecha'"),
            "canciones_no_cantadas": [{"pedido": c["id"], "titulo": c["titulo"],
                                       "motivo": {"en_produccion": "seguía en la cocina",
                                                  "lista": "no alcanzó el tiempo",
                                                  "espera_link": "falta el link"}[c["estado"]]} for c in no_cantadas],
            "tareas_fallidas": cuenta("SELECT COUNT(*) FROM tareas WHERE sesion_id = ? AND estado = 'fallida'"),
        }
        from ..db import a_json
        p.db.ejecutar("INSERT INTO resumenes_sesion (sesion_id, contenido, generado_en) VALUES (?, ?, ?) "
                      "ON CONFLICT (sesion_id) DO UPDATE SET contenido = excluded.contenido",
                      (sesion_id, a_json(contenido), self.reloj.ahora()))

    # ── órdenes del manager ───────────────────────────────────────

    def cerrar_ahora(self, slug: str, motivo: str) -> dict:
        p = self.app.personaje(slug)
        s = p.fila.sesion_activa()
        if s is None:
            raise Rechazado("sin_sesion_activa", "no hay un stream activo")
        if s["estado"] == "en_vivo" and s["espera_al_aire_en"] is not None and s["abierta_en"] is None:
            # Cortar durante la espera al aire: el show nunca abrió, así que
            # no hay despedida que decir (sin la receta de cierre). Pero la
            # sesión sí se limpia como en `terminar_sesion` (interrumpir,
            # cancelar pendientes, chat y encargos) y la escena pasa a
            # DESPEDIDA con una tarea de escena sola, la única que queda
            # viva: la sesión queda en «cierre» y, cuando el Conductor la
            # termina, el Programador termina la sesión (review de #104).
            nombre = p.paquete.escenas.get("DESPEDIDA")
            if nombre is None:
                self._limpiar_sesion(p, s["id"], motivo)
                p.poner_estado_sesion(s["id"], "abortada", motivo)
                if s["turno_ref"]:
                    self.anfitrion.poner_estado_turno(s["turno_ref"], "cancelado", motivo)
                return {"sesion_id": s["id"], "estado": "abortada"}
            despedida_id = p.fila.encolar(
                tipo="seccion", prioridad=4, origen="sistema", clave=f"despedida-{s['id']}",
                receta="despedida",
                pasos=[PasoDef("escena", parametros={"logica": "DESPEDIDA", "nombre": nombre})],
                sesion_id=s["id"])
            self._limpiar_sesion(p, s["id"], motivo, excepto=(despedida_id,))
            p.poner_estado_sesion(s["id"], "cierre")
            if s["turno_ref"]:
                self.anfitrion.poner_estado_turno(s["turno_ref"], "cerrando")
            return {"sesion_id": s["id"], "estado": "cierre"}
        if s["estado"] == "en_vivo":
            self.iniciar_cierre(p, s["id"], corte=True)
            return {"sesion_id": s["id"], "estado": "cierre"}
        if s["estado"] == "cierre":
            return {"sesion_id": s["id"], "estado": "cierre"}
        p.poner_estado_sesion(s["id"], "abortada", motivo)
        if s["turno_ref"]:
            self.anfitrion.poner_estado_turno(s["turno_ref"], "cancelado", motivo)
        return {"sesion_id": s["id"], "estado": "abortada"}

    def reprogramar(self, slug: str, nuevo_inicio: int, *, modo: str, fin: str) -> dict:
        p = self.app.personaje(slug)
        ahora = self.reloj.ahora()
        s = p.fila.sesion_activa()
        en_espera_al_aire = bool(s and s["estado"] == "en_vivo" and s["espera_al_aire_en"] is not None
                                 and s["abierta_en"] is None)
        if s and s["estado"] == "cierre":
            raise Rechazado("ya_en_vivo", "el stream ya está al aire; no se puede mover su inicio")
        if s and s["estado"] == "en_vivo" and not en_espera_al_aire:
            raise Rechazado("ya_en_vivo", "el stream ya está al aire; no se puede mover su inicio")
        if en_espera_al_aire and modo != "al_aire_en_espera":
            raise Rechazado("ya_al_aire_en_espera",
                            "el stream ya salió al aire en la escena de espera; no se puede volver a cerrado")
        if s and s["turno_ref"]:
            turno = self.anfitrion.turno(s["turno_ref"])
        else:
            proximos = [t for t in self.anfitrion.turnos(slug, desde=ahora) if t["estado"] == "programado"]
            if not proximos:
                raise Rechazado("sin_turno", "no hay un turno próximo que reprogramar")
            turno = proximos[0]
        delta = nuevo_inicio - turno["inicio"]
        nuevo_fin = turno["fin"] + delta if fin == "correr" else turno["fin"]
        if nuevo_fin <= nuevo_inicio:
            raise Rechazado("fin_antes_de_inicio", "con ese inicio el turno quedaría sin duración")
        # El modo se guarda (turno y, si ya existe, sesión), no solo se regresa:
        # quien lo ejecuta es el Programador cuando llegue cada hora (#27).
        # `inicio_original` es el inicio antes del primer movimiento y se
        # conserva entre movimientos: mover primero con «abrir_tarde» y luego
        # con «al_aire_en_espera» no debe perder la hora que el público
        # esperaba al principio (review de #104).
        inicio_original = turno["inicio_original"] or turno["inicio"]
        # Con «al_aire_en_espera», `aire_desde` es esa hora original, pero
        # solo si el inicio se retrasa respecto a ella: al adelantar el
        # inicio, guardar la hora vieja haría salir al aire tarde, después
        # de la hora pedida (review de #104, punto alto).
        aire_desde = None
        if modo == "al_aire_en_espera" and nuevo_inicio > inicio_original:
            aire_desde = inicio_original
        # La autorización se revisa contra la hora en que de verdad se sale
        # al aire, COALESCE(aire_desde, inicio), no solo contra la ventana
        # nueva (review de #104).
        if turno["estado"] != "programado" and not self.anfitrion.autorizacion_vigente(
                slug, aire_desde if aire_desde is not None else nuevo_inicio, nuevo_fin):
            raise Rechazado("sin_autorizacion", "la autorización vigente no cubre el nuevo horario")
        self.anfitrion.mover_turno(turno["id"], nuevo_inicio, nuevo_fin,
                                   modo_inicio=modo, aire_desde=aire_desde,
                                   inicio_original=inicio_original)
        if s:
            p.db.ejecutar("UPDATE sesiones SET inicio_programado = ?, fin_programado = ?, "
                          "modo_inicio = ?, aire_desde = ? WHERE id = ?",
                          (nuevo_inicio, nuevo_fin, modo, aire_desde, s["id"]))
        return {"turno_id": turno["id"], "inicio": nuevo_inicio, "fin": nuevo_fin, "modo": modo,
                "aire_desde": aire_desde,
                "escena_mientras": "ESPERA" if modo == "al_aire_en_espera" else None}
