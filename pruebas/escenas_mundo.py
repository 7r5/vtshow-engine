"""Lo que comparten las pruebas de las escenas web: un personaje de mentiras con sus escenas y su arte generado
(PNG, WAV y videos grabados en el navegador). Nada del arte de verdad entra aquí."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import shutil
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import yaml

from avatar_mundo import escribir_wav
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
