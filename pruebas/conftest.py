from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from vtshow.adaptadores.falsos import AvatarFalso, EscenaFalsa, VozFalsa
from vtshow.conductor import ClienteLocal, Conductor
from vtshow.nucleo.app import Nucleo
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.reloj import HORA, MINUTO, RelojFalso

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture
def reloj() -> RelojFalso:
    return RelojFalso()


@pytest.fixture
def personajes_dir(tmp_path) -> Path:
    """Copia de los paquetes, para que una prueba pueda modificarlos sin tocar el repo."""
    destino = tmp_path / "personajes"
    shutil.copytree(RAIZ / "personajes", destino)
    return destino


@pytest.fixture
def datos(tmp_path) -> Path:
    return tmp_path / "datos"


def nuevo_nucleo(datos: Path, personajes_dir: Path, reloj, **kw) -> Nucleo:
    return Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj, **kw)


@pytest.fixture
def nucleo(datos, personajes_dir, reloj) -> Nucleo:
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    return n


@pytest.fixture
def p(nucleo):
    return nucleo.personaje("pixela")


def poner_secretos(datos: Path, slug: str, contenido: dict) -> None:
    ruta = datos / "secretos" / f"{slug}.yaml"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(yaml.safe_dump(contenido, allow_unicode=True), encoding="utf-8")


def en_vivo(p, reloj, duracion_ms: int = 2 * HORA) -> int:
    """Abre una sesión directamente al aire (sin Programador)."""
    sid = p.abrir_sesion(turno_ref=None, inicio=reloj.ahora(), fin=reloj.ahora() + duracion_ms)
    p.poner_estado_sesion(sid, "en_vivo")
    return sid


class Mundo:
    def __init__(self, p, reloj, **kw_escena):
        self.p, self.reloj = p, reloj
        escenas = p.paquete.escenas
        self.voz = VozFalsa(reloj)
        self.avatar = AvatarFalso()
        self.escena = EscenaFalsa(reloj, inicial=escenas["EN_VIVO"], avatar=self.avatar, **kw_escena)
        self.en_vivo = escenas["EN_VIVO"]

    def conductor(self, **kw) -> Conductor:
        return Conductor(ClienteLocal(self.p), self.voz, self.escena, self.avatar, self.reloj,
                         escena_en_vivo=self.en_vivo, **kw)

    def vaciar(self, maximo: int = 200) -> list[dict]:
        """Corre el Conductor hasta que la fila quede vacía.

        Como el de verdad, si la fila está esperando una redacción del Cerebro
        (unos segundos, con la voz libre), sigue sondeando hasta que llega o suena
        el respaldo.
        """
        hechas = []
        c = self.conductor()
        for _ in range(maximo):
            t = c.ejecutar_una()
            if t is None:
                espera = self.p.db.valor("SELECT MIN(espera_hasta) FROM redacciones WHERE estado = 'pendiente' "
                                         "AND espera_hasta > ?", (self.reloj.ahora(),))
                if espera is None or not self.p.db.uno("SELECT 1 FROM tareas WHERE estado = 'pendiente'"):
                    break
                self.reloj.dormir(min(espera - self.reloj.ahora(), 500))
                continue
            hechas.append(t)
        return hechas

    def con_cerebro(self, escribir=None, cada_ms: int = 500) -> list[dict]:
        """Un Cerebro falso que entrega cada redacción pendiente; regresa la lista de lo que escribió."""
        from vtshow.errores import Rechazado
        from vtshow.nucleo import redacciones
        escritas: list[dict] = []
        escribir = escribir or (lambda r: f"{' y '.join(r['debe_incluir']) or 'Chat'}, {r['descripcion'][:60]}.")

        def turno():
            for r in redacciones.pendientes(self.p):
                try:
                    redacciones.cumplir(self.p, r["id"], texto=escribir(r), intento=2)
                    escritas.append(r)
                except Rechazado:
                    pass
        self.reloj.cada(cada_ms, turno)
        return escritas


@pytest.fixture
def mundo(p, reloj) -> Mundo:
    return Mundo(p, reloj)


def chat(p, usuario: str, texto: str, red: str = "twitch", mid: str | None = None, uid: str | None = None) -> dict:
    chat.n = getattr(chat, "n", 0) + 1
    return procesar(p, Evento(red, "chat", mid or f"{red}-{chat.n}", uid or f"{red}-{usuario}", usuario, texto=texto))


def pasar_gracia(p, reloj) -> None:
    """Nadie escribió las redacciones: pasa la espera y la voz usará las frases de respaldo."""
    from vtshow.nucleo import redacciones
    reloj.avanzar(redacciones.gracia_ms(p) + 1)


def letra_de_prueba(duracion_ms: int, lineas: int = 6) -> list[dict]:
    paso = duracion_ms // (lineas + 1)
    return [{"inicio_ms": paso * k, "fin_ms": paso * k + paso - 200, "texto": f"línea {k}"} for k in range(1, lineas + 1)]


def cancion_en_fila(p, reloj, titulo: str = "Prueba", duracion_ms: int = 3 * MINUTO, *, completa: bool = True,
                    genero: str | None = "ranchera", **extra) -> int:
    """Una canción lista y encolada, sin pasar por la cocina. `completa`: con voz guía, letra, género y BPM."""
    from vtshow.nucleo import pedidos
    pid = pedidos.desde_manager(p, titulo=titulo, artista="Alguien", url=None, cuando="ya", comando_id=None)
    cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
    datos = dict(guia_ref=f"canciones/{cid}-guia.wav", guia_sha256="c" * 64, genero=genero, bpm=96.0, desfase_ms=120,
                 letra=letra_de_prueba(duracion_ms)) if completa else {}
    datos.update(extra)
    return pedidos.cancion_lista(p, cid, archivo_ref=f"canciones/{cid}.mp3", sha256="a" * 64,
                                 duracion_ms=duracion_ms, **datos)
