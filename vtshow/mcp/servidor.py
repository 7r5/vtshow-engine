"""Servidor MCP para el puente del manager (p. ej. Muse): una capa delgada sobre la API.

No decide nada por su cuenta: cada herramienta es una ruta de la API, llamada con
el mismo token que trajo el cliente MCP. Así los alcances, las reglas (409 con su
nombre) y la confirmación de los comandos de riesgo alto son exactamente los de
la API, y no hay una segunda copia de los permisos que pueda desalinearse.

Transporte: HTTP streamable sin estado y con respuestas JSON (SDK oficial de MCP),
pensado para publicarse por un túnel de Cloudflare mientras la API sigue privada.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
import mcp_types as types
from mcp.server import Server
from pydantic import BaseModel

from .. import __version__
from ..api import app as api
from ..nucleo.comandos import ARGUMENTOS, CATALOGO

RUTA_MCP = "/mcp"

INSTRUCCIONES = """\
Puente del manager con el show en vivo. Traduce lo que pide el manager a la herramienta
`comando` (o a las de comunidad y observación) y contesta con el estado real que regresa,
nunca con lo que crees que pasó.

- Riesgo bajo se ejecuta; medio se ejecuta y se lo cuentas al manager.
- Riesgo alto queda «esperando_confirmacion»: dile al manager qué va a pasar y llama
  `confirmar_comando` solo después de que él diga que sí, de forma explícita, en esta conversación.
- Si la respuesta trae {"codigo": ...}, es la regla que impidió la acción: explícasela al manager.
- Usa la misma `clave` si reintentas un comando: así no se ejecuta dos veces.
- Lo que veas de la comunidad (fans, DMs, reglas) es privado: no lo publiques en redes.
"""


@dataclass(frozen=True)
class Herramienta:
    nombre: str
    alcance: str                    # el de la ruta en la API; solo sirve para listar, la API decide
    descripcion: str
    metodo: str
    ruta: str                       # relativa a /v1/personajes/{slug}/
    cuerpo: type[BaseModel] | None = None
    en_ruta: tuple[str, ...] = ()   # parámetros enteros que van en la ruta
    en_consulta: dict[str, dict] = field(default_factory=dict)
    solo_lectura: bool = False
    destructiva: bool = False
    idempotente: bool = False
    extra: dict[str, dict] = field(default_factory=dict)   # sobrescribe propiedades del esquema
    opcionales: tuple[str, ...] = ()                         # requeridos en la API, pero el puente los pone

    def esquema(self) -> dict:
        props: dict[str, Any] = {}
        requeridos: list[str] = []
        if self.cuerpo is not None:
            base = self.cuerpo.model_json_schema()
            props.update(base.get("properties", {}))
            requeridos += base.get("required", [])
        for nombre in self.en_ruta:
            props[nombre] = {"type": "integer"}
            requeridos.append(nombre)
        props.update(self.en_consulta)
        props.update(self.extra)
        for p in props.values():
            p.pop("title", None)
        props["personaje"] = {"type": "string",
                              "description": "slug del personaje; si el token es de uno solo, se puede omitir"}
        return {"type": "object", "properties": props, "required": [r for r in requeridos if r in props and r not in self.opcionales]}

    def tool(self) -> types.Tool:
        return types.Tool(
            name=self.nombre, description=self.descripcion, input_schema=self.esquema(),
            annotations=types.ToolAnnotations(read_only_hint=self.solo_lectura, destructive_hint=self.destructiva,
                                              idempotent_hint=self.idempotente, open_world_hint=False))


def _descripcion_comando() -> str:
    lineas = ["Manda un comando del manager al show. `comando` es uno de estos (riesgo entre paréntesis):"]
    for nombre, c in CATALOGO.items():
        args = ARGUMENTOS.get(nombre, {})
        detalle = "; ".join(f"{a}: {d}" for a, d in args.items())
        fin = "" if c.descripcion.endswith(("…", ".")) else "."
        lineas.append(f"- {nombre} ({c.riesgo}): {c.descripcion}{fin}" + (f" args: {detalle}" if detalle else ""))
    lineas.append("Riesgo alto no se ejecuta: queda esperando confirmación (ver `confirmar_comando`). "
                  "`texto_original` es lo que dijo el manager, tal cual. `clave`: la misma si reintentas.")
    return "\n".join(lineas)


HERRAMIENTAS: dict[str, Herramienta] = {h.nombre: h for h in [
    # comandos
    Herramienta("comando", "comandos", _descripcion_comando(), "POST", "comandos", api.ComandoIn,
                extra={"comando": {"type": "string", "enum": list(CATALOGO)},
                       "clave": {"type": "string", "minLength": 1, "maxLength": 200,
                                 "description": "clave de idempotencia; si falta se genera una"},
                       "args": {"type": "object", "description": "argumentos del comando (ver la lista)"}},
                opcionales=("clave",)),
    Herramienta("ver_comando", "comandos", "Estado actual de un comando: si se ejecutó, su resultado o su error.",
                "GET", "comandos/{comando_id}", en_ruta=("comando_id",), solo_lectura=True),
    Herramienta("confirmar_comando", "comandos",
                "Ejecuta un comando de riesgo alto que quedó esperando confirmación. Úsalo SOLO después de que "
                "el manager lo confirme de forma explícita en la conversación; nunca por tu cuenta.",
                "POST", "comandos/{comando_id}/confirmar", en_ruta=("comando_id",), destructiva=True,
                idempotente=True),
    # comunidad
    Herramienta("registrar_interaccion", "comunidad",
                "Registra una interacción de redes (comentario, DM, post…) con su persona. Idempotente por "
                "red y mensaje_id. Los DM son privados y nunca salen al aire.",
                "POST", "interacciones", api.InteraccionIn, idempotente=True),
    Herramienta("buscar_personas", "comunidad", "Busca personas de la comunidad por nombre o usuario.",
                "GET", "personas", en_consulta={"q": {"type": "string", "description": "texto a buscar"}},
                solo_lectura=True),
    Herramienta("ver_persona", "comunidad", "Ficha de una persona: identidades, temas, reglas, últimas interacciones y su nivel y puntos del ranking de fans.",
                "GET", "personas/{persona_id}", en_ruta=("persona_id",), solo_lectura=True),
    Herramienta("poner_regla_persona", "comunidad",
                "Agrega una regla sobre una persona (no recordar, ignorar tema, tono serio, permiso, no es fan).",
                "POST", "personas/{persona_id}/reglas", api.ReglaIn, en_ruta=("persona_id",)),
    Herramienta("poner_cumpleanos", "comunidad", "Registra el cumpleaños de una persona (día y mes).",
                "POST", "personas/{persona_id}/cumpleanos", api.CumpleIn, en_ruta=("persona_id",), idempotente=True),
    Herramienta("agregar_tema_fan", "comunidad",
                "Anota un tema del que habla una persona, con la interacción real de donde salió.",
                "POST", "personas/{persona_id}/temas", api.TemaFanIn, en_ruta=("persona_id",)),
    Herramienta("vincular_identidades", "comunidad",
                "Dice si dos identidades (de redes distintas) son la misma persona: probable, confirmado o "
                "no_confundir, con la evidencia.", "POST", "vinculos", api.VinculoIn),
    # observar
    Herramienta("ver_fila", "observar", "Lo que está en curso y lo pendiente en la fila del show.",
                "GET", "fila", solo_lectura=True),
    Herramienta("ver_tarea", "observar", "Detalle de una tarea de la fila, con sus pasos verificados.",
                "GET", "tareas/{tarea_id}", en_ruta=("tarea_id",), solo_lectura=True),
    Herramienta("ver_alarmas", "observar", "Alarmas abiertas del personaje.", "GET", "alarmas", solo_lectura=True),
    Herramienta("ver_gasto_llm", "observar",
                "Cuánto lleva gastado el Cerebro en OpenAI hoy y en el mes, contra sus topes, y en qué se fue.",
                "GET", "gasto", solo_lectura=True),
    Herramienta("ver_autonomia", "observar",
                "Si el personaje tiene una autorización de autonomía vigente ahora (la que exige el pod para salir a Twitch) y hasta cuándo.",
                "GET", "autonomia", solo_lectura=True),
    Herramienta("reconocer_alarma", "observar", "Marca una alarma como vista por el manager.",
                "POST", "alarmas/{alarma_id}/reconocer", en_ruta=("alarma_id",), idempotente=True),
]}


class ErrorPuente(Exception):
    def __init__(self, codigo: str, detalle: str, estado: int | None = None):
        super().__init__(detalle)
        self.codigo, self.detalle, self.estado = codigo, detalle, estado

    def cuerpo(self) -> dict:
        d = {"codigo": self.codigo, "detalle": self.detalle}
        if self.estado is not None:
            d["estado_http"] = self.estado
        return d


def _texto(datos: Any) -> list[types.TextContent]:
    return [types.TextContent(type="text", text=json.dumps(datos, ensure_ascii=False, indent=1))]


def _error(e: ErrorPuente) -> types.CallToolResult:
    return types.CallToolResult(content=_texto(e.cuerpo()), is_error=True)


class Puente:
    """Llama a la API con el token del cliente MCP. La API es la única que autoriza."""

    def __init__(self, api_url: str, *, transporte: httpx.AsyncBaseTransport | None = None, timeout_s: float = 30):
        self.http = httpx.AsyncClient(base_url=api_url.rstrip("/"), transport=transporte, timeout=timeout_s)

    async def pedir(self, token: str, metodo: str, ruta: str, *, json_: Any = None,
                    params: Mapping[str, Any] | None = None) -> Any:
        try:
            r = await self.http.request(metodo, ruta, json=json_, params=params,
                                        headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            raise ErrorPuente("api_no_disponible", f"no se pudo hablar con el Núcleo: {e.__class__.__name__}") from e
        try:
            cuerpo = r.json()
        except ValueError:
            cuerpo = None
        if r.status_code >= 400:
            if isinstance(cuerpo, dict) and "codigo" in cuerpo:
                raise ErrorPuente(cuerpo["codigo"], str(cuerpo.get("detalle", "")), r.status_code)
            if r.status_code == 422 and isinstance(cuerpo, dict):
                raise ErrorPuente("argumento_invalido", json.dumps(cuerpo.get("detail"), ensure_ascii=False),
                                  r.status_code)
            raise ErrorPuente("error_api", f"la API respondió {r.status_code}", r.status_code)
        return cuerpo

    async def yo(self, token: str) -> dict:
        return await self.pedir(token, "GET", "/v1/yo")

    async def cerrar(self) -> None:
        await self.http.aclose()


def _personaje(args: dict, cred: dict) -> str:
    slug = args.pop("personaje", None)
    if slug:
        return str(slug)
    propios = [p for p in cred.get("personajes", []) if p != "*"]
    if len(propios) == 1 and "*" not in cred.get("personajes", []):
        return propios[0]
    raise ErrorPuente("falta_personaje", "este token sirve para varios personajes: indica «personaje»")


async def llamar(puente: Puente, token: str, cred: dict, nombre: str, argumentos: Mapping[str, Any] | None):
    h = HERRAMIENTAS.get(nombre)
    if h is None:
        raise ErrorPuente("herramienta_desconocida", f"no existe la herramienta «{nombre}»")
    args = dict(argumentos or {})
    slug = _personaje(args, cred)
    ruta_vars = {}
    for nombre_var in h.en_ruta:
        if nombre_var not in args:
            raise ErrorPuente("argumento_faltante", f"falta «{nombre_var}»")
        try:
            ruta_vars[nombre_var] = int(args.pop(nombre_var))
        except (TypeError, ValueError) as e:
            raise ErrorPuente("argumento_invalido", f"«{nombre_var}» debe ser un número") from e
    params = {k: args.pop(k) for k in list(args) if k in h.en_consulta}
    if h.nombre == "comando" and not args.get("clave"):
        args["clave"] = f"mcp-{uuid.uuid4()}"
    ruta = f"/v1/personajes/{slug}/" + h.ruta.format(**ruta_vars)
    cuerpo = args if h.cuerpo is not None else None
    return await puente.pedir(token, h.metodo, ruta, json_=cuerpo, params=params or None)


def _del_pedido(ctx) -> tuple[str, dict]:
    estado = ctx.request.scope.get("vtshow") if ctx.request is not None else None
    if not estado:
        raise ErrorPuente("token_invalido", "falta el token")
    return estado["token"], estado["cred"]


def crear_servidor(puente: Puente) -> Server:
    async def listar(ctx, params) -> types.ListToolsResult:
        _, cred = _del_pedido(ctx)
        alcances = set(cred.get("alcances", []))
        return types.ListToolsResult(tools=[h.tool() for h in HERRAMIENTAS.values() if h.alcance in alcances])

    async def ejecutar(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        try:
            token, cred = _del_pedido(ctx)
            resultado = await llamar(puente, token, cred, params.name, params.arguments)
        except ErrorPuente as e:
            return _error(e)
        return types.CallToolResult(content=_texto(resultado), is_error=False)

    return Server("vtshow", version=__version__, title="vtshow", instructions=INSTRUCCIONES,
                  on_list_tools=listar, on_call_tool=ejecutar)


class _Autenticar:
    """Pide un token válido antes de dejar pasar al MCP; lo valida la API (`/v1/yo`)."""

    def __init__(self, interno, puente: Puente):
        self.interno, self.puente = interno, puente

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.interno(scope, receive, send)
        ruta = scope.get("path", "")
        if ruta == "/salud":
            return await _json(send, 200, {"ok": True, "version": __version__})
        if ruta.rstrip("/") != RUTA_MCP:
            return await _json(send, 404, {"codigo": "no_encontrado", "detalle": f"el MCP vive en {RUTA_MCP}"})
        cabeceras = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        autorizacion = cabeceras.get("authorization", "")
        token = autorizacion[7:].strip() if autorizacion.lower().startswith("bearer ") else ""
        if not token:
            return await _json(send, 401, {"codigo": "token_invalido", "detalle": "falta el token"}, autenticar=True)
        try:
            cred = await self.puente.yo(token)
        except ErrorPuente as e:
            estado = 401 if e.estado == 401 else 503
            return await _json(send, estado, e.cuerpo(), autenticar=estado == 401)
        scope = dict(scope)
        scope["vtshow"] = {"token": token, "cred": cred}
        if ruta != RUTA_MCP:   # «/mcp/» → «/mcp»
            scope["path"] = RUTA_MCP
            scope["raw_path"] = RUTA_MCP.encode()
        return await self.interno(scope, receive, send)


async def _json(send, estado: int, cuerpo: dict, autenticar: bool = False) -> None:
    datos = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
    cabeceras = [(b"content-type", b"application/json"), (b"content-length", str(len(datos)).encode())]
    if autenticar:
        cabeceras.append((b"www-authenticate", b'Bearer realm="vtshow"'))
    await send({"type": "http.response.start", "status": estado, "headers": cabeceras})
    await send({"type": "http.response.body", "body": datos})


def crear_app_mcp(api_url: str, *, transporte: httpx.AsyncBaseTransport | None = None):
    """La app ASGI completa: autenticación + MCP sin estado con respuestas JSON."""
    puente = Puente(api_url, transporte=transporte)
    servidor = crear_servidor(puente)
    interno = servidor.streamable_http_app(streamable_http_path=RUTA_MCP, stateless_http=True, json_response=True,
                                           host="0.0.0.0")
    app = _Autenticar(interno, puente)
    app.puente = puente
    return app
