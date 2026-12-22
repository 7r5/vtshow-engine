"""Servidor de las escenas: una página por escena y la del show, que cambia cuando se lo piden.

    GET  /                       el show: empieza en la escena pedida y obedece las órdenes
    GET  /escena/<id>            una escena fija, para verla (no obedece órdenes ni reporta)
    GET  /web/<archivo>          escenario.js, motor.js, estilo.css
    GET  /escenario.json         las escenas, con la URL de cada archivo y sus medidas
    GET  /paginas/<ruta>         las páginas del personaje (y los archivos que ellas piden: fuentes, imágenes)
    GET  /arte/<ruta>            los binarios del manifiesto, y nada más, desde datos/
    POST /v1/ordenes             el Conductor le pide algo a la escena (cambiar, música, efecto, chat, evento…)
    GET  /v1/ordenes?desde=N     long-poll de la página (≤ 25 s); sin `desde` solo dice en qué número va
    POST /v1/estado              la página reporta lo que de verdad se ve y suena
    GET  /v1/estado              lo último que reportó, y hace cuánto

Igual que el del avatar: va en la misma máquina que el navegador (127.0.0.1) y no tiene tokens.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..avatar.servidor import MAX_ESPERA_S, MAX_ESTADO_BYTES, Canal, _dentro
from ..reloj import Reloj, RelojReal
from . import config as cfg

WEB = Path(__file__).parent / "web"
ARCHIVOS_WEB = {"escenario.html": "text/html; charset=utf-8", "escenario.js": "text/javascript; charset=utf-8",
                "motor.js": "text/javascript; charset=utf-8", "estilo.css": "text/css; charset=utf-8"}
TIPOS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp",
         ".gif": "image/gif", ".svg": "image/svg+xml", ".webm": "video/webm", ".mp4": "video/mp4",
         ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".woff2": "font/woff2",
         ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf"}

FAMILIA_LETRA = "vtshow-letra"      # el nombre con el que la página registra la tipografía del personaje


class Orden(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tipo: Literal["escena", "medio", "detener_medio", "efecto", "musica", "volumen", "detener_musica", "evento", "chat"]
    nombre: str | None = Field(None, max_length=100)              # escena, efecto
    clave: str | None = Field(None, min_length=1, max_length=100)    # medio, efecto, musica
    archivo: str | None = Field(None, max_length=300)             # medio, musica: un nombre de `medios`
    nivel: float | None = Field(None, ge=0, le=1)                 # musica, volumen
    ms: int | None = Field(None, ge=0, le=600_000)                # volumen
    datos: dict | None = None                                     # evento, chat

    @model_validator(mode="after")
    def _completa(self):
        pide = {"escena": ["nombre"], "medio": ["clave", "archivo"], "efecto": ["clave", "nombre"],
                "musica": ["clave", "archivo", "nivel"], "volumen": ["nivel", "ms"], "evento": ["datos"],
                "chat": ["datos"]}.get(self.tipo, [])
        faltan = [c for c in pide if getattr(self, c) is None]
        if faltan:
            raise ValueError(f"«{self.tipo}» necesita {', '.join(faltan)}")
        return self


def publico(m: cfg.Montaje, *, avatar_url: str | None, zona: str | None) -> dict:
    """El escenario como lo lee la página: con la URL y las medidas de cada archivo."""
    e = m.escenario
    entradas = m.manifiesto.por_nombre()

    def arte(archivo: str) -> dict:
        a = entradas[archivo]
        return {"url": f"/arte/{archivo}", "ancho": a.ancho, "alto": a.alto}

    escenas = []
    for escena in e.escenas:
        capas = []
        for c in escena.capas:
            d = c.model_dump(exclude_none=True)
            if c.tipo in ("imagen", "video"):
                d.update(arte(c.archivo))
                d["escala"] = list(c.escalas)
            elif c.tipo == "pagina":
                d["url"] = f"/paginas/{c.archivo}"
                d["escala"] = list(c.escalas)
            elif c.tipo in ("chat", "letra"):
                d["escala"] = list(c.escalas)
            capas.append(d)
        escenas.append({"nombre": escena.nombre, "id": escena.id, "musica": escena.musica, "capas": capas})
    escalas = [c.escala for x in e.escenas for c in x.capas if c.tipo == "avatar"]
    return {
        "lienzo": e.lienzo.model_dump(),
        "inicial": e.inicial,
        "transicion": None if e.transicion is None else {**arte(e.transicion.archivo), "corte_ms": e.transicion.corte_ms,
                                                         "volumen": e.transicion.volumen},
        "fuente_letra": None if e.fuente_letra is None else {"archivo": e.fuente_letra, "url": f"/arte/{e.fuente_letra}",
                                                             "familia": FAMILIA_LETRA},
        "chat": {"url": f"/paginas/{e.chat.archivo}", "ancho": e.chat.ancho, "alto": e.chat.alto},
        "musica": {n: {"volumen": x.volumen, "azar": x.azar, "pistas": [f"/arte/{a}" for a in x.archivos]}
                   for n, x in e.musica.items()},
        "medios": {n: {"url": f"/arte/{x.archivo}", "volumen": x.volumen} for n, x in e.medios.items()},
        "escenas": escenas,
        "avatar": None if not avatar_url else {"url": avatar_url.rstrip("/") + "/", "escala_maxima": max(escalas, default=1.0)},
        "zona_horaria": zona,
    }


def crear_app(montaje: cfg.Montaje, *, arte: Path, avatar_url: str | None = None, zona: str | None = None,
              reloj: Reloj | None = None, web: Path | None = None) -> FastAPI:
    """`arte`: la carpeta de datos/ del manifiesto. `web`: la carpeta de la página (las pruebas de mutación pasan una
    copia rota a propósito)."""
    reloj = reloj or RelojReal()
    web_dir = Path(web) if web else WEB
    arte = Path(arte)
    escenario = publico(montaje, avatar_url=avatar_url, zona=zona)
    en_manifiesto = set(montaje.manifiesto.por_nombre())
    nombres = {e["nombre"] for e in escenario["escenas"]}
    ids = {e["id"] for e in escenario["escenas"]}
    medios = set(escenario["medios"])
    canal = Canal(reloj)
    pedida = {"escena": escenario["inicial"]}       # al recargar la página, vuelve a la última escena pedida

    app = FastAPI(title="vtshow · escenas", docs_url=None, redoc_url=None)
    app.state.canal = canal

    @app.middleware("http")
    async def sin_cache(request: Request, call_next):
        r = await call_next(request)
        # `no-cache` (se revalida siempre, nunca se sirve una copia vieja) y NO `no-store`: con `no-store` el Chromium del
        # pod deja abierta una región de memoria compartida de 2 MiB por CADA petición de la página (~500 por minuto con
        # los dos reportes de 250 ms: medido el 22 dic, issue #116). `no-cache` da lo mismo para el arte y no la deja.
        r.headers["Cache-Control"] = "no-cache"
        r.headers["X-Content-Type-Options"] = "nosniff"
        return r

    def _de_arte(nombre: str) -> FileResponse:
        ruta = _dentro(arte, nombre) if nombre in en_manifiesto else None
        if ruta is None:
            raise HTTPException(404)
        return FileResponse(ruta, media_type=TIPOS.get(ruta.suffix.lower()))

    def _pagina() -> FileResponse:
        return FileResponse(web_dir / "escenario.html", media_type=ARCHIVOS_WEB["escenario.html"])

    @app.get("/")
    async def show():
        return _pagina()

    @app.get("/escena/{id}")
    async def una(id: str):
        if id not in ids:
            raise HTTPException(404)
        return _pagina()

    @app.get("/favicon.ico", include_in_schema=False)
    async def sin_icono():
        return Response(status_code=204)

    @app.get("/web/{archivo}")
    async def web_(archivo: str):
        if archivo not in ARCHIVOS_WEB or archivo == "escenario.html":
            raise HTTPException(404)
        return FileResponse(web_dir / archivo, media_type=ARCHIVOS_WEB[archivo])

    @app.get("/escenario.json")
    async def json_():
        return {**escenario, "escena_pedida": pedida["escena"]}

    @app.get("/paginas/{ruta:path}")
    async def paginas(ruta: str):
        propia = _dentro(montaje.paginas, ruta)
        if propia is not None and propia.suffix.lower() in TIPOS:
            return FileResponse(propia, media_type=TIPOS[propia.suffix.lower()])
        return _de_arte(ruta)

    @app.get("/arte/{ruta:path}")
    async def binario(ruta: str):
        return _de_arte(ruta)

    @app.get("/v1/salud")
    async def salud():
        f = canal.foto()
        viva = f["edad_ms"] is not None and f["edad_ms"] <= 3000
        return {"ok": True, "pagina_viva": viva, "pagina_lista": bool(viva and f["estado"] and f["estado"].get("listo")),
                "edad_ms": f["edad_ms"]}

    @app.post("/v1/ordenes")
    async def poner_orden(orden: Orden):
        if orden.tipo == "escena":
            if orden.nombre not in nombres:
                raise HTTPException(409, {"codigo": "escena_desconocida", "detalle": f"«{orden.nombre}» no es una escena"})
            pedida["escena"] = orden.nombre
        if orden.tipo in ("medio", "musica") and orden.archivo not in medios:
            raise HTTPException(409, {"codigo": "medio_desconocido",
                                      "detalle": f"«{orden.archivo}» no está en `medios` de escenario.yaml"})
        if orden.tipo == "efecto" and orden.nombre not in medios:
            raise HTTPException(409, {"codigo": "medio_desconocido", "detalle": f"el efecto «{orden.nombre}» no está en `medios`"})
        return {"seq": canal.poner(orden.model_dump(exclude_none=True))}

    @app.get("/v1/ordenes")
    async def leer_ordenes(desde: int | None = None, espera: float = 0):
        if desde is None:
            return {"seq": canal.seq, "ordenes": []}
        ordenes = await canal.esperar(desde, min(max(espera, 0), MAX_ESPERA_S))
        return {"seq": canal.seq, "ordenes": ordenes}

    @app.post("/v1/estado")
    async def reportar_estado(request: Request):
        cuerpo = await request.body()
        if len(cuerpo) > MAX_ESTADO_BYTES:
            raise HTTPException(413)
        try:
            estado = json.loads(cuerpo)
        except ValueError:
            raise HTTPException(400, "no es JSON")
        if not isinstance(estado, dict):
            raise HTTPException(400, "el estado es un objeto")
        canal.reportar(estado)
        return {"ok": True}

    @app.get("/v1/estado")
    async def ver_estado():
        return JSONResponse(canal.foto())

    return app


def desde_paquete(paquete, datos: Path, *, avatar_url: str | None = None, reloj: Reloj | None = None,
                  web: Path | None = None) -> FastAPI:
    """Las escenas de un personaje, con su arte verificado. Si falta algo no se levantan (`EscenasIncompletas`):
    una escena a medias no sale al aire."""
    montaje = cfg.cargar(paquete.ruta)
    problemas = cfg.validar(paquete.ruta, paquete.escenas) or cfg.revisar_arte(montaje, datos)
    if problemas:
        raise cfg.EscenasIncompletas(problemas)
    return crear_app(montaje, arte=montaje.carpeta_arte(datos), avatar_url=avatar_url,
                     zona=paquete.personaje.zona_horaria, reloj=reloj, web=web)
