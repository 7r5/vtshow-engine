"""`vtshow setup`: revisa la instalación completa y dice qué falta, sin imprimir nunca un secreto.

Instalar el sistema son una veintena de pasos repartidos en tres documentos (`despliegue-nas.md`,
`cocina-pc.md`, `pod-pc.md`) y los errores típicos ya ocurrieron: `VTSHOW_PERSONAJES_HOST` sin carpeta
(Compose no la crea y el Núcleo no arranca), arrancar sin esa variable y que cargue el personaje de
ejemplo, un token anterior a un alcance nuevo, secretos con permisos abiertos. Este módulo recorre
todo eso en una lista de ✓/✗/aviso con cómo arreglar cada ✗.

Reglas:
- Nunca se imprime un token, una key ni el contenido de un secreto: solo existencia, permisos y
  FORMA (p. ej. «la key empieza como una key de OpenAI»). Las rutas que se imprimen son las de la
  propia instalación que el manager pasó (datos/personajes), nunca datos personales.
- Tres estados: «bien» (✓), «mal» (✗, bloquea: el comando sale con código distinto de 0) y
  «aviso» (no bloquea: una pieza opcional o que no se puede revisar en esta máquina).
- `--arreglar` solo hace lo seguro: crear las carpetas de datos y poner 0600 en los secretos,
  y solo con confirmación. Nunca crea la carpeta de `VTSHOW_PERSONAJES_HOST` (un directorio vacío
  ahí escondería el error real: el repo del personaje no está clonado).
- Todo lo que toca el mundo (buscar ejecutables, correrlos, probar puertos, mirar el pod) se puede
  inyectar, para probarlo sin Docker, sin red y sin procesos reales.
"""
from __future__ import annotations

import os
import shutil
import socket
import stat
import subprocess
from pathlib import Path
from typing import Callable, Mapping

import yaml

# (estado, texto) — estado: "bien" | "mal" | "aviso"
Linea = tuple[str, str]

PUERTOS = (8770, 8781, 8772, 8773)   # Núcleo, MCP (en el host), avatar y escenas
_CANDIDATOS_CHROMIUM = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")


def _forma_de_key(ruta: Path) -> str | None:
    """La api_key de un yaml de secretos, SOLO para mirar su forma. Nunca sale de aquí su valor."""
    try:
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    valor = datos.get("api_key") if isinstance(datos, dict) else None
    return valor if isinstance(valor, str) and valor.strip() else None


def _puerto_libre(puerto: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", puerto))
        except OSError:
            return False
    return True


def _version(exe: str) -> str | None:
    try:
        sal = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if sal.returncode != 0:
        return None
    return (sal.stdout or "").splitlines()[0][:60] if sal.stdout else ""


def _pod(docker: str | None) -> Linea | None:
    """El pod, si Docker está y hay contenedores de vtshow que mirar. None = no se pudo revisar."""
    if not docker:
        return None
    try:
        sal = subprocess.run([docker, "ps", "--format", "{{.Names}}\t{{.Status}}"],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if sal.returncode != 0:
        return None
    filas = [l for l in (sal.stdout or "").splitlines() if "vtshow" in l.lower()]
    if not filas:
        return None
    malos = [l for l in filas if "unhealthy" in l or "restarting" in l.lower()]
    if malos:
        return ("mal", f"pod: {len(malos)} contenedor(es) de vtshow no están sanos ({malos[0].split(chr(9))[0]}); "
                       "mira `vtshow pod salud`")
    return ("bien", f"pod: {len(filas)} contenedor(es) de vtshow en marcha y sin unhealthy")


def revisar(datos: Path, personajes: Path, entorno: Mapping[str, str] | None = None,
            which: Callable[[str], str | None] = shutil.which,
            puerto_libre: Callable[[int], bool] = _puerto_libre,
            version: Callable[[str], str | None] = _version,
            sonda_pod: Callable[[str | None], Linea | None] = _pod,
            cocina_config: Path | None = None) -> list[Linea]:
    """La lista completa de comprobaciones. `datos` y `personajes` son los ya resueltos por el CLI
    (VTSHOW_DATOS / VTSHOW_PERSONAJES); `entorno` es el entorno del proceso (para VTSHOW_PERSONAJES_HOST)."""
    entorno = os.environ if entorno is None else entorno
    r: list[Linea] = []

    def bien(cond: bool, si: str, no: str) -> None:
        r.append(("bien" if cond else "mal", si if cond else no))

    # --- Carpeta de datos y secretos -------------------------------------------------
    bien(datos.is_dir(), f"carpeta de datos: {datos}",
         f"no existe la carpeta de datos {datos} (con --arreglar la creo)")
    secretos = datos / "secretos"
    bien(secretos.is_dir(), f"carpeta de secretos: {secretos}",
         f"no existe {secretos} (con --arreglar la creo; ahí van tokens.yaml y las keys, modo 0600)")
    if secretos.is_dir():
        archivos = sorted(p for p in secretos.iterdir() if p.is_file())
        if not archivos:
            r.append(("mal", f"{secretos} está vacía: crea un token con `vtshow token nuevo` y guarda las keys "
                             "con `vtshow cerebro llave`"))
        for p in archivos:
            if os.name == "posix":
                modo = stat.S_IMODE(p.stat().st_mode)
                bien(modo & 0o077 == 0, f"secreto {p.name}: permisos 0600",
                     f"secreto {p.name} tiene permisos {modo:03o}: cualquiera puede leerlo; ponlo en 0600 "
                     "(con --arreglar lo pongo yo)")
            else:
                r.append(("aviso", f"secreto {p.name}: en Windows no reviso los permisos 0600; "
                                   "cuida que solo tu usuario pueda leerlo"))

    # --- Tokens ----------------------------------------------------------------------
    ruta_tokens = secretos / "tokens.yaml"
    if not ruta_tokens.is_file():
        r.append(("mal", "no hay tokens.yaml: el Núcleo arranca sin tokens y nadie puede entrar; "
                         "crea uno con `vtshow token nuevo --cliente muse --personaje <slug>`"))
    else:
        try:
            from .api.auth import Tokens
            tokens = Tokens.desde_archivo(ruta_tokens)
            clientes = sorted({e.get("cliente", "?") for e in tokens.entradas})
            bien(bool(tokens.entradas),
                 f"tokens: {len(tokens.entradas)} guardado(s) (clientes: {', '.join(clientes)}); "
                 "solo se guardan sus huellas, nunca el token",
                 "tokens.yaml no trae ningún token: crea uno con `vtshow token nuevo`")
        except Exception as e:
            r.append(("mal", f"tokens.yaml no se puede leer ({type(e).__name__}): vuelve a crearlo con "
                             "`vtshow token nuevo`"))

    # --- Personajes ------------------------------------------------------------------
    host = (entorno.get("VTSHOW_PERSONAJES_HOST") or "").strip()
    if host:
        carpeta_host = Path(host)
        if not carpeta_host.is_dir():
            r.append(("mal", "VTSHOW_PERSONAJES_HOST apunta a una carpeta que NO existe: Compose no la crea "
                             "y el Núcleo no arranca; clona el repo del personaje y corrige la ruta en "
                             "despliegue/.env (no la creo con --arreglar: vacía escondería el error)"))
        else:
            paquetes = sorted(d.name for d in carpeta_host.iterdir() if d.is_dir() and not d.name.startswith("_"))
            bien(bool(paquetes), f"VTSHOW_PERSONAJES_HOST: {len(paquetes)} paquete(s) ({', '.join(paquetes)})",
                 "VTSHOW_PERSONAJES_HOST existe pero no trae paquetes de personaje (solo la plantilla?): "
                 "revisa que apunte a la carpeta `personajes/` del repo del personaje")
    else:
        paquetes = (sorted(d.name for d in personajes.iterdir() if d.is_dir() and not d.name.startswith("_"))
                    if personajes.is_dir() else [])
        if paquetes:
            r.append(("aviso", "sin VTSHOW_PERSONAJES_HOST: se usa la carpeta local de personajes "
                               f"({', '.join(paquetes)}). En el NAS, sin esa variable arranca el personaje "
                               "de ejemplo, no el real: ponla en despliegue/.env"))
        else:
            r.append(("mal", f"no hay paquetes de personaje en {personajes} ni VTSHOW_PERSONAJES_HOST: "
                             "crea uno con `vtshow personaje nuevo` o apunta la variable al repo del personaje"))

    # --- Keys del Cerebro y de la voz (solo existencia y forma) -----------------------
    for proveedor, archivo, prefijo, forma in (("OpenAI", "openai.yaml", "sk-", "sk-..."),
                                               ("Meta", "meta.yaml", "LLM_", "LLM_...")):
        ruta = secretos / archivo
        if not ruta.is_file():
            continue
        valor = _forma_de_key(ruta)
        if valor is None:
            r.append(("mal", f"key del Cerebro ({proveedor}): {archivo} no trae una api_key legible; "
                             f"guárdala con `vtshow cerebro llave`"))
        elif not valor.startswith(prefijo):
            r.append(("mal", f"key del Cerebro ({proveedor}): la de {archivo} no empieza como una key de "
                             f"{proveedor} ({forma}); ¿es la de otro proveedor? Guárdala con "
                             f"`vtshow cerebro llave`"))
        else:
            r.append(("bien", f"key del Cerebro ({proveedor}): presente en {archivo} y con la forma de "
                              f"{proveedor} ({forma})"))
    if not any((secretos / a).is_file() for a in ("openai.yaml", "meta.yaml")):
        r.append(("aviso", "sin key del Cerebro (ni openai.yaml ni meta.yaml): el Cerebro es opcional, pero "
                           "sin key no propone líneas; se guarda con `vtshow cerebro llave`"))
    ruta_voz = secretos / "elevenlabs.yaml"
    if ruta_voz.is_file():
        bien(_forma_de_key(ruta_voz) is not None, "key de la voz (ElevenLabs): presente en elevenlabs.yaml",
             "elevenlabs.yaml no trae una api_key legible: sin ella suena la voz local de pruebas")
    else:
        r.append(("aviso", "sin key de la voz (elevenlabs.yaml): sonará la voz local de pruebas; "
                           "la key va en datos/secretos/elevenlabs.yaml (api_key)"))

    # --- Herramientas de la máquina ---------------------------------------------------
    ffmpeg = which("ffmpeg")
    if ffmpeg:
        v = version(ffmpeg)
        bien(v is not None, f"ffmpeg: {v or ffmpeg}", "ffmpeg está en el PATH pero no responde a -version")
    else:
        r.append(("aviso", "sin ffmpeg en esta máquina: el pod trae el suyo en su imagen; "
                           "solo hace falta fuera si la cocina o las escenas corren sin contenedor"))
    chromium = next((which(c) for c in _CANDIDATOS_CHROMIUM if which(c)), None)
    if chromium:
        r.append(("bien", f"chromium: {chromium}"))
    else:
        r.append(("aviso", "sin Chromium en el PATH: el pod trae el suyo; para las pruebas del avatar y las "
                           "escenas en esta máquina, `playwright install chromium`"))

    # --- Docker y puertos -------------------------------------------------------------
    docker = which("docker")
    if docker:
        r.append(("bien", f"docker: {docker}"))
        linea_pod = sonda_pod(docker)
        r.append(linea_pod if linea_pod is not None else
                 ("aviso", "pod: no hay contenedores de vtshow que mirar (¿está levantado?); "
                           "su salud se ve con `vtshow pod salud`"))
    else:
        r.append(("aviso", "sin Docker en esta máquina: en la PC de la cocina no hace falta (la cocina es "
                           "Python sin contenedor); en el NAS sí: ahí corre todo con Compose"))
    ocupados = [p for p in PUERTOS if not puerto_libre(p)]
    bien(not ocupados, f"puertos libres: {', '.join(str(p) for p in PUERTOS)}",
         f"puerto(s) ocupado(s): {', '.join(str(p) for p in ocupados)}; si es el propio vtshow ya en marcha, "
         "bien; si es otro programa, ajusta VTSHOW_PUERTO / VTSHOW_MCP_PUERTO en despliegue/.env")

    # --- La cocina (solo si se pide) ----------------------------------------------------
    if cocina_config is not None:
        if not cocina_config.is_file():
            r.append(("mal", f"no existe la configuración de la cocina {cocina_config}: "
                             "parte de despliegue/cocina-pc.ejemplo.yaml"))
        else:
            try:
                yaml.safe_load(cocina_config.read_text(encoding="utf-8"))
                r.append(("bien", f"cocina: configuración presente ({cocina_config.name}); el detalle de la PC "
                                  "se revisa con `vtshow cocina revisar --config ...`"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                r.append(("mal", f"la configuración de la cocina {cocina_config} no es un YAML legible"))
    return r


def arreglar(datos: Path, lineas: list[Linea]) -> list[str]:
    """Lo único seguro: crear datos/ y datos/secretos/ y poner 0600 en cada secreto. Devuelve lo hecho.
    Nunca crea la carpeta de VTSHOW_PERSONAJES_HOST ni toca el contenido de ningún archivo."""
    hechos: list[str] = []
    secretos = datos / "secretos"
    for carpeta in (datos, secretos):
        if not carpeta.is_dir():
            carpeta.mkdir(parents=True, exist_ok=True)
            hechos.append(f"creada la carpeta {carpeta}")
    if os.name == "posix" and secretos.is_dir():
        for p in sorted(secretos.iterdir()):
            if p.is_file() and stat.S_IMODE(p.stat().st_mode) & 0o077:
                p.chmod(0o600)
                hechos.append(f"permisos 0600 en {p.name}")
    return hechos


def bloquea(lineas: list[Linea]) -> bool:
    return any(estado == "mal" for estado, _ in lineas)
