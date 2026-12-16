"""Un intento HTTP contra la API de Respuestas de OpenAI, con salida estructurada estricta.

Hace UNA llamada y nunca reintenta: quien decide si se puede llamar (presupuesto, corta-circuito) y quien anota el
gasto es `guardia.Llamador`. Aquí solo se arma la petición y se entiende la respuesta.

Contrato (documentación de OpenAI, revisada el 2026-12-16; se confirma de verdad con `vtshow cerebro probar`):

    POST https://api.openai.com/v1/responses
    {"model", "input": [{"role": "developer", ...}, {"role": "user", ...}],
     "text": {"format": {"type": "json_schema", "name", "strict": true, "schema"}},
     "max_output_tokens", "store": false, "prompt_cache_key", ["reasoning": {"effort"}], ["temperature"]}

    ← {"status": "completed" | "incomplete", "output": [{"type": "message", "content":
         [{"type": "output_text", "text": "<json>"} | {"type": "refusal", "refusal": "..."}]}],
       "usage": {"input_tokens", "input_tokens_details": {"cached_tokens"}, "output_tokens"}}

El texto de un error de OpenAI NO se copia a ningún lado (el de un 401 trae un pedazo de la key y el de un 400
puede traer partes del prompt): solo su código corto.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

from .secretos import Llave, ocultar

BASE = "https://api.openai.com/v1"
_CODIGO = re.compile(r"[^a-z0-9_.-]")


@dataclass
class Respuesta:
    """Lo que pasó con un intento. `resultado` usa los nombres del libro del gasto, más «bloqueado» (no se llamó)."""
    resultado: str
    datos: dict | None = None
    http_estado: int | None = None
    entrada: int = 0
    cacheados: int = 0
    salida: int = 0
    detalle: str | None = None
    fatal: bool = False                # la key o el modelo no sirven: insistir no arregla nada
    reintentar_en_s: float | None = None
    motivo: str | None = None          # solo para «bloqueado»: por qué no se llamó
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.resultado == "ok"

    @property
    def costo_tokens(self) -> int:
        return self.entrada + self.salida


def _codigo_corto(cuerpo: object) -> str:
    """`insufficient_quota`, `invalid_api_key`, `rate_limit_exceeded`...: el código, nunca el mensaje."""
    error = cuerpo.get("error") if isinstance(cuerpo, dict) else None
    if isinstance(error, dict):
        for campo in ("code", "type"):
            valor = error.get(campo)
            if isinstance(valor, str) and valor:
                return _CODIGO.sub("", valor.lower())[:60] or "error"
    return "error"


def armar_peticion(*, modelo: str, fijo: str, variable: str, nombre_esquema: str, esquema: dict, max_salida: int,
                   razonamiento: str | None, temperatura: float | None, clave_cache: str) -> dict:
    cuerpo: dict = {
        "model": modelo,
        "input": [{"role": "developer", "content": fijo}, {"role": "user", "content": variable}],
        "text": {"format": {"type": "json_schema", "name": nombre_esquema, "strict": True, "schema": esquema}},
        "max_output_tokens": max_salida,
        "store": False,                       # lo que dice el personaje no se guarda en OpenAI
        "prompt_cache_key": clave_cache,      # junta las llamadas del mismo personaje en la misma caché
    }
    if razonamiento is not None:
        cuerpo["reasoning"] = {"effort": razonamiento}
    if temperatura is not None:
        cuerpo["temperature"] = temperatura
    return cuerpo


class ClienteOpenAI:
    def __init__(self, llave: Llave, *, http: httpx.Client | None = None, base_url: str = BASE,
                 espera_max_s: float = 20.0):
        self._llave = llave
        self.http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(espera_max_s, connect=5.0))

    def intentar(self, peticion: dict) -> Respuesta:
        try:
            r = self.http.post("/responses",
                               headers={**self._llave.encabezado(), "Content-Type": "application/json"},
                               content=json.dumps(peticion, ensure_ascii=False).encode("utf-8"))
        except httpx.TimeoutException:
            return Respuesta("error_red", detalle="timeout")
        except httpx.HTTPError as e:
            return Respuesta("error_red", detalle=ocultar(type(e).__name__, self._llave))
        if r.status_code >= 400:
            return self._error(r)
        try:
            cuerpo = r.json()
        except ValueError:
            return Respuesta("json_invalido", http_estado=r.status_code, detalle="respuesta_no_json")
        return self._entender(cuerpo, r.status_code)

    def _error(self, r: httpx.Response) -> Respuesta:
        try:
            codigo = _codigo_corto(r.json())
        except ValueError:
            codigo = "error"
        estado = r.status_code
        espera = None
        if estado == 429 and codigo != "insufficient_quota":
            try:
                espera = min(float(r.headers.get("retry-after", "")), 60.0)
            except ValueError:
                espera = None
        # 401/403: key mala; 404: el modelo no existe (para esta cuenta); 429 sin cuota: no hay saldo.
        fatal = estado in (401, 403, 404) or (estado == 429 and codigo == "insufficient_quota")
        return Respuesta("error_http", http_estado=estado, detalle=f"{estado}:{codigo}", fatal=fatal,
                         reintentar_en_s=espera)

    def _entender(self, cuerpo: dict, estado_http: int) -> Respuesta:
        uso = cuerpo.get("usage") or {}
        base = dict(http_estado=estado_http, entrada=int(uso.get("input_tokens") or 0),
                    cacheados=int((uso.get("input_tokens_details") or {}).get("cached_tokens") or 0),
                    salida=int(uso.get("output_tokens") or 0))
        base["cacheados"] = min(base["cacheados"], base["entrada"])
        if cuerpo.get("status") == "incomplete":
            razon = (cuerpo.get("incomplete_details") or {}).get("reason")
            return Respuesta("incompleto", detalle=f"incompleto:{_CODIGO.sub('', str(razon or '?').lower())[:40]}", **base)
        if cuerpo.get("status") not in (None, "completed"):
            return Respuesta("json_invalido", detalle=f"status:{_CODIGO.sub('', str(cuerpo.get('status')).lower())[:30]}",
                             **base)
        texto = None
        for item in cuerpo.get("output") or []:
            if item.get("type") != "message":
                continue
            for parte in item.get("content") or []:
                if parte.get("type") == "refusal":
                    return Respuesta("rechazo_del_modelo", detalle="refusal", **base)
                if parte.get("type") == "output_text" and isinstance(parte.get("text"), str):
                    texto = parte["text"]
        if texto is None:
            return Respuesta("json_invalido", detalle="sin_texto", **base)
        try:
            datos = json.loads(texto)
        except ValueError:
            return Respuesta("json_invalido", detalle="no_es_json", **base)
        if not isinstance(datos, dict):
            return Respuesta("json_invalido", detalle="no_es_objeto", **base)
        return Respuesta("ok", datos=datos, **base)
