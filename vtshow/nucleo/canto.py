"""Canto: la canción como interpretación, no como un archivo que suena.

Portado del canto en vivo del sistema actual (canto_vivo.py), y armado para
que cada parte se pueda verificar:

- **la mezcla** suena al aire; **la voz guía** (el stem seco de la voz) solo
  mueve la boca y nunca sale al aire. Sin voz guía, la boca sigue la mezcla y
  queda un aviso;
- **la letra** sale en pantalla línea por línea, con el reloj de la canción;
- **las expresiones** cambian cada 14 s según el género (con su sombrero:
  charro y texana en rancheras, texana en corridos, cumbia, rockera,
  metalera), también por tramos si la canción cambia de género;
- **el balanceo** va al BPM, con la fase desde el primer tiempo fuerte y un
  perfil por expresión;
- **el cierre**: «terminó» sostenido 2 s, se quita la letra, se apaga la guía,
  el avatar vuelve a su lugar con la cara feliz, y todo se lee de vuelta.

El Núcleo arma el **plan** (todo lo que va a pasar, con sus tiempos); la
escena lo ejecuta contra el reloj del audio, y el Conductor lo vigila y deja
evidencia. Un plan es determinista: la misma canción da el mismo plan.

Mientras canta no habla encima: el chat se atiende por texto (regla del
manager, 2026-12-08) y lo respondido por texto no se repite en voz.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..db import de_json
from ..errores import InvarianteRota
from ..personajes.biblia import normalizar
from ..reloj import SEGUNDO

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje


def genero_de(p: "NucleoPersonaje", genero: str | None) -> str:
    """El género tal como lo nombra canto.yaml («Corrido tumbado» → corrido), o sin_sombrero."""
    cfg = p.paquete.canto
    g = normalizar(genero or "")
    if g in cfg.rotacion:
        return g
    return cfg.alias_genero.get(g, "sin_sombrero")


def _tramos(p: "NucleoPersonaje", c: dict) -> list[tuple[int, str]]:
    tramos = sorted(((int(t["desde_ms"]), genero_de(p, t.get("genero"))) for t in de_json(c["tramos"], []) or []
                     if 0 <= int(t.get("desde_ms", -1)) < c["duracion_ms"]), key=lambda x: x[0])
    if not tramos or tramos[0][0] > 0:
        tramos.insert(0, (0, genero_de(p, c["genero"])))
    limpios: list[tuple[int, str]] = []
    for desde, genero in tramos:
        if limpios and limpios[-1][1] == genero:
            continue
        limpios.append((desde, genero))
    return limpios


def expresiones(p: "NucleoPersonaje", c: dict) -> list[dict]:
    """Cada cuándo cambia de cara y a cuál, por género y por tramos. Nunca repite la misma seguida."""
    cfg = p.paquete.canto
    paso_ms = int(cfg.cada_expresion_s * SEGUNDO)
    tramos = _tramos(p, c)
    salida: list[dict] = []
    for i, (desde, genero) in enumerate(tramos):
        hasta = tramos[i + 1][0] if i + 1 < len(tramos) else c["duracion_ms"]
        lista = cfg.rotacion[genero]
        k = c["id"] % len(lista)   # cada canción arranca en otro punto del ciclo
        t = desde
        while t < hasta:
            cara = lista[k % len(lista)]
            if salida and salida[-1]["expresion"] == cara and len(lista) > 1:
                k += 1
                cara = lista[k % len(lista)]
            if not salida or salida[-1]["expresion"] != cara:
                salida.append({"desde_ms": t, "expresion": cara, "genero": genero})
            k += 1
            t += paso_ms
    return salida


def plan(p: "NucleoPersonaje", cancion_id: int) -> dict:
    c = p.db.uno("SELECT * FROM canciones WHERE id = ?", (cancion_id,))
    if c is None:
        raise InvarianteRota("cancion_inexistente", f"no existe la canción {cancion_id}")
    c = dict(c)
    if c["estado"] != "lista" or not c["archivo_ref"] or not c["duracion_ms"]:
        raise InvarianteRota("cancion_no_lista", f"la canción {cancion_id} no está lista para cantarse")
    cfg = p.paquete.canto
    caras = expresiones(p, c)
    perfiles = {cara["expresion"]: (cfg.balanceo.get(cara["expresion"]) or cfg.balanceo["por_defecto"]).model_dump()
                for cara in caras}
    letra = [dict(f) for f in p.db.todos("SELECT n, inicio_ms, fin_ms, texto FROM letras WHERE cancion_id = ? "
                                         "ORDER BY n", (cancion_id,))]
    boca = de_json(c["boca"], None) if c["boca"] else None
    return {
        "cancion_id": cancion_id,
        "titulo": c["titulo"],
        "mezcla": c["archivo_ref"], "mezcla_sha256": c["sha256"],
        "guia": c["guia_ref"], "guia_sha256": c["guia_sha256"],
        "guia_adelanto_ms": cfg.guia_adelanto_ms,
        "boca": boca, "boca_adelanto_ms": cfg.boca_adelanto_ms,
        "boca_por": "envolvente" if boca else "guia" if c["guia_ref"] else "mezcla",
        "duracion_ms": c["duracion_ms"],
        "letra": letra,
        "expresiones": caras,
        "balanceo": ({"bpm": c["bpm"], "desfase_ms": c["desfase_ms"] or 0, "perfiles": perfiles}
                     if c["bpm"] else None),
        "genero": c["genero"], "genero_rotacion": genero_de(p, c["genero"]),
        "fin_sostenido_ms": cfg.fin_sostenido_ms,
        "deriva_maxima_ms": cfg.deriva_maxima_ms,
        "expresion_final": cfg.expresion_final,
    }


def avisos_del_plan(pl: dict) -> list[str]:
    """Lo que la canción no trae y hace que se cante con menos (no impide cantarla)."""
    avisos = []
    if not pl["genero"]:
        avisos.append("pendiente de género: se canta con la rotación general, sin sombrero")
    elif pl["genero_rotacion"] == "sin_sombrero":
        avisos.append(f"género «{pl['genero']}» sin rotación propia: se canta con la general")
    if pl["boca_por"] == "mezcla":
        avisos.append("sin voz guía: la boca sigue la mezcla")
    elif pl["boca_por"] == "guia":
        avisos.append("sin envolvente de boca: la boca sigue la voz guía tocada aparte, que puede ir desfasada")
    if not pl["letra"]:
        avisos.append("sin letra: no hay karaoke en pantalla")
    if not pl["balanceo"]:
        avisos.append("sin BPM: no hay balanceo al ritmo")
    return avisos


def guardar_letra(p: "NucleoPersonaje", cancion_id: int, lineas: list[dict]) -> int:
    """La letra con tiempos que entrega la cocina. Reemplaza la anterior; la base revisa el orden."""
    with p.db.tx():
        p.db.ejecutar("DELETE FROM letras WHERE cancion_id = ?", (cancion_id,))
        for n, linea in enumerate(lineas, start=1):
            p.db.ejecutar("INSERT INTO letras (cancion_id, n, inicio_ms, fin_ms, texto) VALUES (?, ?, ?, ?, ?)",
                          (cancion_id, n, int(linea["inicio_ms"]), int(linea["fin_ms"]), str(linea["texto"]).strip()))
    return len(lineas)


def _replanear(p: "NucleoPersonaje", cancion_id: int) -> int:
    """Las veces que la canción está por cantarse (aún no empieza) toman el plan de ahora; la que suena no se toca."""
    from ..db import a_json
    nuevo = plan(p, cancion_id)
    pasos = p.db.todos("SELECT x.id FROM pasos x JOIN tareas t ON t.id = x.tarea_id WHERE t.cancion_id = ? "
                       "AND t.estado = 'pendiente' AND x.tipo = 'cantar' AND x.estado = 'pendiente'", (cancion_id,))
    for paso in pasos:
        p.db.ejecutar("UPDATE pasos SET parametros = json_set(parametros, '$.plan', json(?)) WHERE id = ?",
                      (a_json(nuevo), paso["id"]))
    return len(pasos)


def cambiar_letra(p: "NucleoPersonaje", cancion_id: int, lineas: list[dict]) -> dict:
    """Pone otra letra (o ninguna) a una canción ya lista, sin tocar su audio (`cocina rehacer-letra`)."""
    from ..errores import Rechazado
    c = p.db.uno("SELECT estado, duracion_ms FROM canciones WHERE id = ?", (cancion_id,))
    if c is None:
        raise InvarianteRota("cancion_inexistente", f"no existe la canción {cancion_id}")
    if c["estado"] != "lista":
        raise InvarianteRota("cancion_no_lista", f"la canción {cancion_id} no está lista")
    previo = 0
    for linea in lineas:
        if not previo <= linea["inicio_ms"] < linea["fin_ms"] <= c["duracion_ms"] or not str(linea["texto"]).strip():
            raise Rechazado("letra_invalida", "la letra va en orden, dentro de la canción y sin líneas vacías")
        previo = linea["inicio_ms"]
    with p.db.tx():
        guardar_letra(p, cancion_id, lineas)
        replaneadas = _replanear(p, cancion_id)
    return {"cancion_id": cancion_id, "lineas": len(lineas), "replaneadas": replaneadas}


def poner_genero(p: "NucleoPersonaje", cancion_id: int, genero: str, tramos: list[dict] | None = None) -> dict:
    """El manager dice el género (y tramos) de una canción. Las que aún no empiezan se vuelven a planear;
    la que ya suena no se toca."""
    from ..db import a_json
    from ..errores import Rechazado
    conocidos = sorted({*p.paquete.canto.rotacion, *p.paquete.canto.alias_genero} - {"sin_sombrero"})
    for g in [genero, *(t.get("genero") for t in tramos or [])]:
        if genero_de(p, g) == "sin_sombrero":
            raise Rechazado("genero_desconocido", f"no conozco el género «{g}»; conozco: {', '.join(conocidos)}")
    if p.db.uno("SELECT 1 FROM canciones WHERE id = ?", (cancion_id,)) is None:
        raise InvarianteRota("cancion_inexistente", f"no existe la canción {cancion_id}")
    limpios = [{"desde_ms": int(t["desde_ms"]), "genero": str(t["genero"])} for t in tramos or []]
    with p.db.tx():
        p.db.ejecutar("UPDATE canciones SET genero = ?, genero_fuente = 'manager', tramos = ? WHERE id = ?",
                      (genero, a_json(limpios) if limpios else None, cancion_id))
        replaneadas = 0
        if p.db.valor("SELECT estado FROM canciones WHERE id = ?", (cancion_id,)) == "lista":
            replaneadas = _replanear(p, cancion_id)
    return {"cancion_id": cancion_id, "genero": genero, "rotacion": genero_de(p, genero), "replaneadas": replaneadas}


def cantando(p: "NucleoPersonaje") -> dict | None:
    """La canción que suena ahora (su tarea tiene la voz y su paso «cantar» está en curso), o None."""
    s = p.fila.sesion_con_voz()
    if s is None:
        return None
    fila = p.db.uno(
        "SELECT t.id, c.titulo, c.id AS cancion_id FROM tareas t JOIN pasos x ON x.tarea_id = t.id "
        "LEFT JOIN canciones c ON c.id = t.cancion_id WHERE t.sesion_id = ? AND t.estado = 'sonando' "
        "AND x.tipo = 'cantar' AND x.estado IN ('en_curso','verificando')", (s["id"],))
    return dict(fila) if fila else None
