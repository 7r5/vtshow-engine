"""Lo que pasó con un intento de llamada al LLM, igual para cualquier proveedor.

Cada cliente (`cliente_openai`, `cliente_meta`) traduce a su manera lo que le contesta su API, pero todos entregan
una `Respuesta` con los mismos resultados del libro del gasto. Así el presupuesto, el corta-circuito y el Núcleo no
saben con quién se habló.

El texto de un error NUNCA se copia a ningún lado (el de un 401 trae un pedazo de la key y el de un 400 puede traer
partes del prompt): solo su código corto.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

import httpx

_CODIGO = re.compile(r"[^a-z0-9_.-]")


@dataclass
class Respuesta:
    """Lo que pasó con un intento. `resultado` usa los nombres del libro del gasto, más «bloqueado» (no se llamó)."""
    resultado: str
    datos: dict | None = None
    http_estado: int | None = None
    entrada: int = 0
    cacheados: int = 0
    escritos: int = 0                  # entrada escrita en la caché del prompt (OpenAI la cobra a 1.25×)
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


def limpiar(valor: object, largo: int = 40) -> str:
    """Un código corto y seguro para el libro: minúsculas, sin espacios ni nada que pudiera traer otra cosa."""
    return _CODIGO.sub("", str(valor).lower())[:largo]


def codigo_corto(cuerpo: object) -> str:
    """`insufficient_quota`, `invalid_api_key`, `rate_limit_exceeded`...: el código, nunca el mensaje."""
    error = cuerpo.get("error") if isinstance(cuerpo, dict) else None
    if isinstance(error, dict):
        for campo in ("code", "type"):
            valor = error.get(campo)
            if isinstance(valor, str) and valor:
                return limpiar(valor, 60) or "error"
    return "error"


def campos_de_uso(uso: object) -> list[str]:
    """Solo los NOMBRES de los campos de uso que devolvió la API (nunca sus valores): `vtshow cerebro probar` los
    muestra para comparar contra lo que el cliente espera, que es lo que no se pudo verificar sin la key real."""
    nombres: list[str] = []

    def recorrer(dato: object, prefijo: str, nivel: int) -> None:
        if not isinstance(dato, dict) or nivel > 3:
            return
        for k, v in dato.items():
            nombre = f"{prefijo}{limpiar(k, 40)}"
            nombres.append(nombre)
            recorrer(v, nombre + ".", nivel + 1)

    recorrer(uso, "", 1)
    return sorted(set(nombres))


def conteos_de_uso(uso: object) -> dict[str, int]:
    """Los CONTEOS de tokens que devolvió la API (números, nunca texto), por su nombre: `vtshow cerebro probar` los
    imprime para ver, con la key real, si el razonamiento viene dentro de la salida o aparte."""
    if not isinstance(uso, dict):
        return {}
    plano: dict[str, object] = {}
    for k, v in uso.items():
        if isinstance(v, dict):
            plano.update(v)
        else:
            plano[k] = v
    nombres = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens",
               "input_tokens", "output_tokens", "cache_write_tokens")
    return {k: int(plano[k]) for k in nombres
            if isinstance(plano.get(k), int) and not isinstance(plano[k], bool) and plano[k] >= 0}


def error_de_http(r: httpx.Response, es_fatal: Callable[[int, str], bool]) -> Respuesta:
    """Un 4xx/5xx convertido en `Respuesta`. `es_fatal(estado, codigo)`: ¿insistir no arregla nada (key mala, sin
    saldo, modelo que no existe)? Un 429 normal trae cuánto esperar en `Retry-After`."""
    try:
        codigo = codigo_corto(r.json())
    except ValueError:
        codigo = "error"
    estado = r.status_code
    fatal = es_fatal(estado, codigo)
    espera = None
    if estado == 429 and not fatal:
        try:
            espera = min(float(r.headers.get("retry-after", "")), 60.0)
        except ValueError:
            espera = None
    return Respuesta("error_http", http_estado=estado, detalle=f"{estado}:{codigo}", fatal=fatal,
                     reintentar_en_s=espera)
