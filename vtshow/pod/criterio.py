"""El criterio de decisión del hito 2: los umbrales del documento de diseño y el veredicto.

Medidas (con la cocina activa, en 2 h):

    CPU sostenida del pod      ≤ 25 % de la máquina (unos 4 de 16 hilos)
    fotogramas perdidos        < 0.5 %
    desfase de audio y video   < 100 ms al final
    memoria del pod            estable, sin crecer hora tras hora

Además, las condiciones sin las cuales ningún número vale: que se haya medido 2 horas, que el pod no se haya
reiniciado, que la cocina de verdad estuviera corriendo, que el stream tenga el perfil pedido (1280×720 a 30 fps,
fotograma clave cada 2 s) y que la página de escenas haya reportado fresca casi todo el rato (#125: con el
renderer congelado, FFmpeg sigue mandando el último cuadro y CPU, memoria y fotogramas se ven normales, así que
sin esta condición una medición con la página muerta salía aprobada, como el 17 dic). Un veredicto tiene tres resultados:

    aprobado        todo se midió y todo pasa
    no_aprobado     alguna medida no pasa (da igual lo demás): el plan B del documento entra en la conversación
    no_concluyente  nada falló, pero falta algo para poder aprobar (medición corta, sin prueba de la cocina…)

Nunca se aprueba por falta de datos. Los umbrales son los «propuestos, ajustables tras la primera medición»
del documento. Las definiciones de «sostenida» y «estable» las confirmó el manager el 2026-12-18 (#16; ver docs/decisiones.md).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

OK, FALLA, SIN_DATOS = "ok", "falla", "sin_datos"
APROBADO, NO_APROBADO, NO_CONCLUYENTE = "aprobado", "no_aprobado", "no_concluyente"


@dataclass(frozen=True)
class Umbrales:
    duracion_min_s: float = 7200.0
    duracion_tolerancia_s: float = 60.0       # `medir --horas 2` queda unos milisegundos abajo de 7200 s: sin esto fallaría por nada
    cpu_max_pct: float = 25.0                 # de la máquina entera
    cpu_ventana_s: float = 300.0              # «sostenida» = la peor ventana de este largo
    perdidos_max_pct: float = 0.5
    desfase_max_ms: float = 100.0
    desfase_dispersion_max_ms: float = 40.0   # lo que explica la resolución (±20 ms): más dispersión entre pares es ruido de la lectura
    memoria_crecimiento_max_pct_h: float = 5.0
    memoria_calentamiento_s: float = 600.0    # lo que Chromium crece al abrir la escena no cuenta
    memoria_min_span_s: float = 180.0         # con menos que esto no hay pendiente que valga
    cpu_calentamiento_s: float = 120.0
    clave_tolerancia_s: float = 0.15
    fps_tolerancia: float = 1.5
    cocina_cpu_min_pct: float = 5.0           # la cocina «activa» usa al menos esto de la máquina…
    cocina_tiempo_min_pct: float = 50.0       # …durante al menos esta parte de la medición
    evaluar_desde_s: float | None = None      # dónde empieza lo que cuenta; None = lo que se declaró al medir (`--calentamiento-min`)
    cocina_ventana_s: float = 600.0           # «la cocina estaba trabajando» se mira en ventanas de este largo, no en muestras sueltas
    tramo_s: float = 900.0                    # el informe resume la memoria y la cocina en tramos de este largo (no decide nada)
    pagina_no_viva_max_pct: float = 2.0       # la página sin reportar fresca en más de este % de las muestras invalida la medición (#125)
    pagina_edad_max_ms: float = 10000.0       # una edad mayor que esto ya es «la página no reporta fresca»
    pagina_edad_ventana_s: float = 300.0      # …y si se sostiene una ventana de este largo, también invalida (#125)


@dataclass
class Prueba:
    nombre: str
    estado: str                    # ok | falla | sin_datos
    valor: Any
    limite: str
    detalle: str
    clase: str = "medida"          # medida (umbral del documento) | condicion (para que la medida valga)


@dataclass
class Veredicto:
    resultado: str
    pruebas: list[Prueba] = field(default_factory=list)
    razones: list[str] = field(default_factory=list)

    def a_dict(self) -> dict:
        return {"resultado": self.resultado, "razones": self.razones, "pruebas": [asdict(p) for p in self.pruebas]}


def _sin(nombre: str, limite: str, que: str, clase: str = "medida") -> Prueba:
    return Prueba(nombre, SIN_DATOS, None, limite, f"no hay datos: {que}", clase)


def evaluar(r: dict[str, Any], u: Umbrales = Umbrales()) -> Veredicto:
    """`r` es el resumen que arma `informe.resumir`; aquí solo se compara con los umbrales."""
    pruebas: list[Prueba] = []

    # ── condiciones ──
    dur = r.get("duracion_s")
    desde = r.get("evaluar_desde_s") or 0.0
    evaluada = None if dur is None else dur - desde
    minimo = u.duracion_min_s - u.duracion_tolerancia_s
    completa = evaluada is not None and evaluada >= minimo
    pruebas.append(Prueba("duracion", OK if completa else FALLA,
                          None if evaluada is None else f"{evaluada / 60:.1f} min",
                          f"≥ {u.duracion_min_s / 3600:g} h (con {u.duracion_tolerancia_s:g} s de tolerancia)"
                          + (f", después de {desde / 60:g} min de calentamiento" if desde else ""),
                          "medición completa" if completa else
                          f"solo se evaluaron {(evaluada or 0) / 60:.1f} min" + (f" (de {dur / 60:.1f} medidos; los primeros {desde / 60:g} min son calentamiento)" if desde and dur else "") +
                          ": es una prueba corta, no la medición del hito",
                          "condicion"))
    rein = r.get("reinicios")
    pruebas.append(_sin("sin_reinicios", "0", "no hay estado del pod", "condicion") if rein is None else
                   Prueba("sin_reinicios", OK if rein == 0 else FALLA, rein, "0",
                          "el pod no se reinició" if rein == 0 else
                          f"el pod o el stream se reiniciaron {rein} vez/veces durante la medición: " + "; ".join(r.get("motivos_reinicio", [])),
                          "condicion"))
    cocina = r.get("cocina")
    if cocina is None:
        pruebas.append(_sin("cocina_activa", f"≥ {u.cocina_cpu_min_pct:g} % de la máquina, ≥ {u.cocina_tiempo_min_pct:g} % del tiempo",
                            "falta el registro de la PC (vtshow pod anfitrion): sin él no se sabe si la cocina corría", "condicion"))
    else:
        # Por ventanas de 10 min: la cocina baja a casi cero entre etapas (descarga, separación, conversión) y eso no es «parada».
        # Un resumen viejo sin ventanas cae a las muestras sueltas.
        activa = cocina.get("activa_pct_ventanas", cocina["activa_pct_tiempo"])
        unidad = f"de las ventanas de {u.cocina_ventana_s / 60:g} min" if "activa_pct_ventanas" in cocina else "del tiempo"
        pruebas.append(Prueba("cocina_activa", OK if activa >= u.cocina_tiempo_min_pct else FALLA, round(activa, 1),
                              f"≥ {u.cocina_tiempo_min_pct:g} % {unidad} con ≥ {u.cocina_cpu_min_pct:g} % de CPU de promedio"
                              if "activa_pct_ventanas" in cocina else
                              f"≥ {u.cocina_tiempo_min_pct:g} % del tiempo con ≥ {u.cocina_cpu_min_pct:g} % de CPU",
                              f"la cocina estuvo activa en el {activa:.0f} % {unidad} (CPU media {cocina['cpu_media_pct']:.1f} %)",
                              "condicion"))
    perfil = r.get("perfil_stream")
    if perfil is None:
        pruebas.append(_sin("perfil_del_stream", "1280×720 · 30 fps · clave cada 2 s", "ninguna sonda de ffprobe salió bien", "condicion"))
    else:
        pruebas.append(Prueba("perfil_del_stream", OK if not perfil["problemas"] else FALLA, perfil["resumen"],
                              perfil["esperado"], "el stream tiene el perfil pedido" if not perfil["problemas"] else
                              "; ".join(perfil["problemas"]), "condicion"))
    # La página viva es CONDICIÓN y no medida (#125): no dice que el pod rinda mal, dice que sin ella los
    # demás números no valen, porque un renderer congelado deja el último cuadro en pantalla con todo lo
    # demás en verde. Por eso su falla da NO_CONCLUYENTE (vía `fallas_cond`), no NO_APROBADO.
    pagina = r.get("pagina")
    limite_pagina = (f"sin reportar fresca en ≤ {u.pagina_no_viva_max_pct:g} % de las muestras y ninguna ventana de "
                     f"{u.pagina_edad_ventana_s / 60:g} min con edad > {u.pagina_edad_max_ms / 1000:g} s")
    if pagina is None:
        pruebas.append(_sin("pagina_viva", limite_pagina,
                            "la medición no trae la salud de la página de escenas (#65): un renderer congelado pasaría invisible",
                            "condicion"))
    else:
        no_viva_pct = pagina.get("no_viva_pct")
        if no_viva_pct is None and pagina.get("con_salud"):     # un resumen anterior a #125: se deriva de lo que trae
            no_viva_pct = (pagina["con_salud"] - pagina.get("viva", 0)) / pagina["con_salud"] * 100
        ventana_s = pagina.get("edad_sobre_max_s") or 0.0
        if no_viva_pct is None:
            pruebas.append(_sin("pagina_viva", limite_pagina, "ninguna muestra trae la salud de la página", "condicion"))
        else:
            pasa = no_viva_pct <= u.pagina_no_viva_max_pct and ventana_s < u.pagina_edad_ventana_s
            razones_pagina = []
            if no_viva_pct > u.pagina_no_viva_max_pct:
                razones_pagina.append(f"la página no reportó fresca en el {no_viva_pct:.1f} % de las muestras "
                                      f"({pagina.get('muestras', '?')} muestras; las de error cuentan como no viva)")
            if ventana_s >= u.pagina_edad_ventana_s:
                razones_pagina.append(f"la edad de la página pasó de {u.pagina_edad_max_ms / 1000:g} s durante "
                                      f"{ventana_s / 60:.1f} min seguidos")
            pruebas.append(Prueba("pagina_viva", OK if pasa else FALLA, round(no_viva_pct, 1), limite_pagina,
                                  "la página reportó fresca casi todo el rato "
                                  f"(sin reportar en el {no_viva_pct:.1f} % de las muestras; ventana mayor con edad alta: "
                                  f"{ventana_s:.0f} s)" if pasa else "; ".join(razones_pagina),
                                  "condicion"))

    # ── medidas ──
    cpu = r.get("cpu")
    pruebas.append(_sin("cpu_sostenida", f"≤ {u.cpu_max_pct:g} %", "sin muestras de CPU") if cpu is None else
                   Prueba("cpu_sostenida", OK if cpu["peor_ventana_pct"] <= u.cpu_max_pct else FALLA, round(cpu["peor_ventana_pct"], 2),
                          f"≤ {u.cpu_max_pct:g} % de la máquina",
                          (f"peor ventana de {u.cpu_ventana_s / 60:g} min" if cpu["ventana_completa"] else
                           f"se midió menos que una ventana de {u.cpu_ventana_s / 60:g} min: vale todo lo medido ({cpu['ventana_s'] / 60:.1f} min)") +
                          f": {cpu['peor_ventana_pct']:.1f} % ({cpu['peor_ventana_hilos']:.2f} de {cpu['hilos_maquina']:g} hilos); "
                          f"media {cpu['media_pct']:.1f} %"))
    fot = r.get("fotogramas")
    pruebas.append(_sin("fotogramas_perdidos", f"< {u.perdidos_max_pct:g} %", "FFmpeg no entregó su progreso") if fot is None else
                   Prueba("fotogramas_perdidos", OK if fot["perdidos_pct"] < u.perdidos_max_pct else FALLA, round(fot["perdidos_pct"], 3),
                          f"< {u.perdidos_max_pct:g} %",
                          f"{fot['duplicados']} duplicados + {fot['descartados']} descartados de {fot['total']} fotogramas"))
    des = r.get("desfase")
    if des is None or des.get("final_ms") is None:
        pruebas.append(_sin("desfase_audio_video", f"< {u.desfase_max_ms:g} ms",
                            "no se pudo medir el desfase al final" + (f" ({des['motivo']})" if des and des.get("motivo") else "")))
    else:
        inicial = f"al principio {des['inicial_ms']:+.0f} ms" if des.get("inicial_ms") is not None else "sin medida inicial"
        disp, pares = des.get("final_dispersion_ms"), des.get("final_pares")
        lectura = f"al final {des['final_ms']:+.0f} ms" + (f" (mediana de {pares} pares" + (f", de {des['final_min_ms']:+.0f} a {des['final_max_ms']:+.0f} ms)"
                                                       if des.get("final_min_ms") is not None else ")") if pares else "")
        resto = f"{inicial}; el mayor en toda la medición {des['maximo_abs_ms']:.0f} ms; resolución ±20 ms"
        # Una lectura final más dispersa de lo que explica la resolución no puede ser el único respaldo del veredicto:
        # se exige además que la mediana de las últimas lecturas pase. Nunca afloja nada: la lectura final sola ya tiene que pasar.
        ruidosa = disp is not None and disp > u.desfase_dispersion_max_ms
        respaldo, n_resp = des.get("respaldo_ms"), des.get("respaldo_lecturas") or 0
        if abs(des["final_ms"]) >= u.desfase_max_ms:
            estado, detalle = FALLA, f"{lectura} ({resto})"
        elif not ruidosa:
            estado, detalle = OK, f"{lectura} ({resto})"
        else:
            ruido = (f"lectura ruidosa: dispersión de {disp:.0f} ms entre pares, más de los {u.desfase_dispersion_max_ms:g} ms que explica la resolución")
            if n_resp < 2 or respaldo is None:
                estado, detalle = SIN_DATOS, f"{lectura}, pero {ruido}, y no hay otras lecturas que la respalden ({resto})"
            else:
                estado = OK if abs(respaldo) < u.desfase_max_ms else FALLA
                detalle = (f"{lectura}; {ruido}; respaldo: mediana de las últimas {n_resp} lecturas {respaldo:+.0f} ms ({resto})")
        if estado == SIN_DATOS:
            pruebas.append(_sin("desfase_audio_video", f"< {u.desfase_max_ms:g} ms", detalle))
        else:
            pruebas.append(Prueba("desfase_audio_video", estado, des["final_ms"], f"< {u.desfase_max_ms:g} ms", detalle))
    mem = r.get("memoria")
    pruebas.append(_sin("memoria_estable", f"crece ≤ {u.memoria_crecimiento_max_pct_h:g} % por hora", "muestras insuficientes después del calentamiento")
                   if mem is None else
                   Prueba("memoria_estable", OK if mem["crecimiento_pct_h"] <= u.memoria_crecimiento_max_pct_h else FALLA,
                          round(mem["crecimiento_pct_h"], 2), f"≤ {u.memoria_crecimiento_max_pct_h:g} % por hora",
                          f"{mem['pendiente_mb_h']:+.1f} MB por hora ({mem['crecimiento_pct_h']:+.1f} %); de {mem['inicio_mb']:.0f} a "
                          f"{mem['fin_mb']:.0f} MB, máximo {mem['max_mb']:.0f} MB"))

    fallas = [p for p in pruebas if p.estado == FALLA and p.clase == "medida"]
    fallas_cond = [p for p in pruebas if p.estado == FALLA and p.clase == "condicion" and p.nombre not in ("duracion", "cocina_activa")]
    faltas = [p for p in pruebas if p.estado == SIN_DATOS or (p.estado == FALLA and p.nombre in ("duracion", "cocina_activa"))]
    v = Veredicto(NO_CONCLUYENTE, pruebas)
    if fallas:
        v.resultado = NO_APROBADO
        v.razones = [f"{p.nombre}: {p.detalle}" for p in fallas]
    elif fallas_cond:
        v.resultado = NO_CONCLUYENTE
        v.razones = [f"{p.nombre}: {p.detalle}" for p in fallas_cond]
    elif faltas:
        v.resultado = NO_CONCLUYENTE
        v.razones = [f"{p.nombre}: {p.detalle}" for p in faltas]
    else:
        v.resultado = APROBADO
        v.razones = ["todas las medidas pasan en una medición completa, con la cocina activa"]
    return v
