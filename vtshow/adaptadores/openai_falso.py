"""Un OpenAI de mentiras para probar el Cerebro de punta a punta sin gastar ni un centavo.

Es el servidor, no un doble de la clase: el Cerebro real arma su petición HTTP, la manda por un `httpx` con
transporte falso y recibe una respuesta con la forma de la API de Respuestas. Así se prueba todo lo que sí es
nuestro: el cuerpo de la petición, la salida estructurada, la autenticación, los tokens y la caché, los errores.

El servidor FALSO también exige el contrato de la API (la parte que revisé en la documentación): sin la key
correcta, sin `strict: true`, sin `store: false`, sin tope de salida o con un esquema que no cumpla el modo
estricto, responde 400 como el de verdad. Si el Cerebro cambia y rompe el contrato, sus pruebas lo ven.

Lo que NO prueba es que OpenAI se comporte así hoy: eso solo lo confirma `vtshow cerebro probar` con la key real.
"""
from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field

import httpx

from ..cerebro.cliente_openai import BASE, ClienteOpenAI
from ..cerebro.esquema import estricto_valido
from ..cerebro.secretos import Llave
from .falsos import LLMFalso, _frase

LLAVE_DE_PRUEBA = "sk-prueba-0123456789abcdefghij"
FALLAS = ("http500", "http429", "sin_saldo", "http401", "http400", "timeout", "red", "refusal", "incompleto",
          "json_malo", "sin_texto")


@dataclass
class OpenAIFalso:
    llave_valida: str = LLAVE_DE_PRUEBA
    modelos: tuple[str, ...] = ("gpt-6-luna", "gpt-4o-mini")
    fallas: deque = field(default_factory=deque)        # una por petición, en orden; None = sin falla
    llm: LLMFalso = field(default_factory=LLMFalso)
    peticiones: list[dict] = field(default_factory=list)    # el cuerpo de cada petición recibida
    cabeceras: list[dict] = field(default_factory=list)
    texto_fijo: str | None = None                       # si se pone, el «modelo» siempre responde esto (en hablar)
    redaccion_fija: str | None = None                   # ídem para las redacciones (p. ej. sin el nombre que piden)
    siempre_callar: bool = False                        # el «modelo» decide no decir nada
    _fijos_vistos: set = field(default_factory=set)

    # ── el cliente ────────────────────────────────────────────────

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._manejar)

    def cliente(self, llave: Llave | None = None, **kw) -> ClienteOpenAI:
        http = httpx.Client(transport=self.transporte(), base_url=BASE)
        return ClienteOpenAI(llave or Llave(self.llave_valida), http=http, **kw)

    # ── el servidor ───────────────────────────────────────────────

    @staticmethod
    def partes(cuerpo: dict) -> tuple[str, str]:
        """(la parte fija, la parte variable) de una petición: las pruebas y la simulación no necesitan saber
        cómo la arma cada proveedor."""
        return cuerpo["input"][0]["content"], cuerpo["input"][1]["content"]

    @staticmethod
    def _error(estado: int, codigo: str, mensaje: str, **cab) -> httpx.Response:
        return httpx.Response(estado, headers=cab, json={"error": {"message": mensaje, "type": codigo, "code": codigo}})

    def _manejar(self, req: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(req.content or b"{}")
        self.cabeceras.append(dict(req.headers))
        self.peticiones.append(cuerpo)
        if req.url.path != "/v1/responses" or req.method != "POST":
            return self._error(404, "not_found", "ruta desconocida")
        if req.headers.get("authorization") != f"Bearer {self.llave_valida}":
            # El de verdad repite un pedazo de la key en el mensaje; el Cerebro no debe copiarlo a ningún lado.
            return self._error(401, "invalid_api_key", f"Incorrect API key provided: {self._pista(req)}")
        falla = self.fallas.popleft() if self.fallas else None
        if falla == "timeout":
            raise httpx.ReadTimeout("tiempo agotado", request=req)
        if falla == "red":
            raise httpx.ConnectError("sin red", request=req)
        if falla == "http500":
            return self._error(500, "server_error", "falló del lado de OpenAI")
        if falla == "http429":
            return self._error(429, "rate_limit_exceeded", "demasiado rápido", **{"retry-after": "2"})
        if falla == "sin_saldo":
            return self._error(429, "insufficient_quota", "sin saldo")
        if falla == "http401":
            return self._error(401, "invalid_api_key", f"Incorrect API key provided: {self._pista(req)}")
        if falla == "http400":
            return self._error(400, "invalid_request_error", f"mala petición: {json.dumps(cuerpo)[:80]}")
        problemas = self._contrato(cuerpo)
        if problemas:
            return self._error(400, "invalid_request_error", "; ".join(problemas))
        return self._contestar(cuerpo, falla)

    @staticmethod
    def _pista(req: httpx.Request) -> str:
        enviada = req.headers.get("authorization", "").removeprefix("Bearer ")
        return f"{enviada[:12]}***{enviada[-4:]}"

    def _contrato(self, c: dict) -> list[str]:
        p = []
        if c.get("model") not in self.modelos:
            p.append(f"el modelo {c.get('model')!r} no existe")
        entrada = c.get("input")
        if not (isinstance(entrada, list) and [m.get("role") for m in entrada] == ["developer", "user"]):
            p.append("input debe ser [developer, user]")
        formato = (c.get("text") or {}).get("format") or {}
        if formato.get("type") != "json_schema" or formato.get("strict") is not True or not formato.get("name"):
            p.append("text.format debe ser json_schema con name y strict: true")
        p.extend(f"esquema: {m}" for m in estricto_valido(formato.get("schema") or {}))
        if c.get("store") is not False:
            p.append("store debe ser false")
        if not isinstance(c.get("max_output_tokens"), int) or c["max_output_tokens"] <= 0:
            p.append("falta max_output_tokens")
        if "reasoning" in c and "effort" not in c["reasoning"]:
            p.append("reasoning necesita effort")
        return p

    def _contestar(self, c: dict, falla: str | None) -> httpx.Response:
        fijo, variable = self.partes(c)
        salida = json.dumps(self._decidir(variable, formato=c["text"]["format"]), ensure_ascii=False)
        if falla == "json_malo":
            salida = salida[:-3]
        # Tokens: ~4 caracteres por token (el Cerebro estima 3: nunca subestima). La caché se activa cuando el
        # comienzo (lo fijo) ya se vio y pasa de 1 024 tokens, redondeada a bloques de 128.
        t_fijo, t_total = len(fijo) // 4, (len(fijo) + len(variable)) // 4
        huella = hashlib.sha256(fijo.encode()).hexdigest()
        cacheados = (t_fijo // 128) * 128 if huella in self._fijos_vistos and t_fijo >= 1024 else 0
        self._fijos_vistos.add(huella)
        # Lo que NO se leyó de la caché y cabe en bloques de 128 se ESCRIBE en ella (la API real lo trae aparte en
        # `cache_write_tokens` y lo cobra a 1.25×: #36). La primera llamada escribe casi todo; las siguientes, la parte variable.
        escritos = max((t_total // 128) * 128 - cacheados, 0) if t_total >= 1024 else 0
        t_salida = len(salida) // 4 + 12
        uso = {"input_tokens": t_total,
               "input_tokens_details": {"cached_tokens": cacheados, "cache_write_tokens": escritos},
               "output_tokens": t_salida, "output_tokens_details": {"reasoning_tokens": 12},
               "total_tokens": t_total + t_salida}
        contenido: list[dict] = [{"type": "output_text", "text": salida, "annotations": []}]
        estado = "completed"
        if falla == "refusal":
            contenido = [{"type": "refusal", "refusal": "No puedo ayudar con eso."}]
        elif falla == "sin_texto":
            contenido = []
        elif falla == "incompleto":
            estado = "incomplete"
        cuerpo = {"id": f"resp_{len(self.peticiones)}", "object": "response", "status": estado, "model": c["model"],
                  "output": [{"type": "reasoning", "id": "rs_1", "summary": []},
                             {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                              "content": contenido}],
                  "usage": uso}
        if estado == "incomplete":
            cuerpo["incomplete_details"] = {"reason": "max_output_tokens"}
        return httpx.Response(200, json=cuerpo)

    # ── lo que «piensa» el modelo ─────────────────────────────────

    def _decidir(self, variable: str, formato: dict) -> dict:
        tipo, _, resto = variable.partition("\n")
        datos = json.loads(resto)
        if tipo == "LLAMADA: redaccion":
            return {"texto": self.redaccion_fija if self.redaccion_fija is not None
                    else self.llm.redactar(datos["redaccion"])}
        mensajes = [m for m in datos.get("mensajes", []) if not m.get("es_emote")]
        base = {"accion": "callar", "texto": None, "emocion": None, "tarjeta": None, "atiende": [], "ignora": [],
                "continua": None, "enlace": None}
        if datos.get("canto") is not None:
            if not mensajes:
                return base
            m = mensajes[0]
            return {**base, "accion": "texto", "texto": f"{m['nombre']}, ya te contesto: {_frase(m['id'])[:60]}",
                    "atiende": [m["id"]]}
        trabajo = datos.get("trabajo", {})
        if self.siempre_callar:
            return base
        if self.texto_fijo is not None and trabajo.get("tipo") == "mensajes" and datos.get("mensajes"):
            return {**base, "accion": "hablar", "texto": self.texto_fijo, "atiende": [datos["mensajes"][0]["id"]]}
        if trabajo.get("tipo") == "tema":
            tema = datos.get("tema_manager") or {}
            return {**base, "accion": "hablar",
                    "texto": f"Sobre {tema.get('tema', 'eso')}: {_frase(tema.get('id', 0) * 1000 + len(self.peticiones))}"}
        propuesta = self.llm.generar(datos)
        if not propuesta:
            return base
        return {**base, "accion": "hablar", "texto": propuesta["texto"], "atiende": propuesta.get("atiende") or [],
                "continua": propuesta.get("continua"), "emocion": propuesta.get("emocion")}
