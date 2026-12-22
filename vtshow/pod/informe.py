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

from ..reloj import RelojReal
from .criterio import APROBADO, NO_APROBADO, NO_CONCLUYENTE, SIN_DATOS, Umbrales, Veredicto, evaluar
from .estado import anotar_veredicto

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
    """El registro de la PC (`vtshow pod anfitrion`): epoch, cpu_total, cpu_cocina, cpu_wsl (% de la máquina).

    Acepta también un archivo sin encabezado (el registro de una PC cuyo archivo ya existía al arrancar) y uno con la marca
    de orden de bytes (BOM) que ponen algunos editores de Windows: los datos son los mismos, y rechazarlos solo
    llevaría a decir «no hay registro» con el registro delante.
    """
    from .anfitrion import CAMPOS
    filas = []
    with open(ruta, newline="", encoding="utf-8-sig") as f:
        lineas = list(csv.reader(f))
    if lineas and _es_numero(lineas[0][0] if lineas[0] else ""):
        lineas = [CAMPOS] + lineas                # sin encabezado: la primera fila ya es un dato
    if not lineas:
        return filas
    campos = [c.strip() for c in lineas[0]]
    for celdas in lineas[1:]:
        fila = dict(zip(campos, celdas))
        try:
            filas.append({k: float(v) for k, v in fila.items() if v not in (None, "")})
        except ValueError:
            continue
    return filas


def _es_numero(texto: str) -> bool:
    try:
        float(texto)
        return True
    except ValueError:
        return False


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
    """CPU media (en hilos) y memoria de cada programa del pod, y cuánto crece. Es para saber quién gasta; no decide nada.

    La memoria es la residente (RSS) de todos sus procesos: lo compartido se cuenta en cada uno, así que los programas
    no suman lo que dice el contenedor. Sí sirve para ver cuál crece (`rss_pendiente_mb_h`, después del calentamiento).
    """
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
        puntos = [((m["epoch_ms"] / 1000 - t0) / 3600, m["procesos"][g]["rss_bytes"] / MB) for m in muestras
                  if m.get("procesos") and g in m["procesos"] and (m["epoch_ms"] / 1000 - t0) >= u.memoria_calentamiento_s]
        if len(puntos) >= 12:
            salida[g]["rss_inicio_mb"] = statistics.fmean(y for _, y in puntos[:min(30, len(puntos))])
            salida[g]["rss_pendiente_mb_h"] = pendiente([x for x, _ in puntos], [y for _, y in puntos])
    return salida


def _pendiente_pct_h(pts: list[tuple[float, float]]) -> float | None:
    """Crecimiento por hora, en % de lo que había al empezar, de puntos (horas, MB)."""
    if len(pts) < 12:
        return None
    base = statistics.fmean(y for _, y in pts[:min(30, len(pts))])
    return pendiente([x for x, _ in pts], [y for _, y in pts]) / base * 100 if base else None


def _memoria(muestras: list[dict], t0: float, u: Umbrales) -> dict | None:
    todos = [((m["epoch_ms"] / 1000 - t0), m["cgroup"]["mem_bytes"] / MB) for m in muestras if m.get("cgroup")]
    pts = [p for p in todos if p[0] >= u.memoria_calentamiento_s]
    if len(pts) < 12 or pts[-1][0] - pts[0][0] < u.memoria_min_span_s:
        return None
    horas = [p[0] / 3600 for p in pts]
    mbs = [p[1] for p in pts]
    base = statistics.fmean(mbs[:min(30, len(mbs))])
    pend = pendiente(horas, mbs)
    r = {"pendiente_mb_h": pend, "crecimiento_pct_h": pend / base * 100 if base else 0.0, "inicio_mb": base,
         "fin_mb": statistics.fmean(mbs[-min(30, len(mbs)):]), "max_mb": max(mbs), "puntos": len(pts)}
    # Lo que sigue es para distinguir una fuga de un calentamiento lento; no entra al veredicto.
    medio = (pts[0][0] + pts[-1][0]) / 2
    r["crecimiento_pct_h_mitades"] = [_pendiente_pct_h([(p[0] / 3600, p[1]) for p in pts if p[0] < medio]),
                                      _pendiente_pct_h([(p[0] / 3600, p[1]) for p in pts if p[0] >= medio])]
    tramos: dict[int, list[float]] = {}
    for t, y in todos:
        tramos.setdefault(int(t // u.tramo_s), []).append(y)
    r["tramos_mb"] = [statistics.fmean(tramos[k]) if k in tramos else None for k in range(max(tramos) + 1)]
    r["componentes_mb_h"] = _componentes(muestras, t0, u)
    return r


_NOMBRES_COMPONENTE = {"anon": "memoria de los programas (anon)", "archivo": "caché de archivos", "compartida": "memoria compartida (shm)",
                       "archivo_activo": "caché activa", "archivo_inactivo": "caché inactiva", "nucleo": "núcleo",
                       "anon_thp": "de la anónima, en páginas enormes (THP)"}


def _componentes(muestras: list[dict], t0: float, u: Umbrales) -> dict[str, float]:
    """Cuánto crece por hora (MB) cada parte de la memoria del contenedor, si la medición trae el desglose."""
    series: dict[str, list[tuple[float, float]]] = {}
    for m in muestras:
        t = m["epoch_ms"] / 1000 - t0
        if t < u.memoria_calentamiento_s:
            continue
        for k, v in ((m.get("cgroup") or {}).get("detalle") or {}).items():
            series.setdefault(k, []).append((t / 3600, v / MB))
    return {k: pendiente([x for x, _ in pts], [y for _, y in pts]) for k, pts in series.items() if len(pts) >= 12}

SALTO_VENTANA_S = 360.0          # el escalón de FFmpeg de las corridas de 3 h cabía en ~5 min: dos rampas de ~2 min con una pausa
SALTO_MIN_MB = 20.0              # menos que esto es el vaivén normal de la memoria residente, no un escalón


def _thp(muestras: list[dict], t0: float, meta: dict) -> dict | None:
    """Páginas enormes (THP) y el mayor salto de memoria de FFmpeg: ¿el escalón de FFmpeg es de páginas enormes?

    Informativo: no entra al veredicto. La hipótesis (issue 15) es que x264 pide páginas enormes para sus búferes grandes y
    `khugepaged` las va juntando durante la primera hora, con lo que la memoria residente de FFmpeg sube de golpe una vez.
    Aquí queda lo necesario para confirmarla o descartarla con los datos de la propia medición.
    """
    r: dict[str, Any] = {}
    if meta.get("thp"):
        r["configuracion"] = meta["thp"]
    vm = [m["thp"] for m in muestras if m.get("thp")]
    if len(vm) >= 2:
        for k in ("colapsos", "fallos"):
            if k in vm[0] and k in vm[-1]:
                r[k] = vm[-1][k] - vm[0][k]
    anon = [(m.get("cgroup") or {}).get("detalle", {}).get("anon_thp") for m in muestras]
    anon = [x for x in anon if x is not None]
    if anon:
        r["contenedor_thp_mb"] = [anon[0] / MB, anon[-1] / MB]
    ff = [(m["epoch_ms"] / 1000 - t0, m["procesos"]["ffmpeg"]) for m in muestras if (m.get("procesos") or {}).get("ffmpeg")]
    if ff:
        r["ffmpeg_rss_mb"] = [ff[0][1]["rss_bytes"] / MB, ff[-1][1]["rss_bytes"] / MB]
        if all("thp_bytes" in d for _, d in ff):
            r["ffmpeg_thp_mb"] = [ff[0][1]["thp_bytes"] / MB, ff[-1][1]["thp_bytes"] / MB]
    final = (muestras[-1].get("procesos") or {}) if muestras else {}
    if any("thp_bytes" in d for d in final.values()):
        r["por_programa_final_mb"] = {g: [d["rss_bytes"] / MB, d["thp_bytes"] / MB] for g, d in final.items() if "thp_bytes" in d}
    mejor = None
    for j in range(1, len(ff)):
        ventana = [i for i in range(j) if ff[j][0] - ff[i][0] <= SALTO_VENTANA_S]
        if not ventana:
            continue
        i = min(ventana, key=lambda k: (ff[k][1]["rss_bytes"], -k))     # el punto más bajo antes de subir (el último, si hay varios)
        sube = (ff[j][1]["rss_bytes"] - ff[i][1]["rss_bytes"]) / MB
        if sube >= SALTO_MIN_MB and (mejor is None or sube > mejor[0]):
            mejor = (sube, i, j)
    if mejor:
        sube, i, j = mejor
        salto = {"mb": sube, "desde_min": ff[i][0] / 60, "hasta_min": ff[j][0] / 60}
        if "thp_bytes" in ff[i][1] and "thp_bytes" in ff[j][1]:
            salto["thp_mb"] = (ff[j][1]["thp_bytes"] - ff[i][1]["thp_bytes"]) / MB
        tiempos = {id(m): m["epoch_ms"] / 1000 - t0 for m in muestras}
        antes = next((m["thp"] for m in muestras if abs(tiempos[id(m)] - ff[i][0]) < 1e-6 and m.get("thp")), None)
        despues = next((m["thp"] for m in muestras if abs(tiempos[id(m)] - ff[j][0]) < 1e-6 and m.get("thp")), None)
        if antes and despues and "colapsos" in antes and "colapsos" in despues:
            salto["colapsos"] = despues["colapsos"] - antes["colapsos"]
        r["salto_ffmpeg"] = salto
    return None if set(r) <= {"ffmpeg_rss_mb"} else r          # sin nada de páginas enormes ni un salto, no hay sección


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


RESPALDO_LECTURAS = 3          # la lectura final se respalda con la mediana de las últimas tantas lecturas


def _desfase(desfases: list[dict]) -> dict | None:
    if not desfases:
        return None
    validos = [d["desfase_ms"] for d in desfases if d.get("desfase_ms") is not None]
    ultimo = desfases[-1]
    # Con qué se respalda la lectura final: la mediana de las últimas lecturas válidas (la final incluida). Una sola
    # lectura de ~12 pares puede salir ruidosa (el video tiene un fotograma cada 33 ms): dos puntos no son tendencia.
    ultimas = validos[-RESPALDO_LECTURAS:] if ultimo.get("desfase_ms") is not None else []
    return {"inicial_ms": validos[0] if validos else None, "final_ms": ultimo.get("desfase_ms"),
            "maximo_abs_ms": max((abs(v) for v in validos), default=0.0), "medidas": len(validos), "intentos": len(desfases),
            "motivo": ultimo.get("motivo", ""), "serie_ms": validos,
            "final_pares": ultimo.get("pares"), "final_min_ms": ultimo.get("min_ms"), "final_max_ms": ultimo.get("max_ms"),
            "final_dispersion_ms": ultimo.get("dispersion_ms"),
            "respaldo_ms": round(statistics.median(ultimas), 1) if ultimas else None, "respaldo_lecturas": len(ultimas)}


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


def _cocina(filas: list[dict], t0: float, t_fin: float, u: Umbrales, desde_s: float = 0.0) -> dict | None:
    """La cocina en el registro de la PC. Lo que cuenta empieza `desde_s` después de `t0`; los tramos se ven desde `t0`."""
    todas = [f for f in filas if t0 <= f.get("epoch", -1) <= t_fin]
    dentro = [f for f in todas if f["epoch"] >= t0 + desde_s]
    if not dentro:
        return None
    activa = lambda f: f.get("cpu_cocina", 0) >= u.cocina_cpu_min_pct
    ventanas: dict[int, list[float]] = {}
    for f in dentro:
        ventanas.setdefault(int((f["epoch"] - t0 - desde_s) // u.cocina_ventana_s), []).append(f.get("cpu_cocina", 0))
    n_completas = int((t_fin - t0 - desde_s) // u.cocina_ventana_s)
    completas = [v for k, v in sorted(ventanas.items()) if k < max(n_completas, 1)]       # una medición más corta que una ventana: la única
    tramos: dict[int, list[bool]] = {}
    for f in todas:
        tramos.setdefault(int((f["epoch"] - t0) // u.tramo_s), []).append(activa(f))
    return {"muestras": len(dentro), "activa_pct_tiempo": sum(activa(f) for f in dentro) / len(dentro) * 100,
            "activa_pct_ventanas": sum(statistics.fmean(v) >= u.cocina_cpu_min_pct for v in completas) / len(completas) * 100,
            "ventanas": len(completas),
            "activa_pct_tramos": [sum(tramos[k]) / len(tramos[k]) * 100 if k in tramos else None for k in range(max(tramos) + 1)],
            "cpu_media_pct": statistics.fmean(f.get("cpu_cocina", 0) for f in dentro),
            "cpu_total_media_pct": statistics.fmean(f.get("cpu_total", 0) for f in dentro),
            "cpu_wsl_media_pct": statistics.fmean(f.get("cpu_wsl", 0) for f in dentro) if any("cpu_wsl" in f for f in dentro) else None}


def _pagina(muestras: list[dict], edad_max_ms: float = 10000.0) -> dict | None:
    """Si la página de escenas reportó fresca en cada muestra (#65): cuántas muestras la vieron viva, su `edad_ms`,
    en qué % de las muestras NO reportó fresca (las de error cuentan como no viva: no saber no es «página viva»)
    y la ventana más larga con la edad por encima de `edad_max_ms`.

    Desde #125 esto es una condición del criterio (`criterio.Umbrales.pagina_*`): una página congelada
    deja el veredicto en NO_CONCLUYENTE. Mediciones viejas, sin este dato en sus muestras, regresan None.
    """
    pares = [(m["epoch_ms"] / 1000, m["escena"]) for m in muestras if isinstance(m.get("escena"), dict)]
    if not pares:
        return None
    datos = [d for _, d in pares]
    con_salud = [d for d in datos if "pagina_viva" in d]
    edades = [d["edad_ms"] for d in con_salud if isinstance(d.get("edad_ms"), (int, float))]
    ultima = datos[-1]
    sobre_desde: float | None = None
    edad_sobre_max_s = 0.0
    for epoch, d in pares:
        edad = d.get("edad_ms")
        if isinstance(edad, (int, float)) and edad > edad_max_ms:
            sobre_desde = epoch if sobre_desde is None else sobre_desde
            edad_sobre_max_s = max(edad_sobre_max_s, epoch - sobre_desde)
        else:
            sobre_desde = None
    return {"muestras": len(datos), "con_salud": len(con_salud),
            "con_error": len(datos) - len(con_salud),
            "viva": sum(1 for d in con_salud if d["pagina_viva"]),
            "no_viva_pct": sum(1 for d in datos if not d.get("pagina_viva")) / len(datos) * 100,
            "edad_sobre_max_s": edad_sobre_max_s,
            "edad_ms_max": max(edades) if edades else None,
            "edad_ms_ultima": ultima.get("edad_ms") if isinstance(ultima.get("edad_ms"), (int, float)) else None,
            "ultima_error": ultima.get("error")}


def _descriptores(muestras: list[dict], t0: float, u: Umbrales) -> dict | None:
    """Los descriptores abiertos del renderer de Chromium a lo largo de la medición: inicio, fin, cuánto crecen por hora y de qué tipo son al final.

    Informativo: no cambia el veredicto. Es el registro que pide la revisión del #115 para que la fuga
    del #19 se note en el informe: el renderer abre ~250/min y no los suelta, y el `ulimits` del compose
    solo mitiga esa fuga (con 1 048 576 el tope se agota en ~70 h), no la corrige. Mediciones viejas,
    sin este dato en sus muestras, regresan None.
    """
    pts = [((m["epoch_ms"] / 1000 - t0) / 3600, (m["procesos"]["chromium"] or {}).get("descriptores_renderer"))
           for m in muestras if (m.get("procesos") or {}).get("chromium")]
    pts = [(x, y) for x, y in pts if isinstance(y, (int, float))]
    if not pts:
        return None
    por_tipo = {}
    for m in reversed(muestras):
        por_tipo = ((m.get("procesos") or {}).get("chromium") or {}).get("descriptores_renderer_por_tipo") or {}
        if por_tipo:
            break
    return {"inicio": pts[0][1], "fin": pts[-1][1], "max": max(y for _, y in pts),
            "pendiente_por_h": pendiente([x for x, _ in pts], [y for _, y in pts]) if len(pts) >= 2 else None,
            "por_tipo_fin": por_tipo, "muestras": len(pts)}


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
    # Lo que cuenta empieza donde se declaró al medir (`--calentamiento-min`), o donde se pida aquí: la regla se fija antes, no después.
    desde = umbrales.evaluar_desde_s if umbrales.evaluar_desde_s is not None else float((meta.get("plan") or {}).get("calentamiento_s") or 0)
    r["evaluar_desde_s"] = desde
    if desde:
        umbrales = replace(umbrales, cpu_calentamiento_s=max(umbrales.cpu_calentamiento_s, desde),
                           memoria_calentamiento_s=max(umbrales.memoria_calentamiento_s, desde))
    r["cpu"] = _cpu(muestras, t0, umbrales, hilos_maquina)
    r["por_programa"] = _por_programa(muestras, t0, umbrales, meta.get("clk_tck", 100))
    r["memoria"] = _memoria(muestras, t0, umbrales)
    r["thp"] = _thp(muestras, t0, meta)
    r["fotogramas"] = _fotogramas(muestras, t0, umbrales)
    r["reinicios"], r["motivos_reinicio"] = _reinicios(muestras)
    r["desfase"] = _desfase(desfases)
    r["perfil_stream"] = _perfil(sondas, meta, umbrales)
    r["bitrate"] = _bitrate(muestras)
    r["pagina"] = _pagina(muestras, umbrales.pagina_edad_max_ms)
    r["descriptores"] = _descriptores(muestras, t0, umbrales)
    r["capturas"] = _capturas(carpeta)
    r["cocina"] = _cocina(cargar_cocina(cocina_csv), t0, t1, umbrales, desde) if cocina_csv else None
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


def _memoria_a_markdown(m: dict | None, u: Umbrales) -> list[str]:
    """La forma de la memoria a lo largo de la medición: ¿se asienta o sigue creciendo? Informativo: no cambia el veredicto."""
    if not m or not m.get("tramos_mb"):
        return []
    L = ["## Memoria a lo largo de la medición (informativo; no cambia el veredicto)", "",
         f"Memoria de trabajo del contenedor, promedio por tramos de {u.tramo_s / 60:g} min (MB): " +
         ", ".join("—" if x is None else f"{x:.0f}" for x in m["tramos_mb"]) + ".", ""]
    primera, segunda = (m.get("crecimiento_pct_h_mitades") or [None, None])
    if primera is not None and segunda is not None:
        L += [f"Crecimiento por hora después del calentamiento, primera mitad / segunda mitad: {primera:+.1f} % / {segunda:+.1f} % "
              f"(límite {u.memoria_crecimiento_max_pct_h:g} %).", ""]
        if segunda <= u.memoria_crecimiento_max_pct_h:
            L += ["En la segunda mitad la memoria ya crece dentro del límite: es lo que se vería si el calentamiento se asienta. "
                  "Medir más tiempo lo confirmaría; el veredicto sigue la regla de arriba.", ""]
        else:
            L += ["En la segunda mitad la memoria sigue creciendo por encima del límite: es lo que se vería con una fuga (o con un "
                  "calentamiento muy lento). Con 2 h no se distinguen; mirar qué programa o qué componente crece, o medir más tiempo.", ""]
    if m.get("componentes_mb_h"):
        L += ["| Componente de la memoria del contenedor | Crece (MB/h) |", "|---|---|"]
        for k, v in sorted(m["componentes_mb_h"].items(), key=lambda kv: -abs(kv[1])):
            L.append(f"| {_NOMBRES_COMPONENTE.get(k, k)} | {v:+.0f} |")
        L += ["", "La memoria de trabajo que decide el veredicto es el uso del contenedor menos la caché inactiva.", ""]
    else:
        L += ["Esta medición no trae el desglose de la memoria por componente (se agregó después).", ""]
    return L


def _thp_a_markdown(t: dict | None) -> list[str]:
    """Qué parte de la memoria está en páginas enormes y si el mayor salto de FFmpeg lo explican. Informativo."""
    if not t:
        return []
    L = ["## Páginas enormes (THP) y el escalón de FFmpeg (informativo; no cambia el veredicto)", ""]
    c = t.get("configuracion")
    if c:
        L += ["Kernel: páginas enormes en modo `" + str(c.get("modo", "?")) + "`"
              + (f"; `khugepaged` revisa cada {c['khugepaged_pausa_ms'] / 1000:g} s, {c['khugepaged_paginas']} páginas por vuelta"
                 if "khugepaged_pausa_ms" in c and "khugepaged_paginas" in c else "") + ".", ""]
    if t.get("por_programa_final_mb"):
        L += ["Al final, memoria residente y la parte en páginas enormes (MB): " + ", ".join(
            f"{g} {rss:.0f} (de ellos {thp:.0f})" for g, (rss, thp) in sorted(t["por_programa_final_mb"].items(), key=lambda kv: -kv[1][0])) + ".", ""]
    if t.get("ffmpeg_thp_mb"):
        a, b = t["ffmpeg_thp_mb"]
        L += [f"FFmpeg en páginas enormes: {a:.0f} MB al empezar → {b:.0f} MB al terminar.", ""]
    if t.get("contenedor_thp_mb"):
        a, b = t["contenedor_thp_mb"]
        L += [f"Contenedor, memoria anónima en páginas enormes: {a:.0f} MB → {b:.0f} MB.", ""]
    if "colapsos" in t:
        L += [f"`khugepaged` juntó {t['colapsos']} páginas enormes en toda la medición (≈ {t['colapsos'] * 2} MB; es el contador de toda la "
              f"máquina virtual, no solo del pod)" + (f"; el kernel dio {t['fallos']} al primer uso" if "fallos" in t else "") + ".", ""]
    s = t.get("salto_ffmpeg")
    if s:
        L += [f"Mayor salto de la memoria de FFmpeg: +{s['mb']:.0f} MB entre el minuto {s['desde_min']:.0f} y el {s['hasta_min']:.0f}."]
        if "thp_mb" in s:
            L += [f"En ese tramo sus páginas enormes subieron {s['thp_mb']:+.0f} MB ({s['thp_mb'] / s['mb'] * 100:.0f} % del salto)"
                  + (f" y `khugepaged` juntó {s['colapsos']} páginas (≈ {s['colapsos'] * 2} MB)" if "colapsos" in s else "") + ". "
                  "Si es casi todo el salto, el escalón es de páginas enormes; si no, es otra cosa."]
        L += [""]
    elif t.get("ffmpeg_rss_mb"):
        L += [f"La memoria de FFmpeg no dio ningún salto de {SALTO_MIN_MB:g} MB o más en {SALTO_VENTANA_S / 60:g} min.", ""]
    return L


def a_markdown(r: dict, v: Veredicto, u: Umbrales) -> str:
    sello = {"ok": "✓", "falla": "✗", "sin_datos": "?"}
    L = [f"# Informe del pod de stream · {v.resultado.replace('_', ' ').upper()}", "",
         f"Carpeta: `{r['carpeta']}` · {r['duracion_s'] / 60:.1f} min medidos · {r['muestras']} muestras · "
         f"{r.get('capturas', {}).get('total', 0)} capturas", "",
         "## Veredicto", "", *[f"- {x}" for x in v.razones], "", SIGUE[v.resultado], "",
         "## Pruebas", "", "| | Prueba | Resultado | Umbral | Detalle |", "|---|---|---|---|---|"]
    for p in v.pruebas:
        valor = "—" if p.valor is None else str(p.valor)
        L.append(f"| {sello[p.estado]} | {p.nombre} ({'condición' if p.clase == 'condicion' else 'medida'}) | {valor} | {p.limite} | {p.detalle} |")
    L += ["", "«Condición» es lo que tiene que cumplirse para que las medidas valgan; «medida» es un umbral del documento de diseño.", ""]
    if r.get("por_programa"):
        L += ["## Por programa (promedio de lo medido; informativo)", "",
              "| Programa | Procesos | CPU (hilos) | Memoria al final (MB) | Crece (MB/h) |", "|---|---|---|---|---|"]
        for g, d in sorted(r["por_programa"].items(), key=lambda kv: -kv[1]["cpu_hilos"]):
            crece = d.get("rss_pendiente_mb_h")
            L.append(f"| {g} | {d['procesos']} | {d['cpu_hilos']:.2f} | {d['memoria_mb']:.0f} | "
                     f"{'—' if crece is None else f'{crece:+.0f}'} |")
        L += ["", "La memoria de cada programa es la residente de todos sus procesos: lo compartido se cuenta en cada uno, "
                  "así que no suma lo que gasta el contenedor. Sirve para ver cuál crece.", ""]
    L += _memoria_a_markdown(r.get("memoria"), u)
    L += _thp_a_markdown(r.get("thp"))
    if r.get("bitrate"):
        L += [f"Bitrate recibido por MediaMTX: {r['bitrate']['medio_kbps']:.0f} kbps (video {r['meta'].get('perfil', {}).get('kbps', '?')} + "
              f"audio {r['meta'].get('perfil', {}).get('audio_kbps', '?')} + envoltura).", ""]
    if r.get("pagina"):
        p = r["pagina"]
        L += ["## Página de escenas (condición del veredicto, #125)", ""]
        if p["con_salud"]:
            ultima = (f"error ({p['ultima_error']})" if p["ultima_error"] else
                      "—" if p["edad_ms_ultima"] is None else f"{p['edad_ms_ultima']:.0f}")
            L += [f"La página reportó fresca (`pagina_viva`) en {p['viva']} de {p['con_salud']} muestras con salud; "
                  f"no reportó fresca en el {p['no_viva_pct']:.1f} % de las muestras; "
                  f"`edad_ms` mayor vista: {'—' if p['edad_ms_max'] is None else f'{p['edad_ms_max']:.0f}'}; "
                  f"ventana mayor con la edad por encima del tope: {p['edad_sobre_max_s']:.0f} s; "
                  f"en la última muestra: {ultima}.", ""]
            if p["con_error"]:
                L += [f"En {p['con_error']} de {p['muestras']} muestras no se pudo leer la salud de la página "
                      "(error): no cuentan como página viva ni salen de la razón en silencio.", ""]
        else:
            L += [f"En ninguna de las {p['muestras']} muestras se pudo leer la salud de la página (quedó el error en cada una).", ""]
        L += [f"Es condición del criterio desde #125: sin reportar fresca en más del {u.pagina_no_viva_max_pct:g} % de las muestras, "
              f"o con la edad por encima de {u.pagina_edad_max_ms / 1000:g} s durante una ventana de {u.pagina_edad_ventana_s / 60:g} min, "
              "el veredicto es NO_CONCLUYENTE — la medición del 17 dic dejó de reportar a los ~57 min y salió aprobada sin que nadie lo mirara (#65).", ""]
    else:
        L += ["## Página de escenas (condición del veredicto, #125)", "",
              "Esta medición no trae la salud de la página en sus muestras (se agregó después, #65): no se sabe si reportó fresca todo el rato, y sin ese dato no se aprueba.", ""]
    if r.get("descriptores"):
        d = r["descriptores"]
        L += ["## Descriptores del renderer de Chromium (informativo; no cambia el veredicto)", "",
              f"Descriptores abiertos del renderer: {d['inicio']:.0f} al empezar → {d['fin']:.0f} al terminar "
              f"(máximo {d['max']:.0f})" + (f", creciendo {d['pendiente_por_h']:+.0f} por hora" if d.get("pendiente_por_h") is not None else "") + ".", ""]
        if d.get("por_tipo_fin"):
            L += ["Al final, por tipo: " + ", ".join(f"{k} {v}" for k, v in sorted(d["por_tipo_fin"].items(), key=lambda kv: -kv[1])) + ".", ""]
        L += ["Con el arreglo de #116 (`Cache-Control: no-cache`, PR #155) el renderer debe quedar plano: si aquí crece, "
              "hay otra fuga. El `ulimits` del compose es solo la red de seguridad: sin él, el límite de 1024 de Docker "
              "en WSL reventaba con «Too many open files» y el SIGTRAP del issue #19.", ""]
    else:
        L += ["## Descriptores del renderer de Chromium (informativo; no cambia el veredicto)", "",
              "Esta medición no trae los descriptores del renderer en sus muestras (se agregó después, #115): "
              "no se sabe si la fuga del #19 creció durante la medición.", ""]
    if r.get("cocina"):
        c = r["cocina"]
        L += [f"Registro de la PC ({c['muestras']} muestras): CPU total media {c['cpu_total_media_pct']:.0f} %, cocina {c['cpu_media_pct']:.1f} %"
              + (f", WSL {c['cpu_wsl_media_pct']:.1f} %" if c.get("cpu_wsl_media_pct") is not None else "") + ".", ""]
    if r.get("cocina") and r["cocina"].get("activa_pct_tramos"):
        L += [f"Cocina activa (≥ {u.cocina_cpu_min_pct:g} % de la máquina) por tramos de {u.tramo_s / 60:g} min, desde que empezó la medición (% del tramo): " +
              ", ".join("—" if x is None else f"{x:.0f}" for x in r["cocina"]["activa_pct_tramos"]) + ".", ""]
    if r.get("desfase") and r["desfase"].get("serie_ms"):
        L += ["Desfase de audio y video a lo largo de la medición (ms, + = audio tarde): " +
              ", ".join(f"{x:+.0f}" for x in r["desfase"]["serie_ms"]) + ".", ""]
    if r.get("capturas", {}).get("identicas_seguidas"):
        L += [f"⚠ {r['capturas']['identicas_seguidas']} pares de capturas seguidas son idénticas: la escena pudo congelarse. "
              "Revisar `capturas/`.", ""]
    if r.get("advertencias_ffmpeg"):
        L += [f"FFmpeg dio {r['advertencias_ffmpeg']} advertencias (`docker logs`).", ""]
    L += ["## Cómo se midió", "",
          *([f"- **Lo que cuenta empieza en el minuto {r['evaluar_desde_s'] / 60:g}**: ese calentamiento se declaró antes de medir (`--calentamiento-min`); "
             "CPU, fotogramas, memoria, duración y cocina se evalúan desde ahí (reinicios y desfase, en toda la medición)."] if r.get("evaluar_desde_s") else []),
          f"- CPU: la que gasta el contenedor entero (cgroup), menos la de la propia medición; «sostenida» = la peor ventana de {u.cpu_ventana_s / 60:g} min, "
          f"como porcentaje de {r['hilos_maquina']:g} hilos. Se salta el calentamiento ({max(u.cpu_calentamiento_s, r.get('evaluar_desde_s') or 0):g} s).",
          f"- Fotogramas: duplicados + descartados que cuenta FFmpeg, entre los fotogramas totales, después del calentamiento.",
          f"- Memoria: memoria de trabajo del contenedor (como `docker stats`); la pendiente es de mínimos cuadrados, "
          f"después de {max(u.memoria_calentamiento_s, r.get('evaluar_desde_s') or 0):g} s de calentamiento.",
          "- Desfase: destello y pitido de la página de escena, leídos en el stream (ver `vtshow/pod/desfase.py`); resolución ±20 ms.",
          "- Página de escenas: en cada muestra se lee su `/v1/salud` (`pagina_viva` y `edad_ms`, #65); desde #125 es condición del veredicto (ver la sección «Página de escenas»).",
          "- Descriptores del renderer: en cada muestra se cuentan los de `/proc/<pid>/fd` de los procesos de Chromium con `--type=renderer`, con su tipo (memfd/shm, sockets, archivos…); informativo, no cambia el veredicto (#115).",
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
    anotar_veredicto(carpeta, v.a_dict(), RelojReal().ahora())     # el veredicto también queda en estado.json (#160)
    return r, v
