"""El libro del gasto en el LLM y sus topes.

Cada llamada HTTP al LLM deja una fila en `consumo_llm`, salga bien o mal: un
intento fallido también cuenta contra el ritmo, porque un ciclo que insiste en
vacío fue justo lo que pasó el 2026-12-14 (8,515 llamadas, ~$8.50 de un tope de
$50, descubiertas por los correos de gasto). El Cerebro pregunta aquí si puede
llamar ANTES de cada llamada; los topes viven en la base del personaje, así que
reiniciar nada los borra.

Todo se cuenta en micro-dólares (1 000 000 = 1 USD): enteros, sin errores de
redondeo, y el cálculo siempre redondea hacia arriba (nunca se subestima).
El costo lo calcula el Núcleo con los precios de `cerebro.yaml`; el cliente solo
dice cuántos tokens usó.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import TYPE_CHECKING

from ..errores import InvarianteRota, Rechazado
from ..reloj import HORA, MINUTO

if TYPE_CHECKING:
    from ..personajes.paquete import Precio
    from .personaje import NucleoPersonaje

PROPOSITOS = ("turno", "redaccion", "prueba")
RESULTADOS = ("ok", "incompleto", "rechazo_del_modelo", "json_invalido", "error_http", "error_red")
MICRO = 1_000_000
LLAVE = re.compile(r"(?:sk-|LLM_\d+_)[A-Za-z0-9_\-]{8,}")   # la forma de una API key (OpenAI: sk-..., Meta: LLM_<n>_...): nunca se guarda ni se muestra


def usd_a_micro(usd: float) -> int:
    return round(usd * MICRO)


def micro_a_usd(micro: int) -> float:
    return micro / MICRO


def costo_microusd(precio: "Precio", *, entrada: int, cacheados: int, salida: int, escritos: int = 0) -> int:
    """Lo que cuesta una llamada. `entrada` incluye los cacheados y los escritos en la caché (OpenAI los cobra más
    caros que la entrada normal: 1.25×, #36); `salida` incluye el razonamiento."""
    if cacheados < 0 or escritos < 0 or cacheados + escritos > entrada:
        raise ValueError("los tokens cacheados y los escritos en la caché son parte de los de entrada")
    return math.ceil((entrada - cacheados - escritos) * precio.entrada + cacheados * precio.cacheada
                     + escritos * precio.escritura + salida * precio.salida)


def cota_de_costo(precio: "Precio", *, entrada_estimada: int, salida_maxima: int) -> int:
    """Lo máximo que puede costar una llamada: sin lectura de caché, con TODA la entrada escrita en la caché (si escribir
    cuesta más que la entrada normal, ese es el peor caso) y con toda la salida permitida."""
    peor_entrada = max(precio.entrada, precio.escritura)
    return math.ceil(entrada_estimada * peor_entrada + salida_maxima * precio.salida)


def _inicio_de_dia(p: "NucleoPersonaje", ahora: int) -> int:
    local = datetime.fromtimestamp(ahora / 1000, p.paquete.tz)
    return int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def _inicio_de_mes(p: "NucleoPersonaje", ahora: int) -> int:
    local = datetime.fromtimestamp(ahora / 1000, p.paquete.tz)
    return int(local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def gastado_desde(p: "NucleoPersonaje", desde: int) -> int:
    return p.db.valor("SELECT COALESCE(SUM(costo_microusd), 0) FROM consumo_llm WHERE creado_en >= ?", (desde,))


def llamadas_desde(p: "NucleoPersonaje", desde: int) -> int:
    return p.db.valor("SELECT COUNT(*) FROM consumo_llm WHERE creado_en >= ?", (desde,))


def registrar(p: "NucleoPersonaje", *, proposito: str, modelo: str, resultado: str, http_estado: int | None = None,
              entrada: int = 0, cacheados: int = 0, salida: int = 0, escritos: int = 0, detalle: str | None = None) -> dict:
    """Anota una llamada. El costo lo pone el Núcleo, no el cliente."""
    if proposito not in PROPOSITOS:
        raise Rechazado("proposito_invalido", f"«{proposito}» no es un propósito; usa {', '.join(PROPOSITOS)}")
    if resultado not in RESULTADOS:
        raise Rechazado("resultado_invalido", f"«{resultado}» no es un resultado; usa {', '.join(RESULTADOS)}")
    precio = p.paquete.cerebro.precios.get(modelo)
    if precio is None:
        raise InvarianteRota("modelo_sin_precio", f"«{modelo}» no tiene precio en cerebro.yaml: no se puede llevar el gasto")
    if min(entrada, cacheados, salida, escritos) < 0 or cacheados + escritos > entrada:
        raise Rechazado("tokens_invalidos", "los tokens no pueden ser negativos y los cacheados y los escritos en la caché "
                                            "son parte de la entrada")
    costo = costo_microusd(precio, entrada=entrada, cacheados=cacheados, salida=salida, escritos=escritos)
    cur = p.db.ejecutar(
        "INSERT INTO consumo_llm (creado_en, proposito, modelo, resultado, http_estado, entrada_tokens, "
        " cacheados_tokens, escritos_tokens, salida_tokens, costo_microusd, detalle) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (p.reloj.ahora(), proposito, modelo, resultado, http_estado, entrada, cacheados, escritos, salida, costo,
         LLAVE.sub("«key»", detalle)[:300] if detalle else None))
    _avisar_si_se_acerca(p)
    return {"id": cur.lastrowid, "costo_microusd": costo}


def _avisar_si_se_acerca(p: "NucleoPersonaje") -> None:
    cfg = p.paquete.cerebro.presupuesto
    ahora = p.reloj.ahora()
    for nombre, desde, tope_usd in (("diario", _inicio_de_dia(p, ahora), cfg.diario_usd),
                                    ("mensual", _inicio_de_mes(p, ahora), cfg.mensual_usd)):
        tope = usd_a_micro(tope_usd)
        gastado = gastado_desde(p, desde)
        if gastado >= tope:
            p.salud.alarma("presupuesto", "critica",
                           f"el Cerebro llegó al tope {nombre} de OpenAI (${micro_a_usd(gastado):.2f} de ${tope_usd:.2f}): "
                           "no vuelve a llamar hasta el siguiente periodo", clave=f"presupuesto-{nombre}-tope-{desde}")
        elif gastado >= tope * cfg.alarma_en:
            p.salud.alarma("presupuesto", "aviso",
                           f"el Cerebro lleva ${micro_a_usd(gastado):.2f} de ${tope_usd:.2f} del tope {nombre} de OpenAI",
                           clave=f"presupuesto-{nombre}-aviso-{desde}")


def estado(p: "NucleoPersonaje", estimado_microusd: int = 0) -> dict:
    """¿Puede el Cerebro llamar ahora? `estimado_microusd` es lo máximo que costaría la llamada que quiere hacer."""
    cfg = p.paquete.cerebro.presupuesto
    ahora = p.reloj.ahora()
    dia, mes = gastado_desde(p, _inicio_de_dia(p, ahora)), gastado_desde(p, _inicio_de_mes(p, ahora))
    tope_dia, tope_mes = usd_a_micro(cfg.diario_usd), usd_a_micro(cfg.mensual_usd)
    ultimo_minuto = p.db.todos("SELECT creado_en FROM consumo_llm WHERE creado_en > ? ORDER BY creado_en",
                               (ahora - MINUTO,))
    ultima_hora = p.db.todos("SELECT creado_en FROM consumo_llm WHERE creado_en > ? ORDER BY creado_en",
                             (ahora - HORA,))
    permitido, motivo, espera = True, None, None
    # `>=`: llegar al tope ya es no poder gastar más (con `>` el manager vería «permitido» en el centavo exacto).
    if dia + estimado_microusd >= tope_dia:
        permitido, motivo = False, "tope_diario"
        espera = _inicio_de_dia(p, _inicio_de_dia(p, ahora) + 30 * HORA) - ahora   # la próxima medianoche
    elif mes + estimado_microusd >= tope_mes:
        permitido, motivo = False, "tope_mensual"
    elif len(ultimo_minuto) >= cfg.llamadas_por_minuto:
        permitido, motivo = False, "ritmo_por_minuto"
        espera = ultimo_minuto[0]["creado_en"] + MINUTO - ahora
    elif len(ultima_hora) >= cfg.llamadas_por_hora:
        permitido, motivo = False, "ritmo_por_hora"
        espera = ultima_hora[0]["creado_en"] + HORA - ahora
    return {
        "modelo": p.paquete.cerebro.modelo,
        "permitido": permitido, "motivo": motivo, "reintentar_en_ms": espera,
        "gastado_hoy_microusd": dia, "tope_diario_microusd": tope_dia,
        "gastado_mes_microusd": mes, "tope_mensual_microusd": tope_mes,
        "llamadas_ultimo_minuto": len(ultimo_minuto), "llamadas_ultima_hora": len(ultima_hora),
    }


def resumen(p: "NucleoPersonaje") -> dict:
    """Lo que el manager quiere ver: cuánto va, contra qué tope y en qué se fue hoy (sin texto de nadie)."""
    base = estado(p)
    desde = _inicio_de_dia(p, p.reloj.ahora())
    hoy = [dict(f) for f in p.db.todos(
        "SELECT proposito, resultado, COUNT(*) AS llamadas, SUM(costo_microusd) AS costo_microusd, "
        "  SUM(entrada_tokens) AS entrada_tokens, SUM(cacheados_tokens) AS cacheados_tokens, "
        "  SUM(escritos_tokens) AS escritos_tokens, SUM(salida_tokens) AS salida_tokens "
        "FROM consumo_llm WHERE creado_en >= ? GROUP BY proposito, resultado ORDER BY proposito, resultado", (desde,))]
    return {**base, "gastado_hoy_usd": micro_a_usd(base["gastado_hoy_microusd"]),
            "gastado_mes_usd": micro_a_usd(base["gastado_mes_microusd"]),
            "precios_al": p.paquete.cerebro.precios_al, "hoy": hoy}
