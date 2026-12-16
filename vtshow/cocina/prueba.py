"""`vtshow cocina probar`: una canción de punta a punta con la cocina REAL de esta PC, sin necesitar el NAS.

Levanta un Núcleo efímero (en una carpeta temporal), le pide una canción como manager, corre el adaptador una vez
y cuenta qué quedó: lo mismo que pasará con el Núcleo de verdad, con la diferencia de que lo cocinado en la PC
(las dos copias de la mezcla, la guía y la letra) sí se queda en sus carpetas, y la base se tira al terminar.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from ..nucleo import boca as boca_mod, canto, pedidos
from ..nucleo.app import Nucleo
from ..reloj import RelojReal
from .adaptador import Adaptador, Tiempos
from .cliente import ClienteLocal
from .fuente import Metadatos
from .genero import Generos
from .pc import ConfigPC


def probar(cfg: ConfigPC, metadatos: Metadatos, *, titulo: str, artista: str | None, link: str | None,
           personajes: Path, slug: str | None = None, tiempos: Tiempos = Tiempos(),
           generos: Generos | None = None) -> dict:
    slug = slug or sorted(d.name for d in personajes.iterdir() if d.is_dir() and not d.name.startswith("_"))[0]
    with tempfile.TemporaryDirectory() as tmp:
        n = Nucleo(datos=Path(tmp), personajes_dir=personajes, reloj=RelojReal())
        n.alta_personaje(slug)
        p = n.personaje(slug)
        pid = pedidos.desde_manager(p, titulo=titulo, artista=artista, url=link, cuando="ya", comando_id=None)
        cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
        Adaptador(cfg, ClienteLocal(n), metadatos, tiempos=tiempos, generos=generos).servir(una_vez=True)
        c = dict(p.db.uno("SELECT * FROM canciones WHERE id = ?", (cid,)))
        t = dict(n.anfitrion.trabajo(c["trabajo_cocina_ref"] or n.anfitrion.db.valor(
            "SELECT id FROM trabajos_cocina WHERE cancion_ref = ?", (cid,))))
        informe = {"estado": c["estado"], "trabajo": t["estado"], "error": t["error"], "cocina_n": cfg.kid(t["id"]),
                   "alarmas": [a["mensaje"] for a in p.salud.alarmas_abiertas()]}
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
