"""Del montón de datos crudos que deja `vtshow pod medir` al veredicto y al informe.

    vtshow pod informe /medicion/2026-12-17 [--cocina anfitrion.csv] [--hilos-maquina 16] [--cpu-max 25 …]

Se puede correr las veces que haga falta sobre la misma carpeta, con otros umbrales o con el registro de la PC
que llegó después: nada de esto vuelve a medir. Todo número del informe sale de los archivos de la carpeta.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import statistics
from dataclasses import replace
from pathlib import Path
from typing import Any

from .criterio import APROBADO, NO_APROBADO, NO_CONCLUYENTE, SIN_DATOS, Umbrales, Veredicto, evaluar

MB = 1024 * 1024


def cargar_jsonl(ruta: Path) -> list[dict]:
    if not ruta.exists():
        return []
    filas = []
    for linea in ruta.read_text("utf-8").splitlines():
        try:
            filas.append(json.loads(linea))
        except ValueError:
            continue              # una línea cortada por un apagón no invalida las demás
    return filas


def cargar_cocina(ruta: Path) -> list[dict[str, float]]:
    """El registro de la PC (`vtshow pod anfitrion`): epoch, cpu_total, cpu_cocina, cpu_wsl (% de la máquina)."""
    filas = []
    with open(ruta, newline="", encoding="utf-8") as f:
        for fila in csv.DictReader(f):
            try:
                filas.append({k: float(v) for k, v in fila.items() if v not in (None, "")})
            except ValueError:
                continue
    return filas


# ── estadística ─────────────────────────────────────────────────────

def pendiente(xs: list[float], ys: list[float]) -> float:
    """Mínimos cuadrados: cuánto cambia y por cada unidad de x."""
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0


def peor_ventana(intervalos: list[tuple[float, float, float]], ventana_s: float) -> tuple[float, float] | None:
    """La ventana de `ventana_s` con más CPU. `intervalos`: (inicio_s, fin_s, µs de CPU). Regresa (hilos, largo_s).

    Si lo medido dura menos que la ventana, la ventana es todo lo medido.
    """
    if not intervalos:
        return None
    total = intervalos[-1][1] - intervalos[0][0]
    if total < ventana_s:
        return sum(i[2] for i in intervalos) / 1e6 / total, total
    mejor, i, suma = 0.0, 0, 0.0
    for j, (_, fin, cpu) in enumerate(intervalos):
        suma += cpu
        while i < j and fin - intervalos[i + 1][0] >= ventana_s:      # quitar el más viejo mientras siga cubriendo la ventana
            suma -= intervalos[i][2]
            i += 1
        largo = fin - intervalos[i][0]
        if largo >= ventana_s * 0.99:
            mejor = max(mejor, suma / 1e6 / largo)
    return mejor, ventana_s


# ── el resumen ──────────────────────────────────────────────────────

def _cpu(muestras: list[dict], t0: float, u: Umbrales, hilos_maquina: float) -> dict | None:
    pts = [((m["epoch_ms"] / 1000) - t0, m["cgroup"]["cpu_us"] - m.get("propia_us", 0)) for m in muestras if m.get("cgroup")]
    pts = [p for p in pts if p[0] >= u.cpu_calentamiento_s]
    intervalos = [(a[0], b[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]) if b[0] > a[0] and b[1] >= a[1]]
    if len(intervalos) < 2:
        return None
    peor = peor_ventana(intervalos, u.cpu_ventana_s)
    total_s = intervalos[-1][1] - intervalos[0][0]
    media_hilos = sum(i[2] for i in intervalos) / 1e6 / total_s
    return {"media_hilos": media_hilos, "media_pct": media_hilos / hilos_maquina * 100,
            "peor_ventana_hilos": peor[0], "peor_ventana_pct": peor[0] / hilos_maquina * 100,
            "ventana_s": peor[1], "ventana_completa": peor[1] >= u.cpu_ventana_s, "hilos_maquina": hilos_maquina,
            "medido_s": total_s}


def _por_programa(muestras: list[dict], t0: float, u: Umbrales, hz: int) -> dict:
    """CPU media (en hilos) y memoria al final de cada programa del pod. Es para saber quién gasta; no decide nada."""
    utiles = [m for m in muestras if m.get("procesos") and (m["epoch_ms"] / 1000 - t0) >= u.cpu_calentamiento_s]
    if len(utiles) < 2:
        return {}
    a, b = utiles[0], utiles[-1]
    dt = (b["epoch_ms"] - a["epoch_ms"]) / 1000
    salida = {}
    for g, datos in b["procesos"].items():
        antes = a["procesos"].get(g, {"cpu_ticks": datos["cpu_ticks"]})
        salida[g] = {"cpu_hilos": max(datos["cpu_ticks"] - antes["cpu_ticks"], 0) / hz / dt if dt > 0 else 0.0,
                     "memoria_mb": datos["rss_bytes"] / MB, "procesos": datos["n"]}
    return salida


def _memoria(muestras: list[dict], t0: float, u: Umbrales) -> dict | None:
    pts = [((m["epoch_ms"] / 1000 - t0), m["cgroup"]["mem_bytes"] / MB) for m in muestras if m.get("cgroup")]
    pts = [p for p in pts if p[0] >= u.memoria_calentamiento_s]
    if len(pts) < 12 or pts[-1][0] - pts[0][0] < u.memoria_min_span_s:
        return None
    horas = [p[0] / 3600 for p in pts]
    mbs = [p[1] for p in pts]
    base = statistics.fmean(mbs[:min(30, len(mbs))])
    pend = pendiente(horas, mbs)
    return {"pendiente_mb_h": pend, "crecimiento_pct_h": pend / base * 100 if base else 0.0, "inicio_mb": base,
            "fin_mb": statistics.fmean(mbs[-min(30, len(mbs)):]), "max_mb": max(mbs), "puntos": len(pts)}


def _fotogramas(muestras: list[dict], t0: float, u: Umbrales) -> dict | None:
    pts = []
    for m in muestras:
        f = (m.get("pod") or {}).get("ffmpeg") or {}
        if "frame" in f and (m["epoch_ms"] / 1000 - t0) >= u.cpu_calentamiento_s:
            try:
                pts.append((int(f["frame"]), int(f.get("dup_frames", 0)), int(f.get("drop_frames", 0))))
            except ValueError:
                continue
    total = dup = desc = 0
    for a, b in zip(pts, pts[1:]):
        if b[0] >= a[0] and b[1] >= a[1] and b[2] >= a[2]:      # un contador que baja es un reinicio: se salta
            total += b[0] - a[0]; dup += b[1] - a[1]; desc += b[2] - a[2]
    if total <= 0:
        return None
    return {"total": total, "duplicados": dup, "descartados": desc, "perdidos_pct": (dup + desc) / total * 100}


def _reinicios(muestras: list[dict]) -> tuple[int | None, list[str]]:
    vistos: dict[str, set] = {"el pod": set(), "FFmpeg": set(), "la transmisión en MediaMTX": set()}
    no_transmitiendo = set()
    hubo_pod = False
    for m in muestras:
        pod = m.get("pod")
        if pod:
            hubo_pod = True
            vistos["el pod"].add(pod.get("desde_epoch"))
            vistos["FFmpeg"].add(((pod.get("servicios") or {}).get("ffmpeg") or {}).get("inicio_epoch"))
            if pod.get("estado") != "transmitiendo":
                no_transmitiendo.add(pod.get("estado"))
        desde = (m.get("mediamtx") or {}).get("listo_desde")
        if desde:
            vistos["la transmisión en MediaMTX"].add(desde)
    if not hubo_pod:
        return None, []
    motivos = [f"{que} arrancó {len(v - {None})} veces" for que, v in vistos.items() if len(v - {None}) > 1]
    motivos += [f"el pod llegó a estar «{e}»" for e in sorted(no_transmitiendo, key=str)]
    cuenta = max([len(v - {None}) - 1 for v in vistos.values()] + [len(no_transmitiendo)])
    return max(cuenta, 0), motivos


def _desfase(desfases: list[dict]) -> dict | None:
    if not desfases:
        return None
    validos = [d["desfase_ms"] for d in desfases if d.get("desfase_ms") is not None]
    ultimo = desfases[-1]
    return {"inicial_ms": validos[0] if validos else None, "final_ms": ultimo.get("desfase_ms"),
            "maximo_abs_ms": max((abs(v) for v in validos), default=0.0), "medidas": len(validos), "intentos": len(desfases),
            "motivo": ultimo.get("motivo", ""), "serie_ms": validos}


def _perfil(sondas: list[dict], meta: dict, u: Umbrales) -> dict | None:
    buenas = [s for s in sondas if s.get("ok")]
    if not buenas:
        return None
    p = meta.get("perfil", {})
    problemas = []
    if len(buenas) < len(sondas):
        problemas.append(f"{len(sondas) - len(buenas)} de {len(sondas)} sondas de ffprobe fallaron")
    v = [s["video"] for s in buenas]
    if any(x["codec"] != "h264" for x in v):
        problemas.append("el video no es h264")
    if p and any((x["ancho"], x["alto"]) != (p["ancho"], p["alto"]) for x in v):
        problemas.append(f"el tamaño no es {p['ancho']}×{p['alto']}")
    if p and any(abs(x["fps"] - p["fps"]) > u.fps_tolerancia for x in v):
        problemas.append(f"los fps no son {p['fps']}")
    if any(s["audio"]["codec"] != "aac" or s["audio"]["frecuencia"] != 48000 for s in buenas):
        problemas.append("el audio no es AAC a 48 kHz")
    claves = [c for s in buenas for c in s["claves_s"]]
    esperado_clave = p.get("clave_cada_s") if p else None
    if esperado_clave and claves and any(abs(c - esperado_clave) > u.clave_tolerancia_s for c in claves):
        problemas.append(f"hubo fotogramas clave a {min(claves):.2f}–{max(claves):.2f} s en vez de cada {esperado_clave} s")
    if esperado_clave and not claves:
        problemas.append("ninguna sonda alcanzó a ver dos fotogramas clave")
    x = v[-1]
    resumen = f"{x['ancho']}×{x['alto']} · {x['fps']:g} fps · clave cada {statistics.median(claves):.2f} s" if claves else f"{x['ancho']}×{x['alto']} · {x['fps']:g} fps"
    esperado = (f"{p['ancho']}×{p['alto']} · {p['fps']} fps · clave cada {p['clave_cada_s']} s" if p else "—")
    return {"problemas": problemas, "resumen": resumen, "esperado": esperado, "sondas": len(sondas), "buenas": len(buenas)}


def _bitrate(muestras: list[dict]) -> dict | None:
    pts = [(m["epoch_ms"] / 1000, m["mediamtx"]["bytes"]) for m in muestras
           if (m.get("mediamtx") or {}).get("bytes") is not None]
    if len(pts) < 2 or pts[-1][0] <= pts[0][0] or pts[-1][1] < pts[0][1]:
        return None
    return {"medio_kbps": (pts[-1][1] - pts[0][1]) * 8 / (pts[-1][0] - pts[0][0]) / 1000}


def _cocina(filas: list[dict], t_ini: float, t_fin: float, u: Umbrales) -> dict | None:
    dentro = [f for f in filas if t_ini <= f.get("epoch", -1) <= t_fin]
    if not dentro:
        return None
    activas = sum(1 for f in dentro if f.get("cpu_cocina", 0) >= u.cocina_cpu_min_pct)
    return {"muestras": len(dentro), "activa_pct_tiempo": activas / len(dentro) * 100,
            "cpu_media_pct": statistics.fmean(f.get("cpu_cocina", 0) for f in dentro),
            "cpu_total_media_pct": statistics.fmean(f.get("cpu_total", 0) for f in dentro),
            "cpu_wsl_media_pct": statistics.fmean(f.get("cpu_wsl", 0) for f in dentro) if any("cpu_wsl" in f for f in dentro) else None}


def _capturas(carpeta: Path) -> dict:
    archivos = sorted((carpeta / "capturas").glob("*.jpg"))
    hashes = [hashlib.sha256(a.read_bytes()).hexdigest() for a in archivos]
    return {"total": len(archivos), "identicas_seguidas": sum(1 for a, b in zip(hashes, hashes[1:]) if a == b)}


def resumir(carpeta: Path, *, hilos_maquina: float = 16.0, umbrales: Umbrales = Umbrales(),
            cocina_csv: Path | None = None) -> dict[str, Any]:
    carpeta = Path(carpeta)
    meta = json.loads((carpeta / "meta.json").read_text("utf-8")) if (carpeta / "meta.json").exists() else {}
    muestras = cargar_jsonl(carpeta / "muestras.jsonl")
    sondas = cargar_jsonl(carpeta / "sondas.jsonl")
    desfases = cargar_jsonl(carpeta / "desfases.jsonl")
    r: dict[str, Any] = {"carpeta": str(carpeta), "muestras": len(muestras), "meta": meta, "hilos_maquina": hilos_maquina}
    if len(muestras) < 2:
        return {**r, "duracion_s": 0.0}
    t0 = muestras[0]["epoch_ms"] / 1000
    t1 = muestras[-1]["epoch_ms"] / 1000
    r["duracion_s"] = t1 - t0
    r["cpu"] = _cpu(muestras, t0, umbrales, hilos_maquina)
    r["por_programa"] = _por_programa(muestras, t0, umbrales, meta.get("clk_tck", 100))
    r["memoria"] = _memoria(muestras, t0, umbrales)
    r["fotogramas"] = _fotogramas(muestras, t0, umbrales)
    r["reinicios"], r["motivos_reinicio"] = _reinicios(muestras)
    r["desfase"] = _desfase(desfases)
    r["perfil_stream"] = _perfil(sondas, meta, umbrales)
    r["bitrate"] = _bitrate(muestras)
    r["capturas"] = _capturas(carpeta)
    r["cocina"] = _cocina(cargar_cocina(cocina_csv), t0, t1, umbrales) if cocina_csv else None
    ultima = (muestras[-1].get("pod") or {})
    r["advertencias_ffmpeg"] = ultima.get("advertencias_ffmpeg")
    return r


# ── el informe ──────────────────────────────────────────────────────

SIGUE = {
    APROBADO: ("**El video puede vivir en un contenedor en la PC.** Sigue el hito 3: el avatar web y la voz dentro del pod. "
               "Antes, repetir esta medición con la página real del avatar (carga distinta de la de prueba) apuntando "
               "`VTSHOW_POD_ESCENA_URL` a ella."),
    NO_APROBADO: ("**No se aprueba.** El documento de diseño deja dos salidas, y ninguna cambia el Núcleo ni el resto del diseño: "
                  "el plan B mantiene OBS nativo detrás del mismo puerto Escena (un adaptador `obs_ws`), o el pod se mueve a otra "
                  "máquina. Antes de decidir, mirar qué programa gasta (tabla «Por programa») y si basta ajustar el perfil de "
                  "codificación (`veryfast` → `superfast`, menos fps) o los límites de `.wslconfig`."),
    NO_CONCLUYENTE: ("**Todavía no se puede aprobar ni descartar.** Falta lo que dice la columna de detalle de las condiciones "
                     "que no están en verde; corregirlo y volver a medir (o, si solo faltaba el registro de la PC, correr de nuevo "
                     "`vtshow pod informe` con `--cocina`)."),
}


def a_markdown(r: dict, v: Veredicto, u: Umbrales) -> str:
    sello = {"ok": "✓", "falla": "✗", "sin_datos": "?"}
    L = [f"# Informe del pod de stream · {v.resultado.replace('_', ' ').upper()}", "",
         f"Carpeta: `{r['carpeta']}` · {r['duracion_s'] / 60:.0f} min medidos · {r['muestras']} muestras · "
         f"{r.get('capturas', {}).get('total', 0)} capturas", "",
         "## Veredicto", "", *[f"- {x}" for x in v.razones], "", SIGUE[v.resultado], "",
         "## Pruebas", "", "| | Prueba | Resultado | Umbral | Detalle |", "|---|---|---|---|---|"]
    for p in v.pruebas:
        valor = "—" if p.valor is None else str(p.valor)
        L.append(f"| {sello[p.estado]} | {p.nombre} ({'condición' if p.clase == 'condicion' else 'medida'}) | {valor} | {p.limite} | {p.detalle} |")
    L += ["", "«Condición» es lo que tiene que cumplirse para que las medidas valgan; «medida» es un umbral del documento de diseño.", ""]
    if r.get("por_programa"):
        L += ["## Por programa (promedio de lo medido; informativo)", "", "| Programa | Procesos | CPU (hilos) | Memoria (MB) |", "|---|---|---|---|"]
        for g, d in sorted(r["por_programa"].items(), key=lambda kv: -kv[1]["cpu_hilos"]):
            L.append(f"| {g} | {d['procesos']} | {d['cpu_hilos']:.2f} | {d['memoria_mb']:.0f} |")
        L.append("")
    if r.get("bitrate"):
        L += [f"Bitrate recibido por MediaMTX: {r['bitrate']['medio_kbps']:.0f} kbps (video {r['meta'].get('perfil', {}).get('kbps', '?')} + "
              f"audio {r['meta'].get('perfil', {}).get('audio_kbps', '?')} + envoltura).", ""]
    if r.get("cocina"):
        c = r["cocina"]
        L += [f"Registro de la PC ({c['muestras']} muestras): CPU total media {c['cpu_total_media_pct']:.0f} %, cocina {c['cpu_media_pct']:.1f} %"
              + (f", WSL {c['cpu_wsl_media_pct']:.1f} %" if c.get("cpu_wsl_media_pct") is not None else "") + ".", ""]
    if r.get("desfase") and r["desfase"].get("serie_ms"):
        L += ["Desfase de audio y video a lo largo de la medición (ms, + = audio tarde): " +
              ", ".join(f"{x:+.0f}" for x in r["desfase"]["serie_ms"]) + ".", ""]
    if r.get("capturas", {}).get("identicas_seguidas"):
        L += [f"⚠ {r['capturas']['identicas_seguidas']} pares de capturas seguidas son idénticas: la escena pudo congelarse. "
              "Revisar `capturas/`.", ""]
    if r.get("advertencias_ffmpeg"):
        L += [f"FFmpeg dio {r['advertencias_ffmpeg']} advertencias (`docker logs`).", ""]
    L += ["## Cómo se midió", "",
          f"- CPU: la que gasta el contenedor entero (cgroup), menos la de la propia medición; «sostenida» = la peor ventana de {u.cpu_ventana_s / 60:g} min, "
          f"como porcentaje de {r['hilos_maquina']:g} hilos. Se salta el calentamiento ({u.cpu_calentamiento_s:g} s).",
          f"- Fotogramas: duplicados + descartados que cuenta FFmpeg, entre los fotogramas totales, después del calentamiento.",
          f"- Memoria: memoria de trabajo del contenedor (como `docker stats`); la pendiente es de mínimos cuadrados, "
          f"después de {u.memoria_calentamiento_s:g} s de calentamiento.",
          "- Desfase: destello y pitido de la página de escena, leídos en el stream (ver `vtshow/pod/desfase.py`); resolución ±20 ms.",
          "- La página de escena de la prueba es mínima: un avatar de relleno y un audio en bucle. El avatar real puede gastar más.", ""]
    return "\n".join(L)


def generar(carpeta: Path, *, hilos_maquina: float = 16.0, umbrales: Umbrales = Umbrales(),
            cocina_csv: Path | None = None) -> tuple[dict, Veredicto]:
    r = resumir(carpeta, hilos_maquina=hilos_maquina, umbrales=umbrales, cocina_csv=cocina_csv)
    v = evaluar(r, umbrales)
    carpeta = Path(carpeta)
    (carpeta / "informe.json").write_text(json.dumps({"resumen": {k: x for k, x in r.items() if k != "meta"},
                                                      "veredicto": v.a_dict(), "umbrales": umbrales.__dict__}, indent=2,
                                                     ensure_ascii=False, default=str), "utf-8")
    (carpeta / "informe.md").write_text(a_markdown(r, v, umbrales), "utf-8")
    return r, v
