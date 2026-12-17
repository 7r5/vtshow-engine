"""Una Model API de Meta de mentiras, para probar el Cerebro con Muse Ember sin gastar ni un centavo.

Igual que `OpenAIFalso`: es el servidor, no un doble de la clase. El Cerebro real arma su petición HTTP, la manda
por un `httpx` con transporte falso y recibe una respuesta con la forma de Chat Completions de Meta. Y exige el
contrato que dice la documentación de Meta (dev.meta.ai, 2026-12-16): sin la key correcta, con `max_output_tokens`
en lugar de `max_completion_tokens`, con `reasoning_effort` ausente o «none», con `store`, `stop`, `n`... o con un
esquema que no cumpla su modo estricto, responde 400 como el de verdad.

Lo que NO prueba es que Meta se comporte así hoy: eso solo lo confirma `vtshow cerebro probar --perfil ember` con la
key real, y la primera prueba real (2026-12-17) ya confirmó la forma de `usage`, la caché y el esquema con anyOf.
Lo que sigue sin comprobar (el `finish_reason` de un rechazo) está en `docs/decisiones.md`.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

import httpx

from ..cerebro.cliente_meta import BASE, ClienteMeta
from ..cerebro.esquema import estricto_valido_meta
from ..cerebro.secretos import Llave
from ..personajes.paquete import RAZONAMIENTOS_META
from .openai_falso import OpenAIFalso

LLAVE_DE_PRUEBA = "LLM_0000000000000000_prueba0123456789abcdef"
# Lo que este endpoint rechaza con 400 aunque OpenAI lo acepte.
NO_SOPORTADOS = ("stop", "n", "logit_bias", "prediction", "modalities", "audio", "web_search_options",
                 "frequency_penalty", "presence_penalty", "text", "input", "store", "max_output_tokens", "max_tokens")


@dataclass
class MetaFalso(OpenAIFalso):
    llave_valida: str = LLAVE_DE_PRUEBA
    modelos: tuple[str, ...] = ("muse-ember-1.1", "muse-ember-1.0")
    razonamiento_tokens: int = 0         # tokens de razonamiento que «gasta» cada llamada
    razonamiento_aparte: bool = False    # False: dentro de completion_tokens (lo que se vio con la key real)

    # ── el cliente ────────────────────────────────────────────────

    def cliente(self, llave: Llave | None = None, **kw) -> ClienteMeta:
        http = httpx.Client(transport=self.transporte(), base_url=BASE)
        return ClienteMeta(llave or Llave(self.llave_valida), http=http, **kw)

    # ── el servidor ───────────────────────────────────────────────

    @staticmethod
    def partes(cuerpo: dict) -> tuple[str, str]:
        return cuerpo["messages"][0]["content"], cuerpo["messages"][1]["content"]

    @staticmethod
    def _error(estado: int, codigo: str, mensaje: str, tipo: str | None = None, **cab) -> httpx.Response:
        # El sobre de errores de Meta: type es la familia y code el motivo concreto.
        return httpx.Response(estado, headers=cab, json={"error": {"message": mensaje, "type": tipo or codigo,
                                                                  "param": None, "code": codigo}})

    def _manejar(self, req: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(req.content or b"{}")
        self.cabeceras.append(dict(req.headers))
        self.peticiones.append(cuerpo)
        if req.url.path != "/v1/chat/completions" or req.method != "POST":
            return httpx.Response(404)                       # una ruta que no existe: cuerpo vacío
        if req.headers.get("authorization") != f"Bearer {self.llave_valida}":
            return self._error(401, "invalid_api_key", f"Invalid API key: {self._pista(req)}", "authentication_error")
        falla = self.fallas.popleft() if self.fallas else None
        if falla == "timeout":
            raise httpx.ReadTimeout("tiempo agotado", request=req)
        if falla == "red":
            raise httpx.ConnectError("sin red", request=req)
        if falla == "http500":
            return self._error(500, "internal_error", "falló del lado de Meta", "server_error")
        if falla == "http503":
            return self._error(503, "service_overloaded", "sobrecargado", "server_error")
        if falla == "http504":
            return self._error(504, "gateway_timeout", "tardó demasiado", "gateway_timeout")
        if falla == "http429":
            return self._error(429, "rate_limit_exceeded", "demasiado rápido", "rate_limit_error",
                               **{"retry-after": "2"})
        if falla == "sin_saldo":
            return self._error(402, "billing_not_configured", "sin saldo ni facturación", "billing_error")
        if falla == "http401":
            return self._error(401, "invalid_api_key", f"Invalid API key: {self._pista(req)}", "authentication_error")
        if falla == "http400":
            return self._error(400, "invalid_request", f"mala petición: {json.dumps(cuerpo)[:80]}",
                               "invalid_request_error")
        problemas = self._contrato(cuerpo)
        if problemas:
            return self._error(400, "invalid_request", "; ".join(problemas), "invalid_request_error")
        return self._contestar(cuerpo, falla)

    def _contrato(self, c: dict) -> list[str]:
        p = []
        if c.get("model") not in self.modelos:
            p.append(f"el modelo {c.get('model')!r} no existe")
        mensajes = c.get("messages")
        if not (isinstance(mensajes, list) and [m.get("role") for m in mensajes] == ["developer", "user"]):
            p.append("messages debe ser [developer, user]")
        formato = c.get("response_format") or {}
        js = formato.get("json_schema") or {}
        if formato.get("type") != "json_schema" or js.get("strict") is not True or not js.get("name"):
            p.append("response_format debe ser json_schema con name y strict: true")
        p.extend(f"esquema: {m}" for m in estricto_valido_meta(js.get("schema") or {}))
        for campo in NO_SOPORTADOS:
            if campo in c:
                p.append(f"«{campo}» no se admite en este endpoint")
        if not isinstance(c.get("max_completion_tokens"), int) or c["max_completion_tokens"] <= 0:
            p.append("falta max_completion_tokens")
        if c.get("reasoning_effort") not in RAZONAMIENTOS_META:
            p.append("reasoning_effort debe ser uno de minimal, low, medium, high, xhigh, max: «none» no se admite "
                     "en un modelo que razona y sin él piensa al máximo")
        if not c.get("prompt_cache_key"):
            p.append("falta prompt_cache_key")
        return p

    def _contestar(self, c: dict, falla: str | None) -> httpx.Response:
        fijo, variable = self.partes(c)
        salida = json.dumps(self._decidir(variable, formato=c["response_format"]), ensure_ascii=False)
        if falla == "json_malo":
            salida = salida[:-3]
        t_fijo, t_total = len(fijo) // 4, (len(fijo) + len(variable)) // 4
        huella = hashlib.sha256(fijo.encode()).hexdigest()
        cacheados = (t_fijo // 128) * 128 if huella in self._fijos_vistos and t_fijo >= 1024 else 0
        self._fijos_vistos.add(huella)
        t_salida = len(salida) // 4 + 12
        razon_dentro = 0 if self.razonamiento_aparte else self.razonamiento_tokens
        mensaje: dict = {"role": "assistant", "content": salida}
        fin = "stop"
        if falla == "refusal":
            mensaje = {"role": "assistant", "content": None, "refusal": "No puedo ayudar con eso."}
        elif falla == "sin_texto":
            mensaje = {"role": "assistant", "content": ""}
        elif falla == "incompleto":
            fin = "length"
        elif falla == "content_filter":
            fin = "content_filter"
        cuerpo = {"id": f"chatcmpl-{len(self.peticiones)}", "object": "chat.completion", "model": c["model"],
                  "choices": [{"index": 0, "message": mensaje, "finish_reason": fin}],
                  "usage": {"prompt_tokens": t_total, "completion_tokens": t_salida + razon_dentro,
                            "total_tokens": t_total + t_salida + self.razonamiento_tokens,
                            "prompt_tokens_details": {"cached_tokens": cacheados},
                            "completion_tokens_details": {"reasoning_tokens": self.razonamiento_tokens}}}
        return httpx.Response(200, json=cuerpo)
