"""NucleoPersonaje: la base de un personaje y todo lo que opera sobre ella."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from ..db import Base, migrar
from ..errores import InvarianteRota, NoEncontrado, Rechazado
from ..personajes import Paquete
from dataclasses import asdict

from ..recetas import materializar
from ..reloj import Reloj
from . import canto, chat, redacciones, saludos
from .comunidad import Comunidad
from .fila import Fila
from .filtro import FiltroSalida
from .salud import Notificador, Salud


class NucleoPersonaje:
    def __init__(self, *, paquete: Paquete, db: Base, reloj: Reloj, secretos: dict | None = None,
                 notificador: Notificador | None = None,
                 cocina_encolar: Callable[[str, int, int], int] | None = None):
        secretos = secretos or {}
        self.paquete = paquete
        self.slug = paquete.slug
        self.db = db
        self.reloj = reloj
        self.salud = Salud(db, reloj, notificador, prefijo=self.slug)
        self.comunidad = Comunidad(db, reloj, paquete.tz)
        self.filtro = FiltroSalida(
            terminos_protegidos=secretos.get("terminos_protegidos", []),
            terminos_internos=[*paquete.limites.terminos_internos, *paquete.limites.afirmaciones_prohibidas],
            restricciones=self._restricciones)
        self._biblia_sin_datos_protegidos(secretos.get("terminos_protegidos", []))
        self.fila = Fila(db, reloj, self.salud,
                         componer_saludo=lambda nombres, semilla: saludos.componer(self, nombres, semilla),
                         al_paso_chat=lambda tarea, paso: chat.paso_de_receta(self, tarea, paso),
                         tras_decir=lambda tarea, textos, payload: chat.tras_decir(self, tarea, textos, payload))
        self._cocina_encolar = cocina_encolar
        self.app = None  # lo pone vtshow.nucleo.app.Nucleo

    def _biblia_sin_datos_protegidos(self, protegidos: list[str]) -> None:
        """Todo lo de la Biblia viaja al LLM: un nombre real ahí sería una fuga. El Núcleo no arranca así."""
        solo_protegidos = FiltroSalida(terminos_protegidos=protegidos)
        b = self.paquete.biblia
        textos = [(nombre, texto) for nombre, texto in b.capas_fijas] + \
            [(m.nombre, m.texto) for m in b.modulos] + \
            [(f"ejemplos ({e.situacion[:30]})", e.respuesta + " " + e.situacion) for e in b.ejemplos] + \
            [(f"tarjeta {t.codigo}", t.model_dump_json()) for t in b.tarjetas]
        sucios = [nombre for nombre, texto in textos if not solo_protegidos.permite(texto)]
        if sucios:
            raise InvarianteRota("biblia_con_dato_protegido",
                                 f"la Biblia trae un término protegido en: {', '.join(sucios)}")

    @classmethod
    def abrir(cls, ruta_db: Path | str, paquete: Paquete, reloj: Reloj, **kwargs) -> "NucleoPersonaje":
        db = Base(ruta_db)
        migrar(db, "personaje", reloj.ahora())
        actual = db.valor("SELECT valor FROM meta WHERE clave = 'personaje_slug'")
        if actual is None:
            db.ejecutar("INSERT INTO meta (clave, valor) VALUES ('personaje_slug', ?)", (paquete.slug,))
        elif actual != paquete.slug:
            raise InvarianteRota("base_de_otro_personaje",
                                 f"{ruta_db} pertenece a «{actual}», no a «{paquete.slug}»")
        return cls(paquete=paquete, db=db, reloj=reloj, **kwargs)

    # ── piezas compartidas ────────────────────────────────────────

    def _restricciones(self) -> list[dict]:
        ahora = self.reloj.ahora()
        return [dict(f) for f in self.db.todos(
            "SELECT id, tipo, valor, patron FROM restricciones_salida WHERE vigente_desde <= ? "
            "AND (vigente_hasta IS NULL OR vigente_hasta > ?)", (ahora, ahora))]

    def voz_de(self, tipo: str, emocion: str | None = None) -> dict:
        """Emoción y filtro de voz para lo que no genera el Cerebro (saludos, alertas, órdenes)."""
        biblia = self.paquete.biblia
        emocion = emocion or biblia.emocion_para(tipo)
        if emocion not in biblia.emociones.validas:
            raise InvarianteRota("emocion_invalida", f"«{emocion}» no es una emoción del personaje")
        filtro = biblia.filtro_de(emocion)
        return {"emocion": emocion, "filtro": filtro.filtro if filtro else None,
                "filtro_parametros": filtro.parametros if filtro else None,
                "expresion": self.paquete.avatar.estado_de(emocion)}

    def cocina_encolar(self, cancion_id: int, prioridad: int) -> int:
        if self._cocina_encolar is None:
            raise InvarianteRota("sin_cocina", "este Núcleo no tiene cocina configurada")
        return self._cocina_encolar(self.slug, cancion_id, prioridad)

    def encolar_receta(self, nombre: str, *, tipo: str, prioridad: int, clave: str, variables: dict,
                       cancion_id: int | None = None, payload: dict | None = None,
                       pendientes: list[str] | None = None, origen: str = "receta",
                       caduca_en: int | None = None, sesion_id: int | None = None) -> int:
        receta = self.paquete.recetas.get(nombre)
        if receta is None:
            raise NoEncontrado("receta", f"el personaje no tiene la receta «{nombre}»")
        enlaces = {k: self.paquete.chat.texto_enlace(k) for k in self.paquete.chat.enlaces}
        pasos = materializar(receta, frases=self.paquete.frases, variables=variables, semilla=clave,
                             escenas=self.paquete.escenas, pendientes_cierre=pendientes, enlaces=enlaces)
        biblia = self.paquete.biblia
        filtro_de_la_tarea = None
        seguimiento = None
        corte = next((i for i, p in enumerate(pasos) if p.tipo == "ceder"), None)
        if corte is not None:
            pasos, despues = pasos[:corte], pasos[corte + 1:]
            if despues:
                seguimiento = despues
        for p in [*pasos, *(seguimiento or [])]:
            if p.texto and not self.filtro.permite(p.texto):
                raise InvarianteRota("filtro_salida", f"un paso de «{nombre}» no pasa el filtro de salida")
            if p.tipo == "chat":
                try:
                    chat.revisar(self, p.texto or "", origen="enlace" if p.parametros.get("enlace") else "receta")
                except Rechazado as e:
                    raise InvarianteRota(e.codigo, f"el paso de chat de «{nombre}»: {e.detalle}") from e
            if p.tipo == "expresion":
                p.parametros["nombre"] = self.paquete.avatar.estado_de(p.parametros["nombre"])
            emocion = p.parametros.get("emocion")
            if emocion:
                if emocion not in biblia.emociones.validas:
                    raise InvarianteRota("emocion_invalida", f"«{emocion}» no es una emoción del personaje")
                p.parametros["expresion"] = self.paquete.avatar.estado_de(emocion)
                filtro = biblia.filtro_de(emocion)
                if filtro:
                    p.parametros["filtro"] = filtro_de_la_tarea = filtro.filtro
                    p.parametros["filtro_parametros"] = filtro.parametros
        if filtro_de_la_tarea:
            # Una receta con voz de filtro cuenta para el candado de filtros de voz.
            payload = {**(payload or {}), "filtro": filtro_de_la_tarea}
        cantar = [p for p in [*pasos, *(seguimiento or [])] if p.tipo == "cantar"]
        if cantar:
            if cancion_id is None:
                raise InvarianteRota("cantar_sin_cancion", f"la receta «{nombre}» canta, pero la tarea no trae canción")
            plan = canto.plan(self, cancion_id)
            for p in cantar:
                p.parametros["plan"] = plan
            for aviso in canto.avisos_del_plan(plan):
                self.salud.alarma("canto", "info", f"«{plan['titulo']}»: {aviso}", clave=f"canto-{cancion_id}-{aviso[:12]}")
        # Cada «improvisar» pide su línea al Cerebro desde ya: así escribe el comentario de la canción
        # mientras ella canta, y no cuando la voz ya está esperando.
        improvisados = [p for p in [*pasos, *(seguimiento or [])] if "improvisar" in p.parametros]
        for k, p in enumerate(improvisados, start=1):
            p.parametros["redaccion"] = f"{clave}#{k}"
        if seguimiento:
            payload = {**(payload or {}), "seguimiento": {"receta": nombre,
                                                         "pasos": [asdict(p) for p in seguimiento]}}
        with self.db.tx():
            tarea_id = self.fila.encolar(tipo=tipo, prioridad=prioridad, origen=origen, clave=clave, receta=nombre,
                                         pasos=pasos, cancion_id=cancion_id, payload=payload, caduca_en=caduca_en,
                                         sesion_id=sesion_id)
            for p in improvisados:
                redacciones.crear(self, clave=p.parametros["redaccion"], tarea_id=tarea_id, tipo=nombre,
                                  descripcion=p.parametros["improvisar"], respaldo=p.texto or "",
                                  debe_incluir=p.parametros.get("incluir"),
                                  largo_maximo=p.parametros.get("largo_maximo"),
                                  emocion=p.parametros.get("emocion") or (payload or {}).get("emocion"))
        return tarea_id

    # ── sesiones ──────────────────────────────────────────────────

    def abrir_sesion(self, *, turno_ref: int | None, inicio: int, fin: int,
                     modo_inicio: str | None = None, aire_desde: int | None = None) -> int:
        cur = self.db.ejecutar(
            "INSERT INTO sesiones (turno_ref, estado, inicio_programado, fin_programado, creada_en, "
            "modo_inicio, aire_desde) VALUES (?, 'preflight', ?, ?, ?, ?, ?)",
            (turno_ref, inicio, fin, self.reloj.ahora(), modo_inicio, aire_desde))
        return cur.lastrowid

    def sesion(self, sesion_id: int) -> dict:
        fila = self.db.uno("SELECT * FROM sesiones WHERE id = ?", (sesion_id,))
        if fila is None:
            raise NoEncontrado("sesion", f"no existe la sesión {sesion_id}")
        return dict(fila)

    def poner_estado_sesion(self, sesion_id: int, estado: str, motivo: str | None = None) -> None:
        ahora = self.reloj.ahora()
        campos = ["estado = ?"]
        params: list = [estado]
        if estado == "en_vivo":
            campos.append("inicio_real = COALESCE(inicio_real, ?)")
            params.append(ahora)
        if estado in ("terminada", "abortada"):
            campos += ["fin_real = ?", "motivo_fin = ?"]
            params += [ahora, motivo]
        self.db.ejecutar(f"UPDATE sesiones SET {', '.join(campos)} WHERE id = ?", (*params, sesion_id))
        if estado in ("terminada", "abortada"):
            # Al cerrar la sesión se recalcula el ranking con la fórmula del personaje.
            self.comunidad.recalcular_ranking(self.paquete.comunidad.ranking)
        self.fila.avisador.notificar()

    def recuperar(self) -> None:
        self.fila.recuperar()
        chat.recuperar(self)
        self.comunidad.purgar_textos_vencidos()

    # ── observabilidad ────────────────────────────────────────────

    def fila_visible(self, ultimas: int = 15) -> dict:
        s = self.fila.sesion_activa()
        if s is None:
            return {"sesion": None, "en_curso": None, "pendientes": [], "recientes": []}
        columnas = ("id, tipo, prioridad, origen, estado, texto, receta, encolada_en, tomada_en, sonando_en, "
                    "terminada_en, caduca_en, error")
        pendientes = [dict(f) for f in self.db.todos(
            f"SELECT {columnas} FROM tareas WHERE sesion_id = ? AND estado = 'pendiente' "
            "ORDER BY prioridad, encolada_en, id", (s["id"],))]
        recientes = [dict(f) for f in self.db.todos(
            f"SELECT {columnas} FROM tareas WHERE sesion_id = ? AND estado NOT IN ('pendiente','tomada','sonando') "
            "ORDER BY terminada_en DESC LIMIT ?", (s["id"], ultimas))]
        return {"sesion": s, "en_curso": self.fila.en_curso(), "pendientes": pendientes, "recientes": recientes,
                "frenos": sorted(self.fila.interruptores_vigentes())}
