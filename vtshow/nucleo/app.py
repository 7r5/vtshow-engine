"""Nucleo: el proceso completo. Una base del anfitrión y una por personaje."""
from __future__ import annotations

from pathlib import Path

import yaml

from ..errores import InvarianteRota, NoEncontrado
from ..personajes import cargar as cargar_paquete
from ..reloj import Reloj
from . import pedidos
from .anfitrion import Anfitrion
from .comandos import Comandos
from .personaje import NucleoPersonaje
from .programador import Chequeo, Programador
from .salud import KumaPush, Notificador


def leer_secretos(datos: Path, slug: str) -> dict:
    ruta = datos / "secretos" / f"{slug}.yaml"
    if not ruta.is_file():
        return {}
    with ruta.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def notificador_kuma(datos: Path, reloj: Reloj) -> Notificador | None:
    ruta = datos / "secretos" / "kuma.yaml"
    if not ruta.is_file():
        return None
    with ruta.open(encoding="utf-8") as f:
        urls = (yaml.safe_load(f) or {}).get("urls", {})
    return KumaPush(urls, reloj) if urls else None


class Nucleo:
    def __init__(self, *, datos: Path | str, personajes_dir: Path | str, reloj: Reloj,
                 notificador: Notificador | None = None, chequeos: list[Chequeo] | None = None,
                 umbrales: dict[str, int] | None = None):
        self.datos = Path(datos)
        self.personajes_dir = Path(personajes_dir)
        self.reloj = reloj
        self.notificador = notificador if notificador is not None else notificador_kuma(self.datos, reloj)
        self.anfitrion = Anfitrion.abrir(self.datos / "anfitrion.db", reloj, self.notificador)
        self.personajes: dict[str, NucleoPersonaje] = {}
        self.comandos: dict[str, Comandos] = {}
        for fila in self.anfitrion.personajes_activos():
            self._cargar(fila["slug"])
        self.programador = Programador(self, chequeos=chequeos, umbrales=umbrales)

    def _cargar(self, slug: str) -> NucleoPersonaje:
        paquete = cargar_paquete(self.personajes_dir / slug)
        p = NucleoPersonaje.abrir(
            self.datos / "personajes" / slug / "nucleo.db", paquete, self.reloj,
            secretos=leer_secretos(self.datos, slug), notificador=self.notificador,
            cocina_encolar=self.anfitrion.cocina_encolar)
        p.app = self
        self.personajes[slug] = p
        self.comandos[slug] = Comandos(p)
        return p

    def alta_personaje(self, slug: str) -> NucleoPersonaje:
        """Valida el paquete, crea su base y lo registra en el anfitrión."""
        paquete = cargar_paquete(self.personajes_dir / slug)
        self.anfitrion.registrar_personaje(slug, f"personajes/{slug}/", paquete.personaje.zona_horaria)
        return self._cargar(slug)

    def personaje(self, slug: str) -> NucleoPersonaje:
        p = self.personajes.get(slug)
        if p is None:
            raise NoEncontrado("personaje", f"no hay un personaje «{slug}» cargado")
        return p

    # ── cocina: cruza las dos bases ───────────────────────────────

    def cocina_tomar(self, dueno: str) -> dict | None:
        """El siguiente trabajo y lo que la cocina necesita saber de la canción (título, artista y link).
        La base garantiza una sola cocina viva; si hay una atorada, no sale nada."""
        t = self.anfitrion.cocina_tomar(dueno)
        if t is None:
            return None
        try:
            fila = self.personaje(t["personaje_slug"]).db.uno(
                "SELECT titulo, artista, fuente_url, genero FROM canciones WHERE id = ?", (t["cancion_ref"],))
        except NoEncontrado:
            fila = None  # el paquete del personaje no cargó: la cocina lo reporta como falla, no se pierde
        return {**t, "cancion": dict(fila) if fila else None}

    def cocina_resultado(self, trabajo_id: int, dueno: str, *, ok: bool, archivo_ref: str | None = None,
                         sha256: str | None = None, duracion_ms: int | None = None, bpm: float | None = None,
                         desfase_ms: int | None = None, no_encontrada: bool = False,
                         error: str | None = None, guia_ref: str | None = None, guia_sha256: str | None = None,
                         genero: str | None = None, tramos: list[dict] | None = None,
                         letra: list[dict] | None = None, avisos: list[str] | None = None) -> dict:
        t = self.anfitrion.trabajo(trabajo_id)
        if t["estado"] not in ("cocinando", "verificando") or t["lease_dueno"] != dueno:
            raise InvarianteRota("trabajo_no_en_curso", f"el trabajo {trabajo_id} no es tuyo o ya cerró")
        p = self.personaje(t["personaje_slug"])
        # Primero el personaje (idempotente), luego el anfitrión: si algo cae a la mitad,
        # el lease vence, el trabajo se reintenta y nada se duplica.
        if ok:
            if not (archivo_ref and sha256 and duracion_ms):
                raise InvarianteRota("cocina_lista_requiere_archivo", "falta archivo, sha256 o duración")
            if guia_ref and not guia_sha256:
                raise InvarianteRota("cocina_guia_sin_sha", "la voz guía también se verifica con su sha256")
            pedidos.cancion_lista(p, t["cancion_ref"], archivo_ref=archivo_ref, sha256=sha256,
                                  duracion_ms=duracion_ms, bpm=bpm, desfase_ms=desfase_ms, guia_ref=guia_ref,
                                  guia_sha256=guia_sha256, genero=genero, tramos=tramos, letra=letra)
            if avisos:
                p.salud.alarma("cocina", "aviso",
                               f"la canción {t['cancion_ref']} llegó con avisos: " + "; ".join(avisos)[:450])
        elif no_encontrada:
            pedidos.cancion_no_encontrada(p, t["cancion_ref"])
        else:
            p.db.ejecutar("UPDATE canciones SET estado = 'fallida' WHERE id = ?", (t["cancion_ref"],))
            p.salud.alarma("cocina", "critica", f"la cocina falló con la canción {t['cancion_ref']}: {error}")
        return self.anfitrion.cocina_cerrar(
            trabajo_id, dueno, ok=ok, archivo_ref=archivo_ref, sha256=sha256,
            error="no_encontrada" if no_encontrada else error,
            resultado={"duracion_ms": duracion_ms, "bpm": bpm, "desfase_ms": desfase_ms, "genero": genero,
                       "guia": bool(guia_ref), "lineas_de_letra": len(letra or []), "avisos": avisos or []})
