"""Los formatos de secretos que ninguna prueba ni documento del repo público puede traer (#129).

Cada patrón lleva una muestra que debe encontrarse y otra que no. Las muestras se arman con concatenaciones
para que este archivo no se encuentre a sí mismo. Un marcador falso es lo que las pruebas del repo ponen en
lugar de una clave: lleva «prueba», «falso», «ejemplo» o es un solo carácter repetido.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path


@dataclass(frozen=True)
class Patron:
    nombre: str
    regex: re.Pattern
    positivo: str      # una muestra que el patrón debe encontrar
    negativo: str      # una muestra parecida que no debe encontrar


def _p(nombre: str, regex: str, positivo: str, negativo: str) -> Patron:
    return Patron(nombre, re.compile(regex), positivo, negativo)


_ALFA = "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7"        # 27 caracteres variados, para armar muestras

PATRONES: tuple[Patron, ...] = (
    _p("OpenAI", r"sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}",
       "sk-" + "proj-" + _ALFA, "sk-corto"),
    _p("Meta (Muse Ember)", r"LLM_\d+_[A-Za-z0-9_-]{10,}",
       "LLM_" + "1234_" + _ALFA, "LLM_solo_letras"),
    _p("ElevenLabs", r"(?<![A-Za-z0-9_])sk_[0-9a-f]{32,}",
       "sk" + "_" + "0123456789abcdef" * 3, "sk_" + "0123"),
    _p("Google (API key)", r"AIza[0-9A-Za-z_-]{35}",
       "AI" + "za" + _ALFA + "ABCDEFGH", "AIza" + "corta"),
    _p("Google (token OAuth)", r"ya29\.[0-9A-Za-z_-]{20,}|(?<![A-Za-z0-9/])1//[0-9A-Za-z_-]{30,}",
       "ya" + "29." + _ALFA, "ya29.corto"),
    _p("Twitch (clave de transmisión)", r"live_\d{6,}_[A-Za-z0-9]{20,}",
       "live" + "_" + "123456789" + "_" + _ALFA, "live_123_abc"),
    _p("Twitch (OAuth del chat)", r"oauth:[a-z0-9]{30}\b",
       "oauth" + ":" + "abcdefghij0123456789abcdefghij", "oauth:corto"),
    _p("YouTube (clave de transmisión)",
       r"(?<![A-Za-z0-9-])[a-z0-9]{4}(?:-[a-z0-9]{4}){4}(?![A-Za-z0-9-])",
       "ab12" + "-cd34" + "-ef56" + "-gh78" + "-ij90", "ab12-cd34-ef56-gh78"),
    _p("GitHub", r"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}",
       "gh" + "p_" + _ALFA + "ABCDEFG", "ghp_corto"),
    _p("Token de la API de vtshow", r"vts_[A-Za-z0-9_-]{40,}",
       "vts" + "_" + _ALFA + "ABCDEFGHIJKLMNOP", "vts_corto"),
    _p("Token del túnel de Cloudflare", r"eyJhIjoi[A-Za-z0-9+/=_-]{40,}",
       "eyJh" + "Ijoi" + _ALFA + _ALFA, "eyJhIjoi"),
    _p("Llave privada", r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----",
       "-----" + "BEGIN RSA PRIVATE KEY" + "-----", "-----BEGIN PUBLIC KEY-----"),
)

# Archivos que guardan secretos: ninguno puede estar rastreado por git (fuera de datos/, que ya está ignorado).
ARCHIVOS_DE_SECRETOS = (
    "*/secretos/*", "secretos/*",
    "openai*.yaml", "meta*.yaml", "twitch*.yaml", "youtube*.yaml", "elevenlabs*.yaml", "tokens*.yaml", "kuma*.yaml",
    "*clave*.txt", "*.key", "*.apikey", ".env", "*/.env",
)


def es_marcador_falso(hallazgo: str) -> bool:
    """Lo que las pruebas y los ejemplos ponen en lugar de una clave de verdad."""
    bajo = hallazgo.lower()
    if any(m in bajo for m in ("prueba", "falso", "falsa", "ejemplo", "xxxx")):
        return True
    cuerpo = re.sub(r"^(?:sk-(?:proj-|svcacct-|admin-)?|sk_|LLM_\d+_|AIza|ya29\.|vts_|gh[pousr]_|github_pat_|live_\d+_|oauth:)",
                    "", hallazgo)
    letras = set(re.sub(r"[-_.]", "", cuerpo))
    return len(letras) <= 2          # «aaaaaaaa…» o «a1a1a1…»: relleno, no una clave


def buscar(texto: str) -> list[tuple[str, str]]:
    """(nombre del formato, lo que se encontró) de cada coincidencia que no es un marcador falso."""
    hallazgos = []
    for patron in PATRONES:
        for m in patron.regex.finditer(texto):
            if not es_marcador_falso(m.group(0)):
                hallazgos.append((patron.nombre, m.group(0)))
    return hallazgos


def es_archivo_de_secretos(ruta: str) -> bool:
    ruta = ruta.replace("\\", "/")
    nombre = ruta.rsplit("/", 1)[-1]
    return any(fnmatch(ruta, p) or fnmatch(nombre, p) for p in ARCHIVOS_DE_SECRETOS)


BINARIOS = {".png", ".pngRemix", ".mp3", ".wav", ".db", ".jpg", ".ico", ".woff", ".woff2", ".ttf"}


def archivos_rastreados(raiz: Path) -> list[str]:
    """Lo que git rastrea; en una copia sin .git (la de las mutaciones), todos los archivos."""
    salida = subprocess.run(["git", "ls-files"], cwd=raiz, capture_output=True, text=True).stdout.split("\n")
    rastreados = [n for n in salida if n]
    if rastreados:
        return rastreados
    return [str(a.relative_to(raiz)).replace("\\", "/") for a in raiz.rglob("*") if a.is_file()
            and not {".git", "__pycache__", ".pytest_cache"} & set(a.parts)]


def escanear(raiz: Path, archivos: list[str]) -> list[str]:
    """Una línea por problema: un secreto en un texto, o un archivo de secretos que no debería estar ahí."""
    problemas = []
    for nombre in archivos:
        if es_archivo_de_secretos(nombre) or nombre.startswith("datos/"):
            problemas.append(f"{nombre}: es un archivo de secretos y no puede estar en el repositorio")
        ruta = raiz / nombre
        if ruta.suffix in BINARIOS or not ruta.is_file():
            continue
        for formato, _hallazgo in buscar(ruta.read_text(encoding="utf-8", errors="ignore")):
            problemas.append(f"{nombre}: parece una clave de {formato}")    # nunca se imprime lo encontrado
    return problemas
