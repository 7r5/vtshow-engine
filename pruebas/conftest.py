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
        self.escena = EscenaFalsa(reloj, inicial=escenas["EN_VIVO"], **kw_escena)
        self.avatar = AvatarFalso()
        self.en_vivo = escenas["EN_VIVO"]

    def conductor(self, **kw) -> Conductor:
        return Conductor(ClienteLocal(self.p), self.voz, self.escena, self.avatar, self.reloj,
                         escena_en_vivo=self.en_vivo, **kw)

    def vaciar(self, maximo: int = 200) -> list[dict]:
        hechas = []
        c = self.conductor()
        for _ in range(maximo):
            t = c.ejecutar_una()
            if t is None:
                break
            hechas.append(t)
        return hechas


@pytest.fixture
def mundo(p, reloj) -> Mundo:
    return Mundo(p, reloj)


def chat(p, usuario: str, texto: str, red: str = "twitch", mid: str | None = None, uid: str | None = None) -> dict:
    chat.n = getattr(chat, "n", 0) + 1
    return procesar(p, Evento(red, "chat", mid or f"{red}-{chat.n}", uid or f"{red}-{usuario}", usuario, texto=texto))


def cancion_en_fila(p, reloj, titulo: str = "Prueba", duracion_ms: int = 3 * MINUTO) -> int:
    """Una canción lista y encolada, sin pasar por la cocina."""
    from vtshow.nucleo import pedidos
    pid = pedidos.desde_manager(p, titulo=titulo, artista="Alguien", url=None, cuando="ya", comando_id=None)
    cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
    return pedidos.cancion_lista(p, cid, archivo_ref=f"canciones/{cid}.mp3", sha256="a" * 64,
                                 duracion_ms=duracion_ms)
