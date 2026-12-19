"""`vtshow cocina revisar`: lo que hay que ver en una PC antes de la primera canción real."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import fuente, genero, letra_internet
from .cliente import ClienteHttp, ErrorRed
from .pc import Candado, ConfigPC, sondear
from .sinventana import sin_ventana

Linea = tuple[bool, str]


class DesafiosJS:
    """Lo que yt-dlp necesita para resolver los desafíos de YouTube: el paquete `yt-dlp-ejs` en el mismo
    Python de la cocina y Node para correrlo. Sin eso las bajadas dan 403 a puñados (#58: 11 de 29)."""

    def __init__(self, correr=subprocess.run, cual=shutil.which):
        self._correr, self._cual = correr, cual

    def comprobar(self, python: str) -> list[Linea]:
        r: list[Linea] = []
        try:
            sal = self._correr([python, "-c",
                                "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('yt_dlp_ejs') else 1)"],
                               capture_output=True, text=True, timeout=30, **sin_ventana())
            if sal.returncode == 0:
                r.append((True, "yt-dlp-ejs está en el python de la cocina"))
            else:
                r.append((False, "falta yt-dlp-ejs en el python de la cocina: sin él YouTube da 403 al bajar "
                                 f"(instálalo en ese python: {python} -m pip install yt-dlp-ejs)"))
        except (OSError, subprocess.SubprocessError) as e:
            r.append((False, f"no puedo comprobar yt-dlp-ejs en el python de la cocina ({python}): {e}"))
        nodo = self._cual("node")
        if not nodo:
            r.append((False, "falta Node: yt-dlp-ejs lo necesita para resolver los desafíos de YouTube"))
        else:
            try:
                sal = self._correr([nodo, "--version"], capture_output=True, text=True, timeout=30, **sin_ventana())
                version = (sal.stdout or "").strip()
                r.append((True, f"node responde: {version}") if sal.returncode == 0 and version
                         else (False, "node está en el PATH pero no responde"))
            except (OSError, subprocess.SubprocessError) as e:
                r.append((False, f"no puedo correr node ({nodo}): {e}"))
        return r


def revisar(cfg: ConfigPC, cliente: ClienteHttp | None, metadatos: fuente.Metadatos | None,
            buscar: tuple[str, str | None] | None = None, generos: genero.Generos | None = None,
            letras: letra_internet.Letras | None = None, desafios: DesafiosJS | None = None) -> list[Linea]:
    r: list[Linea] = []

    def ok(cond: bool, bien: str, mal: str) -> bool:
        r.append((bool(cond), bien if cond else mal))
        return bool(cond)

    ok(cfg.script.is_file(), f"la cocina existe: {cfg.script}", f"no existe la cocina: {cfg.script}")
    ok(Path(cfg.python).exists(), f"python: {cfg.python}", f"no existe el python de la cocina: {cfg.python}")
    ok(cfg.trabajo.is_dir(), f"carpeta de trabajo: {cfg.trabajo}", f"no existe la carpeta de trabajo: {cfg.trabajo}")
    for nombre, carpeta in (("canciones", cfg.canciones), ("canciones con nombre", cfg.con_nombre), ("estado", cfg.estado)):
        try:
            carpeta.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=carpeta, delete=True):
                pass
            ok(True, f"puedo escribir en {nombre}: {carpeta}", "")
        except OSError as e:
            ok(False, "", f"no puedo escribir en {nombre} ({carpeta}): {e}")
    for nombre, exe in (("yt-dlp", cfg.yt_dlp), ("ffprobe", cfg.ffprobe)):
        if not exe:
            ok(False, "", f"falta «{nombre}» en la configuración")
            continue
        try:
            sal = subprocess.run([exe, "--version" if nombre == "yt-dlp" else "-version"], capture_output=True, text=True,
                                 timeout=30, **sin_ventana())
            ok(sal.returncode == 0, f"{nombre} responde: {(sal.stdout or '').splitlines()[0][:60]}", f"{nombre} falló")
        except (OSError, subprocess.SubprocessError, IndexError) as e:
            ok(False, "", f"no puedo correr {nombre} ({exe}): {e}")
    if desafios is not None:
        r.extend(desafios.comprobar(cfg.python))
    c = Candado(cfg.estado / "cocina.lock", cfg.mutex)
    libre = c.tomar()
    c.soltar()
    ok(libre, "el candado de la PC está libre", "otra cocina tiene el candado de la PC (¿otro adaptador, o el lanzador viejo?)")
    try:
        sonda = sondear(cfg.procesos_de_cocina, carpetas=[cfg.trabajo], ventana_s=cfg.sin_progreso_s)
        vivas = sonda.lista()
        ok(not vivas, "no hay ninguna cocina viva", f"hay una cocina viva (pid {vivas[0][0] if vivas else '?'}): no se tomará nada")
        if sonda.ciegos and not sonda.sospechosa:
            r.append((True, f"ojo: no puedo mirar {len(sonda.ciegos)} proceso(s) de python (otro nivel de permisos, p. ej. una "
                            "sesión de administrador por SSH); la carpeta de trabajo lleva rato quieta, así que no se toma "
                            "como cocina viva. Corre el adaptador con los mismos permisos para que los vea"))
    except Exception as e:
        ok(False, "", f"no puedo mirar los procesos de la PC: {e}")
    if not os.environ.get(cfg.token_env):
        ok(False, "", f"falta el token en la variable {cfg.token_env}")
    elif cliente is not None:
        try:
            yo = cliente.yo()
            ok("cocina" in yo.get("alcances", []), f"la API me reconoce como «{yo.get('cliente')}» con alcance cocina",
               f"el token no tiene alcance de cocina (es de «{yo.get('cliente')}»)")
        except ErrorRed as e:
            ok(False, "", f"no llego a la API: {e}")
        except Exception as e:
            ok(False, "", f"la API no aceptó el token: {e}")
    dura_video: float | None = None
    if buscar and metadatos is not None:
        titulo, artista = buscar
        try:
            c = fuente.resolver(titulo, artista, None, metadatos)
            dura_video = c.duracion_s
            ok(True, f"búsqueda de prueba «{artista} {titulo}» → {c.url} «{c.titulo}» ({c.canal}, {c.duracion_s:.0f} s)", "")
        except fuente.NoEncontrada as e:
            ok(False, "", f"búsqueda de prueba «{artista} {titulo}»: no hay versión clara ({e})")
        except fuente.FuenteNoDisponible as e:
            ok(False, "", f"búsqueda de prueba: no pude consultar YouTube ({e})")
    if buscar and buscar[1] and generos is not None:
        titulo, artista = buscar
        try:
            etiquetas = generos.buscar(titulo, artista)
            ok(bool(etiquetas), "género por internet «{} {}»: {}".format(artista, titulo, ", ".join(
                f"{e['nombre']} ({e['votos']})" for e in etiquetas[:6])),
               f"género por internet: MusicBrainz no tiene etiquetas de «{artista} {titulo}» con certeza")
        except genero.GenerosNoDisponible as e:
            ok(False, "", f"género por internet: no pude consultar MusicBrainz ({e})")
    elif not cfg.genero_por_internet:
        r.append((True, "género por internet apagado en la configuración: el manager lo pone con genero_cancion"))
    if buscar and buscar[1] and letras is not None and dura_video:
        titulo, artista = buscar
        try:
            h = letras.buscar(titulo, artista, dura_video)
            ok(h is not None, "letra por internet «{} {}»: {} tiene {} líneas con tiempos (dura {:.0f} s; el video, {:.0f} s)".format(
                artista, titulo, h.fuente if h else "", sum(1 for e in h.entradas if e.texto) if h else 0,
                h.duracion_s if h else 0, dura_video),
               f"letra por internet: LRCLIB no tiene una letra con tiempos de «{artista} {titulo}» que dure lo del video "
               "(se usará la que transcriba la cocina)")
        except letra_internet.LetraNoDisponible as e:
            ok(False, "", f"letra por internet: no pude consultar LRCLIB ({e})")
    elif not cfg.letra_por_internet:
        r.append((True, "letra por internet apagada en la configuración: se usa la que transcribe la cocina"))
    return r
