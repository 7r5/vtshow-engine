"""API HTTP del Núcleo. Solo dentro de la red privada (Tailscale).

Cada cliente tiene su token y sus alcances. Una escritura que choca con una
invariante responde 409 con el nombre de la regla; nunca un 500.
"""
from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import __version__
from ..errores import ErrorVtshow, NoAutenticado, SinPermiso
from ..nucleo import cerebro, chat, consumo, redacciones, ritmo
from ..nucleo.app import Nucleo
from ..nucleo.eventos import Evento, procesar
from ..nucleo.salud import ReportePod
from ..nucleo.personaje import NucleoPersonaje
from ..recetas import RecetaInvalida
from .auth import Credencial, Tokens
from .voz import registrar_voz

MAX_ESPERA_MS = 25_000


# ── cuerpos ───────────────────────────────────────────────────────

class Dueno(BaseModel):
    dueno: str = Field(min_length=1, max_length=64)


class Tomar(Dueno):
    espera_ms: int = Field(0, ge=0, le=MAX_ESPERA_MS)


class Verificar(Dueno):
    evidencia: dict


class ConError(Dueno):
    error: str = Field(min_length=1, max_length=500)


class Saltar(Dueno):
    motivo: str = Field(min_length=1, max_length=500)


class EventoIn(BaseModel):
    red: str
    tipo: str
    mensaje_id: str = Field(min_length=1, max_length=200)
    usuario_id: str = Field(min_length=1, max_length=200)
    usuario: str = Field(min_length=1, max_length=100)
    nombre: str | None = None
    texto: str | None = Field(None, max_length=2000)
    ocurrio_en: int | None = None
    datos: dict = {}


class LatidoIn(BaseModel):
    componente: Literal["ingesta", "cerebro", "conductor"]
    detalle: str | None = Field(None, max_length=200)


class RespuestaTextoIn(BaseModel):
    clave: str = Field(min_length=1, max_length=200)
    texto: str = Field(min_length=1, max_length=500)
    atiende: list[int] = Field(min_length=1)


class ConsumoIn(BaseModel):
    """Una llamada al LLM, con o sin éxito. Nunca trae texto: solo cuentas y un código corto."""
    proposito: Literal["turno", "redaccion", "prueba"]
    modelo: str = Field(min_length=1, max_length=100)
    resultado: Literal["ok", "incompleto", "rechazo_del_modelo", "json_invalido", "error_http", "error_red"]
    http_estado: int | None = Field(None, ge=100, le=599)
    entrada_tokens: int = Field(0, ge=0, le=2_000_000)
    cacheados_tokens: int = Field(0, ge=0, le=2_000_000)
    escritos_tokens: int = Field(0, ge=0, le=2_000_000)      # entrada que se escribió en la caché del prompt (se cobra más)
    salida_tokens: int = Field(0, ge=0, le=2_000_000)
    detalle: str | None = Field(None, max_length=300)


class PropuestaIn(BaseModel):
    clave: str = Field(min_length=1, max_length=200)
    texto: str = Field("", max_length=1000)
    atiende: list[int] = []
    ignora: list[int] = []
    tema_id: int | None = None
    emocion: str | None = None
    tarjeta: str | None = None
    intento: int = Field(1, ge=1, le=2)
    continua: int | None = None
    enlace: str | None = None


class ChatTomar(Dueno):
    red: Literal["twitch", "youtube"]
    espera_ms: int = Field(0, ge=0, le=MAX_ESPERA_MS)


class RedaccionIn(BaseModel):
    texto: str = Field(min_length=1, max_length=1000)
    intento: int = Field(1, ge=1, le=2)


class AudienciaIn(BaseModel):
    red: str = Field(min_length=1, max_length=40)
    espectadores: int = Field(ge=0, le=10_000_000)
    medido_en: int | None = None


class ComandoIn(BaseModel):
    clave: str = Field(min_length=1, max_length=200)
    comando: str
    args: dict = {}
    texto_original: str | None = Field(None, max_length=2000)


class InteraccionIn(BaseModel):
    red: str
    id_plataforma: str
    usuario: str | None = None
    nombre: str | None = None
    mensaje_id: str
    tipo: Literal["chat", "comentario", "respuesta_hilo", "post", "dm", "whisper", "donacion", "sub", "bits",
                  "canje", "reaccion"]
    texto: str | None = Field(None, max_length=5000)
    url: str | None = None
    hilo_ref: str | None = None
    ocurrio_en: int | None = None
    clasificacion: Literal["positivo", "neutral", "negativo", "vulgar"] | None = None


class ReglaIn(BaseModel):
    tipo: Literal["no_recordar", "ignorar_tema", "tono_serio_y_escalar", "permiso_contenido", "no_es_fan"]
    parametros: dict = {}
    secreta: bool = True
    vigente_hasta: int | None = None


class CumpleIn(BaseModel):
    dia: int = Field(ge=1, le=31)
    mes: int = Field(ge=1, le=12)
    fuente_interaccion_id: int | None = None


class TemaFanIn(BaseModel):
    tema: str = Field(min_length=1, max_length=200)
    fuente_interaccion_id: int


class VinculoIn(BaseModel):
    identidad_a: int
    identidad_b: int
    estado: Literal["probable", "confirmado", "no_confundir"]
    evidencia: str = Field(min_length=1, max_length=1000)


class AlarmaIn(BaseModel):
    severidad: Literal["info", "aviso", "critica"]
    mensaje: str = Field(min_length=1, max_length=500)


class AlarmaCerebroIn(AlarmaIn):
    clave: str | None = Field(None, min_length=1, max_length=100, pattern=r"^[a-z0-9_.:-]+$")


class ResolverAlarmaCerebroIn(BaseModel):
    clave: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9_.:-]+$")


class CocinaLatido(Dueno):
    fase: Literal["cocinando", "verificando"] | None = None


class LineaLetra(BaseModel):
    inicio_ms: int = Field(ge=0)
    fin_ms: int = Field(gt=0)
    texto: str = Field(min_length=1, max_length=200)


class TramoGenero(BaseModel):
    desde_ms: int = Field(ge=0)
    genero: str = Field(min_length=1, max_length=40)


class BocaEnvolvente(BaseModel):
    """Cuánto abre la voz en cada `paso_ms`, sobre el reloj de la mezcla (ver vtshow/nucleo/boca.py)."""
    paso_ms: int = Field(ge=10, le=100)
    niveles: str = Field(min_length=4, max_length=100_000, pattern=r"^[A-Za-z0-9+/]+={0,2}$")


class CocinaLetra(BaseModel):
    """La letra nueva de una canción ya lista; vacía = sin letra en pantalla."""
    letra: list[LineaLetra] = Field(max_length=400)


class GeneroCandidato(BaseModel):
    """Una etiqueta de género que la cocina encontró por internet para la canción (o, si no, para el artista)."""
    nombre: str = Field(min_length=1, max_length=40)
    votos: int = Field(0, ge=0)
    de: Literal["cancion", "artista"] = "cancion"


class CocinaResultado(Dueno):
    ok: bool
    archivo_ref: str | None = None              # la mezcla: lo que suena al aire
    sha256: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    duracion_ms: int | None = Field(None, gt=0)
    bpm: float | None = None
    desfase_ms: int | None = None               # el primer tiempo fuerte, para el balanceo
    guia_ref: str | None = None                 # la voz guía (stem seco): solo mueve la boca
    guia_sha256: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    boca: BocaEnvolvente | None = None          # lo que abre la boca, medido sobre la mezcla: no hay segundo reloj
    genero: str | None = Field(None, max_length=40)
    generos: list[GeneroCandidato] | None = Field(None, max_length=30)   # etiquetas de internet: el Núcleo elige
    tramos: list[TramoGenero] | None = None     # si la canción cambia de género a la mitad
    letra: list[LineaLetra] | None = Field(None, max_length=400)
    avisos: list[Annotated[str, Field(min_length=1, max_length=300)]] | None = Field(None, max_length=10)
    no_encontrada: bool = False
    error: str | None = Field(None, max_length=600)


# ── aplicación ────────────────────────────────────────────────────

def crear_app(nucleo: Nucleo, tokens: Tokens, *, programar_cada_s: float | None = 2.0, docs: bool = False) -> FastAPI:
    """`docs=True` publica `/docs`, `/redoc` y `/openapi.json` (solo para desarrollo, #131): sin token
    cualquiera que llegue al puerto aprendería todas las rutas y sus parámetros."""
    detener = threading.Event()

    def bucle_programador():
        while not detener.wait(programar_cada_s):
            try:
                nucleo.programador.tick()
            except Exception as e:  # el Programador nunca debe tumbar la API
                nucleo.anfitrion.salud.alarma("programador", "critica", f"tick falló: {e!r}")

    @asynccontextmanager
    async def ciclo(app):
        hilo = None
        if programar_cada_s:
            hilo = threading.Thread(target=bucle_programador, name="programador", daemon=True)
            hilo.start()
        yield
        detener.set()

    app = FastAPI(title="vtshow Núcleo", version=__version__, lifespan=ciclo,
                  docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
                  openapi_url="/openapi.json" if docs else None)
    app.state.nucleo = nucleo

    @app.exception_handler(ErrorVtshow)
    async def _error(request: Request, e: ErrorVtshow):
        return JSONResponse(status_code=e.estado_http, content={"codigo": e.codigo, "detalle": e.detalle})

    @app.exception_handler(RecetaInvalida)
    async def _receta(request: Request, e: RecetaInvalida):
        return JSONResponse(status_code=422, content={"codigo": "receta_invalida", "detalle": str(e)})

    def credencial(authorization: str | None = Header(None)) -> Credencial:
        token = authorization.removeprefix("Bearer ").strip() if authorization else None
        cred = tokens.verificar(token)
        if cred is None:
            raise NoAutenticado("token_invalido", "falta el token o no es válido")
        return cred

    def personaje_con(alcance: str):
        def dependencia(slug: str, cred: Credencial = Depends(credencial)) -> NucleoPersonaje:
            if not cred.puede(alcance, slug):
                raise SinPermiso("sin_permiso", f"«{cred.cliente}» no tiene «{alcance}» sobre «{slug}»")
            return nucleo.personaje(slug)
        return dependencia

    def personaje_con_alguno(*alcances: str):
        """El personaje y quién pide, si el token tiene al menos uno de esos alcances sobre él."""
        def dependencia(slug: str, cred: Credencial = Depends(credencial)) -> tuple[NucleoPersonaje, Credencial]:
            if not any(cred.puede(a, slug) for a in alcances):
                pedidos = "» ni «".join(alcances)
                raise SinPermiso("sin_permiso", f"«{cred.cliente}» no tiene «{pedidos}» sobre «{slug}»")
            return nucleo.personaje(slug), cred
        return dependencia

    def anfitrion_con(alcance: str):
        def dependencia(cred: Credencial = Depends(credencial)) -> Credencial:
            if alcance not in cred.alcances:
                raise SinPermiso("sin_permiso", f"«{cred.cliente}» no tiene «{alcance}»")
            return cred
        return dependencia

    fila_ = personaje_con("fila")
    eventos_ = personaje_con("eventos")
    cerebro_ = personaje_con("cerebro")
    chat_ = personaje_con("chat")
    comandos_ = personaje_con("comandos")
    comunidad_ = personaje_con("comunidad")
    observar_ = personaje_con("observar")
    P = "/v1/personajes/{slug}"

    @app.get("/v1/salud")
    def salud():
        # La única ruta sin token (la usa el healthcheck de Docker): no dice qué personajes hay cargados.
        # Quien necesite esa lista tiene `/v1/yo`, que sí exige token.
        return {"ok": True, "version": __version__}

    @app.get("/v1/yo")
    def yo(cred: Credencial = Depends(credencial)):
        """Quién es este token: cliente, alcances y personajes. El servidor MCP lo usa para no adivinar."""
        return {"cliente": cred.cliente, "alcances": sorted(cred.alcances), "personajes": sorted(cred.personajes)}

    @app.get(P + "/autonomia")
    def autonomia(par: tuple = Depends(personaje_con_alguno("autonomia", "observar"))):
        """¿Hay autorización de autonomía vigente para ESTE personaje ahora mismo? Es la consulta del
        relé de Twitch del pod (issue #96): sin un «vigente» de aquí no sale, y si deja de serlo a
        media transmisión, corta. Solo dice sí/no y hasta cuándo: nada más sale de la tabla.

        La ruta se abre con el alcance de solo lectura `autonomia` (el del cliente `pod` y el que
        suma el token del Conductor, que es el que el pod usa por defecto): la review del PR #103
        cazó que antes exigía `observar`, que el token del pod no tiene (403 y el relé no arrancaba),
        y que los tokens que sí podían leerla (`muse`, `panel`) traen alcances de escritura. Con
        `autonomia` el pod lee esto y nada más; autorizarse sigue exigiendo `comandos`. `observar`
        se sigue aceptando para el manager (la herramienta MCP `ver_autonomia`).

        La respuesta suma `cortada` (PR #112, issue #47): si el manager cortó ESTE turno hay
        una suspensión vigente en el Anfitrión, y eso se distingue de «sin autorización»
        (vencida o nunca dada): el relé la trata como negativa confirmada y corta en esa
        misma revisión, sin contar fallos como si fuera un tropiezo de red."""
        p = par[0]
        e = nucleo.anfitrion.estado_autonomia(p.slug)
        return {"vigente": e["vigente"], "hasta": e["hasta"], "cortada": e["cortada"]}

    # Conductor ────────────────────────────────────────────────────
    @app.post(P + "/fila/tomar")
    def tomar(cuerpo: Tomar, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.tomar_esperando(cuerpo.dueno, cuerpo.espera_ms) if cuerpo.espera_ms else p.fila.tomar(cuerpo.dueno)

    @app.post(P + "/tareas/{tarea_id}/latido")
    def latido(tarea_id: int, cuerpo: Dueno, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.latido(tarea_id, cuerpo.dueno)

    @app.post(P + "/tareas/{tarea_id}/sonando")
    def sonando(tarea_id: int, cuerpo: Dueno, p: NucleoPersonaje = Depends(fila_)):
        p.fila.marcar_sonando(tarea_id, cuerpo.dueno)
        return {"ok": True}

    @app.post(P + "/tareas/{tarea_id}/pasos/{n}/empezar")
    def paso_empezar(tarea_id: int, n: int, cuerpo: Dueno, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.paso_empezar(tarea_id, n, cuerpo.dueno)

    @app.post(P + "/tareas/{tarea_id}/pasos/{n}/verificar")
    def paso_verificar(tarea_id: int, n: int, cuerpo: Verificar, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.paso_verificar(tarea_id, n, cuerpo.dueno, cuerpo.evidencia)

    @app.post(P + "/tareas/{tarea_id}/pasos/{n}/saltar")
    def paso_saltar(tarea_id: int, n: int, cuerpo: Saltar, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.paso_saltar(tarea_id, n, cuerpo.dueno, cuerpo.motivo)

    @app.post(P + "/tareas/{tarea_id}/pasos/{n}/fallar")
    def paso_fallar(tarea_id: int, n: int, cuerpo: ConError, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.paso_fallar(tarea_id, n, cuerpo.dueno, cuerpo.error)

    @app.post(P + "/tareas/{tarea_id}/terminar")
    def terminar(tarea_id: int, cuerpo: Dueno, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.terminar(tarea_id, cuerpo.dueno)

    @app.post(P + "/tareas/{tarea_id}/fallar")
    def fallar(tarea_id: int, cuerpo: ConError, p: NucleoPersonaje = Depends(fila_)):
        return p.fila.fallar(tarea_id, cuerpo.dueno, cuerpo.error)

    @app.post(P + "/alarmas")
    def reportar(cuerpo: AlarmaIn, p: NucleoPersonaje = Depends(fila_)):
        return {"alarma_id": p.salud.alarma("conductor", cuerpo.severidad, cuerpo.mensaje)}

    # Ingesta ──────────────────────────────────────────────────────
    @app.post(P + "/eventos")
    def evento(cuerpo: EventoIn, p: NucleoPersonaje = Depends(eventos_)):
        return procesar(p, Evento(**cuerpo.model_dump()))

    @app.post(P + "/audiencia")
    def audiencia(cuerpo: AudienciaIn, p: NucleoPersonaje = Depends(eventos_)):
        ritmo.registrar_audiencia(p, cuerpo.red, cuerpo.espectadores, cuerpo.medido_en)
        return {"ritmo": ritmo.medir(p).modo}

    @app.post(P + "/chat/tomar")
    def chat_tomar(cuerpo: ChatTomar, p: NucleoPersonaje = Depends(chat_)):
        if cuerpo.espera_ms:
            return chat.tomar_esperando(p, cuerpo.dueno, cuerpo.red, cuerpo.espera_ms)
        return chat.tomar(p, cuerpo.dueno, cuerpo.red)

    @app.post(P + "/chat/{mensaje_id}/enviado")
    def chat_enviado(mensaje_id: int, cuerpo: Dueno, p: NucleoPersonaje = Depends(chat_)):
        return chat.enviado(p, mensaje_id, cuerpo.dueno)

    @app.post(P + "/chat/{mensaje_id}/fallido")
    def chat_fallido(mensaje_id: int, cuerpo: ConError, p: NucleoPersonaje = Depends(chat_)):
        return chat.fallido(p, mensaje_id, cuerpo.dueno, cuerpo.error)

    @app.post(P + "/latido")
    def latido_componente(cuerpo: LatidoIn, slug: str, cred: Credencial = Depends(credencial)):
        if cred.cliente != cuerpo.componente or not ("*" in cred.personajes or slug in cred.personajes):
            raise SinPermiso("sin_permiso", "cada componente solo late por sí mismo")
        nucleo.personaje(slug).salud.latido(cuerpo.componente, cuerpo.detalle)
        return {"ok": True}

    @app.post(P + "/pod")
    def reporte_pod(cuerpo: ReportePod, slug: str, cred: Credencial = Depends(credencial)):
        """El reporte del pod (#28), por su propio endpoint: NO es un latido del Conductor.

        Antes viajaba dentro de `POST /latido` y cada reporte refrescaba el latido del
        Conductor, así que un Conductor con el bucle principal colgado seguía «vivo» para
        el preflight y para la alarma de 60 s. Aquí solo se guarda el reporte (componente
        «pod» de la salud); el latido del Conductor lo refresca su sondeo de la fila y
        nada más. El cuerpo es el modelo tipado `ReportePod`: un valor mal formado
        responde 422 y no llega a la base.
        """
        if cred.cliente != "conductor" or not ("*" in cred.personajes or slug in cred.personajes):
            raise SinPermiso("sin_permiso", "el estado del pod solo lo reporta el Conductor")
        p = nucleo.personaje(slug)
        p.salud.reportar_pod(cuerpo)
        # La respuesta dice en qué estado está la sesión según el Núcleo: es la única
        # fuente que sabe si hay show al aire. El Conductor la usa para decidir si
        # puede pedir la escena inicial sin pisar un stream en vivo (un Conductor
        # recién reiniciado no lo sabe por sí mismo; review de Claudio en #105).
        s = p.fila.sesion_activa()
        return {"ok": True, "sesion": s["estado"] if s else None}

    # Cerebro ──────────────────────────────────────────────────────
    @app.get(P + "/contexto")
    def contexto(p: NucleoPersonaje = Depends(cerebro_)):
        return cerebro.contexto(p)

    @app.post(P + "/propuestas")
    def propuesta(cuerpo: PropuestaIn, p: NucleoPersonaje = Depends(cerebro_)):
        tid = cerebro.proponer(p, texto=cuerpo.texto, clave=cuerpo.clave, atiende=cuerpo.atiende,
                               ignora=cuerpo.ignora, tema_id=cuerpo.tema_id, emocion=cuerpo.emocion,
                               tarjeta=cuerpo.tarjeta, intento=cuerpo.intento, continua=cuerpo.continua,
                               enlace=cuerpo.enlace)
        return {"tarea_id": tid or None}

    @app.post(P + "/respuestas_texto")
    def respuesta_texto(cuerpo: RespuestaTextoIn, p: NucleoPersonaje = Depends(cerebro_)):
        return {"mensajes": cerebro.responder_por_texto(p, texto=cuerpo.texto, clave=cuerpo.clave,
                                                        atiende=cuerpo.atiende)}

    @app.get(P + "/redacciones")
    def ver_redacciones(espera_ms: int = 0, p: NucleoPersonaje = Depends(cerebro_)):
        espera = min(max(espera_ms, 0), MAX_ESPERA_MS)
        return redacciones.esperar(p, espera) if espera else redacciones.pendientes(p)

    @app.post(P + "/redacciones/{redaccion_id}")
    def redactar(redaccion_id: int, cuerpo: RedaccionIn, p: NucleoPersonaje = Depends(cerebro_)):
        return redacciones.cumplir(p, redaccion_id, texto=cuerpo.texto, intento=cuerpo.intento)

    @app.post(P + "/cerebro/alarmas")
    def alarma_cerebro(cuerpo: AlarmaCerebroIn, p: NucleoPersonaje = Depends(cerebro_)):
        """Con clave, una falla abierta no se duplica. Las claves del Cerebro son suyas: no toca las de otros."""
        mensaje = consumo.LLAVE.sub("«key»", cuerpo.mensaje)      # una key en un mensaje jamás llega a la base
        clave = f"cerebro-{cuerpo.clave}" if cuerpo.clave else None
        return {"alarma_id": p.salud.alarma("cerebro", cuerpo.severidad, mensaje, clave=clave)}

    @app.post(P + "/cerebro/alarmas/resolver")
    def resolver_alarma_cerebro(cuerpo: ResolverAlarmaCerebroIn, p: NucleoPersonaje = Depends(cerebro_)):
        p.salud.resolver(f"cerebro-{cuerpo.clave}")
        return {"ok": True}

    @app.post(P + "/ingesta/alarmas")
    def alarma_ingesta(cuerpo: AlarmaCerebroIn, p: NucleoPersonaje = Depends(eventos_)):
        """Con clave, una falla abierta no se duplica. Las claves de la ingesta son suyas: no toca las de otros."""
        mensaje_limpio = consumo.LLAVE.sub("«key»", cuerpo.mensaje)   # una key en un mensaje jamás llega a la base
        clave = f"ingesta-{cuerpo.clave}" if cuerpo.clave else None
        return {"alarma_id": p.salud.alarma("ingesta", cuerpo.severidad, mensaje_limpio, clave=clave)}

    @app.post(P + "/ingesta/alarmas/resolver")
    def resolver_alarma_ingesta(cuerpo: ResolverAlarmaCerebroIn, p: NucleoPersonaje = Depends(eventos_)):
        p.salud.resolver(f"ingesta-{cuerpo.clave}")
        return {"ok": True}

    pod_alarmas_ = personaje_con("pod_alarmas")

    @app.post(P + "/pod/alarmas")
    def alarma_pod(cuerpo: AlarmaCerebroIn, p: NucleoPersonaje = Depends(pod_alarmas_)):
        """Las alarmas del pod (issue #100), con clave y prefijo propio como las del Cerebro: una
        caída abierta no se duplica y el pod no toca las claves de otros. Es la ruta de la alarma
        `salida_youtube` del relé del espejo. El alcance `pod_alarmas` no sirve para nada más."""
        mensaje_limpio = consumo.LLAVE.sub("«key»", cuerpo.mensaje)
        clave = f"pod-{cuerpo.clave}" if cuerpo.clave else None
        return {"alarma_id": p.salud.alarma("pod", cuerpo.severidad, mensaje_limpio, clave=clave)}

    @app.post(P + "/pod/alarmas/resolver")
    def resolver_alarma_pod(cuerpo: ResolverAlarmaCerebroIn, p: NucleoPersonaje = Depends(pod_alarmas_)):
        p.salud.resolver(f"pod-{cuerpo.clave}")
        return {"ok": True}

    @app.get(P + "/cerebro/config")
    def config_cerebro(p: NucleoPersonaje = Depends(cerebro_)):
        """Modelo, precios, topes y memoria: no son secretos y el trabajador no necesita el paquete."""
        return p.paquete.cerebro.model_dump(mode="json")

    @app.get(P + "/presupuesto")
    def presupuesto(estimado_microusd: int = 0, p: NucleoPersonaje = Depends(cerebro_)):
        """¿Puedo llamar? Se pregunta ANTES de cada llamada, con lo máximo que costaría."""
        return consumo.estado(p, max(estimado_microusd, 0))

    @app.post(P + "/consumo")
    def registrar_consumo(cuerpo: ConsumoIn, p: NucleoPersonaje = Depends(cerebro_)):
        return consumo.registrar(p, proposito=cuerpo.proposito, modelo=cuerpo.modelo, resultado=cuerpo.resultado,
                                 http_estado=cuerpo.http_estado, entrada=cuerpo.entrada_tokens,
                                 cacheados=cuerpo.cacheados_tokens, escritos=cuerpo.escritos_tokens,
                                 salida=cuerpo.salida_tokens,
                                 detalle=cuerpo.detalle)

    # Muse y panel: comandos ───────────────────────────────────────
    @app.post(P + "/comandos")
    def comando(cuerpo: ComandoIn, slug: str, p: NucleoPersonaje = Depends(comandos_),
                cred: Credencial = Depends(credencial)):
        autor = "panel" if cred.cliente == "panel" else "manager_via_muse"
        return nucleo.comandos[slug].recibir(clave=cuerpo.clave, comando=cuerpo.comando, args=cuerpo.args,
                                             texto_original=cuerpo.texto_original, autor=autor)

    @app.get(P + "/comandos/{comando_id}")
    def ver_comando(comando_id: int, slug: str, p: NucleoPersonaje = Depends(comandos_)):
        return nucleo.comandos[slug].obtener(comando_id)

    @app.post(P + "/comandos/{comando_id}/confirmar")
    def confirmar(comando_id: int, slug: str, p: NucleoPersonaje = Depends(comandos_)):
        return nucleo.comandos[slug].confirmar(comando_id)

    # Comunidad ────────────────────────────────────────────────────
    @app.post(P + "/interacciones")
    def interaccion(cuerpo: InteraccionIn, p: NucleoPersonaje = Depends(comunidad_)):
        identidad_id, persona_id = p.comunidad.identidad(cuerpo.red, cuerpo.id_plataforma, cuerpo.usuario,
                                                         cuerpo.nombre)
        iid, nueva = p.comunidad.registrar_interaccion(
            identidad_id=identidad_id, red=cuerpo.red, mensaje_id=cuerpo.mensaje_id, tipo=cuerpo.tipo,
            texto=cuerpo.texto, registrada_por="muse", ocurrio_en=cuerpo.ocurrio_en, url=cuerpo.url,
            hilo_ref=cuerpo.hilo_ref, clasificacion=cuerpo.clasificacion)
        return {"interaccion_id": iid, "nueva": nueva, "persona_id": persona_id, "identidad_id": identidad_id}

    @app.get(P + "/personas")
    def buscar(q: str = "", p: NucleoPersonaje = Depends(comunidad_)):
        return p.comunidad.buscar(q)

    @app.get(P + "/personas/{persona_id}")
    def persona(persona_id: int, p: NucleoPersonaje = Depends(comunidad_)):
        return p.comunidad.persona(persona_id)

    @app.post(P + "/personas/{persona_id}/reglas")
    def regla(persona_id: int, cuerpo: ReglaIn, p: NucleoPersonaje = Depends(comunidad_)):
        return {"regla_id": p.comunidad.agregar_regla(persona_id, cuerpo.tipo, cuerpo.parametros,
                                                      secreta=cuerpo.secreta, creada_por="muse",
                                                      vigente_hasta=cuerpo.vigente_hasta)}

    @app.post(P + "/personas/{persona_id}/cumpleanos")
    def cumpleanos(persona_id: int, cuerpo: CumpleIn, p: NucleoPersonaje = Depends(comunidad_)):
        return {"registrado": p.comunidad.poner_cumpleanos(persona_id, cuerpo.dia, cuerpo.mes,
                                                           cuerpo.fuente_interaccion_id)}

    @app.post(P + "/personas/{persona_id}/temas")
    def tema_fan(persona_id: int, cuerpo: TemaFanIn, p: NucleoPersonaje = Depends(comunidad_)):
        p.comunidad.agregar_tema(persona_id, cuerpo.tema, cuerpo.fuente_interaccion_id)
        return {"ok": True}

    @app.post(P + "/vinculos")
    def vinculo(cuerpo: VinculoIn, p: NucleoPersonaje = Depends(comunidad_)):
        p.comunidad.vincular(cuerpo.identidad_a, cuerpo.identidad_b, cuerpo.estado, cuerpo.evidencia, "muse")
        return {"ok": True}

    # Observabilidad ───────────────────────────────────────────────
    @app.get(P + "/fila")
    def ver_fila(p: NucleoPersonaje = Depends(observar_)):
        return p.fila_visible()

    @app.get(P + "/tareas/{tarea_id}")
    def ver_tarea(tarea_id: int, p: NucleoPersonaje = Depends(observar_)):
        return p.fila.detalle(tarea_id)

    @app.get(P + "/gasto")
    def gasto_llm(p: NucleoPersonaje = Depends(observar_)):
        return consumo.resumen(p)

    @app.get(P + "/alarmas")
    def alarmas(p: NucleoPersonaje = Depends(observar_)):
        return p.salud.alarmas_abiertas()

    @app.post(P + "/alarmas/{alarma_id}/reconocer")
    def reconocer(alarma_id: int, p: NucleoPersonaje = Depends(observar_)):
        p.salud.reconocer(alarma_id)
        return {"ok": True}

    # Anfitrión ────────────────────────────────────────────────────
    @app.post("/v1/cocina/tomar")
    def cocina_tomar(cuerpo: Dueno, cred: Credencial = Depends(anfitrion_con("cocina"))):
        return nucleo.cocina_tomar(cuerpo.dueno)

    @app.get("/v1/cocina/canciones")          # antes que `{trabajo_id}`: si no, «canciones» se leería como un número
    def cocina_canciones(cred: Credencial = Depends(anfitrion_con("cocina"))):
        return [c for c in nucleo.cocina_canciones() if cred.puede("cocina", c["personaje"])]

    @app.post("/v1/cocina/canciones/{slug}/{cancion_id}/letra")
    def cocina_letra(cancion_id: int, cuerpo: CocinaLetra, p: NucleoPersonaje = Depends(personaje_con("cocina"))):
        return nucleo.cocina_letra(p.slug, cancion_id, [x.model_dump() for x in cuerpo.letra])

    @app.get("/v1/cocina/{trabajo_id}")
    def cocina_ver(trabajo_id: int, cred: Credencial = Depends(anfitrion_con("cocina"))):
        """Solo lectura: la cocina atorada pregunta si el manager ya decidió, sin latir (latir la «revive»)."""
        t = nucleo.anfitrion.trabajo(trabajo_id)
        return {k: t[k] for k in ("id", "estado", "lease_dueno", "personaje_slug", "cancion_ref")}

    @app.post("/v1/cocina/{trabajo_id}/latido")
    def cocina_latido(trabajo_id: int, cuerpo: CocinaLatido, cred: Credencial = Depends(anfitrion_con("cocina"))):
        return nucleo.anfitrion.cocina_latido(trabajo_id, cuerpo.dueno, cuerpo.fase)

    @app.post("/v1/cocina/{trabajo_id}/resultado")
    def cocina_resultado(trabajo_id: int, cuerpo: CocinaResultado,
                         cred: Credencial = Depends(anfitrion_con("cocina"))):
        datos = cuerpo.model_dump()
        dueno = datos.pop("dueno")
        return nucleo.cocina_resultado(trabajo_id, dueno, **datos)

    @app.get("/v1/turnos")
    def turnos(cred: Credencial = Depends(anfitrion_con("anfitrion"))):
        return nucleo.anfitrion.turnos(desde=nucleo.reloj.ahora())

    @app.get("/v1/alarmas")
    def alarmas_anfitrion(cred: Credencial = Depends(anfitrion_con("anfitrion"))):
        return nucleo.anfitrion.salud.alarmas_abiertas()

    registrar_voz(app, nucleo, personaje_con("voz"), personaje_con_alguno("voz", "voz_precalentar"))
    return app
