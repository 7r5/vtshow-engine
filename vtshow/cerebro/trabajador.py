"""El Cerebro: lee lo que el Núcleo le arma, le pregunta al LLM (OpenAI o Meta) y propone. Nada más.

Un turno es: ¿hay algo que decidir? → ¿cabe en el presupuesto? → una llamada → el Núcleo revisa la línea
(filtro, formato, largo, que no se repita, frecuencias). Si el Núcleo la rechaza por algo corregible se vuelve
a pedir UNA vez con la razón; si sigue mal, los mensajes se ignoran y se sigue. Nunca se queda atorado en el
mismo mensaje y nunca llama dos veces por lo mismo sin que algo cambie.

Las reglas que evitan gastar en vacío (2026-12-14: 8,515 llamadas sin nada que decir):

- Sin mensajes, sin tema del manager y sin continuación posible, no hay llamada (`prompt.detectar_trabajo`).
- Cada trabajo tiene una firma (los mensajes que ve, el tema, la línea que continúa). Con la misma firma el
  Cerebro llama a lo más `intentos_por_mensaje` veces y, resuelta, nunca más: aunque el modelo se calle y los
  mensajes sigan ahí.
- Con el tema del manager y el chat callado, a lo más una vez cada `tema_cada_min` minutos.
- Si hay una línea suya esperando su turno, o el Cerebro está en pausa, no se llama.

Y una ayuda para que la voz conteste más rápido: cada línea que el Núcleo acepta (turno o redacción) se le pasa a
`precalentar.Precalentador`, que le pide a la voz el audio por adelantado. Nunca bloquea ni tumba al Cerebro.
"""
from __future__ import annotations

import hashlib
import logging
import threading
from collections import Counter
from pathlib import Path

import httpx

from ..errores import ErrorVtshow, Rechazado
from ..reloj import HORA, MINUTO, Reloj
from . import prompt
from .backend import Backend
from .guardia import Cliente
from .respuesta import Respuesta
from .esquema import NOMBRE_REDACCION, NOMBRE_TURNO, esquema_redaccion, esquema_turno
from .guardia import Llamador
from .precalentar import Precalentador
from .secretos import Llave, ocultar

log = logging.getLogger("vtshow.cerebro")

# Cosas que el modelo puede arreglar si se le dice qué falló.
CORREGIBLES = frozenset({"repetida", "larga", "formato", "emocion_invalida", "frecuencia_tarjeta", "enlace_reciente",
                         "enlace_desconocido", "filtro_salida", "sin_fuente", "tarjeta_desconocida", "estilo",
                         "falta_nombre", "sin_texto"})


class Cerebro:
    def __init__(self, backend: Backend, cliente: Cliente, reloj: Reloj, *, llave: Llave | None = None,
                 slug: str = "personaje", latido: Path | None = None):
        self.backend = backend
        self.reloj = reloj
        self.llave = llave
        self.latido = latido        # archivo que `_ciclo` toca al completar cada ciclo: el healthcheck del despliegue mira su edad
        self.config = backend.config()
        self.llamador = Llamador(backend, cliente, self.config, reloj, llave=llave, clave_cache=f"vtshow-{slug}")
        self._hechas: dict[tuple, int] = {}         # firma → cuándo se resolvió
        self._intentos: dict[tuple, int] = {}       # firma → llamadas que ya gastó
        self._redacciones: dict[int, int] = {}      # id de redacción → llamadas que ya gastó (-1 = cerrada)
        self.metricas: Counter = Counter()
        # Con `correr` pide por un hilo propio; sin él (simulación, pruebas) pide en el momento.
        self.precalentador = Precalentador(backend, reloj, self.config.get("voz"), self.metricas, llave=llave)

    # ── turnos ────────────────────────────────────────────────────

    @staticmethod
    def _firma(trabajo: prompt.Trabajo) -> tuple:
        return trabajo.firma

    def _resuelto(self, trabajo: prompt.Trabajo, firma: tuple) -> bool:
        """¿Ya se atendió este trabajo? Un tema del manager con el chat callado sí se retoma, pero no antes de
        `tema_cada_min` minutos desde la última vez (separación real, no cubetas del reloj: una cubeta dejaría
        dos llamadas a segundos de distancia si cruzan su borde)."""
        cuando = self._hechas.get(firma)
        if cuando is None:
            return False
        if trabajo.tipo == "tema" and self.reloj.ahora() - cuando >= self.config["tema_cada_min"] * MINUTO:
            self._hechas.pop(firma, None)
            self._intentos.pop(firma, None)
            return False
        return True

    def _limpiar(self) -> None:
        corte = self.reloj.ahora() - HORA
        for firma in [f for f, cuando in self._hechas.items() if cuando < corte]:
            self._hechas.pop(firma, None)
            self._intentos.pop(firma, None)

    def turno(self, contexto: dict | None = None) -> str:
        """Un ciclo. Regresa qué pasó (para métricas y pruebas): sin_trabajo, ya_resuelto, bloqueado:<motivo>,
        error, hablo, texto, callo, ignorados o descartado."""
        ctx = contexto if contexto is not None else self.backend.contexto()
        trabajo = prompt.detectar_trabajo(ctx)
        if trabajo is None:
            return self._contar("sin_trabajo")
        firma = self._firma(trabajo)
        if self._resuelto(trabajo, firma):
            return self._contar("ya_resuelto")
        self._limpiar()
        fijo = prompt.parte_fija(ctx)
        emociones = ctx["emociones"]
        enlaces = [e["clave"] for e in (ctx.get("chat") or {}).get("enlaces", [])]
        esquema = esquema_turno(emociones, enlaces)
        maximo = self.config["intentos_por_mensaje"]
        correccion = None
        while self._intentos.get(firma, 0) < maximo:
            try:
                variable = prompt.turno_que_cabe(ctx, trabajo, correccion, fijo,
                                                 self.config["presupuesto"]["tokens_entrada_max"])
            except prompt.PromptDemasiado:
                self._hechas[firma] = self.reloj.ahora()
                self.backend.alarma("aviso", "El prompt del Cerebro no cabe en el tope de tokens de entrada aun "
                                    "recortado: no se llama. Sube tokens_entrada_max o acorta la Biblia.",
                                    clave="cerebro-prompt-grande")
                return self._contar("descartado")
            r = self.llamador.llamar(proposito="turno", fijo=fijo, variable=variable,
                                     nombre_esquema=NOMBRE_TURNO, esquema=esquema)
            if r.resultado == "bloqueado":
                return self._contar(f"bloqueado:{r.motivo}")
            if r.resultado in ("error_http", "error_red"):
                return self._contar("error")        # el siguiente ciclo reintenta; el corta-circuito y el libro frenan
            self._intentos[firma] = self._intentos.get(firma, 0) + 1
            self.metricas["llamadas_turno"] += 1
            if not r.ok:
                self.metricas[f"respuesta_{r.resultado}"] += 1
                correccion = None
                continue
            veredicto, correccion = self._aplicar(ctx, trabajo, firma, r.datos)
            if veredicto != "corregir":
                self._hechas[firma] = self.reloj.ahora()
                return self._contar(veredicto)
        # Se acabaron los intentos sin una línea buena: se sueltan los mensajes y se sigue.
        self._hechas[firma] = self.reloj.ahora()
        if trabajo.tipo == "mensajes" and trabajo.mensaje_ids:
            self._ignorar(firma, list(trabajo.mensaje_ids))
            return self._contar("ignorados")
        return self._contar("descartado")

    @staticmethod
    def _correccion(e: Rechazado, texto: str) -> dict:
        """Qué falló, para que el modelo lo corrija. Lo que el filtro bloqueó no se le devuelve: sería repetirlo."""
        c = {"rechazo": e.codigo, "detalle": e.detalle[:200]}
        if e.codigo != "filtro_salida":
            c["tu_texto"] = texto[:300]
        return c

    def _contar(self, resultado: str) -> str:
        self.metricas[f"turno:{resultado}"] += 1
        return resultado

    def _clave(self, firma: tuple, etiqueta: str = "") -> str:
        huella = hashlib.sha256(repr((firma, self._intentos.get(firma, 0))).encode()).hexdigest()[:20]
        return f"cerebro-{etiqueta}{huella}"

    def _ignorar(self, firma: tuple, ids: list[int]) -> None:
        try:
            self.backend.proponer(texto="", ignora=ids, clave=self._clave(firma, "ign-"))
        except ErrorVtshow as e:
            self.metricas[f"rechazo:{e.codigo}"] += 1

    def _aplicar(self, ctx: dict, trabajo: prompt.Trabajo, firma: tuple, datos: dict) -> tuple[str, dict | None]:
        """Lo que el modelo decidió, contra el Núcleo. Regresa (veredicto, corrección si hay que repetir)."""
        visibles = {m["id"] for m in ctx.get("mensajes", [])}
        accion = datos.get("accion")
        texto = (datos.get("texto") or "").strip()
        if accion == "callar" or (not texto and accion in ("hablar", "texto") and trabajo.tipo != "mensajes"):
            ignora = [i for i in datos.get("ignora") or [] if i in visibles]
            if ignora:
                self._ignorar(firma, ignora)
            self.metricas["callo"] += 1
            return "callo", None
        if not texto:
            return "corregir", {"rechazo": "sin_texto", "detalle": "dijiste hablar pero no escribiste la línea"}
        cantando = ctx.get("canto") is not None
        atiende = [i for i in datos.get("atiende") or [] if i in visibles]
        ignora = [i for i in datos.get("ignora") or [] if i in visibles and i not in atiende]
        intento = min(self._intentos.get(firma, 1), 2)
        try:
            if cantando:
                if not atiende:
                    return "corregir", {"rechazo": "sin_fuente", "detalle": "cantando contestas por texto a un mensaje: di cuál en «atiende»"}
                self.backend.respuesta_texto(texto=texto, clave=self._clave(firma, "txt-"), atiende=atiende)
                self.metricas["texto"] += 1
                return "texto", None
            cuerpo: dict = {"texto": texto, "clave": self._clave(firma), "ignora": ignora, "intento": intento,
                            "emocion": datos.get("emocion"), "tarjeta": datos.get("tarjeta"),
                            "enlace": datos.get("enlace")}
            if trabajo.tipo == "mensajes":
                cuerpo["atiende"] = atiende
            elif trabajo.tipo == "tema":
                cuerpo["tema_id"] = trabajo.tema_id
            else:
                cuerpo["continua"] = trabajo.continua
            tarea_id = self.backend.proponer(**cuerpo)
            self.metricas["hablo"] += 1
            if tarea_id:
                self.precalentador.pedir(texto)     # ya está entregada: precalentar es ayuda, nunca un paso
            return "hablo", None
        except Rechazado as e:
            self.metricas[f"rechazo:{e.codigo}"] += 1
            if e.codigo in CORREGIBLES:
                return "corregir", self._correccion(e, texto)
            return "descartado", None               # el mundo cambió (sesión, pausa, hilo vencido...): nada que corregir
        except ErrorVtshow as e:
            self.metricas[f"rechazo:{e.codigo}"] += 1
            return "descartado", None

    # ── redacciones ───────────────────────────────────────────────

    def redactar_pendientes(self, pendientes: list[dict] | None = None, espera_ms: int = 0) -> int:
        """Escribe lo que piden las recetas y los eventos (saludos, subs, comentarios). Regresa cuántas entregó.
        La voz las está esperando, así que van antes que cualquier turno."""
        lista = pendientes if pendientes is not None else self.backend.redacciones(espera_ms)
        lista = [r for r in lista if self._redacciones.get(r["id"], 0) >= 0]
        if not lista:
            return 0
        ctx = self.backend.contexto()
        ultimas = ctx.get("ultimas_lineas") or []
        ctx_fijo = prompt.parte_fija(ctx)
        escritas = 0
        maximo = self.config["intentos_por_mensaje"]
        for r in lista:
            correccion = None
            while 0 <= self._redacciones.get(r["id"], 0) < maximo:
                variable = prompt.parte_variable_redaccion(r, ultimas, correccion)
                resp = self.llamador.llamar(proposito="redaccion", fijo=ctx_fijo, variable=variable,
                                            nombre_esquema=NOMBRE_REDACCION, esquema=esquema_redaccion())
                if resp.resultado == "bloqueado":
                    self._contar(f"bloqueado:{resp.motivo}")
                    return escritas                 # suena el respaldo; el resto tampoco podría llamar
                if resp.resultado in ("error_http", "error_red"):
                    return escritas
                n = self._redacciones.get(r["id"], 0) + 1
                self._redacciones[r["id"]] = n
                self.metricas["llamadas_redaccion"] += 1
                if not resp.ok:
                    correccion = None
                    continue
                texto = str(resp.datos.get("texto") or "").strip()
                try:
                    self.backend.redactar(r["id"], texto, min(n, 2))
                    escritas += 1
                    self.metricas["redacciones_escritas"] += 1
                    self._redacciones[r["id"]] = -1
                    self.precalentador.pedir(texto)     # la voz la está esperando: que ya vaya haciendo su audio
                    break
                except Rechazado as e:
                    self.metricas[f"rechazo_redaccion:{e.codigo}"] += 1
                    if e.codigo not in CORREGIBLES:  # cerrada o fuera de show: ya sonó el respaldo
                        self._redacciones[r["id"]] = -1
                        break
                    correccion = self._correccion(e, texto)
            if self._redacciones.get(r["id"], 0) >= maximo:
                self._redacciones[r["id"]] = -1     # sin línea buena: suena el respaldo
                self.metricas["redacciones_al_respaldo"] += 1
        if len(self._redacciones) > 2000:
            self._redacciones = {k: v for k, v in list(self._redacciones.items())[-500:]}
        return escritas

    # ── el servicio ───────────────────────────────────────────────

    def _vigilar(self, parar: threading.Event, nombre: str, fn) -> None:
        espera = self.config["poll_s"]
        while not parar.is_set():
            try:
                fn()
                espera = self.config["poll_s"]
            except (ErrorVtshow, httpx.HTTPError, OSError) as e:
                log.warning("%s: %s", nombre, ocultar(f"{type(e).__name__}: {e}", self.llave))
                espera = min(espera * 2, 60)        # la API del Núcleo no responde: no se le insiste cada segundo
            except Exception as e:                  # un error mío no tira el servicio ni lo pone a girar
                log.error("%s: error inesperado %s", nombre, ocultar(f"{type(e).__name__}: {e}", self.llave))
                espera = min(espera * 2, 60)
            parar.wait(espera)

    def correr(self, parar: threading.Event | None = None) -> None:
        """Tres hilos: las redacciones (la voz las espera: long-poll), los turnos (cada `poll_s`) y el que le pide a la
        voz que precalente lo que ya se aceptó (para que ninguno de los dos espere a la voz)."""
        parar = parar or threading.Event()
        self.precalentador.iniciar(parar)           # antes que los hilos que le piden: ninguno espera a la voz
        hilo = threading.Thread(target=self._vigilar, daemon=True, name="redacciones",
                                args=(parar, "redacciones", lambda: self.redactar_pendientes(espera_ms=20_000)))
        hilo.start()
        try:
            self._vigilar(parar, "turnos", self._ciclo)
        finally:
            parar.set()
            hilo.join(timeout=5)
            self.precalentador.detener()

    def _ciclo(self) -> None:
        self.turno()
        self.backend.latido("vigilando")
        if self.latido is not None:
            # El latido se toca solo con el ciclo COMPLETO: un Cerebro colgado a media llamada
            # o que perdió el Núcleo no lo toca, y el healthcheck lo ve por la edad del archivo.
            try:
                self.latido.touch()
            except OSError as e:
                log.warning("no pude tocar el latido %s: %s", self.latido, e)
