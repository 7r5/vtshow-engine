"""El puerto `Voz` de verdad: pide el audio al servicio de voz y lo reproduce completo.

    VozReal ──► fuente (ServicioVoz aquí mismo, o ClienteVoz contra el NAS) ──► Dicho (audio listo)
       └─────► Reproductor (la bocina de esta máquina, o el audio del pod)

Reglas que esto cuida:

- **Nada se corta.** `estado()` dice «terminado» solo cuando el audio sonó hasta el final; solo
  `detener()` lo interrumpe, y solo lo llama el Conductor cuando una tarea se interrumpe.
- **Nada se dice dos veces.** La misma clave que ya suena o ya sonó no vuelve a empezar (un Conductor
  que se reinicia pregunta primero con `estado()`).
- **Nada a medias.** Si el audio no se pudo generar, `reproducir` falla con `VozNoDisponible` y el
  Conductor lo reporta; no suena otra cosa en su lugar.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..errores import VozNoDisponible
from ..puertos import EstadoAudio
from ..reloj import Reloj, RelojReal
from ..voz.servicio import Dicho

HOLGURA_MS = 150          # lo que se espera de más sin poder preguntarle a la bocina si ya terminó


class Fuente(Protocol):
    def audio(self, texto: str, filtro: str | None = None, parametros: dict | None = None) -> Dicho:
        ...


class Reproductor(Protocol):
    def iniciar(self, clave: str, dicho: Dicho) -> None:
        ...

    def estado(self, clave: str) -> EstadoAudio:
        ...

    def detener(self) -> None:
        ...


@dataclass
class Dicha:
    clave: str
    texto: str
    inicio: int
    fin: int
    filtro: str | None = None
    filtro_parametros: dict | None = None
    cortado: bool = False
    dicho: Dicho | None = None


class VozReal:
    def __init__(self, fuente: Fuente, reproductor: Reproductor, reloj: Reloj | None = None):
        self.fuente = fuente
        self.reproductor = reproductor
        self.reloj = reloj or RelojReal()
        self.registro: list[Dicha] = []

    def reproducir(self, clave: str, texto: str, filtro: str | None = None,
                   filtro_parametros: dict | None = None) -> None:
        if self.reproductor.estado(clave) != "desconocido":
            return                       # ya suena o ya sonó: nunca dos veces
        dicho = self.fuente.audio(texto, filtro, filtro_parametros)
        self.reproductor.iniciar(clave, dicho)
        ahora = self.reloj.ahora()
        self.registro.append(Dicha(clave, texto, ahora, ahora + dicho.duracion_ms, filtro, filtro_parametros,
                                   dicho=dicho))

    def estado(self, clave: str) -> EstadoAudio:
        return self.reproductor.estado(clave)

    def detener(self) -> None:
        ahora = self.reloj.ahora()
        self.reproductor.detener()
        for d in self.registro:
            if d.inicio <= ahora < d.fin and not d.cortado:
                d.cortado, d.fin = True, ahora

    # Lo mismo que muestra la voz falsa de las pruebas, para medir con las mismas preguntas.
    def veces_dicho(self, texto: str) -> int:
        return sum(1 for d in self.registro if d.texto == texto and not d.cortado)

    def intervalos(self) -> list[tuple[int, int]]:
        return [(d.inicio, d.fin) for d in self.registro]


# ── reproductores ─────────────────────────────────────────────────

class ReproductorFalso:
    """Reproduce sobre un reloj (el de las simulaciones): sabe cuánto dura el audio y cuándo termina."""

    def __init__(self, reloj: Reloj):
        self.reloj = reloj
        self._sonando: dict[str, tuple[int, int, bool]] = {}      # clave → inicio, fin, cortado
        self.reproducidos: list[tuple[str, Dicho]] = []

    def iniciar(self, clave: str, dicho: Dicho) -> None:
        ahora = self.reloj.ahora()
        self._sonando[clave] = (ahora, ahora + dicho.duracion_ms, False)
        self.reproducidos.append((clave, dicho))

    def estado(self, clave: str) -> EstadoAudio:
        s = self._sonando.get(clave)
        if s is None or s[2]:
            return "desconocido"
        return "terminado" if self.reloj.ahora() >= s[1] else "sonando"

    def detener(self) -> None:
        ahora = self.reloj.ahora()
        for clave, (inicio, fin, cortado) in list(self._sonando.items()):
            if inicio <= ahora < fin and not cortado:
                self._sonando[clave] = (inicio, ahora, True)

    def sonadas(self) -> list[tuple[str, int, int, bool, Dicho]]:
        """Lo que de verdad sonó, según la bocina: (clave, inicio, fin, cortado, audio). Para medir «nada se corta»."""
        return [(clave, *self._sonando[clave], dicho) for clave, dicho in self.reproducidos]


class ReproductorMudo(ReproductorFalso):
    """Sin bocina: deja pasar el tiempo real de cada audio pero no suena. Para máquinas sin salida de audio."""

    def __init__(self, reloj: Reloj | None = None):
        super().__init__(reloj or RelojReal())


class ReproductorLocal:
    """La bocina de esta máquina: `winsound` en Windows, `afplay` en Mac y el primer reproductor que haya en Linux.

    `comando` permite poner otro (con `{archivo}` donde va el WAV); sin él, se busca el de siempre.
    """

    def __init__(self, comando: list[str] | None = None, reloj: Reloj | None = None, carpeta: Path | None = None):
        self.reloj = reloj or RelojReal()
        self._comando = comando or self._buscar()
        if self._comando is None and sys.platform != "win32":
            raise VozNoDisponible("voz_sin_reproductor", "no encuentro con qué reproducir audio (paplay, aplay, ffplay, afplay)")
        self._carpeta = Path(carpeta or tempfile.mkdtemp(prefix="vtshow-voz-"))
        self._actual: tuple[str, subprocess.Popen | None, int, int] | None = None   # clave, proceso, inicio, fin
        self._cortada: set[str] = set()
        self._terminadas: dict[str, bool] = {}

    @staticmethod
    def _buscar() -> list[str] | None:
        if sys.platform == "win32":
            return None            # winsound
        if sys.platform == "darwin" and shutil.which("afplay"):
            return ["afplay", "{archivo}"]
        for nombre, argumentos in (("paplay", []), ("aplay", ["-q"]), ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"]),
                                   ("play", ["-q"])):
            ruta = shutil.which(nombre)
            if ruta:
                return [ruta, *argumentos, "{archivo}"]
        return None

    def iniciar(self, clave: str, dicho: Dicho) -> None:
        if self._actual is not None:
            self.estado(self._actual[0])          # deja anotado cómo terminó la anterior
        archivo = self._carpeta / f"{hashlib.sha256(clave.encode()).hexdigest()[:16]}.wav"
        archivo.write_bytes(dicho.a_wav())
        ahora = self.reloj.ahora()
        proceso = None
        if self._comando is None:
            import winsound
            winsound.PlaySound(str(archivo), winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            try:
                proceso = subprocess.Popen([a.replace("{archivo}", str(archivo)) for a in self._comando],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                raise VozNoDisponible("voz_sin_reproductor", f"no se pudo abrir el reproductor ({type(e).__name__})") from e
        self._actual = (clave, proceso, ahora, ahora + dicho.duracion_ms + HOLGURA_MS)
        self._cortada.discard(clave)
        self._terminadas.pop(clave, None)

    def estado(self, clave: str) -> EstadoAudio:
        if clave in self._cortada:
            return "desconocido"
        if clave in self._terminadas:
            return "terminado" if self._terminadas[clave] else "desconocido"
        if self._actual is None or self._actual[0] != clave:
            return "desconocido"
        _, proceso, _, fin = self._actual
        if proceso is None:                       # winsound no avisa cuando termina: se cuenta el tiempo
            if self.reloj.ahora() < fin:
                return "sonando"
            self._terminadas[clave] = True
            return "terminado"
        codigo = proceso.poll()
        if codigo is None:
            return "sonando"
        self._terminadas[clave] = codigo == 0     # si el reproductor se rindió, no se da por dicho
        return "terminado" if codigo == 0 else "desconocido"

    def detener(self) -> None:
        if self._actual is None:
            return
        clave, proceso, _, fin = self._actual
        if self.estado(clave) != "sonando":
            return
        if proceso is None:
            import winsound
            winsound.PlaySound(None, winsound.SND_PURGE)
        else:
            proceso.terminate()
            proceso.wait(timeout=2)
        self._cortada.add(clave)


def crear_reproductor(reloj: Reloj | None = None, preferido: str = "auto") -> Reproductor:
    """La bocina si se puede; si no, un reproductor mudo que solo deja correr el tiempo (se avisa en el estado)."""
    if preferido == "mudo":
        return ReproductorMudo(reloj)
    try:
        return ReproductorLocal(reloj=reloj)
    except VozNoDisponible:
        if preferido == "bocina":
            raise
        return ReproductorMudo(reloj)
