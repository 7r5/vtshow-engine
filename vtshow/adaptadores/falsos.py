"""Adaptadores falsos: el mundo exterior simulado sobre un reloj.

Modelan lo que importa para probar la fila: que el audio tarda, que OBS a
veces no cambia de escena a la primera, que un medio termina solo, y que el
mundo real sigue existiendo aunque el Conductor muera.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..nucleo.boca import nivel_en
from ..reloj import Reloj


@dataclass
class _Audio:
    clave: str
    texto: str
    inicio: int
    fin: int
    cortado: bool = False
    filtro: str | None = None
    filtro_parametros: dict | None = None


class VozFalsa:
    def __init__(self, reloj: Reloj, ms_por_caracter: int = 55, minimo_ms: int = 900):
        self.reloj = reloj
        self.ms_por_caracter = ms_por_caracter
        self.minimo_ms = minimo_ms
        self.registro: list[_Audio] = []
        self._por_clave: dict[str, _Audio] = {}

    def duracion(self, texto: str) -> int:
        return max(self.minimo_ms, len(texto) * self.ms_por_caracter)

    def reproducir(self, clave: str, texto: str, filtro: str | None = None,
                   filtro_parametros: dict | None = None) -> None:
        ahora = self.reloj.ahora()
        audio = _Audio(clave, texto, ahora, ahora + self.duracion(texto), filtro=filtro,
                       filtro_parametros=filtro_parametros)
        self.registro.append(audio)
        self._por_clave[clave] = audio

    def estado(self, clave: str) -> str:
        audio = self._por_clave.get(clave)
        if audio is None:
            return "desconocido"
        if audio.cortado:
            return "desconocido"
        return "terminado" if self.reloj.ahora() >= audio.fin else "sonando"

    def detener(self) -> None:
        ahora = self.reloj.ahora()
        for audio in self.registro:
            if audio.inicio <= ahora < audio.fin and not audio.cortado:
                audio.cortado = True
                audio.fin = ahora

    def veces_dicho(self, texto: str) -> int:
        return sum(1 for a in self.registro if a.texto == texto and not a.cortado)

    def intervalos(self) -> list[tuple[int, int]]:
        return [(a.inicio, a.fin) for a in self.registro]


class EscenaFalsa:
    """OBS simulado. `rebeldes` = cuántas veces ignora el cambio a cada escena."""

    def __init__(self, reloj: Reloj, inicial: str = "ESPERA", duraciones_ms: dict[str, int] | None = None,
                 rebeldes: dict[str, int] | None = None, duracion_por_defecto_ms: int = 180_000,
                 volumen_rebelde: bool = False, avatar: "AvatarFalso | None" = None, guia_al_aire: bool = False,
                 deriva_ms: int = 0, cierre_rebelde: bool = False):
        self.reloj = reloj
        self._actual = inicial
        self.duraciones = duraciones_ms or {}
        self.rebeldes = dict(rebeldes or {})
        self.duracion_por_defecto = duracion_por_defecto_ms
        self.historial: list[tuple[int, str]] = [(reloj.ahora(), inicial)]
        self._medios: dict[str, tuple[int, int, bool]] = {}
        self._reproducciones: dict[str, int] = {}
        self._efectos: dict[str, str] = {}
        self.volumen_rebelde = volumen_rebelde
        self._musica: dict | None = None
        self.musicas_iniciadas: list[tuple[int, str, str]] = []
        self._rampa = (0.0, 0.0, 0, 0)       # desde, hacia, inicio, ms
        self.historial_volumen: list[tuple[int, float, int]] = []
        # canto
        self.avatar = avatar
        self.guia_al_aire = guia_al_aire        # simula la voz guía saliendo al aire (no debe pasar)
        self.deriva_ms = deriva_ms
        self.cierre_rebelde = cierre_rebelde
        self.precargadas: list[str] = []         # claves que el Conductor mandó precargar, en orden
        self._cantos: dict[str, dict] = {}       # clave → {inicio, plan, cortado}
        self._en_pantalla = False                # letra, guía o avatar fuera de su lugar
        self.lineas_mostradas: list[tuple[int, int]] = []    # (momento, n)

    def cambiar(self, nombre: str) -> None:
        if self.rebeldes.get(nombre, 0) > 0:
            self.rebeldes[nombre] -= 1
            return
        self._actual = nombre
        self.historial.append((self.reloj.ahora(), nombre))

    def actual(self) -> str | None:
        return self._actual

    def reproducir_medio(self, clave: str, archivo: str) -> None:
        ahora = self.reloj.ahora()
        self._medios[clave] = (ahora, ahora + self.duraciones.get(archivo, self.duracion_por_defecto), False)
        self._reproducciones[clave] = self._reproducciones.get(clave, 0) + 1

    def estado_medio(self, clave: str) -> str:
        medio = self._medios.get(clave)
        if medio is None:
            return "desconocido"
        inicio, fin, cortado = medio
        if cortado:
            return "desconocido"
        return "terminado" if self.reloj.ahora() >= fin else "reproduciendo"

    def detener_medio(self) -> None:
        ahora = self.reloj.ahora()
        for clave, (inicio, fin, cortado) in list(self._medios.items()):
            if inicio <= ahora < fin and not cortado:
                self._medios[clave] = (inicio, ahora, True)
        for c in self._cantos.values():
            if not c["cortado"] and ahora - c["inicio"] < c["plan"]["duracion_ms"]:
                c["cortado"] = True

    # ── canto ──
    def precargar(self, clave: str, plan: dict) -> None:
        self.precargadas.append(clave)

    def cantar(self, clave: str, plan: dict) -> None:
        self._cantos[clave] = {"inicio": self.reloj.ahora(), "plan": plan, "cortado": False}
        self._reproducciones[clave] = self._reproducciones.get(clave, 0) + 1
        self._en_pantalla = True

    def canto_estado(self, clave: str) -> dict:
        c = self._cantos.get(clave)
        if c is None or c["cortado"]:
            return {"estado": "desconocido"}
        plan = c["plan"]
        cursor = min(self.reloj.ahora() - c["inicio"], plan["duracion_ms"])
        if cursor >= plan["duracion_ms"]:
            return {"estado": "terminado", "cursor_ms": cursor, "linea": None, "guia_al_aire": False,
                    "expresion": self.avatar.actual() if self.avatar else None, "deriva_ms": 0}
        linea = next((x["n"] for x in plan["letra"] if x["inicio_ms"] <= cursor < x["fin_ms"]), None)
        if linea is not None and (not self.lineas_mostradas or self.lineas_mostradas[-1][1] != linea):
            self.lineas_mostradas.append((self.reloj.ahora(), linea))
        cara = None
        for e in plan["expresiones"]:
            if e["desde_ms"] <= cursor:
                cara = e["expresion"]
        if self.avatar and cara and self.avatar.actual() != cara:
            self.avatar.expresion(cara)   # la página mueve al avatar con el reloj de la canción
        boca = nivel_en(plan["boca"], cursor, plan.get("boca_adelanto_ms", 0)) if plan.get("boca") else None
        return {"estado": "reproduciendo", "cursor_ms": cursor, "linea": linea, "expresion": cara, "boca": boca,
                "guia_al_aire": self.guia_al_aire and bool(plan.get("guia")),
                "deriva_ms": self.deriva_ms if plan.get("balanceo") else 0}

    def canto_cerrar(self, expresion_final: str | None) -> None:
        if self.cierre_rebelde:
            return
        self._en_pantalla = False
        if self.avatar and expresion_final:
            self.avatar.expresion(expresion_final)

    def canto_limpio(self) -> bool:
        return not self._en_pantalla

    def efecto(self, clave: str, nombre: str) -> None:
        self._efectos[clave] = nombre

    def efecto_lanzado(self, clave: str) -> bool:
        return clave in self._efectos

    # ── música y volumen ──
    def musica_iniciar(self, clave: str, archivo: str, nivel: float) -> None:
        ahora = self.reloj.ahora()
        self._musica = {"clave": clave, "archivo": archivo, "inicio": ahora}
        self.musicas_iniciadas.append((ahora, clave, archivo))
        self._rampa = (nivel, nivel, ahora, 0)

    def musica_estado(self, clave: str) -> str:
        if self._musica and self._musica["clave"] == clave:
            return "reproduciendo"
        return "terminado" if any(c == clave for _, c, _ in self.musicas_iniciadas) else "desconocido"

    def musica_activa(self) -> bool:
        return self._musica is not None

    def volumen(self, nivel: float, ms: int) -> None:
        if self.volumen_rebelde or self._musica is None:
            return
        ahora = self.reloj.ahora()
        self._rampa = (self.volumen_actual() or 0.0, nivel, ahora, ms)
        self.historial_volumen.append((ahora, nivel, ms))

    def volumen_actual(self) -> float | None:
        if self._musica is None:
            return None
        desde, hacia, inicio, ms = self._rampa
        if ms <= 0:
            return hacia
        avance = min(max((self.reloj.ahora() - inicio) / ms, 0.0), 1.0)
        return desde + (hacia - desde) * avance

    def volumen_en(self, momento: int) -> float | None:
        """Volumen objetivo vigente en un instante pasado (para revisar la mezcla en pruebas)."""
        nivel = None
        for t, hacia, ms in self.historial_volumen:
            if t + ms <= momento:
                nivel = hacia
        return nivel

    def musica_detener(self) -> None:
        self._musica = None

    def veces_reproducido(self, clave: str) -> int:
        return self._reproducciones.get(clave, 0)


class AvatarFalso:
    def __init__(self, inicial: str = "neutral"):
        self._actual = inicial
        self.historial = [inicial]

    def expresion(self, nombre: str) -> None:
        self._actual = nombre
        self.historial.append(nombre)

    def actual(self) -> str | None:
        return self._actual


_INICIOS = ["fíjate que", "no manches,", "o sea,", "te digo que", "la neta", "ahí te va:", "mira,"]
_MEDIOS = ["mi quincena", "el brazo izquierdo", "la renta de este mes", "mi cargador", "la maquila",
           "el chat de hoy", "mi garantía", "la impresora del jefe", "el wifi del vecino", "mi Instagram"]
_FINALES = ["sigue en pruebas", "ya no me alcanza", "se reinició solo", "me cae bien", "anda raro hoy",
            "pidió aumento", "se quedó cargando"]


_CIERRES = ["y eso que es martes", "como siempre", "no me pregunten cómo", "lo juro por mi batería",
            "pero ahí la llevamos", "y nadie me avisó", "otra vez"]


def _frase(n: int) -> str:
    """Respuestas deterministas y variadas: el LLM falso no debe repetirse más que uno real."""
    import random
    az = random.Random(n)
    return f"{az.choice(_INICIOS)} {az.choice(_MEDIOS)} {az.choice(_FINALES)}, {az.choice(_CIERRES)}."


@dataclass
class LLMFalso:
    """LLM determinista. Modos: 'responder' al mensaje más antiguo, 'fijo' (siempre `texto_fijo`)."""
    modo: str = "responder"
    texto_fijo: str = ""
    emocion: str | None = None
    continuar: bool = True               # con poca gente, desarrolla lo último que dijo
    contextos_vistos: list[dict] = field(default_factory=list)
    _n: int = 0

    def generar(self, contexto: dict) -> dict | None:
        self.contextos_vistos.append(json.loads(json.dumps(contexto)))
        mensajes = contexto.get("mensajes", [])
        if self.modo == "fijo":
            atiende = [mensajes[0]["id"]] if mensajes else []
            tema = contexto.get("tema_manager")
            if not atiende and not tema:
                return None
            return {"texto": self.texto_fijo, "atiende": atiende, "tema_id": tema["id"] if tema else None,
                    "emocion": self.emocion}
        if not mensajes:
            continuar = (contexto.get("ritmo") or {}).get("puede_continuar")
            if self.continuar and continuar:
                self._n += 1
                return {"texto": f"Y otra cosa: {_frase(10_000 + self._n)}", "continua": continuar["tarea_id"],
                        "emocion": self.emocion}
            return None
        m = mensajes[0]
        return {"texto": f"{m['nombre']}, {_frase(m['id'])}", "atiende": [m["id"]], "emocion": self.emocion}

    def redactar(self, redaccion: dict) -> str:
        """Escribe lo que pide una redacción: con sus nombres, corto y sin repetirse."""
        self._n += 1
        nombres = " y ".join(redaccion.get("debe_incluir") or [])
        az = __import__("random").Random(20_000 + self._n)
        texto = f"{nombres + ', ' if nombres else ''}{az.choice(_INICIOS)} {az.choice(_MEDIOS)} {az.choice(_FINALES)}."
        largo = redaccion.get("largo_maximo")
        if largo and len(texto) > largo:
            texto = f"{nombres + ', ' if nombres else ''}{az.choice(_FINALES)}, {self._n}."
        return texto
