"""Servidor del avatar: la página, el arte, el audio y el canal de órdenes y estado.

    GET  /                       la página (transparente, para componer encima de la escena)
    GET  /web/<archivo>          motor.js, avatar.js, estilo.css
    GET  /config.json            el avatar.yaml que necesita la página
    GET  /arte/avatar_capas.json y /arte/capas/<capa>.png    el modelo extraído
    GET  /audio/<ref>            las canciones (la ruta de la fila, relativa a la carpeta de audio)
    POST /v1/ordenes             el Conductor/la Escena le pide algo al avatar (expresión, cantar, detener…)
    GET  /v1/ordenes?desde=N     long-poll de la página (≤ 25 s); sin `desde` solo dice en qué número va
    POST /v1/estado              la página reporta lo que de verdad se ve y suena (cada ~250 ms)
    GET  /v1/estado              lo último que reportó, y hace cuánto

Va en la misma máquina que el navegador (127.0.0.1 por defecto): no tiene tokens porque no se publica.
El estado es lo que la página dice que está pasando: lo que lleva más de `vida_estado_ms` sin reportarse
se considera que no se sabe (una página caída no se hace pasar por una que sigue cantando).
"""
from __future__ import annotations

import asyncio
import json
from collections import deque
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..personajes.paquete import Paquete, _yaml
from ..reloj import Reloj, RelojReal
from . import config as cfg

MAX_ESPERA_S = 25
MAX_ESTADO_BYTES = 64 * 1024
ORDENES_GUARDADAS = 200
ARCHIVOS_WEB = {"index.html": "text/html; charset=utf-8", "motor.js": "text/javascript; charset=utf-8",
                "avatar.js": "text/javascript; charset=utf-8", "estilo.css": "text/css; charset=utf-8"}
AUDIO = {".mp3", ".wav", ".ogg", ".flac", ".m4a"}
WEB = Path(__file__).parent / "web"


class Orden(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tipo: Literal["expresion", "precargar", "cantar", "detener", "cerrar_canto", "hablar", "callar"]
    nombre: str | None = Field(None, max_length=100)            # expresion
    clave: str | None = Field(None, min_length=1, max_length=100)    # cantar, precargar, hablar
    plan: dict | None = None                                    # cantar, precargar
    expresion_final: str | None = Field(None, max_length=100)   # cerrar_canto
    ref: str | None = Field(None, max_length=300)               # hablar
    sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")  # hablar

    @model_validator(mode="after")
    def _completa(self):
        pide = {"expresion": ["nombre"], "precargar": ["clave", "plan"], "cantar": ["clave", "plan"],
                "hablar": ["clave", "ref", "sha256"]}.get(self.tipo, [])
        faltan = [c for c in pide if getattr(self, c) is None]
        if faltan:
            raise ValueError(f"«{self.tipo}» necesita {', '.join(faltan)}")
        return self


class Canal:
    """Las órdenes que esperan a la página y lo último que ella reportó. Vive en el hilo del servidor."""

    def __init__(self, reloj: Reloj):
        self.reloj = reloj
        self.seq = 0
        self.ordenes: deque[dict] = deque(maxlen=ORDENES_GUARDADAS)
        self.estado: dict | None = None
        self.estado_en: int | None = None
        self._evento: asyncio.Event | None = None

    def poner(self, orden: dict) -> int:
        self.seq += 1
        self.ordenes.append({**orden, "seq": self.seq})
        if self._evento is not None:
            self._evento.set()
            self._evento = None
        return self.seq

    async def esperar(self, desde: int, espera_s: float) -> list[dict]:
        def nuevas():
            return [o for o in self.ordenes if o["seq"] > desde]
        if espera_s > 0 and not nuevas():
            if self._evento is None:
                self._evento = asyncio.Event()
            try:
                await asyncio.wait_for(self._evento.wait(), espera_s)
            except asyncio.TimeoutError:
                pass
        return nuevas()

    def reportar(self, estado: dict) -> None:
        self.estado, self.estado_en = estado, self.reloj.ahora()

    def foto(self) -> dict:
        return {"estado": self.estado, "edad_ms": None if self.estado_en is None else self.reloj.ahora() - self.estado_en,
                "seq": self.seq}


def _dentro(raiz: Path, relativa: str) -> Path | None:
    """El archivo, solo si de verdad cuelga de `raiz` (sin `..`, sin enlaces que salgan)."""
    if not relativa or "\x00" in relativa or relativa.startswith(("/", "\\")):
        return None
    raiz = raiz.resolve()
    ruta = (raiz / relativa).resolve()
    return ruta if raiz in ruta.parents and ruta.is_file() else None


def crear_app(*, config: dict, capas: dict, arte: Path, audio: Path | None = None, reloj: Reloj | None = None,
              vida_estado_ms: int = 3000, web: Path | None = None) -> FastAPI:
    """`web`: la carpeta de la página (por defecto la del paquete; las pruebas de mutación pasan una copia rota a propósito)."""
    reloj = reloj or RelojReal()
    web_dir = Path(web) if web else WEB
    canal = Canal(reloj)
    arte = Path(arte)
    app = FastAPI(title="vtshow · avatar", docs_url=None, redoc_url=None)
    app.state.canal = canal
    estados = set(config["estados"])

    @app.middleware("http")
    async def sin_cache(request: Request, call_next):
        r = await call_next(request)
        # `no-cache` (se revalida siempre, nunca se sirve una copia vieja) y NO `no-store`: con `no-store` el Chromium del
        # pod deja abierta una región de memoria compartida de 2 MiB por CADA petición de la página (~500 por minuto con
        # los dos reportes de 250 ms: medido el 22 dic, issue #116). `no-cache` da lo mismo para el arte y no la deja.
        r.headers["Cache-Control"] = "no-cache"
        r.headers["X-Content-Type-Options"] = "nosniff"
        return r

    @app.get("/v1/salud")
    async def salud():
        f = canal.foto()
        viva = f["edad_ms"] is not None and f["edad_ms"] <= vida_estado_ms
        return {"ok": True, "pagina_viva": viva, "pagina_lista": bool(viva and f["estado"] and f["estado"].get("listo"))}

    @app.get("/")
    async def pagina():
        return FileResponse(web_dir / "index.html", media_type=ARCHIVOS_WEB["index.html"])

    @app.get("/favicon.ico", include_in_schema=False)
    async def sin_icono():
        return Response(status_code=204)

    @app.get("/web/{archivo}")
    async def web(archivo: str):
        if archivo not in ARCHIVOS_WEB or archivo == "index.html":
            raise HTTPException(404)
        return FileResponse(web_dir / archivo, media_type=ARCHIVOS_WEB[archivo])

    @app.get("/config.json")
    async def config_json():
        return config

    @app.get("/arte/avatar_capas.json")
    async def capas_json():
        return capas

    @app.get("/arte/capas/{archivo}")
    async def capa(archivo: str):
        ruta = _dentro(arte, f"capas/{archivo}")
        if ruta is None or ruta.suffix != ".png":
            raise HTTPException(404)
        return FileResponse(ruta, media_type="image/png")

    @app.get("/audio/{ref:path}")
    async def cancion(ref: str):
        ruta = _dentro(audio, ref) if audio else None
        if ruta is None or ruta.suffix.lower() not in AUDIO:
            raise HTTPException(404)
        return FileResponse(ruta)

    def _conocido(nombre: str | None) -> None:
        if nombre is not None and nombre not in estados:
            raise HTTPException(409, {"codigo": "estado_desconocido", "detalle": f"«{nombre}» no es un estado del avatar"})

    @app.post("/v1/ordenes")
    async def poner_orden(orden: Orden):
        _conocido(orden.nombre)
        _conocido(orden.expresion_final)
        for e in (orden.plan or {}).get("expresiones", []):
            _conocido(e.get("expresion") if isinstance(e, dict) else None)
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


class ArteIncompleto(Exception):
    def __init__(self, problemas: list[str]):
        super().__init__("; ".join(problemas))
        self.problemas = problemas


def desde_paquete(paquete: Paquete, datos: Path, *, audio: Path | None = None, reloj: Reloj | None = None,
                  vida_estado_ms: int = 3000, web: Path | None = None) -> FastAPI:
    """El servidor de un personaje: su avatar.yaml y su canto.yaml, y su arte en datos/ verificado contra el manifiesto.
    Si falta algo del arte no se levanta (`ArteIncompleto`): un avatar a medias no sale al aire."""
    manifiesto = _yaml(paquete.ruta / "arte" / "manifiesto.yaml") if (paquete.ruta / "arte" / "manifiesto.yaml").is_file() else {}
    if not manifiesto.get("carpeta"):
        raise ArteIncompleto([f"{paquete.ruta / 'arte' / 'manifiesto.yaml'}: sin carpeta de arte registrada (`vtshow arte extraer`)"])
    carpeta = Path(datos) / manifiesto["carpeta"]
    capas, problemas = cfg.revisar_arte(paquete.avatar, carpeta, manifiesto.get("archivos") or [])
    if problemas:
        raise ArteIncompleto(problemas)
    return crear_app(config=cfg.construir(paquete.avatar, paquete.canto), capas=capas, arte=carpeta,
                     audio=audio if audio is not None else Path(datos) / "personajes" / paquete.slug,
                     reloj=reloj, vida_estado_ms=vida_estado_ms, web=web)
