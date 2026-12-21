"""El token de la cocina viene de un archivo, no de una variable de entorno de Windows (#130).

El 17 dic se encontró el token en cuatro registros de un instalador que copiaba las variables de entorno, y hubo que
taparlo y rotarlo. Una variable de usuario la ve cualquier programa del mismo usuario y cualquier diagnóstico que vuelque
el entorno la copia. El Conductor, la ingesta y el pod ya leen el suyo de un archivo (`--token-archivo`); la cocina ahora
también: `token_archivo` en `cocina-pc.yaml` o `--token-archivo`. La variable (`token_env`) queda como último recurso y
`vtshow cocina revisar` lo avisa.

Reglas:
- Si hay archivo (de la línea de comandos o de la configuración), **solo** se mira el archivo: si está vacío, ausente o
  ilegible es un error claro y NO se cae a la variable en silencio (eso escondería una configuración rota).
- El valor del token no sale nunca: ni en un mensaje de error, ni en `repr`, ni en lo que imprime `revisar`.
- Un archivo con permisos abiertos se avisa (en Windows, con `icacls`: sin herencia y sin grupos amplios).
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .sinventana import ES_WINDOWS, sin_ventana

Linea = tuple[str, str]        # («bien» | «aviso» | «mal», texto)


@dataclass(frozen=True)
class Token:
    valor: str | None = field(default=None, repr=False)       # el secreto: nunca en un repr
    origen: str = "ninguno"                                    # «archivo», «entorno» o «ninguno»
    archivo: Path | None = None
    problema: str | None = None                                # qué falló, sin el valor del token


def _leer_archivo(ruta: Path) -> Token:
    try:
        crudo = ruta.read_bytes()
    except FileNotFoundError:
        return Token(origen="archivo", archivo=ruta, problema=f"no existe el archivo del token de la cocina: {ruta}")
    except OSError as e:
        return Token(origen="archivo", archivo=ruta,
                     problema=f"no pude leer el archivo del token de la cocina en {ruta} ({type(e).__name__})")
    if crudo[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return Token(origen="archivo", archivo=ruta,
                     problema=f"el archivo del token está en UTF-16 (¿lo escribiste con «>» de PowerShell?): {ruta}. "
                              "Guárdalo como texto simple (Set-Content -Encoding ascii)")
    try:
        texto = crudo.decode("utf-8-sig")          # con o sin BOM: el Set-Content de Windows PowerShell 5 lo agrega
    except UnicodeDecodeError:
        return Token(origen="archivo", archivo=ruta, problema=f"el archivo del token no es texto UTF-8: {ruta}")
    token = texto.strip()
    if not token:
        return Token(origen="archivo", archivo=ruta, problema=f"el archivo del token de la cocina está vacío: {ruta}")
    if re.search(r"\s", token):
        return Token(origen="archivo", archivo=ruta,
                     problema=f"el archivo del token debe traer solo el token, en una línea: {ruta}")
    return Token(valor=token, origen="archivo", archivo=ruta)


def leer_token(token_archivo: Path | str | None, token_env: str, entorno: Mapping[str, str] | None = None,
               archivo_cli: Path | str | None = None) -> Token:
    """El archivo de la línea de comandos manda sobre el de la configuración, y cualquier archivo sobre la variable."""
    entorno = os.environ if entorno is None else entorno
    archivo = archivo_cli or token_archivo
    if archivo:
        return _leer_archivo(Path(archivo))
    valor = (entorno.get(token_env) or "").strip()
    if valor:
        return Token(valor=valor, origen="entorno")
    return Token(problema=f"falta el token de la cocina: pon `token_archivo` en cocina-pc.yaml (o --token-archivo); "
                          f"como último recurso, la variable {token_env}")


def del_config(cfg, entorno: Mapping[str, str] | None = None, archivo_cli: Path | str | None = None) -> Token:
    return leer_token(cfg.token_archivo, cfg.token_env, entorno, archivo_cli)


# ── permisos del archivo ───────────────────────────────────────────

# Grupos amplios de Windows, en inglés y en español: si aparecen en el archivo del token, lo lee más gente que su dueño.
_GRUPOS_AMPLIOS = re.compile(r"(^|\\)(everyone|todos|users|usuarios|authenticated users|usuarios autenticados|"
                             r"interactive|interactivo)$", re.IGNORECASE)
_ACE = re.compile(r"^(?P<quien>.+?):(?P<permisos>(?:\([^()]*\))+)$")


def analizar_icacls(salida: str, ruta: Path | str) -> list[str]:
    """Los problemas que muestra la salida de `icacls <archivo>`: permisos heredados de la carpeta o grupos amplios.
    No depende del idioma de Windows: se fija en la marca `(I)` de herencia y en los nombres de los grupos amplios."""
    problemas: list[str] = []
    heredados = False
    for linea in salida.splitlines():
        texto = linea.strip()
        if texto.lower().startswith(str(ruta).lower()):
            texto = texto[len(str(ruta)):].strip()
        m = _ACE.match(texto)
        if not m:
            continue
        if "(I)" in m["permisos"]:
            heredados = True
        if _GRUPOS_AMPLIOS.search(m["quien"].strip()):
            problemas.append(f"lo puede leer «{m['quien'].strip()}»")
    if heredados:
        problemas.append("hereda los permisos de la carpeta donde está")
    return problemas


def _icacls(ruta: Path) -> str | None:
    try:
        r = subprocess.run(["icacls", str(ruta)], capture_output=True, timeout=15, **sin_ventana())
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", errors="replace") if r.returncode == 0 else None


def revisar_permisos(ruta: Path) -> list[Linea]:
    if ES_WINDOWS:
        salida = _icacls(ruta)
        if salida is None:
            return [("aviso", f"no pude leer los permisos de {ruta} con icacls: revísalos a mano")]
        problemas = analizar_icacls(salida, ruta)
        if problemas:
            return [("mal", f"el archivo del token no es solo tuyo ({'; '.join(problemas)}). Arréglalo con: "
                            f'icacls "{ruta}" /inheritance:r /grant:r "${{env:USERNAME}}:F"')]
        return [("bien", "el archivo del token no hereda permisos ni lo lee un grupo amplio")]
    modo = ruta.stat().st_mode & 0o777
    if modo & 0o077:
        return [("mal", f"el archivo del token lo pueden leer otros usuarios (modo {modo:o}): chmod 600 {ruta}")]
    return [("bien", "el archivo del token es solo del usuario (modo 600)")]


def revisar(token: Token, token_env: str) -> list[Linea]:
    """Lo que `vtshow cocina revisar` y `vtshow setup` dicen del token, sin su valor."""
    if token.problema:
        return [("mal", token.problema)]
    if token.origen == "entorno":
        return [("aviso", f"el token viene de la variable {token_env}: es el último recurso (cualquier programa del "
                          "mismo usuario la ve y un instalador que vuelque el entorno la copia, como pasó el 17 dic). "
                          "Pásalo a un archivo con `token_archivo` en cocina-pc.yaml (docs/cocina-pc.md)")]
    assert token.archivo is not None
    return [("bien", f"el token se lee del archivo {token.archivo}"), *revisar_permisos(token.archivo)]
