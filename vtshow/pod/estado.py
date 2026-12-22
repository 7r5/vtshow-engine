"""El estado vivo de una medición del pod: `estado.json`, en la misma carpeta que los datos crudos.

    vtshow pod estado /medicion/2026-12-21

Hasta #160 el runner de medición era una caja negra: mientras medía no había ningún estado
programático que consultar, y quien preguntaba «¿ya empezó? ¿en qué minuto va?» solo podía decir
«el agente sigue activo» o ir a leer `meta.json` y los mtimes a mano por SSH. Pasó el 2026-12-21
con la prueba de 45 min del #116: el reloj arrancó 22:32 y la única forma de saberlo fue esa.

Esto lo arregla el propio runner, sin agentes y sin sondeos externos: `medir.correr` crea el
archivo al preparar la carpeta, **antes** de arrancar el reloj (fase `preparando`), lo actualiza
en cada ciclo de muestra con el último dato medido, y al terminar o fallar deja la fase final; el
veredicto lo sella `informe` en el mismo archivo cuando lo calcula. El lector es el subcomando
`vtshow pod estado`: una sola lectura responde fase, minuto, fin estimado y si el runner sigue
vivo o se quedó congelado.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

PREPARANDO = "preparando"
CALENTANDO = "calentando"
MIDIENDO = "midiendo"
TERMINADO = "terminado"
ERROR = "error"
EN_CURSO = (PREPARANDO, CALENTANDO, MIDIENDO)

# Ciclos de muestra seguidos sin actualizar: pasado eso, el runner se da por congelado.
# Un ciclo solo no basta para decirlo: una muestra puede tardar (la sonda y el desfase leen el
# stream durante segundos) y el aviso saldría falso en vez de tarde.
CICLOS_PARA_CONGELADO = 3


class Estado:
    """El `estado.json` de una medición: lo escribe el runner de `medir`, nadie más."""

    def __init__(self, carpeta: Path, *, duracion_ms: int, muestra_ms: int, calentamiento_ms: int = 0,
                 log: str = "medir.log"):
        self.ruta = Path(carpeta) / "estado.json"
        self._duracion_ms = duracion_ms
        self._calentamiento_ms = calentamiento_ms
        self._inicio_ms: int | None = None
        self.datos: dict[str, Any] = {
            "fase": PREPARANDO,
            "inicio_epoch_ms": None,
            "duracion_s": duracion_ms // 1000,
            "calentamiento_s": calentamiento_ms // 1000,
            "muestra_s": muestra_ms // 1000,
            "transcurrido_s": 0,
            "fin_estimado_epoch_ms": None,
            "log": log,
            "actualizado_epoch_ms": None,
            "ultimo_dato": None,
            "veredicto": None,
            "error": None,
        }

    # ── escritura ───────────────────────────────────────────────────
    def _guardar(self, ahora_ms: int) -> None:
        self.datos["actualizado_epoch_ms"] = ahora_ms
        if self._inicio_ms is not None:
            self.datos["transcurrido_s"] = max(0, (ahora_ms - self._inicio_ms) // 1000)
        tmp = self.ruta.parent / (self.ruta.name + ".tmp")
        tmp.write_text(json.dumps(self.datos, indent=2, ensure_ascii=False), "utf-8")
        os.replace(tmp, self.ruta)          # reemplazo atómico: el lector nunca ve un JSON a medias

    def _fase_en(self, ahora_ms: int) -> str:
        if self._inicio_ms is None:
            return PREPARANDO
        return CALENTANDO if ahora_ms < self._inicio_ms + self._calentamiento_ms else MIDIENDO

    # ── el ciclo de vida, llamado por el runner ─────────────────────
    def preparar(self, ahora_ms: int) -> None:
        """El archivo ya existe, en fase `preparando`, antes de que arranque el reloj."""
        self._guardar(ahora_ms)

    def arrancar(self, inicio_ms: int) -> None:
        """El reloj arrancó: quedan el inicio, el fin estimado y la primera fase de medición."""
        self._inicio_ms = inicio_ms
        self.datos["inicio_epoch_ms"] = inicio_ms
        self.datos["fin_estimado_epoch_ms"] = inicio_ms + self._duracion_ms
        self.datos["fase"] = self._fase_en(inicio_ms)
        self._guardar(inicio_ms)

    def muestra(self, ahora_ms: int, *, muestras: int, escena: dict | None = None, pod: dict | None = None) -> None:
        """Cada ciclo de muestra: el último dato medido, tal como lo vio el runner en esa muestra."""
        ultimo: dict[str, Any] = {"epoch_ms": ahora_ms, "muestras": muestras}
        if isinstance(escena, dict):
            if "edad_ms" in escena:
                ultimo["pagina_edad_ms"] = escena["edad_ms"]
            if "pagina_viva" in escena:
                ultimo["pagina_viva"] = bool(escena["pagina_viva"])
        if isinstance(pod, dict) and pod.get("estado") is not None:
            ultimo["pod_estado"] = pod["estado"]
        self.datos["ultimo_dato"] = ultimo
        self.datos["fase"] = self._fase_en(ahora_ms)
        self._guardar(ahora_ms)

    def latido(self, ahora_ms: int) -> None:
        """El runner sigue vivo: acaba de terminar una tarea que no es la muestra (captura, sonda, desfase).

        El runner hace una tarea a la vez. Cuando coinciden la sonda (~10 s) y el desfase (14 s, 26 s al final)
        con la captura, pasa casi medio minuto sin una muestra: sin este latido el lector vería envejecer el
        archivo y daría por congelada una medición sana justo cuando mejor está midiendo.
        """
        self.datos["fase"] = self._fase_en(ahora_ms)
        self._guardar(ahora_ms)

    def terminar(self, ahora_ms: int) -> None:
        self.datos["fase"] = TERMINADO
        self._guardar(ahora_ms)

    def fallar(self, ahora_ms: int, error: str) -> None:
        self.datos["fase"] = ERROR
        self.datos["error"] = error
        self._guardar(ahora_ms)


# ── el lector ───────────────────────────────────────────────────────

def leer(carpeta: Path) -> dict[str, Any] | None:
    """El `estado.json` de una carpeta de medición; None si no está o está roto."""
    try:
        datos = json.loads((Path(carpeta) / "estado.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return datos if isinstance(datos, dict) else None


def anotar_veredicto(carpeta: Path, veredicto: dict[str, Any], ahora_ms: int) -> bool:
    """Sella el veredicto en el `estado.json` de una medición ya terminada. Regresa si lo selló.

    Solo con la fase en `terminado`: sellar sobre una medición en curso mentiría (su estado
    sigue siendo el del runner, que aún no termina), y una carpeta sin estado — las mediciones
    viejas — no se toca.
    """
    datos = leer(carpeta)
    if datos is None or datos.get("fase") != TERMINADO:
        return False
    datos["veredicto"] = veredicto
    datos["actualizado_epoch_ms"] = ahora_ms
    ruta = Path(carpeta) / "estado.json"
    tmp = ruta.parent / (ruta.name + ".tmp")
    tmp.write_text(json.dumps(datos, indent=2, ensure_ascii=False), "utf-8")
    os.replace(tmp, ruta)
    return True


def resumen(datos: dict[str, Any], ahora_ms: int) -> dict[str, Any]:
    """Lo que responde el lector en una llamada: fase, minuto, fin estimado y vivo o congelado.

    Congelado = en curso y sin actualizar durante más de `CICLOS_PARA_CONGELADO` ciclos de
    muestra seguidos: el runner actualiza en cada muestra, así que si el archivo envejece más
    que eso, el runner ya no está midiendo (se colgó o murió) aunque el proceso siga existiendo.
    """
    fase = datos.get("fase")
    inicio = datos.get("inicio_epoch_ms")
    fin = datos.get("fin_estimado_epoch_ms")
    actualizado = datos.get("actualizado_epoch_ms")
    if fase in EN_CURSO and isinstance(inicio, int):
        hasta = min(ahora_ms, fin) if isinstance(fin, int) else ahora_ms
        transcurrido_s = max(0, (hasta - inicio) // 1000)
    else:
        transcurrido_s = datos.get("transcurrido_s") or 0
    antiguedad_s = None if not isinstance(actualizado, int) else max(0, (ahora_ms - actualizado) // 1000)
    ciclo_s = datos.get("muestra_s") or 10
    congelado = bool(fase in EN_CURSO and antiguedad_s is not None and antiguedad_s > CICLOS_PARA_CONGELADO * ciclo_s)
    veredicto = datos.get("veredicto")
    return {"fase": fase, "transcurrido_s": transcurrido_s, "minuto": transcurrido_s // 60,
            "duracion_s": datos.get("duracion_s"), "fin_estimado_epoch_ms": fin,
            "antiguedad_s": antiguedad_s, "congelado": congelado,
            "ultimo_dato": datos.get("ultimo_dato"),
            "veredicto": veredicto.get("resultado") if isinstance(veredicto, dict) else None,
            "error": datos.get("error")}
