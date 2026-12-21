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
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Mapping

import yaml

# (estado, texto) — estado: "bien" | "mal" | "aviso"
Linea = tuple[str, str]

# Los únicos puertos que Compose publica en el host: el del Núcleo y el del MCP, y salen de
# despliegue/.env. El avatar (8772) y las escenas (8773) viven dentro del pod y nunca se publican:
# revisarlos aquí solo daría falsos ✗.
PUERTOS_HOST = (("VTSHOW_PUERTO", 8770, "el Núcleo"), ("VTSHOW_MCP_PUERTO", 8781, "el MCP"))
_ESPERADOS_POD = ("nucleo", "mcp", "respaldo")   # los servicios sin perfil de despliegue/compose.yaml
_CANDIDATOS_CHROMIUM = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")


def leer_env_file(ruta: Path) -> dict[str, str]:
    """Un .env de Compose (CLAVE=valor, `#` comenta) como dict. Si no existe, vacío: el .env es
    cosa del NAS y en la PC de la cocina no tiene por qué estar."""
    valores: dict[str, str] = {}
    try:
        texto = Path(ruta).read_text(encoding="utf-8")
    except OSError:
        return valores
    for linea in texto.splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, _, valor = linea.partition("=")
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        elif " #" in valor:
            valor = valor.split(" #", 1)[0].rstrip()
        valores[clave.strip()] = valor
    return valores


def entorno_efectivo(env_file: Path | None, entorno: Mapping[str, str] | None = None) -> dict[str, str]:
    """El entorno que ve setup: el .env de Compose debajo y el entorno real encima (como hace
    Compose: lo que la terminal ya trae manda sobre el archivo)."""
    base = leer_env_file(env_file) if env_file is not None else {}
    return {**base, **(os.environ if entorno is None else entorno)}


def _puerto_de_entorno(entorno: Mapping[str, str], variable: str, defecto: int) -> int:
    try:
        return int((entorno.get(variable) or "").strip() or defecto)
    except ValueError:
        return defecto


def _responde_vtshow(puerto: int) -> bool:
    """¿Lo que escucha en ese puerto es el propio vtshow? Su salud responde en /v1/salud
    (el Núcleo) o en /salud (el MCP)."""
    for ruta in ("/v1/salud", "/salud"):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{puerto}{ruta}", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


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
    """El pod, si Docker está y hay contenedores del proyecto que mirar. None = no se pudo revisar.

    Con `-a` y el filtro por la etiqueta del proyecto: un contenedor que ya salió (el Núcleo que
    revienta por un bind mount faltante, p. ej.) también se ve, y la lista se compara contra los
    servicios esperados, para que la línea no diga «bien» con un servicio ausente."""
    if not docker:
        return None
    try:
        sal = subprocess.run([docker, "ps", "-a", "--filter", "label=com.docker.compose.project=vtshow-v2",
                              "--format", "{{.Names}}\t{{.Status}}\t{{.Label \"com.docker.compose.service\"}}"],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if sal.returncode != 0:
        return None
    filas = []
    for linea in (sal.stdout or "").splitlines():
        partes = linea.split("\t")
        if len(partes) >= 2:
            filas.append((partes[0], partes[1], partes[2] if len(partes) > 2 else ""))
    if not filas:
        return None
    problemas = []
    for nombre, estado, _servicio in filas:
        if estado.startswith("Exited"):
            problemas.append(f"{nombre} ya salió ({estado})")
        elif "unhealthy" in estado.lower() or "restarting" in estado.lower():
            problemas.append(f"{nombre} no está sano ({estado})")
    presentes = {servicio for _, _, servicio in filas if servicio}
    faltan = [s for s in _ESPERADOS_POD if s not in presentes]
    if faltan:
        problemas.append(f"falta(n) servicio(s): {', '.join(faltan)}")
    if problemas:
        return ("mal", "pod: " + "; ".join(problemas) + "; mira `vtshow pod salud`")
    return ("bien", f"pod: {len(filas)} contenedor(es) de vtshow en marcha y sin unhealthy")


def revisar(datos: Path, personajes: Path, entorno: Mapping[str, str] | None = None,
            which: Callable[[str], str | None] = shutil.which,
            puerto_libre: Callable[[int], bool] = _puerto_libre,
            version: Callable[[str], str | None] = _version,
            sonda_pod: Callable[[str | None], Linea | None] = _pod,
            sonda_http: Callable[[int], bool] = _responde_vtshow,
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
            from .api.auth import ALCANCES_POR_CLIENTE, Tokens
            tokens = Tokens.desde_archivo(ruta_tokens)
            clientes = sorted({e.get("cliente", "?") for e in tokens.entradas})
            bien(bool(tokens.entradas),
                 f"tokens: {len(tokens.entradas)} guardado(s) (clientes: {', '.join(clientes)}); "
                 "solo se guardan sus huellas, nunca el token",
                 "tokens.yaml no trae ningún token: crea uno con `vtshow token nuevo`")
            # Un token guarda los alcances con los que se creó: si hoy su cliente pide uno nuevo,
            # el token viejo no lo gana solo (ver la nota en api/auth.py). Sin lista guardada, en
            # cambio, auth le da los alcances de hoy: ese no es un token viejo.
            for e in tokens.entradas:
                esperados = ALCANCES_POR_CLIENTE.get(e.get("cliente", ""))
                guardados = e.get("alcances") or []
                if not esperados or not guardados:
                    continue
                faltan = sorted(esperados - set(guardados))
                if faltan:
                    r.append(("mal", f"token de {e.get('cliente')}: le falta(n) alcance(s) que hoy se piden "
                                     f"({', '.join(faltan)}); un token no gana alcances nuevos solo: crea uno "
                                     f"nuevo con `vtshow token nuevo --cliente {e.get('cliente')}`"))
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
    # La revisión de las keys del Cerebro es la misma carga que hace el Cerebro
    # (cerebro/secretos.ruta_de_llave + cargar_llave): respeta OPENAI_API_KEY_FILE /
    # META_API_KEY_FILE y acepta el archivo con la llave sola en una línea.
    from .cerebro.secretos import SinLlave, cargar_llave, ruta_de_llave
    for clave, proveedor, prefijo, forma in (("openai", "OpenAI", "sk-", "sk-..."),
                                             ("meta", "Meta", "LLM_", "LLM_...")):
        ruta = ruta_de_llave(datos, entorno, clave)
        if not ruta.is_file():
            continue
        try:
            valor = cargar_llave(datos, entorno, clave).valor()
        except SinLlave:
            r.append(("mal", f"key del Cerebro ({proveedor}): {ruta.name} no trae una api_key legible; "
                             f"guárdala con `vtshow cerebro llave`"))
            continue
        if not valor.startswith(prefijo):
            r.append(("mal", f"key del Cerebro ({proveedor}): la de {ruta.name} no empieza como una key de "
                             f"{proveedor} ({forma}); ¿es la de otro proveedor? Guárdala con "
                             f"`vtshow cerebro llave`"))
        else:
            r.append(("bien", f"key del Cerebro ({proveedor}): presente en {ruta.name} y con la forma de "
                              f"{proveedor} ({forma})"))
    if not any(ruta_de_llave(datos, entorno, c).is_file() for c in ("openai", "meta")):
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
    # Un puerto ocupado no es un ✗: si lo tiene el propio vtshow, la instalación está corriendo
    # (es el caso normal en el NAS), y si lo tiene otro programa es un aviso, no un bloqueo.
    for variable, defecto, nombre in PUERTOS_HOST:
        puerto = _puerto_de_entorno(entorno, variable, defecto)
        if puerto_libre(puerto):
            r.append(("bien", f"puerto {puerto} ({nombre}): libre"))
        elif sonda_http(puerto):
            r.append(("bien", f"puerto {puerto} ({nombre}): lo tiene el propio vtshow, ya en marcha"))
        else:
            r.append(("aviso", f"puerto {puerto} ({nombre}): ocupado por otro programa; si vtshow no "
                               f"arranca, ajusta {variable} en despliegue/.env"))

    # --- La cocina (solo si se pide) ----------------------------------------------------
    if cocina_config is not None:
        if not cocina_config.is_file():
            r.append(("mal", f"no existe la configuración de la cocina {cocina_config}: "
                             "parte de despliegue/cocina-pc.ejemplo.yaml"))
        else:
            try:
                datos_cocina = yaml.safe_load(cocina_config.read_text(encoding="utf-8"))
                r.append(("bien", f"cocina: configuración presente ({cocina_config.name}); el detalle de la PC "
                                  "se revisa con `vtshow cocina revisar --config ...`"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                r.append(("mal", f"la configuración de la cocina {cocina_config} no es un YAML legible"))
            else:
                r.extend(_token_de_la_cocina(cocina_config, datos_cocina, entorno))
    return r


def _token_de_la_cocina(cocina_config: Path, datos: object, entorno: Mapping[str, str]) -> list[Linea]:
    """El token de la cocina (#130): del archivo `token_archivo` de su configuración, no de una variable de Windows.
    Dice si existe, si no está vacío y si sus permisos son solo del usuario; nunca su valor."""
    from .cocina import token as token_cocina
    datos = datos if isinstance(datos, dict) else {}
    archivo = datos.get("token_archivo")
    if archivo and not Path(str(archivo)).is_absolute():
        archivo = cocina_config.resolve().parent / str(archivo)
    token = token_cocina.leer_token(archivo, str(datos.get("token_env") or "VTSHOW_TOKEN_COCINA"), entorno)
    return [(nivel, f"cocina: {texto}") for nivel, texto in token_cocina.revisar(token, str(datos.get("token_env") or
                                                                                          "VTSHOW_TOKEN_COCINA"))]


def arreglar(datos: Path) -> list[str]:
    """Lo único seguro: crear datos/ y datos/secretos/ (esta última en 0700) y poner 0600 en cada
    secreto. Devuelve lo hecho. Nunca crea la carpeta de VTSHOW_PERSONAJES_HOST ni toca el
    contenido de ningún archivo."""
    hechos: list[str] = []
    secretos = datos / "secretos"
    for carpeta in (datos, secretos):
        if not carpeta.is_dir():
            carpeta.mkdir(parents=True, exist_ok=True)
            hechos.append(f"creada la carpeta {carpeta}")
    if os.name == "posix" and secretos.is_dir():
        if stat.S_IMODE(secretos.stat().st_mode) & 0o077:
            secretos.chmod(0o700)
            hechos.append("permisos 0700 en la carpeta de secretos")
        for p in sorted(secretos.iterdir()):
            if p.is_file() and stat.S_IMODE(p.stat().st_mode) & 0o077:
                p.chmod(0o600)
                hechos.append(f"permisos 0600 en {p.name}")
    return hechos


def bloquea(lineas: list[Linea]) -> bool:
    return any(estado == "mal" for estado, _ in lineas)
