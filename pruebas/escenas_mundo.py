"""Lo que comparten las pruebas de las escenas web: un personaje de mentiras con sus escenas y su arte generado
(PNG, WAV y videos grabados en el navegador). Nada del arte de verdad entra aquí."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import shutil
import struct
import subprocess
import zlib
from dataclasses import dataclass
from pathlib import Path

import yaml

import modelo_falso
from avatar_mundo import escribir_wav
from vtshow.cli import main
from vtshow.escenas import config as cfg
from vtshow.personajes import cargar

RAIZ = Path(__file__).resolve().parents[1]
CARPETA_ARTE = "arte/pixela/escenas-prueba"


def png(ancho: int, alto: int, color=(200, 40, 40, 255)) -> bytes:
    def bloque(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos))
    fila = b"\x00" + bytes(color) * ancho
    return (b"\x89PNG\r\n\x1a\n" + bloque(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 6, 0, 0, 0))
            + bloque(b"IDAT", zlib.compress(fila * alto)) + bloque(b"IEND", b""))


GRABAR_WEBM = """async ([ancho, alto, ms, color]) => {
  const c = document.createElement("canvas"); c.width = ancho; c.height = alto;
  const g = c.getContext("2d");
  const rec = new MediaRecorder(c.captureStream(30), { mimeType: "video/webm;codecs=vp8" });
  const trozos = [];
  rec.ondataavailable = (e) => trozos.push(e.data);
  const fin = new Promise((r) => (rec.onstop = r));
  rec.start(100);
  const t0 = performance.now();
  while (performance.now() - t0 < ms) {
    g.fillStyle = color; g.fillRect(0, 0, ancho, alto);
    g.fillStyle = "#fff"; g.fillRect((performance.now() / 10) % ancho, 0, 4, alto);
    await new Promise((r) => setTimeout(r, 30));
  }
  rec.stop(); await fin;
  const b = new Uint8Array(await new Blob(trozos).arrayBuffer());
  let s = ""; for (let i = 0; i < b.length; i += 8192) s += String.fromCharCode(...b.subarray(i, i + 8192));
  return btoa(s);
}"""


def fuente_de_mentiras() -> bytes:
    """Una tipografía generada por la prueba misma (ningún binario entra al repo): cada letra es un rectángulo
    ancho y todas miden lo mismo, para que un texto dibujado con ella se distinga de la letra del sistema a
    simple vista y en una captura. La usa la letra del karaoke (`fuente_letra` de escenario.yaml)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    caracteres = [chr(c) for c in range(0x20, 0x7F)] + list("áéíóúÁÉÍÓÚñÑüÜ¡¿")
    nombres = {c: ("space" if c == " " else f"uni{ord(c):04X}") for c in caracteres}

    def rectangulo(ancho: int):
        pen = TTGlyphPen(None)
        if ancho:
            pen.moveTo((60, 0))
            pen.lineTo((60, 700))
            pen.lineTo((ancho, 700))
            pen.lineTo((ancho, 0))
            pen.closePath()
        return pen.glyph()

    glifos = {".notdef": rectangulo(500)}
    metricas = {".notdef": (600, 60)}
    for c in caracteres:
        glifos[nombres[c]] = rectangulo(0 if c == " " else 760)
        metricas[nombres[c]] = (840, 60)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef"] + [nombres[c] for c in caracteres])
    fb.setupCharacterMap({ord(c): nombres[c] for c in caracteres})
    fb.setupGlyf(glifos)
    fb.setupHorizontalMetrics(metricas)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Letra de Mentiras", "styleName": "Regular",
                       "uniqueFontIdentifier": "VtshowLetraDeMentiras", "fullName": "Letra de Mentiras",
                       "psName": "LetraDeMentiras", "version": "1.0"})
    fb.setupOS2()
    fb.setupPost()
    salida = io.BytesIO()
    fb.save(salida)
    return salida.getvalue()


def grabar_webm(pagina, ms: int = 700, color: str = "#2060c0", ancho: int = 64, alto: int = 64) -> bytes:
    """Un video de verdad, grabado por el propio Chromium (no hace falta ffmpeg)."""
    return base64.b64decode(pagina.evaluate(GRABAR_WEBM, [ancho, alto, ms, color]))


@dataclass
class MundoEscenas:
    personajes: Path
    datos: Path

    @property
    def ruta(self) -> Path:
        return self.personajes / "pixela"

    @property
    def paquete(self):
        return cargar(self.ruta)

    @property
    def montaje(self) -> cfg.Montaje:
        return cfg.cargar(self.ruta)

    @property
    def arte(self) -> Path:
        return self.datos / CARPETA_ARTE


# Una página que anota lo que le llega y cuántas veces se cargó.
PAGINA_ESPIA = """<!doctype html><html lang="es"><head><meta charset="utf-8"><title>espía</title></head>
<body style="margin:0;background:transparent"><div id="marca" style="width:40px;height:40px;background:#0f0"></div>
<script>
window.llegados = []; window.nacio = Math.random();
window.addEventListener("message", (e) => { if (e.source === window.parent) window.llegados.push(e.data); });
</script></body></html>
"""

CHAT = {"archivo": "chat.html", "ancho": 400, "alto": 600}


def escenario_de_prueba() -> dict:
    return {
        "lienzo": {"ancho": 1920, "alto": 1080},
        "inicial": "YA COMENZAMOS",
        "transicion": {"archivo": "transicion.webm", "corte_ms": 500},
        "fuente_letra": "fuentes/letra-prueba.ttf",
        "chat": CHAT,
        "musica": {"fondo": {"archivos": ["musica/a.wav", "musica/b.wav"], "volumen": 0.2},
                   "otra": {"archivos": ["musica/c.wav"], "volumen": 0.3}},
        "medios": {"celebracion": {"archivo": "sonidos/aplauso.wav"},
                   "sonidero-fondo.mp3": {"archivo": "musica/cama.wav", "volumen": 0.8},
                   "clip": {"archivo": "videos/clip.webm"}, "largo": {"archivo": "musica/c.wav"}},
        "escenas": [
            {"nombre": "YA COMENZAMOS", "id": "ya-comenzamos", "musica": "fondo", "capas": [
                {"tipo": "imagen", "nombre": "fondo", "archivo": "fondo.png", "caja": [0, 0, 1920, 1080]},
                {"tipo": "pagina", "nombre": "espia", "archivo": "espia.html", "x": 300, "y": 150, "escala": 0.5},
                {"tipo": "chat", "x": 1200, "y": 60},
            ]},
            {"nombre": "EN VIVO", "id": "en-vivo", "musica": "fondo", "capas": [
                {"tipo": "imagen", "nombre": "fondo", "archivo": "fondo.png", "caja": [0, 0, 1920, 1080]},
                {"tipo": "imagen", "nombre": "cuadro", "archivo": "cuadro.png", "x": 900, "y": 300, "escala": [-2, 3]},
                {"tipo": "video", "nombre": "sticker", "archivo": "sticker.webm", "x": 120, "y": 600, "escala": 2, "rot": 10},
                {"tipo": "avatar", "x": 960, "y": 700, "escala": 0.5},
                {"tipo": "chat", "x": 1300, "y": 34, "escala": 0.9},
                {"tipo": "pagina", "nombre": "viva", "archivo": "viva.html", "persistente": True},
            ]},
            {"nombre": "CANTO", "id": "canto", "capas": [
                {"tipo": "imagen", "nombre": "consola", "archivo": "verde.png", "caja": [0, 0, 960, 540],
                 "croma": {"color": "#00ff00"}},
                {"tipo": "avatar", "x": 600, "y": 800, "escala": 0.4},
                {"tipo": "letra", "x": 100, "y": 50, "ancho": 1000, "alto": 170, "tam": 52},
            ]},
            {"nombre": "GRACIAS", "id": "gracias", "musica": "otra", "capas": [
                {"tipo": "pagina", "nombre": "viva", "archivo": "viva.html", "persistente": True},
            ]},
            {"nombre": "SONIDERA", "id": "sonidera", "capas": [
                {"tipo": "imagen", "nombre": "fondo", "archivo": "fondo.png", "caja": [0, 0, 1920, 1080]},
            ]},
        ],
    }


NOMBRES = {"EN_VIVO": "EN VIVO", "CANTO": "CANTO", "ESPERA": "YA COMENZAMOS", "DESPEDIDA": "GRACIAS",
           "SONIDERA": "SONIDERA"}


def mundo_escenas(base: Path, *, webm: bytes = b"", escenario: dict | None = None) -> MundoEscenas:
    """El paquete de Pixela copiado, con las escenas cambiadas por unas de mentiras y su arte en datos/."""
    personajes = base / "personajes"
    shutil.copytree(RAIZ / "personajes", personajes)
    escenas = personajes / "pixela" / "escenas"
    shutil.rmtree(escenas)
    (escenas / "paginas").mkdir(parents=True)
    escenario = escenario or escenario_de_prueba()
    (escenas / "escenario.yaml").write_text(yaml.safe_dump(escenario, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (personajes / "pixela" / "escenas.yaml").write_text(yaml.safe_dump({"escenas": NOMBRES}, allow_unicode=True), encoding="utf-8")
    for pagina in ("espia.html", "viva.html", "chat.html"):
        (escenas / "paginas" / pagina).write_text(PAGINA_ESPIA, encoding="utf-8")
    datos = base / "datos"
    arte = datos / CARPETA_ARTE

    def poner(nombre: str, contenido: bytes) -> None:
        (arte / nombre).parent.mkdir(parents=True, exist_ok=True)
        (arte / nombre).write_bytes(contenido)

    poner("fuentes/letra-prueba.ttf", fuente_de_mentiras())
    poner("fondo.png", png(192, 108, (20, 20, 40, 255)))
    poner("cuadro.png", png(100, 50, (250, 200, 0, 255)))
    poner("verde.png", png(96, 54, (0, 255, 0, 255)))
    poner("sticker.webm", webm)
    poner("transicion.webm", webm)
    poner("videos/clip.webm", webm)
    for nombre, segundos in (("musica/a.wav", 0.8), ("musica/b.wav", 0.8), ("musica/c.wav", 5), ("musica/cama.wav", 0.5),
                             ("sonidos/aplauso.wav", 0.3)):
        escribir_wav(arte / nombre, segundos, [(0, segundos, 0.2)])
    medidas = {"fondo.png": (192, 108), "cuadro.png": (100, 50), "verde.png": (96, 54), "sticker.webm": (64, 64),
               "transicion.webm": (64, 64), "videos/clip.webm": (64, 64)}
    entradas = []
    for ruta in sorted(p for p in arte.rglob("*") if p.is_file()):
        nombre = ruta.relative_to(arte).as_posix()
        ancho, alto = medidas.get(nombre, (None, None))
        entradas.append(cfg.Entrada(archivo=nombre, sha256=cfg.sha256(ruta), bytes=ruta.stat().st_size, ancho=ancho, alto=alto))
    cfg.escribir_manifiesto(escenas / "manifiesto.yaml", cfg.Manifiesto(carpeta=CARPETA_ARTE, archivos=entradas))
    return MundoEscenas(personajes, datos)


def arte_de_mentiras(montaje: cfg.Montaje, carpeta: Path, webm: bytes) -> None:
    """Para las escenas de verdad de un personaje: un archivo de mentiras por cada entrada de su manifiesto."""
    import io
    import wave
    silencio = io.BytesIO()
    with wave.open(silencio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(i / 4))) for i in range(4000)))
    for a in montaje.manifiesto.archivos:
        ruta = carpeta / a.archivo
        ruta.parent.mkdir(parents=True, exist_ok=True)
        sufijo = ruta.suffix.lower()
        if sufijo in (".png", ".webp", ".jpg"):
            ruta.write_bytes(png(a.ancho, a.alto, (60, 60, 90, 255)))
        elif sufijo in (".webm", ".mp4"):
            ruta.write_bytes(webm)
        elif sufijo in (".mp3", ".wav"):
            ruta.write_bytes(silencio.getvalue())
        else:
            ruta.write_bytes(b"")


# ── un personaje completo (escenas + avatar) para el pod ─────────────

def webm_con_ffmpeg(ruta: Path, *, segundos: float = 1.0, color: str = "blue", tam: str = "64x64") -> bytes:
    """Un video VP8 de verdad hecho con FFmpeg (el pod lo trae; así no hace falta un navegador para grabarlo)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={tam}:r=30:d={segundos}",
                    "-c:v", "libvpx", "-b:v", "200k", "-an", str(ruta)], check=True, capture_output=True)
    return ruta.read_bytes()


def escenario_del_pod() -> dict:
    """El de pruebas, pero abriendo en una escena con avatar, imagen, video, música y la página persistente."""
    return {**escenario_de_prueba(), "inicial": "EN VIVO"}


CANCION_SEGUNDOS = 9.0
GUIA_RAFAGAS = [(1.0, 2.0, 0.5), (3.0, 4.5, 0.5), (6.0, 7.0, 0.5)]   # cuándo habla la guía (s)


def poner_cancion_de_mentira(mundo: MundoEscenas) -> dict:
    """Una canción cocinada de mentira, donde la cocina la deja y donde el compose de las escenas la monta:
    `datos/personajes/<slug>/canciones` — fuera de `datos/arte` y sin montar `datos/` entera. La mezcla suena
    todo el rato (sin silencios) y la guía trae sus ráfagas; regresa los SHA-256 que el plan de canto entrega."""
    canciones = mundo.datos / "personajes" / "pixela" / "canciones"
    return {
        "mezcla": escribir_wav(canciones / "mezcla.wav", CANCION_SEGUNDOS, [(0, CANCION_SEGUNDOS, 0.3)], canales=2),
        "guia": escribir_wav(canciones / "guia.wav", CANCION_SEGUNDOS, GUIA_RAFAGAS, canales=1),
    }


def mundo_del_pod(base: Path, *, webm: bytes) -> MundoEscenas:
    """Pixela con sus escenas de mentiras y su avatar de mentiras (40 estados), cada archivo en datos/ y verificado contra
    su manifiesto: lo que `vtshow escenas servir` exige para salir al aire. Nada del arte de verdad entra aquí."""
    mundo = mundo_escenas(base, webm=webm, escenario=escenario_del_pod())
    estados = yaml.safe_load((mundo.ruta / "avatar.yaml").read_text(encoding="utf-8"))["estados"]
    modelo = modelo_falso.archivo(base / "Modelo-falso.pngRemix", modelo_falso.proyecto(estados))
    assert main(["--datos", str(mundo.datos), "--personajes", str(mundo.personajes), "arte", "extraer", str(modelo),
                 "--personaje", "pixela"]) == 0
    return mundo


# ── lo que se tiene que ver y saber cuando el pod transmite ese personaje ───

def pixeles(captura: Path):
    """La captura como una matriz (720, 1280, 3) de uint8, leída con FFmpeg (el proyecto no depende de Pillow)."""
    import numpy as np
    crudo = subprocess.run(["ffmpeg", "-v", "error", "-i", str(captura), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True, check=True).stdout
    return np.frombuffer(crudo, dtype=np.uint8).reshape(720, 1280, 3)


def cuantos(img, condicion) -> int:
    r, g, b = (img[..., i].astype(int) for i in range(3))
    return int(condicion(r, g, b).sum())


# Los colores de la escena EN VIVO de mentiras (aun con la compresión del JPEG): el fondo, el cuadro, el video, el avatar
# y la página persistente.
FONDO = lambda r, g, b: (r < 40) & (g < 40) & (20 < b) & (b < 70)                        # noqa: E731  (20, 20, 40)
CUADRO = lambda r, g, b: (r > 200) & (g > 150) & (b < 90)                                # noqa: E731  (250, 200, 0)
VIDEO = lambda r, g, b: (b > 180) & (r < 60) & (g < 60)                                  # noqa: E731  el sticker azul
AVATAR = lambda r, g, b: (abs(r - g) < 25) & (b > r + 60) & (r > 80)                     # noqa: E731  el modelo de mentiras
PAGINA = lambda r, g, b: (g > 200) & (r < 60) & (b < 60)                                 # noqa: E731  el cuadrito verde de viva.html


# Qué tiene que verse (y qué no) en cada escena de mentiras: (nombre de la capa, su color, pixeles mínimos o máximos).
ESCENAS_VISTAS = {
    "EN VIVO": {"visto": (("el fondo", FONDO, 500_000), ("la imagen", CUADRO, 8_000), ("el video", VIDEO, 3_000),
                          ("el avatar", AVATAR, 3_000), ("la página", PAGINA, 300)),
                "ausente": ()},
    "CANTO": {"visto": (("el avatar", AVATAR, 2_000),),
              "ausente": (("el fondo de EN VIVO", FONDO, 5_000), ("la imagen de EN VIVO", CUADRO, 500), ("el video de EN VIVO", VIDEO, 500))},
}


def problemas_de_la_escena(img, escena: str = "EN VIVO") -> list[str]:
    """Qué capa de la escena no está en la captura, o cuál de otra escena sigue ahí (lista vacía = es esa escena)."""
    esperado = ESCENAS_VISTAS[escena]
    problemas = [f"en {escena} no se ve {que} (solo {cuantos(img, c)} pixeles de su color, mínimo {minimo})"
                 for que, c, minimo in esperado["visto"] if cuantos(img, c) < minimo]
    problemas += [f"en {escena} se ve {que} ({cuantos(img, c)} pixeles de su color, máximo {maximo})"
                  for que, c, maximo in esperado["ausente"] if cuantos(img, c) > maximo]
    return problemas


def problemas_del_estado_de_la_pagina(estado: dict, escena: str = "EN VIVO") -> list[str]:
    """Lo que la página del show dice de sí misma: la escena pedida, sin errores, con el avatar y la música sonando."""
    pagina = estado.get("pagina") or {}
    problemas = []
    if not estado.get("listo"):
        problemas.append("la página no está lista")
    if estado.get("escena") != escena:
        problemas.append(f"muestra «{estado.get('escena')}», no «{escena}»")
    if pagina.get("errores"):
        problemas.append(f"errores de la página: {pagina['errores']}")
    if not pagina.get("avatar_listo"):
        problemas.append("el avatar no cargó dentro de la escena")
    if not (estado.get("fondo") or {}).get("sonando"):
        problemas.append("la música de fondo no suena")
    return problemas
