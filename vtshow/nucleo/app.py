"""Nucleo: el proceso completo. Una base del anfitrión y una por personaje."""
from __future__ import annotations

from pathlib import Path

import yaml

from ..errores import InvarianteRota, NoEncontrado
from ..personajes import cargar as cargar_paquete
from ..personajes.biblia import normalizar
from ..reloj import Reloj
from . import boca as boca_mod, canto, pedidos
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

    def cerrar(self) -> None:
        """Cierra todas las bases. En Windows una base abierta no se puede borrar: hace falta antes de limpiar
        una carpeta temporal (las pruebas con un Núcleo efímero)."""
        for p in self.personajes.values():
            p.db.cerrar()
        self.anfitrion.db.cerrar()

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

    def cocina_canciones(self) -> list[dict]:
        """Las canciones listas de todos los personajes: lo que la PC necesita para rehacerles la letra."""
        return [{"personaje": slug, **dict(f)} for slug, p in sorted(self.personajes.items()) for f in p.db.todos(
            "SELECT id AS cancion_id, titulo, artista, archivo_ref, sha256, duracion_ms FROM canciones "
            "WHERE estado = 'lista' ORDER BY id")]

    def cocina_letra(self, slug: str, cancion_id: int, lineas: list[dict]) -> dict:
        return canto.cambiar_letra(self.personaje(slug), cancion_id, lineas)

    @staticmethod
    def _genero_averiguado(p: NucleoPersonaje, cancion_id: int, candidatos: list[dict]
                           ) -> tuple[str | None, list[str], str | None]:
        """Entre las etiquetas que la cocina encontró por internet, la primera que tiene rotación propia en este
        personaje (las de la canción antes que las del artista; luego, las de más votos). El género que puso
        el manager no se toca. Regresa (género, etiquetas vistas, aviso si ninguna sirvió)."""
        if p.db.valor("SELECT genero_fuente FROM canciones WHERE id = ?", (cancion_id,)) == "manager":
            return None, [], None
        orden = sorted(candidatos, key=lambda g: (g.get("de") != "cancion", -int(g.get("votos") or 0), g["nombre"]))
        vistos = list(dict.fromkeys(normalizar(g["nombre"]) for g in orden))[:10]
        for nombre in vistos:
            if canto.genero_de(p, nombre) != "sin_sombrero":
                return nombre, vistos, None
        return None, vistos, ("género: en internet figura como " + ", ".join(f"«{v}»" for v in vistos[:5])
                              + ", sin rotación propia; ponlo con genero_cancion")

    def cocina_resultado(self, trabajo_id: int, dueno: str, *, ok: bool, archivo_ref: str | None = None,
                         sha256: str | None = None, duracion_ms: int | None = None, bpm: float | None = None,
                         desfase_ms: int | None = None, no_encontrada: bool = False,
                         error: str | None = None, guia_ref: str | None = None, guia_sha256: str | None = None,
                         genero: str | None = None, tramos: list[dict] | None = None,
                         letra: list[dict] | None = None, avisos: list[str] | None = None,
                         boca: dict | None = None, generos: list[dict] | None = None) -> dict:
        t = self.anfitrion.trabajo(trabajo_id)
        if t["estado"] not in ("cocinando", "verificando") or t["lease_dueno"] != dueno:
            raise InvarianteRota("trabajo_no_en_curso", f"el trabajo {trabajo_id} no es tuyo o ya cerró")
        p = self.personaje(t["personaje_slug"])
        vistos: list[str] = []
        # Primero el personaje (idempotente), luego el anfitrión: si algo cae a la mitad,
        # el lease vence, el trabajo se reintenta y nada se duplica.
        if ok:
            if not (archivo_ref and sha256 and duracion_ms):
                raise InvarianteRota("cocina_lista_requiere_archivo", "falta archivo, sha256 o duración")
            if guia_ref and not guia_sha256:
                raise InvarianteRota("cocina_guia_sin_sha", "la voz guía también se verifica con su sha256")
            avisos = list(avisos or [])
            if boca is not None:
                try:
                    boca_mod.validar(boca, duracion_ms)
                except boca_mod.BocaInvalida as e:
                    avisos.append(f"la envolvente de la boca no sirve ({e}): la boca seguirá la voz guía")
                    boca = None
            fuente_genero = "cocina"
            if genero is None and generos:
                genero, vistos, aviso = self._genero_averiguado(p, t["cancion_ref"], generos)
                fuente_genero = "internet"
                if aviso:
                    avisos.append(aviso)
            pedidos.cancion_lista(p, t["cancion_ref"], archivo_ref=archivo_ref, sha256=sha256,
                                  duracion_ms=duracion_ms, bpm=bpm, desfase_ms=desfase_ms, guia_ref=guia_ref,
                                  guia_sha256=guia_sha256, genero=genero, tramos=tramos, letra=letra, boca=boca,
                                  genero_fuente=fuente_genero)
            if avisos:
                p.salud.alarma("cocina", "aviso",
                               f"la canción {t['cancion_ref']} llegó con avisos: " + "; ".join(avisos)[:450])
            guardado = p.db.uno("SELECT genero, genero_fuente FROM canciones WHERE id = ?", (t["cancion_ref"],))
            genero, fuente_genero = guardado["genero"], guardado["genero_fuente"]    # lo que quedó: el del manager gana
        elif no_encontrada:
            pedidos.cancion_no_encontrada(p, t["cancion_ref"])
        else:
            p.db.ejecutar("UPDATE canciones SET estado = 'fallida' WHERE id = ? AND estado <> 'descartada'",
                          (t["cancion_ref"],))
            p.salud.alarma("cocina", "critica", f"la cocina falló con la canción {t['cancion_ref']}: {error}")
        return self.anfitrion.cocina_cerrar(
            trabajo_id, dueno, ok=ok, archivo_ref=archivo_ref, sha256=sha256,
            error="no_encontrada" if no_encontrada else error,
            resultado={"duracion_ms": duracion_ms, "bpm": bpm, "desfase_ms": desfase_ms, "genero": genero,
                       "genero_fuente": fuente_genero if ok else None, "generos_vistos": vistos,
                       "guia": bool(guia_ref), "boca": bool(boca), "lineas_de_letra": len(letra or []),
                       "avisos": avisos or []})
