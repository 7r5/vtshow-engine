"""Memoria de streams y de fans: lo que el personaje recuerda, sin inventar.

«Consulta a la Biblia, no inventes»: antes de afirmar algo de un stream pasado o
de un fan, el Cerebro recibe solo los fragmentos que coinciden con lo que le
preguntan (no el archivo entero). Es búsqueda de texto completo (SQLite FTS5,
sin vectores: el corpus es chico y así cada recuerdo es explicable y probable),
dentro de la base del personaje.

La fuente (`MEMORIA-STREAMS.md`) vive FUERA del repo, porque trae gente y cosas
del creador. El importador la deja lista antes de guardar nada:

1. Solo entra lo narrado de cada stream (`### 2026-11-25 · Stream…`); el canon ya
   vive en la Biblia y la bitácora técnica es «cómo funciona por dentro».
2. Los términos protegidos (los nombres reales de `datos/secretos/<slug>.yaml`)
   se reemplazan por «el manager», y los links y correos se quitan.
3. Un fragmento que habla de DMs, de claves o que el filtro de salida
   bloquearía igual se descarta entero (y se cuenta, sin guardarlo).

Se consulta de dos maneras: cuando un mensaje «huele a recuerdo» («¿te acuerdas
de ayer?») y cuando el nombre de quien escribe aparece en la memoria (lo que ya
pasó con esa persona). Lo que le llega al LLM es corto: `k` fragmentos, con tope
de caracteres.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..db import a_json
from ..personajes.biblia import normalizar
from . import chat

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

_FECHA = re.compile(r"^(\d{4}-\d{2}-\d{2})\b[\s·—–:-]*")
_ENCABEZADO = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_VIÑETA = re.compile(r"^\s*(?:[-*•]|\d+\.)\s+")
_CORREO = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_TOKEN = re.compile(r"[a-z0-9ñ]{4,}")
SUSTITUTO = "el manager"

# Palabras que no sirven para buscar (ya sin acentos).
_VACIAS = frozenset("""
para pero como esta este esto estos estas esos esas eso porque cuando donde quien quienes
cual cuales pues hola gracias tambien ademas aunque entonces siempre nunca todo todos todas
nada algo alguien mucho mucha muchos muchas poco poca tengo tiene tienen tenia hacer hace
hizo hice hiciste ayer antes despues ahora aqui alla bien mejor peor tengo puedo puede
puedes quiero quieres quiere vamos vamo estoy estas estan estaba estuvo fue fueron sido
ser son soy eres somos hay habia habian desde hasta entre sobre tras ante bajo con sin por
del las los una unos unas que mas muy ese esa aquel aquella acuerdas acuerdo recuerdas
recuerdo stream streams pasado pasada anterior ultima ultimo vez otro otra dijiste dijo
""".split())


@dataclass
class Seccion:
    tipo: str            # «stream», «bitacora» o «canon» (esta última nunca se importa)
    fecha: str | None
    titulo: str
    texto: str


# ── leer el archivo ───────────────────────────────────────────────

def secciones(markdown: str) -> list[Seccion]:
    """Corta el archivo por encabezados. Un `###` con fecha bajo un `##` es un stream; un `##` con fecha,
    una nota de bitácora; cualquier otro `##` (canon, índices) no se importa."""
    salida: list[Seccion] = []
    actual: dict | None = None
    nivel2 = None
    en_codigo = False

    def cerrar():
        nonlocal actual
        if actual and "\n".join(actual["lineas"]).strip():
            salida.append(Seccion(actual["tipo"], actual["fecha"], actual["titulo"], "\n".join(actual["lineas"])))
        actual = None

    for linea in markdown.splitlines():
        if linea.lstrip().startswith("```"):
            en_codigo = not en_codigo
        m = None if en_codigo else _ENCABEZADO.match(linea)
        if m and len(m.group(1)) in (2, 3):
            nivel, titulo = len(m.group(1)), m.group(2)
            fecha = _FECHA.match(titulo)
            if nivel == 2:
                cerrar()
                nivel2 = titulo
                tipo = "bitacora" if fecha else "canon"
                actual = {"tipo": tipo, "fecha": fecha.group(1) if fecha else None,
                          "titulo": titulo[fecha.end():].strip() if fecha else titulo, "lineas": []}
            else:
                cerrar()
                tipo = "stream" if fecha and nivel2 else "canon"
                actual = {"tipo": tipo, "fecha": fecha.group(1) if fecha else None,
                          "titulo": titulo[fecha.end():].strip() if fecha else titulo, "lineas": []}
            continue
        if actual is not None:
            actual["lineas"].append(linea)
    cerrar()
    return salida


def _bloques(texto: str) -> list[str]:
    """Párrafos y viñetas (de cualquier nivel), con las líneas partidas por el ancho de pantalla ya unidas."""
    bloques, actual = [], []
    for linea in texto.splitlines():
        if not linea.strip():
            if actual:
                bloques.append(" ".join(actual))
                actual = []
            continue
        if _VIÑETA.match(linea) and actual:       # cada viñeta es su propio bloque: así se descarta solo lo que toca
            bloques.append(" ".join(actual))
            actual = []
        actual.append(linea.strip())
    if actual:
        bloques.append(" ".join(actual))
    return [re.sub(r"\s+", " ", re.sub(r"\*\*|__|`", "", b)).strip() for b in bloques if b.strip()]


def _partir(bloque: str, largo: int) -> list[str]:
    if len(bloque) <= largo:
        return [bloque]
    piezas, actual = [], ""
    for frase in re.split(r"(?<=[.!?;:])\s+", bloque):
        while len(frase) > largo:                  # una frase sin puntos: se corta en una palabra
            corte = frase.rfind(" ", 0, largo)
            corte = corte if corte > largo // 2 else largo
            if actual:
                piezas.append(actual)
                actual = ""
            piezas.append(frase[:corte].strip())
            frase = frase[corte:].strip()
        if actual and len(actual) + 1 + len(frase) > largo:
            piezas.append(actual)
            actual = frase
        else:
            actual = f"{actual} {frase}".strip()
    if actual:
        piezas.append(actual)
    return piezas


def empacar(bloques: list[str], largo: int) -> list[str]:
    """Junta bloques cortos en trozos de a lo más `largo` caracteres (y parte los que no caben solos)."""
    trozos, actual = [], ""
    for bloque in bloques:
        for pieza in _partir(bloque, largo):
            if actual and len(actual) + 1 + len(pieza) > largo:
                trozos.append(actual)
                actual = pieza
            else:
                actual = f"{actual} {pieza}".strip()
    if actual:
        trozos.append(actual)
    return trozos


def fragmentos_de(seccion: Seccion, largo: int) -> list[str]:
    """La sección en trozos de a lo más `largo` caracteres."""
    return empacar(_bloques(seccion.texto), largo)


# ── limpiar ───────────────────────────────────────────────────────

def _patron_termino(termino: str) -> re.Pattern:
    """El término sin importar mayúsculas ni acentos (se aplica sobre el texto en NFD)."""
    base = [c for c in unicodedata.normalize("NFD", termino.strip()) if not unicodedata.combining(c)]
    partes = [r"\s+" if c.isspace() else re.escape(c) + r"[\u0300-\u036f]*" for c in base]
    return re.compile(r"(?<!\w)" + "".join(partes) + r"(?!\w)", re.IGNORECASE)


def redactar_protegidos(texto: str, terminos: list[str]) -> tuple[str, int]:
    """Cambia cada término protegido por «el manager». Regresa el texto y cuántos cambió."""
    cambios = 0
    nfd = unicodedata.normalize("NFD", texto)
    for t in terminos:
        if t and t.strip():
            nfd, n = _patron_termino(t).subn(SUSTITUTO, nfd)
            cambios += n
    return unicodedata.normalize("NFC", nfd), cambios


def limpiar(texto: str, protegidos: list[str]) -> tuple[str, int]:
    texto = chat.URL.sub("", _CORREO.sub("", texto))
    texto, n = redactar_protegidos(texto, protegidos)
    return re.sub(r"\s+", " ", texto).strip(" ,;:-"), n


# ── importar ──────────────────────────────────────────────────────

def importar(p: "NucleoPersonaje", markdown: str, *, fuente: str, guardar: bool = True) -> dict:
    """Importa el archivo a la base del personaje. Idempotente: el mismo archivo no cambia nada.
    Con `guardar=False` solo cuenta (para revisar antes). El resumen nunca trae texto de la memoria."""
    cfg = p.paquete.cerebro.memoria
    protegidos = p.filtro.terminos_protegidos
    excluir = [re.compile(r, re.IGNORECASE) for r in cfg.excluir]
    resumen: dict = {"fuente": fuente, "secciones": {}, "bloques_leidos": 0, "guardados": 0, "ya_estaban": 0,
                     "borrados": 0, "con_termino_protegido_cambiado": 0, "descartados": {}}

    def descartar(motivo: str) -> None:
        resumen["descartados"][motivo] = resumen["descartados"].get(motivo, 0) + 1

    nuevos: list[tuple[str, str | None, str, int, str, str]] = []
    for sec in secciones(markdown):
        resumen["secciones"][sec.tipo] = resumen["secciones"].get(sec.tipo, 0) + 1
        if sec.tipo not in cfg.tipos:
            continue
        titulo, _ = limpiar(sec.titulo, protegidos)
        if not p.filtro.permite(titulo):
            titulo = "stream"
        # Se revisa bloque por bloque: lo que toca (una viñeta con un DM) se va solo; el resto de la sección se queda.
        bloques = []
        for bloque in _bloques(sec.texto):
            resumen["bloques_leidos"] += 1
            if any(rx.search(bloque) for rx in excluir):
                descartar("excluido")
                continue
            limpio, cambios = limpiar(bloque, protegidos)
            veredicto = p.filtro.revisar(limpio)
            if not limpio:
                continue
            if not veredicto.permitido:
                descartar(f"filtro:{veredicto.motivo}")
                continue
            resumen["con_termino_protegido_cambiado"] += 1 if cambios else 0
            bloques.append(limpio)
        for n, trozo in enumerate(empacar(bloques, cfg.largo_fragmento), start=1):
            if not p.filtro.permite(f"{titulo}. {trozo}"):      # lo último: el trozo ya armado, completo
                descartar("filtro:trozo")
                continue
            huella = hashlib.sha256(f"{titulo}\n{trozo}".encode("utf-8")).hexdigest()
            nuevos.append((sec.tipo, sec.fecha, titulo or "stream", n, trozo, huella))
    if not guardar:
        resumen["guardados"] = len({h for *_, h in nuevos})
        return resumen
    ahora = p.reloj.ahora()
    huellas = {h for *_, h in nuevos}
    with p.db.tx():
        previas = {f["huella"]: f["id"] for f in p.db.todos(
            "SELECT id, huella FROM memoria_fragmentos WHERE fuente = ?", (fuente,))}
        for huella, fid in previas.items():
            if huella not in huellas:
                p.db.ejecutar("DELETE FROM memoria_fragmentos WHERE id = ?", (fid,))
                resumen["borrados"] += 1
        for tipo, fecha, titulo, parte, texto, huella in nuevos:
            cur = p.db.ejecutar(
                "INSERT INTO memoria_fragmentos (fuente, tipo, fecha, titulo, parte, texto, huella, importado_en) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (huella) DO NOTHING",
                (fuente, tipo, fecha, titulo, parte, texto, huella, ahora))
            resumen["guardados" if cur.rowcount else "ya_estaban"] += 1
        p.db.ejecutar("INSERT INTO memoria_importaciones (fuente, sha256, importado_en, resumen) VALUES (?, ?, ?, ?)",
                      (fuente, hashlib.sha256(markdown.encode("utf-8")).hexdigest(), ahora, a_json(resumen)))
    return resumen


def total(p: "NucleoPersonaje") -> int:
    return p.db.valor("SELECT COUNT(*) FROM memoria_fragmentos")


# ── consultar ─────────────────────────────────────────────────────

def _palabras(texto: str) -> list[str]:
    vistas: dict[str, None] = {}
    for w in _TOKEN.findall(normalizar(texto)):
        if w not in _VACIAS:
            vistas.setdefault(w)
    return list(vistas)


def _consulta_fts(palabras: list[str]) -> str:
    return " OR ".join('"' + w.replace('"', '""') + '"' for w in palabras)


def _buscar(p: "NucleoPersonaje", consulta: str, limite: int) -> list[dict]:
    if not consulta:
        return []
    filas = p.db.todos(
        "SELECT f.id, f.fecha, f.titulo, f.texto FROM memoria_fts JOIN memoria_fragmentos f ON f.id = memoria_fts.rowid "
        "WHERE memoria_fts MATCH ? ORDER BY bm25(memoria_fts), f.fecha DESC, f.id LIMIT ?", (consulta, limite))
    return [dict(f) for f in filas]


def _huele_a_recuerdo(p: "NucleoPersonaje", texto: str) -> bool:
    normal = normalizar(texto)
    return any(re.search(d, normal) for d in p.paquete.cerebro.memoria.disparadores)


def recuerdos_para(p: "NucleoPersonaje", mensajes: list[dict]) -> list[dict]:
    """Los fragmentos que le tocan al Cerebro en este turno: por lo que preguntan y por quién escribe.
    Solo mira mensajes públicos que el Núcleo ya eligió mostrar."""
    cfg = p.paquete.cerebro.memoria
    if not cfg.activa or cfg.k == 0 or total(p) == 0:
        return []
    candidatos: dict[int, dict] = {}          # id del fragmento → recuerdo
    for m in mensajes:
        if m.get("es_emote") or m.get("ambiente") == "serio":
            continue
        texto = m.get("texto") or ""
        if _huele_a_recuerdo(p, texto):
            palabras = _palabras(texto)[:8]
            for f in _buscar(p, _consulta_fts(palabras), cfg.k * 3):
                en_fragmento = set(_palabras(f["texto"] + " " + f["titulo"]))
                if len(en_fragmento & set(palabras)) < min(cfg.coincidencias_minimas, max(len(palabras), 1)):
                    continue
                r = candidatos.setdefault(f["id"], {**f, "motivo": "recuerdo", "para": []})
                r["para"].append(m["id"])
        nombre = (m.get("nombre") or "").strip()
        if cfg.por_persona and len(nombre) >= cfg.nombre_minimo:
            nombre_normal = re.compile(r"(?<!\w)" + re.escape(normalizar(nombre)) + r"(?!\w)")
            for f in _buscar(p, '"' + nombre.replace('"', '""') + '"', cfg.k):
                if nombre_normal.search(normalizar(f["texto"] + " " + f["titulo"])):
                    r = candidatos.setdefault(f["id"], {**f, "motivo": "persona", "para": []})
                    r["para"].append(m["id"])
    salida, usado = [], 0
    ordenados = sorted(candidatos.values(), key=lambda r: (r["motivo"] != "recuerdo", -len(r["para"])))
    for r in ordenados:
        texto = r["texto"][:cfg.largo_fragmento]
        if len(salida) >= cfg.k or usado + len(texto) > cfg.largo_total:
            continue
        usado += len(texto)
        salida.append({"para": sorted(set(r["para"])), "motivo": r["motivo"], "fecha": r["fecha"],
                       "titulo": r["titulo"], "texto": texto})
    return salida
