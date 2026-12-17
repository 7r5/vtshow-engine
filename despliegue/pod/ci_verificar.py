"""Revisa la carpeta de una medición CORTA del CI: que la tubería haya medido todo, no que el pod apruebe.

    python despliegue/pod/ci_verificar.py <carpeta> [--min-capturas 8]

El CI corre en una máquina de 2-4 hilos: los números de CPU o de desfase no dicen nada del hito, y una medición de
4 minutos nunca puede ser «aprobado». Lo que sí se exige es que cada medida SE HAYA PODIDO TOMAR (ninguna «sin datos»),
que el stream tenga el perfil pedido, que el pod no se haya reiniciado y que las capturas no traigan nada del navegador.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vtshow.pod.medir import esquinas_con_navegador


def revisar(carpeta: Path, min_capturas: int) -> list[str]:
    informe = json.loads((carpeta / "informe.json").read_text("utf-8"))
    v, r = informe["veredicto"], informe["resumen"]
    pruebas = {p["nombre"]: p for p in v["pruebas"]}
    problemas: list[str] = []
    if v["resultado"] != "no_concluyente":
        problemas.append(f"una medición corta tenía que quedar «no_concluyente» y quedó «{v['resultado']}»")
    if pruebas["duracion"]["estado"] != "falla":
        problemas.append("la prueba de duración tenía que fallar en una medición corta")
    for nombre in ("sin_reinicios", "perfil_del_stream"):
        if pruebas[nombre]["estado"] != "ok":
            problemas.append(f"{nombre}: {pruebas[nombre]['detalle']}")
    for nombre in ("cpu_sostenida", "fotogramas_perdidos", "desfase_audio_video"):
        if pruebas[nombre]["estado"] == "sin_datos":
            problemas.append(f"{nombre} no se pudo medir: {pruebas[nombre]['detalle']}")
    bitrate = (r.get("bitrate") or {}).get("medio_kbps")
    if bitrate is None or not 1500 <= bitrate <= 5000:
        problemas.append(f"el bitrate recibido por MediaMTX es {bitrate} kbps (esperado ≈ 3200)")
    capturas = sorted((carpeta / "capturas").glob("*.jpg"))
    if len(capturas) < min_capturas:
        problemas.append(f"solo {len(capturas)} capturas (mínimo {min_capturas})")
    for c in capturas:
        sucias = esquinas_con_navegador(c)
        if sucias:
            problemas.append(f"{c.name}: algo claro en {', '.join(sucias)} (¿una burbuja del navegador?)")
    for p in v["pruebas"]:
        print(f"  {p['estado']:<9} {p['nombre']}: {p['detalle']}")
    return problemas


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("carpeta", type=Path)
    ap.add_argument("--min-capturas", type=int, default=8)
    args = ap.parse_args()
    problemas = revisar(args.carpeta, args.min_capturas)
    for p in problemas:
        print(f"::error::{p}")
    print("medición corta: todo se pudo medir" if not problemas else f"{len(problemas)} problema(s)")
    return 1 if problemas else 0


if __name__ == "__main__":
    sys.exit(main())
