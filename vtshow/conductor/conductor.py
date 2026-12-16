"""Conductor de referencia: el único consumidor de la fila.

Por cada tarea: la marca como sonando, ejecuta sus pasos en orden y verifica
cada uno contra el estado real (escena leída de vuelta, fin del audio, fin
del medio). Si un paso no se logra tras sus reintentos, la tarea falla con
alarma y la escena se regresa a EN VIVO. Nunca «sigue como si nada».

Al retomar una tarea tras una caída, primero pregunta al mundo real si el
paso pendiente ya ocurrió (¿ya sonó la presentación?) antes de repetirlo.
"""
from __future__ import annotations

from typing import Callable

from ..puertos import Avatar, Escena, Voz
from ..reloj import Reloj, SEGUNDO, MINUTO
from .cliente import ClienteNucleo


class ConductorCaido(RuntimeError):
    """Caída simulada (pruebas de caos)."""


class _Interrumpida(Exception):
    pass


class Conductor:
    def __init__(self, nucleo: ClienteNucleo, voz: Voz, escena: Escena, avatar: Avatar, reloj: Reloj, *,
                 dueno: str = "conductor", escena_en_vivo: str = "EN_VIVO", latido_ms: int = 5 * SEGUNDO,
                 sondeo_ms: int = 250, espera_escena_ms: int = 3 * SEGUNDO,
                 falla: tuple[int, str] | None = None):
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
        self.falla = falla  # (n del paso, momento): 'antes' | 'empezado' | 'hecho'
        self._ultimo_latido = 0

    # ── ciclo ─────────────────────────────────────────────────────

    def ejecutar_una(self, espera_ms: int = 0) -> dict | None:
        tarea = self.nucleo.tomar(self.dueno, espera_ms)
        if tarea is None:
            return None
        self._ejecutar(tarea)
        return tarea

    def correr(self, seguir: Callable[[], bool] = lambda: True, espera_ms: int = 25 * SEGUNDO) -> None:
        while seguir():
            self.ejecutar_una(espera_ms)

    # ── una tarea ─────────────────────────────────────────────────

    def _ejecutar(self, tarea: dict) -> None:
        tid = tarea["id"]
        self._ultimo_latido = self.reloj.ahora()
        self.nucleo.sonando(tid, self.dueno)
        try:
            if not tarea["pasos"]:
                self._linea_simple(tarea)
                return
            for paso in tarea["pasos"]:
                if paso["estado"] in ("hecho", "saltado"):
                    continue
                if not self._paso(tarea, paso):
                    return
            self.nucleo.terminar(tid, self.dueno)
        except _Interrumpida:
            self.voz.detener()
            self._volver_a_en_vivo(tarea)

    def _linea_simple(self, tarea: dict) -> None:
        tid, clave, texto = tarea["id"], f"t{tarea['id']}", tarea["texto"] or ""
        payload = tarea.get("payload") or {}
        estado = self.voz.estado(clave)
        if estado != "terminado":
            if estado != "sonando":
                if payload.get("emocion"):
                    self.avatar.expresion(payload["emocion"])
                self.voz.reproducir(clave, texto, filtro=payload.get("filtro"))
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
        evidencia = self._ya_ocurrio(tid, paso, clave) if venia_en_curso else None
        intentos = 0
        while evidencia is None:
            intentos += 1
            evidencia = self._hacer(tid, paso, clave)
            if evidencia is None and intentos >= paso["max_intentos"]:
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
            if params.get("emocion"):
                self.avatar.expresion(params["emocion"])
            self.voz.reproducir(clave, texto, filtro=params.get("filtro"))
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
        raise ValueError(f"tipo de paso desconocido: {tipo}")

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
        return None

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
        """Receta de recuperación: nunca dejar el stream en CANTO, con música colgada o en otra escena."""
        if not tarea.get("pasos"):
            return
        if self.escena.musica_activa():
            self.escena.musica_detener()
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
