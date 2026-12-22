"""Conductor de referencia: el único consumidor de la fila.

Por cada tarea: la marca como sonando, ejecuta sus pasos en orden y verifica
cada uno contra el estado real (escena leída de vuelta, fin del audio, fin
del medio). Si un paso no se logra tras sus reintentos, la tarea falla con
alarma y la escena se regresa a EN VIVO. Nunca «sigue como si nada».

Al retomar una tarea tras una caída, primero pregunta al mundo real si el
paso pendiente ya ocurrió (¿ya sonó la presentación?) antes de repetirlo.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

import httpx

from ..errores import ErrorVtshow
from ..puertos import Avatar, Escena, Voz
from ..reloj import Reloj, SEGUNDO, MINUTO
from .cliente import ClienteNucleo

log = logging.getLogger("vtshow.conductor")


def _es_transitorio(e: Exception) -> bool:
    """El tropiezo es del Núcleo o de la red (transporte, timeout, 5xx): esperar y reintentar
    dentro del proceso. Un rechazo (4xx: sin permiso, no encontrado, invariante) no se arregla
    esperando: eso lo decide el supervisor, no un bucle ciego."""
    return isinstance(e, httpx.HTTPError) or (isinstance(e, ErrorVtshow) and (e.estado_http or 0) >= 500)


class ConductorCaido(RuntimeError):
    """Caída simulada (pruebas de caos)."""


class _Interrumpida(Exception):
    pass


class _PasoPerdido(Exception):
    """El paso no se puede reintentar sin empeorar el show (p. ej. repetir media canción): falla ya."""

    def __init__(self, motivo: str, severidad: str = "critica"):
        super().__init__(motivo)
        self.motivo, self.severidad = motivo, severidad


class Conductor:
    def __init__(self, nucleo: ClienteNucleo, voz: Voz, escena: Escena, avatar: Avatar, reloj: Reloj, *,
                 dueno: str = "conductor", escena_en_vivo: str = "EN_VIVO", latido_ms: int = 5 * SEGUNDO,
                 sondeo_ms: int = 250, espera_escena_ms: int = 3 * SEGUNDO, espera_canto_ms: int | None = None,
                 falla: tuple[int, str] | None = None, registro_esperas: Callable[[dict], None] | None = None,
                 reintento_inicial_ms: int = SEGUNDO, reintento_max_ms: int = 30 * SEGUNDO):
        self.nucleo = nucleo
        self.voz = voz
        self.escena = escena
        self.avatar = avatar
        self.reloj = reloj
        self.dueno = dueno
        self.escena_en_vivo = escena_en_vivo
        self.latido_ms = latido_ms
        self.sondeo_ms = sondeo_ms
        self.espera_escena_ms = espera_escena_ms
        # El arranque de una canción no es un cambio de escena: la página baja la mezcla y verifica su
        # SHA-256 antes de sonar. Por eso `cantar` se precarga en cuanto el paso empieza, y quien lo
        # quiera puede esperar su arranque más que un cambio de escena (`espera_canto_ms`: el servicio
        # del pod lo pone en 5 s, el valor con el que la prueba del avatar lo medía). Sin él, manda la
        # espera de escena: la precarga es lo que quita el arranque en frío, no la espera más larga.
        self.espera_canto_ms = espera_canto_ms
        # Cuánto tarda cada canción en arrancar (#133): una línea por canción, para medir `espera_canto_ms` con la red real.
        self.registro_esperas = registro_esperas
        self._precargada_en: dict[str, int] = {}
        self.falla = falla  # (n del paso, momento): 'antes' | 'empezado' | 'hecho'
        self.reintento_inicial_ms = reintento_inicial_ms
        self.reintento_max_ms = reintento_max_ms
        self._ultimo_latido = 0
        # ¿Está el bucle principal ejecutando una tarea? Lo lee el bucle de reporte del
        # pod como guarda extra para pedir la escena inicial (#28): quien decide es el
        # estado de la sesión en el Núcleo (ver `servicio._vuelta_de_reporte`), porque
        # un Conductor recién reiniciado no ha ejecutado nada y aun así puede haber un
        # show al aire. `ultima_tarea_en` queda como dato, ya no como decisión.
        self.tarea_en_curso = False
        self.ultima_tarea_en: int | None = None

    # ── ciclo ─────────────────────────────────────────────────────

    def ejecutar_una(self, espera_ms: int = 0) -> dict | None:
        tarea = self.nucleo.tomar(self.dueno, espera_ms)
        if tarea is None:
            return None
        self._ejecutar(tarea)
        return tarea

    def correr(self, seguir: Callable[[], bool] = lambda: True, espera_ms: int = 25 * SEGUNDO) -> None:
        """El bucle del show. Una caída corta del Núcleo (reinicio del NAS, red que parpadea) NO
        mata al Conductor: el error de transporte o 5xx se espera aquí mismo, con backoff
        creciente, y se vuelve a tomar la fila; la tarea en curso se retoma por su lease y por
        `_ya_ocurrio`, sin repetir lo que ya sonó. Sin esto, cada parpadeo quemaba un reinicio
        del supervisor y tres parpadeos seguidos tumbaban el pod entero."""
        espera = self.reintento_inicial_ms
        while seguir():
            try:
                self.ejecutar_una(espera_ms)
                espera = self.reintento_inicial_ms
            except Exception as e:
                if not _es_transitorio(e):
                    raise
                log.warning("el Núcleo no respondió (%s: %s); reintento en %d ms sin soltar el show",
                            type(e).__name__, e, espera)
                self.reloj.dormir(espera)
                espera = min(espera * 2, self.reintento_max_ms)

    # ── una tarea ─────────────────────────────────────────────────

    def _ejecutar(self, tarea: dict) -> None:
        tid = tarea["id"]
        self._ultimo_latido = self.reloj.ahora()
        self.tarea_en_curso = True
        self.nucleo.sonando(tid, self.dueno)
        try:
            if not tarea["pasos"]:
                self._linea_simple(tarea)
                return
            self._precargar_cantos(tarea)
            for paso in tarea["pasos"]:
                if paso["estado"] in ("hecho", "saltado"):
                    continue
                if not self._paso(tarea, paso):
                    return
            self.nucleo.terminar(tid, self.dueno)
        except _Interrumpida:
            self.voz.detener()
            self._volver_a_en_vivo(tarea)
        finally:
            self.tarea_en_curso = False
            self.ultima_tarea_en = self.reloj.ahora()

    def _precargar_cantos(self, tarea: dict) -> None:
        """Al tomar la tarea: la mezcla de cada paso «cantar» empieza a bajar ya, mientras suenan
        los pasos anteriores (la presentación), no un instante antes de cantar — precargar justo
        antes de `cantar` no adelantaba nada, porque la descarga es la misma espera."""
        for paso in tarea["pasos"]:
            if paso["tipo"] == "cantar" and paso["estado"] not in ("hecho", "saltado"):
                clave = f"t{tarea['id']}p{paso['n']}"
                self._precargada_en[clave] = self.reloj.ahora()
                self.escena.precargar(clave, paso["parametros"]["plan"])

    def _linea_simple(self, tarea: dict) -> None:
        tid, clave, texto = tarea["id"], f"t{tarea['id']}", tarea["texto"] or ""
        payload = tarea.get("payload") or {}
        estado = self.voz.estado(clave)
        if estado != "terminado":
            if estado != "sonando":
                if payload.get("expresion") or payload.get("emocion"):
                    self.avatar.expresion(payload.get("expresion") or payload["emocion"])
                try:
                    self.voz.reproducir(clave, texto, filtro=payload.get("filtro"),
                                        filtro_parametros=payload.get("filtro_parametros"))
                except ErrorVtshow as e:
                    self.nucleo.fallar(tid, self.dueno, f"la voz no pudo decir la línea: {e.codigo}")
                    return
            if not self._esperar(tid, lambda: self.voz.estado(clave) == "terminado", self._tope_audio(texto)):
                self.nucleo.fallar(tid, self.dueno, "el audio no terminó a tiempo")
                return
        self.nucleo.terminar(tid, self.dueno)

    def _paso(self, tarea: dict, paso: dict) -> bool:
        tid, n = tarea["id"], paso["n"]
        clave = f"t{tid}p{n}"
        venia_en_curso = paso["estado"] in ("en_curso", "verificando")
        self._caer_si(n, "antes")
        paso = self.nucleo.paso_empezar(tid, n, self.dueno)
        self._caer_si(n, "empezado")
        intentos = 0
        try:
            evidencia = self._ya_ocurrio(tid, paso, clave) if venia_en_curso else None
            while evidencia is None:
                intentos += 1
                evidencia = self._hacer(tid, paso, clave)
                if evidencia is None and intentos >= paso["max_intentos"]:
                    break
        except _PasoPerdido as e:
            self.nucleo.reportar(e.severidad, f"tarea {tid}, paso {n} «{paso['tipo']}»: {e.motivo}")
            self.nucleo.paso_fallar(tid, n, self.dueno, e.motivo)
            self._volver_a_en_vivo(tarea)
            return False
        if evidencia is None:
            motivo = f"no se logró «{paso['tipo']}» tras {intentos} intentos"
            if paso["obligatorio"]:
                self.nucleo.paso_fallar(tid, n, self.dueno, motivo)
                self._volver_a_en_vivo(tarea)
                return False
            self.nucleo.paso_saltar(tid, n, self.dueno, motivo)
            return True
        self._caer_si(n, "hecho")
        self.nucleo.paso_verificar(tid, n, self.dueno, evidencia)
        return True

    # ── ejecutar y verificar un paso ──────────────────────────────

    def _hacer(self, tid: int, paso: dict, clave: str) -> dict | None:
        tipo, params = paso["tipo"], paso["parametros"]
        if tipo in ("decir", "saludar_llegados"):
            texto = paso.get("texto")
            if not texto:
                return {"sin_texto": True}
            if params.get("expresion") or params.get("emocion"):
                self.avatar.expresion(params.get("expresion") or params["emocion"])
            try:
                self.voz.reproducir(clave, texto, filtro=params.get("filtro"),
                                    filtro_parametros=params.get("filtro_parametros"))
            except ErrorVtshow as e:       # sin voz no hay línea: se reintenta y, si no, falla con su alarma
                self.nucleo.reportar("aviso", f"tarea {tid}: la voz no pudo decir la línea ({e.codigo})")
                return None
            if self._esperar(tid, lambda: self.voz.estado(clave) == "terminado", self._tope_audio(texto)):
                return {"evento": "fin_audio", "clave": clave}
            return None
        if tipo == "esperar_fin_audio":
            return {"evento": "fin_audio_previo"}
        if tipo == "escena":
            nombre = params["nombre"]
            self.escena.cambiar(nombre)
            if self._esperar(tid, lambda: self.escena.actual() == nombre, self.espera_escena_ms):
                return {"escena_leida": self.escena.actual()}
            return None
        if tipo == "reproducir_medio":
            self.escena.reproducir_medio(clave, params["archivo"])
            tope = int(params.get("duracion_ms") or 10 * MINUTO) + MINUTO
            if self._esperar(tid, lambda: self.escena.estado_medio(clave) == "terminado", tope):
                return {"medio": "terminado", "clave": clave}
            self.escena.detener_medio()
            return None
        if tipo == "expresion":
            nombre = params["nombre"]
            self.avatar.expresion(nombre)
            if self._esperar(tid, lambda: self.avatar.actual() == nombre, 2 * SEGUNDO):
                return {"expresion_leida": nombre}
            return None
        if tipo == "celebracion":
            self.escena.efecto(clave, "celebracion")
            return {"efecto": "celebracion"} if self.escena.efecto_lanzado(clave) else None
        if tipo == "pausa":
            ms = int(params.get("ms", 0))
            self._esperar(tid, lambda: False, ms)
            return {"pausa_ms": ms}
        if tipo == "musica":
            nivel = float(params.get("nivel", 0.0))
            self.escena.musica_iniciar(clave, params["archivo"], nivel)
            if self._esperar(tid, lambda: self.escena.musica_estado(clave) == "reproduciendo"
                             and self._cerca(self.escena.volumen_actual(), nivel), 2 * SEGUNDO):
                return {"musica": "sonando", "volumen_leido": self.escena.volumen_actual()}
            return None
        if tipo == "volumen":
            nivel, ms = float(params["nivel"]), int(params.get("ms", 0))
            self.escena.volumen(nivel, ms)
            if self._esperar(tid, lambda: self._cerca(self.escena.volumen_actual(), nivel), ms + 2 * SEGUNDO):
                return {"volumen_leido": round(self.escena.volumen_actual(), 3)}
            return None
        if tipo == "detener_musica":
            self.escena.musica_detener()
            return {"musica": "detenida"} if not self.escena.musica_activa() else None
        if tipo == "chat":
            # El Núcleo ya lo dejó en la bandeja del chat al empezar el paso; la voz no espera el envío.
            return {"chat": "en_bandeja"}
        if tipo == "cantar":
            plan = params["plan"]
            # Sin precargar aquí: la mezcla se mandó a bajar al tomar la tarea (ver
            # `_precargar_cantos`) y `cantar` la encuentra memoizada en la página.
            espera = self.espera_canto_ms if self.espera_canto_ms is not None else self.espera_escena_ms
            pedida_en = self.reloj.ahora()
            self.escena.cantar(clave, plan)
            arranco = self._esperar(tid, lambda: self.escena.canto_estado(clave).get("estado") in
                                    ("reproduciendo", "terminado"), espera)
            self._anotar_espera(tid, paso, clave, plan, espera, pedida_en, arranco)
            if not arranco:
                # No arrancó: se limpia y se reintenta desde cero (aún no se oyó nada).
                self.escena.detener_medio()
                self.escena.canto_cerrar(plan.get("expresion_final"))
                return None
            return self._vigilar_canto(tid, paso, clave)
        raise ValueError(f"tipo de paso desconocido: {tipo}")

    def _anotar_espera(self, tid: int, paso: dict, clave: str, plan: dict, espera: int, pedida_en: int, arranco: bool) -> None:
        """Una línea por canción con lo que tardó en arrancar (#133). Nunca tumba el show: sin dónde escribir, solo avisa."""
        ahora = self.reloj.ahora()
        precargada = self._precargada_en.pop(clave, None)
        if self.registro_esperas is None:
            return
        try:
            self.registro_esperas({"tarea": tid, "paso": paso["n"], "titulo": plan.get("titulo"), "espera_ms": espera,
                                   "arranque_ms": ahora - pedida_en,
                                   "desde_precarga_ms": None if precargada is None else ahora - precargada,
                                   "resultado": "arranco" if arranco else "agotada", "hora_epoch_ms": int(time.time() * 1000)})
        except Exception as e:                               # el registro es una medición: jamás debe parar un show
            log.warning("no se pudo anotar la espera de la canción (%s)", type(e).__name__)

    def _ya_ocurrio(self, tid: int, paso: dict, clave: str) -> dict | None:
        """Tras una caída: ¿el mundo real ya muestra este paso hecho?"""
        tipo, params = paso["tipo"], paso["parametros"]
        if tipo in ("decir", "saludar_llegados"):
            estado = self.voz.estado(clave)
            if estado == "sonando":
                self._esperar(tid, lambda: self.voz.estado(clave) == "terminado", self._tope_audio(paso.get("texto") or ""))
                estado = self.voz.estado(clave)
            return {"evento": "fin_audio", "clave": clave, "recuperado": True} if estado == "terminado" else None
        if tipo == "escena":
            return {"escena_leida": params["nombre"], "recuperado": True} \
                if self.escena.actual() == params["nombre"] else None
        if tipo == "reproducir_medio":
            estado = self.escena.estado_medio(clave)
            if estado == "reproduciendo":
                tope = int(params.get("duracion_ms") or 10 * MINUTO) + MINUTO
                self._esperar(tid, lambda: self.escena.estado_medio(clave) == "terminado", tope)
                estado = self.escena.estado_medio(clave)
            return {"medio": "terminado", "clave": clave, "recuperado": True} if estado == "terminado" else None
        if tipo == "expresion":
            return {"expresion_leida": params["nombre"], "recuperado": True} \
                if self.avatar.actual() == params["nombre"] else None
        if tipo == "celebracion":
            return {"efecto": "celebracion", "recuperado": True} if self.escena.efecto_lanzado(clave) else None
        if tipo == "musica":
            # La pista sigue sonando: no se vuelve a arrancar desde cero.
            return {"musica": "sonando", "recuperado": True} \
                if self.escena.musica_estado(clave) == "reproduciendo" else None
        if tipo == "volumen":
            return {"volumen_leido": self.escena.volumen_actual(), "recuperado": True} \
                if self._cerca(self.escena.volumen_actual(), float(params["nivel"])) else None
        if tipo == "detener_musica":
            return {"musica": "detenida", "recuperado": True} if not self.escena.musica_activa() else None
        if tipo == "chat":
            return {"chat": "en_bandeja", "recuperado": True}  # la bandeja no duplica: misma clave
        if tipo == "cantar":
            # La canción sigue sonando (o ya terminó): se retoma la vigilancia, nunca se reinicia.
            if self.escena.canto_estado(clave).get("estado") in ("reproduciendo", "terminado"):
                return {**self._vigilar_canto(tid, paso, clave), "recuperado": True}
            return None
        return None

    def _vigilar_canto(self, tid: int, paso: dict, clave: str) -> dict:
        """Vigila la canción hasta su fin sostenido y la cierra verificada. Nada de esto se reintenta:
        repetir sería cantar otra vez desde el principio."""
        plan = paso["parametros"]["plan"]
        fin_ms = int(plan.get("fin_sostenido_ms") or 2 * SEGUNDO)
        deriva_maxima = int(plan.get("deriva_maxima_ms") or 80)
        visto = {"lineas": set(), "caras": [], "deriva": 0, "terminado_desde": None, "perdido_desde": None,
                 "aviso_deriva": False, "mitad": False}

        def mirar() -> bool:
            e = self.escena.canto_estado(clave)
            ahora = self.reloj.ahora()
            if e.get("guia_al_aire"):
                self.escena.detener_medio()
                self.escena.canto_cerrar(plan.get("expresion_final"))
                raise _PasoPerdido("la voz guía salió al aire: se cortó la canción")
            estado = e.get("estado")
            if estado == "desconocido":
                visto["perdido_desde"] = visto["perdido_desde"] or ahora
                if ahora - visto["perdido_desde"] >= self.espera_escena_ms:
                    raise _PasoPerdido("la canción dejó de sonar a media canción", "aviso")
                return False
            visto["perdido_desde"] = None
            if e.get("linea") is not None:
                visto["lineas"].add(e["linea"])
            cara = e.get("expresion")
            if cara and (not visto["caras"] or visto["caras"][-1] != cara):
                visto["caras"].append(cara)
            deriva = abs(int(e.get("deriva_ms") or 0))
            visto["deriva"] = max(visto["deriva"], deriva)
            if deriva > deriva_maxima and not visto["aviso_deriva"]:
                visto["aviso_deriva"] = True
                self.nucleo.reportar("aviso", f"«{plan.get('titulo')}»: el balanceo va {deriva} ms fuera del ritmo")
            if not visto["mitad"] and int(e.get("cursor_ms") or 0) * 2 >= int(plan["duracion_ms"]):
                visto["mitad"] = True
                self._caer_si(paso["n"], "durante")
            if estado == "terminado":
                visto["terminado_desde"] = visto["terminado_desde"] if visto["terminado_desde"] is not None else ahora
                return ahora - visto["terminado_desde"] >= fin_ms
            visto["terminado_desde"] = None
            return False

        tope = int(plan["duracion_ms"]) + MINUTO
        if not self._esperar(tid, mirar, tope):
            self.escena.detener_medio()
            self.escena.canto_cerrar(plan.get("expresion_final"))
            raise _PasoPerdido("la canción no terminó a tiempo", "aviso")

        final = plan.get("expresion_final")
        limpio = False
        for _ in range(3):
            self.escena.canto_cerrar(final)
            if self._esperar(tid, lambda: self.escena.canto_limpio() and (not final or self.avatar.actual() == final),
                             self.espera_escena_ms):
                limpio = True
                break
        if not limpio:
            raise _PasoPerdido("no se pudo cerrar el canto: quedó letra, guía o la cara equivocada")
        return {"canto": "terminado", "clave": clave, "lineas_mostradas": len(visto["lineas"]),
                "lineas_de_letra": len(plan.get("letra") or []), "cambios_expresion": len(visto["caras"]),
                "deriva_max_ms": visto["deriva"], "guia_al_aire": False, "expresion_final": self.avatar.actual()}

    @staticmethod
    def _cerca(actual: float | None, nivel: float) -> bool:
        return actual is not None and abs(actual - nivel) <= 0.02

    # ── utilidades ────────────────────────────────────────────────

    def _esperar(self, tid: int, condicion: Callable[[], bool], tope_ms: int) -> bool:
        inicio = self.reloj.ahora()
        while True:
            if condicion():
                return True
            ahora = self.reloj.ahora()
            if ahora - inicio >= tope_ms:
                return False
            if ahora - self._ultimo_latido >= self.latido_ms:
                respuesta = self.nucleo.latido(tid, self.dueno)
                self._ultimo_latido = ahora
                if not respuesta["continuar"]:
                    raise _Interrumpida(respuesta["estado"])
            self.reloj.dormir(self.sondeo_ms)

    @staticmethod
    def _tope_audio(texto: str) -> int:
        return max(15 * SEGUNDO, len(texto) * 150)

    def _volver_a_en_vivo(self, tarea: dict) -> None:
        """Receta de recuperación: nunca dejar el stream en CANTO, con música colgada, en otra escena o
        con la cara de canto puesta tras cortar una canción."""
        if not tarea.get("pasos"):
            return
        if self.escena.musica_activa():
            self.escena.musica_detener()
        cara = self._cara_de_reposo(tarea)
        falta_cerrar = not self.escena.canto_limpio() or bool(cara and self.avatar.actual() != cara)
        if falta_cerrar:
            self.escena.detener_medio()
            self.escena.canto_cerrar(cara)
        self._cambiar_a_en_vivo(tarea)
        if falta_cerrar:
            self._confirmar_cierre(tarea, cara)

    @staticmethod
    def _cara_de_reposo(tarea: dict) -> str | None:
        """La cara con la que queda el avatar tras una canción (`expresion_final` del plan); None si no canta."""
        for paso in tarea.get("pasos") or []:
            if paso["tipo"] == "cantar":
                return paso["parametros"]["plan"].get("expresion_final")
        return None

    def _confirmar_cierre(self, tarea: dict, cara: str | None) -> None:
        """Se lee que la canción cortada quedó limpia y con la cara de reposo; si no, se vuelve a mandar.
        No usa `_esperar`: la tarea ya terminó y el latido la daría por interrumpida otra vez."""
        for intento in range(3):
            if intento:
                self.escena.canto_cerrar(cara)
            tope = self.reloj.ahora() + self.espera_escena_ms
            while True:
                if self.escena.canto_limpio() and (not cara or self.avatar.actual() == cara):
                    return
                if self.reloj.ahora() >= tope:
                    break
                self.reloj.dormir(self.sondeo_ms)
        self.nucleo.reportar("aviso", f"tarea {tarea['id']}: tras cortar el canto quedó letra, guía o la cara equivocada")

    def _cambiar_a_en_vivo(self, tarea: dict) -> None:
        if self.escena.actual() == self.escena_en_vivo:
            return
        self.escena.detener_medio()
        for _ in range(3):
            self.escena.cambiar(self.escena_en_vivo)
            if self.escena.actual() == self.escena_en_vivo:
                return
            self.reloj.dormir(self.sondeo_ms)
        self.nucleo.reportar("critica", f"no se pudo regresar a {self.escena_en_vivo} tras la tarea {tarea['id']}")

    def _caer_si(self, n: int, momento: str) -> None:
        if self.falla == (n, momento):
            raise ConductorCaido(f"caída simulada en el paso {n} ({momento})")
