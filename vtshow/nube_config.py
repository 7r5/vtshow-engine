"""Configurar la copia en la nube, en una sola pasada y sin que ningún secreto pase por el chat ni por el repo (#127).

`vtshow nube-configurar` lo corre EL MANAGER, en persona, en una terminal del NAS. Escribe `rclone.conf` (0600, fuera
del repo) con dos remotos: el almacenamiento (Google Drive, permiso mínimo `drive.file`: solo ve lo que él mismo crea)
y el remoto CIFRADO (`nube:`) encima de él. Pide por teclado, con la escritura oculta:

  * el código que da `rclone authorize` en su PC después de aceptar el permiso de Google;
  * dos claves de cifrado (frase y sal). Si no tiene, las genera aquí y se las muestra UNA vez en su pantalla; las
    tiene que guardar FUERA del NAS (su gestor de contraseñas y una copia en papel) y confirma que lo hizo
    escribiendo los últimos caracteres de cada una.

Las claves pasan por `rclone obscure -` (entrada estándar, nunca en la línea de comandos) y quedan solo en el archivo.
Al final prueba de verdad: escribe un archivo chico por el remoto cifrado, lo comprueba, lo lee de vuelta y comprueba
que en el almacenamiento el nombre y el contenido NO se leen.
"""
from __future__ import annotations

import base64
import getpass
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Callable

from .respaldo_nube import Ejecutar, NubeError, _paso

ALCANCE = "drive.file"
# El «blob» que `rclone authorize` espera de quien configura un equipo sin navegador: {"scope":"drive.file"} en base64 URL.
BLOB = base64.urlsafe_b64encode(json.dumps({"scope": ALCANCE}, separators=(",", ":")).encode()).decode().rstrip("=")
REMOTO_ALMACEN = "almacen"
REMOTO_CIFRADO = "nube"
CARPETA = "vtshow-respaldos"
FIN_CONFIRMACION = 6                      # cuántos caracteres del final de cada clave tiene que reescribir

Entrada = Callable[[str], str]


def instrucciones_pc() -> str:
    return (f"En TU PC (donde tienes navegador), con rclone instalado, corre:\n\n"
            f"    rclone authorize \"drive\" \"{BLOB}\"\n\n"
            "Se abre el navegador: elige la cuenta de Google donde irán las copias y acepta el permiso «Ver y administrar "
            "solo los archivos creados por esta aplicación» (no da acceso al resto de tu Drive). Al terminar, rclone imprime "
            "entre «Paste the following into your remote machine --->» y «<---End paste» una línea que empieza con `{`: "
            "esa línea es el código que se pega aquí.")


def _token_valido(texto: str) -> dict:
    try:
        token = json.loads(texto.strip())
    except ValueError:
        raise NubeError("lo que pegaste no es JSON: copia solo la línea entre «--->» y «<---End paste»") from None
    if not isinstance(token, dict) or not token.get("refresh_token") or not token.get("access_token"):
        raise NubeError("el código no trae access_token y refresh_token: ¿lo copiaste completo?")
    return token


def _obscurecer(ejecutar_con_entrada: Callable[[list[str], str], tuple[int, str]], clave: str) -> str:
    codigo, salida = ejecutar_con_entrada(["obscure", "-"], clave)
    if codigo != 0 or not salida.strip():
        raise NubeError("rclone no pudo ocultar la clave en el archivo")
    return salida.strip().splitlines()[-1]


def texto_config(token: dict, clave_oculta: str, sal_oculta: str, *, carpeta: str = CARPETA) -> str:
    """El contenido de `rclone.conf`. Las dos claves llegan ya «obscure» (reversible: el archivo es secreto)."""
    return (f"[{REMOTO_ALMACEN}]\ntype = drive\nscope = {ALCANCE}\ntoken = {json.dumps(token, separators=(',', ':'))}\n\n"
            f"[{REMOTO_CIFRADO}]\ntype = crypt\nremote = {REMOTO_ALMACEN}:{carpeta}\n"
            "filename_encryption = standard\ndirectory_name_encryption = true\n"
            f"password = {clave_oculta}\npassword2 = {sal_oculta}\n")


def escribir_privado(ruta: Path, texto: str, *, forzar: bool = False) -> None:
    """Escribe el archivo con permisos 0600 desde el primer byte (nunca existe legible por otros)."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    if ruta.exists() and not forzar:
        raise NubeError(f"{ruta} ya existe: con --forzar se reemplaza (se pierde el acceso a lo ya cifrado si cambian las claves)")
    temporal = ruta.with_name(ruta.name + ".tmp")
    fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texto)
    os.chmod(temporal, 0o600)
    os.replace(temporal, ruta)


def pedir_claves(oculta: Entrada, visible: Entrada, salida: Callable[[str], None]) -> tuple[str, str]:
    """(clave, sal). Generadas aquí (se muestran una vez y se confirman) o tecleadas por el manager."""
    if visible("¿Genero las dos claves de cifrado aquí? [S/n] ").strip().lower() in ("", "s", "si", "sí", "y"):
        clave, sal = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        salida("\nAPUNTA ESTAS DOS CLAVES AHORA, fuera del NAS (tu gestor de contraseñas y una copia en papel).\n"
               "Sin ellas la copia de la nube NO se puede abrir; si el NAS se pierde y solo estaban aquí, se pierden con él.\n"
               "No las pegues en ningún chat, issue ni archivo del repo. Se muestran UNA sola vez:\n\n"
               f"    Clave (frase): {clave}\n    Sal:           {sal}\n")
        for nombre, valor in (("la clave", clave), ("la sal", sal)):
            final = valor[-FIN_CONFIRMACION:]
            if oculta(f"Escribe los últimos {FIN_CONFIRMACION} caracteres de {nombre} para confirmar que la guardaste: ").strip() != final:
                raise NubeError(f"no coincide con el final de {nombre}: no se configuró nada; vuelve a correrlo y guárdalas bien")
        return clave, sal
    claves = []
    for nombre in ("la clave (frase) de cifrado", "la sal"):
        a, b = oculta(f"Escribe {nombre} (mínimo 20 caracteres): "), oculta("Otra vez: ")
        if a != b or len(a) < 20:
            raise NubeError(f"{nombre}: no coinciden o son muy cortas (mínimo 20 caracteres)")
        claves.append(a)
    if claves[0] == claves[1]:
        raise NubeError("la clave y la sal tienen que ser distintas")
    return claves[0], claves[1]


def probar(ejecutar: Ejecutar, almacen: str = f"{REMOTO_ALMACEN}:{CARPETA}", cifrado: str = f"{REMOTO_CIFRADO}:", *,
           carpeta_local: Path, marca: str) -> list[str]:
    """La prueba de punta a punta del remoto cifrado. Devuelve lo que comprobó; levanta NubeError si algo no cuadra."""
    chico = carpeta_local / "vtshow-prueba.txt"
    chico.write_text(f"prueba de la copia en la nube {marca}\n", encoding="utf-8")
    destino = f"{cifrado}prueba/vtshow-prueba.txt"
    hecho = []
    try:
        _paso(ejecutar, "escribir por el remoto cifrado", ["copyto", str(chico), destino])
        hecho.append("se escribe por el remoto cifrado")
        _paso(ejecutar, "comprobar lo escrito (cryptcheck)", ["cryptcheck", str(carpeta_local), f"{cifrado}prueba", "--include", "vtshow-prueba.txt", "--one-way"])
        hecho.append("cryptcheck cuadra")
        leido = _paso(ejecutar, "leer de vuelta", ["cat", destino])
        if leido != chico.read_text(encoding="utf-8"):
            raise NubeError("lo leído de vuelta no es lo escrito")
        hecho.append("se lee de vuelta igual")
        crudo = _paso(ejecutar, "mirar el almacenamiento sin descifrar", ["lsf", "-R", almacen])
        if "vtshow-prueba" in crudo or "prueba" in crudo.split():
            raise NubeError("¡el nombre del archivo se ve en claro en el almacenamiento! el cifrado no está activo")
        hecho.append("en el almacenamiento el nombre NO se lee")
    finally:
        ejecutar(["deletefile", destino])
        ejecutar(["rmdir", f"{cifrado}prueba"])
        chico.unlink(missing_ok=True)
    return hecho


def configurar(config: Path, ejecutar_con_entrada: Callable[[list[str], str], tuple[int, str]], *, forzar: bool = False,
               oculta: Entrada = getpass.getpass, visible: Entrada = input, salida: Callable[[str], None] = print,
               ejecutar_con_config: Callable[[Path], Ejecutar] | None = None, carpeta_local: Path | None = None,
               marca: str = "") -> int:
    if config.exists() and not forzar:
        raise NubeError(f"{config} ya existe: con --forzar se reemplaza (se pierde el acceso a lo ya cifrado si cambian las claves)")
    salida(instrucciones_pc() + "\n")
    token = _token_valido(oculta("Pega aquí el código (no se ve al pegarlo) y Enter: "))
    clave, sal = pedir_claves(oculta, visible, salida)
    texto = texto_config(token, _obscurecer(ejecutar_con_entrada, clave), _obscurecer(ejecutar_con_entrada, sal))
    # Se escribe aparte, se prueba, y solo si la prueba sale bien reemplaza al archivo de verdad: una configuración que no
    # se pudo probar (código de Google vencido, claves mal tecleadas, sin red) no queda a medias, y con --forzar la vieja sigue entera.
    nuevo = config.with_name(config.name + ".nuevo")
    escribir_privado(nuevo, texto, forzar=True)
    try:
        if ejecutar_con_config is not None and carpeta_local is not None:
            for linea in probar(ejecutar_con_config(nuevo), carpeta_local=carpeta_local, marca=marca):
                salida(f"✓ {linea}")
        os.replace(nuevo, config)
    except BaseException:
        nuevo.unlink(missing_ok=True)
        raise
    salida(f"✓ configuración escrita en {config} (permisos 0600).")
    if ejecutar_con_config is not None and carpeta_local is not None:
        salida("✓ la nube responde y cifra. Falta solo encender el servicio (docs/despliegue-nas.md, «La copia en la nube»).")
    return 0


def main_interactivo(config: str, forzar: bool, rclone: str = "rclone") -> int:  # pragma: no cover  (necesita una terminal)
    import subprocess
    import tempfile
    from datetime import datetime, timezone
    from .respaldo_nube import ejecutor

    def con_entrada(argumentos: list[str], texto: str) -> tuple[int, str]:
        r = subprocess.run([rclone, *argumentos], input=texto, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + ('' if r.returncode == 0 else r.stderr)

    def con_config(ruta: Path) -> Ejecutar:
        return ejecutor(rclone, entorno={"RCLONE_CONFIG": str(ruta)})

    if not sys.stdin.isatty():
        print("✗ esto pide claves y un código: córrelo tú, en una terminal (docker compose run --rm -it …)", file=sys.stderr)
        return 2
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return configurar(Path(config), con_entrada, forzar=forzar, ejecutar_con_config=con_config, carpeta_local=Path(tmp),
                              marca=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    except NubeError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
