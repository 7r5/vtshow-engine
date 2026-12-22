"""`vtshow cocina revisar`: lo que hay que ver en una PC antes de la primera canción real."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import fuente, genero, letra_internet
from . import token as token_de_la_cocina
from .cliente import ClienteHttp, ErrorRed
from .pc import Candado, ConfigPC, sondear
from .sinventana import sin_ventana

Linea = tuple[bool, str]


NODE_MINIMO = 20


def _mayor_node(version: str) -> int | None:
    """El MAYOR de una salida de `node --version` («v24.22.1» → 24); None si no se puede leer."""
    m = re.match(r"v?(\d+)", (version or "").strip())
    return int(m.group(1)) if m else None


def _lineas_depuracion(sal) -> str:
    """La salida `-v` de yt-dlp va a stderr (y algo a stdout): se lee todo junto."""
    return "\n".join(x for x in (getattr(sal, "stdout", None), getattr(sal, "stderr", None)) if x)


def _version_ejs(texto: str) -> str | None:
    """`yt_dlp_ejs-0.3.2` en la línea «Optional libraries» de `yt-dlp -v`: la versión que el binario real ve."""
    m = re.search(r"yt_dlp_ejs-(\d[^\s,;]*)", texto or "")
    return m.group(1) if m else None


def _runtime_usable(entrada: str) -> bool:
    """Una entrada de «JS runtimes» solo vale si es un runtime de verdad y está habilitado y soportado:
    «none…» (empieza con «none», p. ej. «none (disabled)» con `--no-js-runtimes`) no es ningún runtime, y
    «(disabled)», «(unknown)» o «unsupported» lo dan por no usable aunque nombre un runtime real."""
    baja = (entrada or "").strip().lower()
    return bool(baja) and not baja.startswith("none") and "(disabled)" not in baja \
        and "(unknown)" not in baja and "unsupported" not in baja


def _runtimes_js(texto: str) -> list[str] | None:
    """La línea «JS runtimes» de `yt-dlp -v` («node-24.13.0», «deno-2.5.2», «none»…); None si no está."""
    for linea in (texto or "").splitlines():
        if "JS runtimes:" in linea:
            resto = linea.split("JS runtimes:", 1)[1].strip()
            return [x.strip() for x in resto.split(",") if x.strip()]
    return None


class DesafiosJS:
    """Lo que yt-dlp necesita para resolver los desafíos de YouTube: el paquete `yt-dlp-ejs` y un runtime JS
    que yt-dlp de verdad vea. Sin eso las bajadas dan 403 a puñados (#58: 11 de 29).

    La fuente de verdad es el binario real de la configuración (`cfg.yt_dlp`): su salida `-v` lista las
    bibliotecas opcionales (ahí `yt_dlp_ejs-<versión>`, la que ese yt-dlp va a usar, sea un .exe suelto o los
    Scripts de otro intérprete) y la línea «JS runtimes» (qué runtime detectó, con su versión y si lo da por
    soportado). Que Node esté en el PATH de quien corre `revisar` NO prueba que yt-dlp lo use: yt-dlp ≥ 2025.11
    solo activa Deno por defecto y usa Node solo si se le pide (`--js-runtimes node` o su configuración).
    Sin binario conocido se cae al camino anterior: `yt_dlp_ejs` en `python` y Node en el PATH."""

    def __init__(self, correr=subprocess.run, cual=shutil.which):
        self._correr, self._cual = correr, cual

    def comprobar(self, python: str, yt_dlp: str | None = None) -> list[Linea]:
        r: list[Linea] = []
        if yt_dlp:
            r.extend(self._segun_yt_dlp(yt_dlp))
        else:
            r.extend(self._segun_python(python))
        r.append(self._node())
        return r

    def _segun_python(self, python: str) -> list[Linea]:
        try:
            sal = self._correr([python, "-c",
                                "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('yt_dlp_ejs') else 1)"],
                               capture_output=True, text=True, timeout=30, **sin_ventana())
            if sal.returncode == 0:
                return [(True, "yt-dlp-ejs está en el python de la cocina")]
            return [(False, "falta yt-dlp-ejs en el python de la cocina: sin él YouTube da 403 al bajar "
                            f"(instálalo en ese python: {python} -m pip install yt-dlp-ejs)")]
        except (OSError, subprocess.SubprocessError) as e:
            return [(False, f"no puedo comprobar yt-dlp-ejs en el python de la cocina ({python}): {e}")]

    def _segun_yt_dlp(self, yt_dlp: str) -> list[Linea]:
        """Preguntarle al yt-dlp real. Su `-v` sin URL sale con error tras imprimir la cabecera de depuración,
        así que NO se exige código 0: se parsea lo que haya impreso."""
        try:
            sal = self._correr([yt_dlp, "-v"], capture_output=True, text=True, timeout=30, **sin_ventana())
        except (OSError, subprocess.SubprocessError) as e:
            return [(False, f"no puedo preguntarle al yt-dlp de la configuración ({yt_dlp} -v): {e}"),
                    (False, "sin la salida de `yt-dlp -v` no sé qué runtime JS ve yt-dlp ni qué yt-dlp-ejs trae")]
        texto = _lineas_depuracion(sal)
        r: list[Linea] = []
        version = _version_ejs(texto)
        if version:
            r.append((True, f"yt-dlp-ejs {version} según el yt-dlp real ({yt_dlp} -v)"))
        else:
            r.append((False, "el yt-dlp de la configuración no lista yt-dlp-ejs en sus bibliotecas opcionales "
                             f"(`{yt_dlp} -v`): sin él YouTube da 403 al bajar (instala yt-dlp-ejs junto a ese "
                             "yt-dlp, en su mismo intérprete o carpeta, no en otro python)"))
        runtimes = _runtimes_js(texto)
        if runtimes is None:
            r.append((False, f"la salida de `{yt_dlp} -v` no trae la línea «JS runtimes»: no sé qué runtime JS ve yt-dlp"))
        elif not runtimes or all(x.strip().lower().startswith("none") for x in runtimes):
            r.append((False, "yt-dlp no ve ningún runtime JS (su línea «JS runtimes» dice " +
                             (", ".join(runtimes) if runtimes else "none") + "): que Node esté en el "
                             "PATH no basta, porque yt-dlp solo activa Deno por defecto y usa Node solo con "
                             "`--js-runtimes node` o su archivo de configuración"))
        else:
            buenos = [x for x in runtimes if _runtime_usable(x)]
            if buenos:
                r.append((True, "yt-dlp ve runtime JS: " + ", ".join(buenos) + " (línea «JS runtimes» de su -v)"))
            else:
                r.append((False, "yt-dlp ve runtime(s) JS pero ninguno soportado: " + ", ".join(runtimes) +
                                 " (línea «JS runtimes» de su -v)"))
        return r

    def _node(self) -> Linea:
        nodo = self._cual("node")
        if not nodo:
            return (False, "falta Node: yt-dlp-ejs lo necesita para resolver los desafíos de YouTube")
        try:
            sal = self._correr([nodo, "--version"], capture_output=True, text=True, timeout=30, **sin_ventana())
        except (OSError, subprocess.SubprocessError) as e:
            return (False, f"no puedo correr node ({nodo}): {e}")
        version = (sal.stdout or "").strip()
        if sal.returncode != 0 or not version:
            return (False, "node está en el PATH pero no responde")
        mayor = _mayor_node(version)
        if mayor is None:
            return (False, f"node responde «{version}» pero no puedo leer su versión: hace falta Node {NODE_MINIMO} o mayor")
        if mayor < NODE_MINIMO:
            return (False, f"node responde: {version}, pero hace falta Node {NODE_MINIMO} o mayor para yt-dlp-ejs")
        return (True, f"node responde: {version}")


def revisar(cfg: ConfigPC, cliente: ClienteHttp | None, metadatos: fuente.Metadatos | None,
            buscar: tuple[str, str | None] | None = None, generos: genero.Generos | None = None,
            letras: letra_internet.Letras | None = None, desafios: DesafiosJS | None = None,
            token_archivo: str | Path | None = None) -> list[Linea]:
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
        r.extend(desafios.comprobar(cfg.python, cfg.yt_dlp))
    if cfg.letra_por_internet and cfg.alineador_python:
        try:
            sal = subprocess.run([cfg.alineador_python, "-c", "import stable_whisper, faster_whisper"],
                                 capture_output=True, text=True, timeout=120, **sin_ventana())
            ok(sal.returncode == 0, f"alineador de la letra listo: {cfg.alineador_python}",
               f"el python del alineador no puede importar stable_whisper y faster_whisper ({cfg.alineador_python}): "
               f"{(sal.stderr or '').strip().splitlines()[-1][:120] if (sal.stderr or '').strip() else sal.returncode}")
        except (OSError, subprocess.SubprocessError) as e:
            ok(False, "", f"no puedo correr el python del alineador ({cfg.alineador_python}): {e}")
    elif cfg.letra_por_internet:
        r.append((True, "ojo: sin `alineador_python` la letra de internet va con tiempos aproximados (docs/cocina-pc.md)"))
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
    token = token_de_la_cocina.del_config(cfg, archivo_cli=token_archivo)
    for nivel, texto in token_de_la_cocina.revisar(token, cfg.token_env):
        if nivel == "mal":
            ok(False, "", texto)
        else:                                          # «aviso» no es un fallo: la cocina funciona, pero se dice
            r.append((True, ("ojo: " if nivel == "aviso" else "") + texto))
    if not token.problema and cliente is not None:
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
               "(al cocinar se prueban otras versiones; si ninguna cuadra, la canción sale sin letra)")
        except letra_internet.LetraNoDisponible as e:
            ok(False, "", f"letra por internet: no pude consultar LRCLIB ({e})")
    elif not cfg.letra_por_internet:
        r.append((True, "letra por internet apagada en la configuración: se usa la que transcribe la cocina"))
    return r
