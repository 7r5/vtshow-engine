"""`vtshow cocina probar`: una canción de punta a punta con la cocina REAL de esta PC, sin necesitar el NAS.

Levanta un Núcleo efímero (en una carpeta temporal), le pide una canción como manager, corre el adaptador una vez
y cuenta qué quedó: lo mismo que pasará con el Núcleo de verdad, con la diferencia de que lo cocinado en la PC
(las dos copias de la mezcla, la guía y la letra) sí se queda en sus carpetas, y la base se tira al terminar.
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from ..nucleo import boca as boca_mod, canto, pedidos
from ..nucleo.app import Nucleo
from ..reloj import RelojReal
from .adaptador import Adaptador, Tiempos
from .cliente import ClienteLocal
from .fuente import Metadatos
from .genero import Generos
from .letra_internet import Letras
from .pc import ConfigPC, Diario, DiarioDanado

log = logging.getLogger("vtshow.cocina")


def probar(cfg: ConfigPC, metadatos: Metadatos, *, titulo: str, artista: str | None, link: str | None,
           personajes: Path, slug: str | None = None, tiempos: Tiempos = Tiempos(),
           generos: Generos | None = None, letras: Letras | None = None) -> dict:
    slug = slug or sorted(d.name for d in personajes.iterdir() if d.is_dir() and not d.name.startswith("_"))[0]
    # Su propio diario: la base de una prueba se tira al terminar, así que el resto de una prueba cortada no es de
    # nadie y NO se puede retomar (retomarlo descartaba la prueba nueva sin cocinar ni entregar). El candado y la
    # sonda de procesos siguen siendo los de la PC: una cocina viva de la prueba cortada sigue contando.
    diario = Diario(cfg.estado / "probar" / "trabajo-en-curso.json")
    try:
        resto = diario.leer()
    except DiarioDanado:
        resto = True
    if resto:
        log.warning("una prueba anterior quedó a medias (%s); la ignoro: su base ya no existe", diario.ruta)
        diario.borrar()
    informe: dict = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        n = Nucleo(datos=Path(tmp), personajes_dir=personajes, reloj=RelojReal())
        try:
            n.alta_personaje(slug)
            p = n.personaje(slug)
            pid = pedidos.desde_manager(p, titulo=titulo, artista=artista, url=link, cuando="ya", comando_id=None)
            cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
            # Un solo ciclo, no `servir`: si el candado o una cocina ajena lo impiden, la prueba lo dice y termina
            # en vez de esperar para siempre.
            Adaptador(cfg, ClienteLocal(n), metadatos, tiempos=tiempos, generos=generos, letras=letras,
                      diario=diario).ciclo()
            informe = _informe(cfg, n, p, cid)
        finally:
            n.cerrar()                     # en Windows una base abierta no deja borrar la carpeta temporal
    return informe


def _informe(cfg: ConfigPC, n: Nucleo, p, cid: int) -> dict:
    c = dict(p.db.uno("SELECT * FROM canciones WHERE id = ?", (cid,)))
    t = dict(n.anfitrion.trabajo(c["trabajo_cocina_ref"] or n.anfitrion.db.valor(
        "SELECT id FROM trabajos_cocina WHERE cancion_ref = ?", (cid,))))
    informe = {"estado": c["estado"], "trabajo": t["estado"], "error": t["error"], "cocina_n": cfg.kid(t["id"]),
               "alarmas": [a["mensaje"] for a in p.salud.alarmas_abiertas()]}
    if t["estado"] == "pendiente":
        informe["nota"] = ("el adaptador no tomó el trabajo: hay otra cocina viva en la PC o el candado está tomado "
                           f"(mira {cfg.estado / 'probar.log'})")
    if c["estado"] == "lista":
        lineas = [dict(x) for x in p.db.todos("SELECT inicio_ms, fin_ms, texto FROM letras WHERE cancion_id = ? "
                                              "ORDER BY n", (cid,))]
        plan = canto.plan(p, cid)
        informe.update(mezcla=c["archivo_ref"], sha256=c["sha256"], duracion_ms=c["duracion_ms"], bpm=c["bpm"],
                       guia=c["guia_ref"], guia_sha256=c["guia_sha256"], genero=c["genero"],
                       genero_fuente=c["genero_fuente"],
                       letra={"lineas": len(lineas), "primeras": lineas[:3]}, boca_por=plan["boca_por"],
                       boca_niveles=len(boca_mod.decodificar(plan["boca"])) if plan["boca"] else 0,
                       avisos_del_plan=canto.avisos_del_plan(plan),
                       copias=sorted(f.name for f in cfg.con_nombre.glob(f"{cfg.kid(t['id'])} - *")))
    return informe
