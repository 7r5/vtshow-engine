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
       "usage": {"input_tokens", "input_tokens_details": {"cached_tokens", "cache_write_tokens"}, "output_tokens"}}

Cache del prompt (documentación de OpenAI, 2026-12-22; la respuesta real del 17 dic trae esos nombres): `input_tokens` INCLUYE los
leídos de la caché (`cached_tokens`, 0.1× la entrada) y los escritos en ella (`cache_write_tokens`, 1.25× con la vida por
defecto de 30 min; 2.5× con `prompt_cache_options.ttl: "12h"`, que aquí no se usa). Todo lo demás de la entrada va a precio normal.

El texto de un error de OpenAI NO se copia a ningún lado (el de un 401 trae un pedazo de la key y el de un 400
puede traer partes del prompt): solo su código corto.
"""
from __future__ import annotations

import json

import httpx

from .respuesta import Respuesta, campos_de_uso, conteos_de_uso, error_de_http, limpiar
from .secretos import Llave, ocultar

BASE = "https://api.openai.com/v1"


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
    proveedor = "openai"
    nombre = "OpenAI"

    def __init__(self, llave: Llave, *, http: httpx.Client | None = None, base_url: str = BASE,
                 espera_max_s: float = 20.0):
        self._llave = llave
        self.http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(espera_max_s, connect=5.0))

    def armar(self, **datos) -> dict:
        return armar_peticion(**datos)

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
        # 401/403: key mala; 404: el modelo no existe (para esta cuenta); 429 sin cuota: no hay saldo.
        return error_de_http(r, lambda estado, codigo: estado in (401, 403, 404)
                             or (estado == 429 and codigo == "insufficient_quota"))

    def _entender(self, cuerpo: dict, estado_http: int) -> Respuesta:
        if not isinstance(cuerpo, dict):
            return Respuesta("json_invalido", http_estado=estado_http, detalle="respuesta_no_es_objeto")
        uso = cuerpo.get("usage") or {}
        detalle = uso.get("input_tokens_details") or {}
        base = dict(http_estado=estado_http, entrada=int(uso.get("input_tokens") or 0),
                    cacheados=int(detalle.get("cached_tokens") or 0),
                    escritos=int(detalle.get("cache_write_tokens") or 0),
                    salida=int(uso.get("output_tokens") or 0),
                    extra={"campos_de_uso": campos_de_uso(uso), "conteos_de_uso": conteos_de_uso(uso)})
        # La entrada ya incluye lo cacheado y lo escrito en la caché (la documentación de OpenAI lo muestra: 15 000 =
        # 12 000 leídos + 3 000 escritos). Nunca se cobra más que la entrada: si la API trajera de más, lo que sobre se descarta.
        base["cacheados"] = min(base["cacheados"], base["entrada"])
        base["escritos"] = min(base["escritos"], base["entrada"] - base["cacheados"])
        if cuerpo.get("status") == "incomplete":
            razon = (cuerpo.get("incomplete_details") or {}).get("reason")
            return Respuesta("incompleto", detalle=f"incompleto:{limpiar(razon or '?')}", **base)
        if cuerpo.get("status") not in (None, "completed"):
            return Respuesta("json_invalido", detalle=f"status:{limpiar(cuerpo.get('status'), 30)}",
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
