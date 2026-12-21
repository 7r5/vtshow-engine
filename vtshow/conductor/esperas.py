"""Cuánto tarda en arrancar cada canción (issue #133): se anota una línea por canción y se resume para decidir
`espera_canto_ms` con números de la red real y no a ojo.

El Conductor anota, por cada paso «cantar», cuánto pasó desde que mandó `cantar` hasta que la página dijo «reproduciendo»
(`arranque_ms`) y desde que mandó precargar la mezcla, al tomar la tarea (`desde_precarga_ms`), con la espera que tenía
(`espera_ms`) y si arrancó o se agotó. La resolución es la del sondeo del Conductor (250 ms por defecto): la página no
avisa «ya bajé la mezcla», el Conductor la sondea.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path

log = logging.getLogger("vtshow.conductor")

SOBRA_BAJO_PCT = 20       # p95 por debajo de esto: la espera está muy holgada y se puede bajar
FALTA_ALTO_PCT = 60       # p95 por encima de esto: la espera queda corta cuando la red tarda; subirla o precargar antes


class RegistroEsperas:
    """Un archivo JSONL al que se le agrega una línea por canción. Si no se puede escribir se avisa una vez y el show sigue."""

    def __init__(self, ruta: Path | str):
        self.ruta = Path(ruta)
        self._avisado = False

    def __call__(self, registro: dict) -> None:
        try:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            with self.ruta.open("a", encoding="utf-8") as f:
                f.write(json.dumps(registro, ensure_ascii=False, sort_keys=True) + "\n")
        except OSError as e:
            if not self._avisado:
                self._avisado = True
                log.warning("no se pudo anotar la espera de la canción en %s (%s); el show sigue", self.ruta, type(e).__name__)


def leer(ruta: Path | str) -> list[dict]:
    """Los registros del archivo; una línea rota o a medias (el pod pudo caer escribiendo) se salta."""
    registros = []
    for linea in Path(ruta).read_text("utf-8").splitlines():
        try:
            r = json.loads(linea)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("arranque_ms"), (int, float)):
            registros.append(r)
    return registros


def percentil(valores: list[float], p: float) -> float:
    """Rango más cercano (sin interpolar): con 10 corridas el p95 es el máximo, que es lo honesto con tan pocas."""
    ordenados = sorted(valores)
    return ordenados[max(0, math.ceil(p / 100 * len(ordenados)) - 1)]


def mediana(valores: list[float]) -> float:
    o = sorted(valores)
    m = len(o) // 2
    return o[m] if len(o) % 2 else (o[m - 1] + o[m]) / 2


def resumir(registros: list[dict], limite_ms: int | None = None) -> dict:
    """mín., mediana, p95 y máx. del arranque; `limite_ms` (por defecto la espera anotada más repetida) fija el veredicto."""
    if not registros:
        return {"n": 0}
    arranques = [float(r["arranque_ms"]) for r in registros]
    if limite_ms is None:
        esperas = [r["espera_ms"] for r in registros if isinstance(r.get("espera_ms"), (int, float))]
        limite_ms = max(set(esperas), key=esperas.count) if esperas else None
    p95 = percentil(arranques, 95)
    res = {"n": len(registros), "minimo_ms": min(arranques), "mediana_ms": mediana(arranques), "p95_ms": p95,
           "maximo_ms": max(arranques), "agotadas": sum(1 for r in registros if r.get("resultado") == "agotada"),
           "limite_ms": limite_ms, "p95_pct": None, "veredicto": "sin límite para comparar"}
    if limite_ms:
        res["p95_pct"] = round(100 * p95 / limite_ms)
        if res["agotadas"] or p95 * 100 > FALTA_ALTO_PCT * limite_ms:        # sin redondear: 60,02 % ya es «corta»
            res["veredicto"] = "corta: subir `espera_canto_ms` o mandar `precargar` antes"
        elif p95 * 100 < SOBRA_BAJO_PCT * limite_ms:
            res["veredicto"] = "holgada: se puede bajar `espera_canto_ms`"
        else:
            res["veredicto"] = "bien: el p95 cabe en la espera con margen"
    return res


def texto(res: dict) -> str:
    if not res["n"]:
        return "Sin canciones anotadas todavía."
    lineas = [f"Arranque de {res['n']} canción(es): mín. {res['minimo_ms']:.0f} ms, mediana {res['mediana_ms']:.0f} ms, "
              f"p95 {res['p95_ms']:.0f} ms, máx. {res['maximo_ms']:.0f} ms; {res['agotadas']} agotada(s)."]
    if res["limite_ms"]:
        lineas.append(f"Con una espera de {res['limite_ms']} ms el p95 es el {res['p95_pct']} %: {res['veredicto']}.")
    else:
        lineas.append(f"{res['veredicto'].capitalize()}.")
    if res["n"] < 10:
        lineas.append(f"Ojo: con menos de 10 canciones ({res['n']}) la cifra todavía no justifica cambiar nada.")
    return "\n".join(lineas)
