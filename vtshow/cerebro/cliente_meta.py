"""Un intento HTTP contra la Model API de Meta (modelos Muse Ember), con salida estructurada estricta.

Igual que el cliente de OpenAI: UNA llamada, nunca reintenta, y quien decide si se puede llamar y anota el gasto es
`guardia.Llamador`. Aquí solo se arma la petición y se entiende la respuesta.

Contrato (documentación oficial de Meta, dev.meta.ai, revisada el 2026-12-16; se confirma de verdad con
`vtshow cerebro probar --perfil ember`). Se usa Chat Completions porque es el protocolo mejor documentado:

    POST https://api.meta.ai/v1/chat/completions         Authorization: Bearer <key>
    {"model", "messages": [{"role": "developer", ...}, {"role": "user", ...}],
     "response_format": {"type": "json_schema", "json_schema": {"name", "strict": true, "schema"}},
     "max_completion_tokens", "reasoning_effort", "prompt_cache_key", ["temperature"]}

    ← {"choices": [{"message": {"content": "<json>"}, "finish_reason": "stop" | "length" | ...}],
       "usage": {"prompt_tokens", "completion_tokens", "prompt_tokens_details": {"cached_tokens"}}}

Diferencias con OpenAI que ya costaron o costarían un 400, y por eso están fijas aquí y vigiladas por pruebas:

- El tope de salida es `max_completion_tokens` (`max_output_tokens` lo rechaza este endpoint).
- `reasoning_effort` por defecto es `max` en los Ember: sin mandarlo cada llamada piensa al máximo (lento y caro, y
  un 504 si tarda demasiado). `none` da 400 en un modelo que razona. Por eso SIEMPRE se manda uno explícito.
- Los «tipo o null» se escriben con `anyOf` (lo que Meta documenta bajo la raíz), no con una unión de tipos.
- No se manda `store` (no existe en este endpoint; Meta dice que no guarda estado) ni `stop`, `n`, `logit_bias`,
  `frequency_penalty`, `presence_penalty`, `text` ni `input`: todos dan 400.
- Los errores traen `{"error": {"message", "type", "param", "code"}}`; un saldo sin configurar es 402, no 429.

Como en el de OpenAI, el texto de un error NO se copia a ningún lado: solo su código corto.
"""
from __future__ import annotations

import json

import httpx

from ..personajes.paquete import RAZONAMIENTOS_META
from .esquema import anulables_con_anyof
from .respuesta import Respuesta, campos_de_uso, conteos_de_uso, error_de_http, limpiar
from .secretos import Llave, ocultar

BASE = "https://api.meta.ai/v1"


def armar_peticion(*, modelo: str, fijo: str, variable: str, nombre_esquema: str, esquema: dict, max_salida: int,
                   razonamiento: str | None, temperatura: float | None, clave_cache: str) -> dict:
    if razonamiento not in RAZONAMIENTOS_META:
        raise ValueError(f"Meta necesita un reasoning_effort explícito entre {sorted(RAZONAMIENTOS_META)}: sin él "
                         "piensa al máximo y «none» da 400")
    cuerpo: dict = {
        "model": modelo,
        "messages": [{"role": "developer", "content": fijo}, {"role": "user", "content": variable}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": nombre_esquema, "strict": True,
                                        "schema": anulables_con_anyof(esquema)}},
        "max_completion_tokens": max_salida,
        "reasoning_effort": razonamiento,
        "prompt_cache_key": clave_cache,      # junta las llamadas del mismo personaje en la misma caché
    }
    if temperatura is not None:
        cuerpo["temperature"] = temperatura
    return cuerpo


class ClienteMeta:
    proveedor = "meta"
    nombre = "Meta"

    def __init__(self, llave: Llave, *, http: httpx.Client | None = None, base_url: str = BASE,
                 espera_max_s: float = 20.0):
        self._llave = llave
        self.http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(espera_max_s, connect=5.0))

    def armar(self, **datos) -> dict:
        return armar_peticion(**datos)

    def intentar(self, peticion: dict) -> Respuesta:
        try:
            r = self.http.post("/chat/completions",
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
        # 401: key mala; 402: la cuenta no tiene saldo o facturación; 403: sin permiso; 404: el modelo no existe.
        # 429 y 5xx pasan: se esperan (429 con su `Retry-After`) y el corta-circuito cuenta las que se repiten.
        # Un 504 es una llamada que tardó demasiado: insistir igual tardaría igual, y también lo cuenta el corta-circuito.
        return error_de_http(r, lambda estado, codigo: estado in (401, 402, 403, 404))

    def _entender(self, cuerpo: dict, estado_http: int) -> Respuesta:
        if not isinstance(cuerpo, dict):
            return Respuesta("json_invalido", http_estado=estado_http, detalle="respuesta_no_es_objeto")
        uso = cuerpo.get("usage") or {}
        conteos = conteos_de_uso(uso)
        base = dict(http_estado=estado_http, entrada=int(uso.get("prompt_tokens") or 0),
                    cacheados=int((uso.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
                    salida=int(uso.get("completion_tokens") or 0),
                    extra={"campos_de_uso": campos_de_uso(uso), "conteos_de_uso": conteos})
        base["cacheados"] = min(base["cacheados"], base["entrada"])
        # El razonamiento se cobra como salida. Confirmado con la llamada real del 2026-12-17 y con la doc
        # oficial de Meta (issue #37, 2026-12-21): `reasoning_tokens` viene DENTRO de `completion_tokens`, así
        # que la suma de abajo queda como red de seguridad SIN USO con la contabilidad actual de Meta: solo
        # sumaría si un día el total superara entrada + salida justo por los tokens de razonamiento (que
        # vinieran aparte). Nunca se cuenta doble.
        razonado = conteos.get("reasoning_tokens", 0)
        if razonado and conteos.get("total_tokens", 0) - base["entrada"] - base["salida"] >= razonado:
            base["salida"] += razonado
        elecciones = cuerpo.get("choices")
        if not (isinstance(elecciones, list) and elecciones and isinstance(elecciones[0], dict)):
            return Respuesta("json_invalido", detalle="sin_choices", **base)
        eleccion = elecciones[0]
        mensaje = eleccion.get("message") if isinstance(eleccion.get("message"), dict) else {}
        fin = eleccion.get("finish_reason")
        if fin == "length":                       # se acabó `max_completion_tokens` (razonando o escribiendo)
            return Respuesta("incompleto", detalle="incompleto:length", **base)
        if mensaje.get("refusal") or fin == "content_filter":
            return Respuesta("rechazo_del_modelo", detalle="refusal" if mensaje.get("refusal") else "content_filter",
                             **base)
        texto = mensaje.get("content")
        if not isinstance(texto, str) or not texto.strip():
            return Respuesta("json_invalido", detalle="sin_texto", **base)
        if fin not in (None, "stop"):
            return Respuesta("json_invalido", detalle=f"finish:{limpiar(fin, 30)}", **base)
        try:
            datos = json.loads(texto)
        except ValueError:
            return Respuesta("json_invalido", detalle="no_es_json", **base)
        if not isinstance(datos, dict):
            return Respuesta("json_invalido", detalle="no_es_objeto", **base)
        return Respuesta("ok", datos=datos, **base)
