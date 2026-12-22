"""De los datos crudos al veredicto: dos horas de un pod falso (reloj falso) en cada situación que importa."""
import json

import pytest

from pod_comun import FuentesFalsas, correr_simulacion, csv_de_la_pc
from vtshow import cli
from vtshow.pod import informe, medir
from vtshow.pod.criterio import APROBADO, NO_APROBADO, NO_CONCLUYENTE, Umbrales
from vtshow.reloj import RelojFalso

HORAS = 2.0


def evaluar(tmp_path, *, horas=HORAS, cocina=40.0, hilos_maquina=16.0, umbrales=Umbrales(), **kw):
    """Mide `horas` de un pod falso y evalúa; `cocina` = % de la máquina que usa la cocina (None = sin registro de la PC)."""
    reloj = correr_simulacion(tmp_path, horas=horas, **kw)
    t0 = json.loads((tmp_path / "meta.json").read_text())["inicio_epoch_ms"] / 1000
    csv = None if cocina is None else csv_de_la_pc(tmp_path / "anfitrion.csv", t0, horas=horas, cocina_pct=cocina)
    return informe.generar(tmp_path, hilos_maquina=hilos_maquina, umbrales=umbrales, cocina_csv=csv)


def prueba(v, nombre):
    return next(p for p in v.pruebas if p.nombre == nombre)


def test_dos_horas_sanas_con_la_cocina_activa_se_aprueban(tmp_path):
    r, v = evaluar(tmp_path)
    assert v.resultado == APROBADO, v.razones
    assert r["duracion_s"] == pytest.approx(7200, abs=20)
    assert r["cpu"]["peor_ventana_hilos"] == pytest.approx(3.0, abs=0.05)             # lo que pusimos, sin la medición misma
    assert r["fotogramas"]["perdidos_pct"] == 0.0 and r["reinicios"] == 0
    assert r["desfase"]["final_ms"] == -20.0 and r["memoria"]["crecimiento_pct_h"] == pytest.approx(0.0, abs=0.01)
    assert (tmp_path / "informe.json").exists() and "APROBADO" in (tmp_path / "informe.md").read_text()


def test_un_pico_corto_no_es_cpu_sostenida_pero_uno_largo_si(tmp_path):
    pico = lambda dur: (lambda t: 12.0 if 3000 <= t < 3000 + dur else 3.0)           # 12 hilos = 75 % de la máquina
    _, v = evaluar(tmp_path / "corto", hilos=pico(20))
    assert v.resultado == APROBADO, "20 s de pico en una ventana de 5 min promedian poco"
    _, v = evaluar(tmp_path / "largo", hilos=pico(300))
    assert v.resultado == NO_APROBADO and prueba(v, "cpu_sostenida").estado == "falla"


def test_la_media_de_dos_horas_no_esconde_un_tramo_malo(tmp_path):
    """Una hora a 7 hilos (44 %) y otra a 1 (6 %): la media es 25 % pero la peor ventana pasa."""
    r, v = evaluar(tmp_path, hilos=lambda t: 7.0 if t < 3600 else 1.0)
    assert r["cpu"]["media_pct"] < 26 and r["cpu"]["peor_ventana_pct"] > 40
    assert v.resultado == NO_APROBADO


def test_el_porcentaje_es_de_la_maquina_que_se_diga(tmp_path):
    _, v = evaluar(tmp_path / "a", hilos=lambda t: 3.0, hilos_maquina=16.0)
    assert prueba(v, "cpu_sostenida").valor == pytest.approx(18.75, abs=0.5)
    _, v = evaluar(tmp_path / "b", hilos=lambda t: 3.0, hilos_maquina=8.0)
    assert prueba(v, "cpu_sostenida").valor == pytest.approx(37.5, abs=0.5) and v.resultado == NO_APROBADO


def test_la_cpu_de_la_propia_medicion_no_se_le_carga_al_pod(tmp_path):
    r, _ = evaluar(tmp_path, hilos=lambda t: 0.0)
    assert r["cpu"]["peor_ventana_hilos"] < 0.01


def test_una_fuga_de_memoria_no_se_aprueba(tmp_path):
    _, v = evaluar(tmp_path, mem_mb=lambda t: 1500 + 150 * t / 3600)                 # 10 % por hora
    assert v.resultado == NO_APROBADO and prueba(v, "memoria_estable").estado == "falla"


def test_lo_que_crece_al_calentar_no_es_una_fuga(tmp_path):
    _, v = evaluar(tmp_path, mem_mb=lambda t: 800 + 700 * min(t / 500, 1.0))
    assert v.resultado == APROBADO


def test_una_subida_lenta_dentro_de_lo_aceptable_pasa(tmp_path):
    _, v = evaluar(tmp_path, mem_mb=lambda t: 1500 + 45 * t / 3600)                  # 3 % por hora
    assert v.resultado == APROBADO


def test_los_fotogramas_perdidos_al_filo(tmp_path):
    _, v = evaluar(tmp_path / "bien", dup_por_s=0.09, drop_por_s=0.0)                # 0.3 %
    assert prueba(v, "fotogramas_perdidos").estado == "ok"
    _, v = evaluar(tmp_path / "mal", dup_por_s=0.1, drop_por_s=0.1)                  # 0.67 %
    assert v.resultado == NO_APROBADO and prueba(v, "fotogramas_perdidos").estado == "falla"


def test_el_audio_que_se_va_atrasando_se_nota_al_final(tmp_path):
    _, v = evaluar(tmp_path, desfase=lambda t: -20 + t * 0.05)                       # +340 ms a las 2 h
    assert v.resultado == NO_APROBADO
    d = prueba(v, "desfase_audio_video")
    assert d.estado == "falla" and d.valor > 100


def test_un_desfase_grande_que_se_corrige_solo_se_reporta_pero_vale_el_final(tmp_path):
    r, v = evaluar(tmp_path, desfase=lambda t: 250.0 if t < 3600 else 10.0)
    assert v.resultado == APROBADO and r["desfase"]["maximo_abs_ms"] == 250.0


def test_un_reinicio_a_media_medicion_no_deja_aprobar(tmp_path):
    r, v = evaluar(tmp_path, reinicios_en=(3600.0,))
    assert r["reinicios"] >= 1 and v.resultado == NO_CONCLUYENTE
    assert prueba(v, "sin_reinicios").estado == "falla"
    assert r["fotogramas"]["perdidos_pct"] == 0.0, "el contador que vuelve a cero no es un fotograma perdido"


def test_un_reinicio_mas_una_medida_mala_es_no_aprobado(tmp_path):
    _, v = evaluar(tmp_path, reinicios_en=(3600.0,), hilos=lambda t: 6.0)
    assert v.resultado == NO_APROBADO


def test_una_prueba_corta_no_es_la_medicion_del_hito(tmp_path):
    r, v = evaluar(tmp_path, horas=0.5)
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "duracion").estado == "falla"
    assert all(prueba(v, n).estado == "ok" for n in ("cpu_sostenida", "fotogramas_perdidos", "desfase_audio_video", "memoria_estable"))


def test_sin_el_registro_de_la_pc_no_se_sabe_si_la_cocina_corria(tmp_path):
    _, v = evaluar(tmp_path, cocina=None)
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "cocina_activa").estado == "sin_datos"


def test_la_cocina_parada_no_cuenta_como_cocina_activa(tmp_path):
    _, v = evaluar(tmp_path, cocina=0.5)
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "cocina_activa").estado == "falla"


def test_el_registro_de_la_pc_de_otra_hora_no_cuenta(tmp_path):
    reloj = correr_simulacion(tmp_path, horas=HORAS)
    csv = csv_de_la_pc(tmp_path / "otro.csv", 1_000_000.0, horas=HORAS)
    _, v = informe.generar(tmp_path, cocina_csv=csv)
    assert prueba(v, "cocina_activa").estado == "sin_datos"


def test_un_stream_con_otro_perfil_no_se_aprueba(tmp_path):
    malo = {"ok": True, "video": {"codec": "h264", "perfil": "High", "ancho": 1920, "alto": 1080, "fps": 30.0},
            "audio": {"codec": "aac", "frecuencia": 48000, "canales": 2}, "claves_s": [2.0, 2.0]}
    _, v = evaluar(tmp_path / "tam", sonda=lambda t: malo)
    assert v.resultado == NO_CONCLUYENTE and "1280×720" in prueba(v, "perfil_del_stream").detalle
    _, v = evaluar(tmp_path / "clave", sonda=lambda t: {**malo, "video": {**malo["video"], "ancho": 1280, "alto": 720}, "claves_s": [2.0, 4.0, 2.0]})
    assert v.resultado == NO_CONCLUYENTE and "fotogramas clave" in prueba(v, "perfil_del_stream").detalle
    _, v = evaluar(tmp_path / "fps", sonda=lambda t: {**malo, "video": {**malo["video"], "ancho": 1280, "alto": 720, "fps": 24.0}})
    assert "fps" in prueba(v, "perfil_del_stream").detalle


def test_una_sonda_que_falla_de_vez_en_cuando_se_nota(tmp_path):
    bueno = FuentesFalsas(RelojFalso()).sonda()
    _, v = evaluar(tmp_path, sonda=lambda t: {"ok": False, "error": "timeout"} if 3000 < t < 3400 else bueno)
    assert v.resultado == NO_CONCLUYENTE and "fallaron" in prueba(v, "perfil_del_stream").detalle


def test_todas_las_sondas_fallando_no_se_aprueba(tmp_path):
    _, v = evaluar(tmp_path, sonda=lambda t: {"ok": False, "error": "x"})
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "perfil_del_stream").estado == "sin_datos"


def test_sin_desfase_al_final_no_se_aprueba(tmp_path):
    _, v = evaluar(tmp_path, desfase=lambda t: None if t > 7000 else -20.0)
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "desfase_audio_video").estado == "sin_datos"


def test_una_escena_congelada_se_avisa_en_el_informe(tmp_path):
    r, _ = evaluar(tmp_path, congelado=True)
    assert r["capturas"]["identicas_seguidas"] >= 100
    assert "pudo congelarse" in (tmp_path / "informe.md").read_text()


def test_el_informe_muestra_la_salud_de_la_pagina(tmp_path):
    r, v = evaluar(tmp_path)
    assert v.resultado == APROBADO, v.razones
    p = r["pagina"]
    assert p["con_salud"] == p["viva"] and p["con_salud"] > 100 and p["edad_ms_max"] == 120
    assert "reportó fresca" in (tmp_path / "informe.md").read_text()


def test_una_pagina_que_deja_de_reportar_cambia_el_veredicto(tmp_path):
    # lo del 17 dic (#65): a los ~57 min la página dejó de reportar y el informe dijo APROBADO sin mirarlo.
    # Desde #125 la página es condición: sin reportar en más del 2 % de las muestras (y con la edad
    # disparada el resto de la medición) el veredicto es NO_CONCLUYENTE, y el informe lo dice.
    def escena(t):
        viva = t < 57 * 60
        return {"pagina_viva": viva, "pagina_lista": viva, "edad_ms": 120 if viva else int((t - 57 * 60) * 1000)}
    r, v = evaluar(tmp_path, escena=escena)
    p = r["pagina"]
    assert 0 < p["viva"] < p["con_salud"] and p["edad_ms_ultima"] > 3_600_000
    assert p["no_viva_pct"] > 2.0 and p["edad_sobre_max_s"] >= 300.0, p
    assert v.resultado == NO_CONCLUYENTE, v.razones
    assert "condición del veredicto" in (tmp_path / "informe.md").read_text()


def test_la_ventana_de_edad_de_la_pagina_se_mide_en_el_resumen(tmp_path):
    # La página «responde» pero su edad queda en 20 s durante 10 min seguidos: la ventana se mide.
    def escena(t):
        return {"pagina_viva": True, "pagina_lista": True, "edad_ms": 20000 if 600 <= t <= 1200 else 120}
    r, v = evaluar(tmp_path, escena=escena)
    assert r["pagina"]["edad_sobre_max_s"] >= 300.0, r["pagina"]
    assert v.resultado == NO_CONCLUYENTE, v.razones


def test_la_ventana_de_edad_se_reinicia_cuando_la_pagina_vuelve_a_reportar_fresca():
    # Dos baches de 60 s separados por una muestra fresca no son una ventana de 180 s: la ventana mayor es la de 60 s.
    edades = [20000, 20000, 100, 20000, 20000]
    muestras = [{"epoch_ms": n * 60_000, "escena": {"pagina_viva": e < 10000, "edad_ms": e}} for n, e in enumerate(edades)]
    assert informe._pagina(muestras)["edad_sobre_max_s"] == 60.0


def test_las_lecturas_de_salud_con_error_se_cuentan_y_se_dicen(tmp_path):
    # El servidor de escenas caído desde los 50 min: esas muestras no son «página viva», no
    # desaparecen de la razón, y la última edad que se reporta es el error, no una edad vieja.
    def escena(t):
        if t >= 3000:
            return {"error": "el servidor de escenas respondió 503"}
        return {"pagina_viva": True, "pagina_lista": True, "edad_ms": 120}
    r, v = evaluar(tmp_path, escena=escena)
    p = r["pagina"]
    assert p["con_error"] == p["muestras"] - p["con_salud"] and p["con_error"] > 0
    assert p["viva"] == p["con_salud"] > 0, "las que sí se leyeron, vivas; las de error no se cuelan en la razón"
    assert p["edad_ms_ultima"] is None and "503" in p["ultima_error"], \
        "la última muestra es la que manda: si falló, se dice el error, no la edad de una anterior"
    md = (tmp_path / "informe.md").read_text()
    assert "no se pudo leer la salud" in md and "503" in md
    # desde #125 las muestras con error cuentan como página no viva: más del 2 % sin leer la salud
    # deja el veredicto en NO_CONCLUYENTE (no saber no es «página viva»)
    assert r["pagina"]["no_viva_pct"] > 2.0
    assert v.resultado == NO_CONCLUYENTE, v.razones


def test_el_informe_muestra_los_descriptores_del_renderer_y_su_crecimiento(tmp_path):
    """El registro del #115: a ~250/min durante 2 h el renderer pasa de 100 a ~30 100 descriptores, y el informe lo dice."""
    r, v = evaluar(tmp_path, descriptores_renderer=lambda t: 100 + int(250 * t / 60))
    d = r["descriptores"]
    assert d["inicio"] == 100 and d["fin"] == pytest.approx(30100, abs=300) and d["max"] == d["fin"], d
    assert d["pendiente_por_h"] == pytest.approx(15000, abs=200), d
    assert d["por_tipo_fin"]["memfd_shm"] == d["fin"] // 2, d
    md = (tmp_path / "informe.md").read_text()
    assert "## Descriptores del renderer de Chromium" in md and "red de seguridad" in md and "#116" in md
    assert v.resultado == APROBADO, v.razones          # informativo: el veredicto no cambia


def test_una_medicion_vieja_sin_descriptores_se_dice_en_el_informe(tmp_path):
    r, _ = evaluar(tmp_path)                                              # sin descriptores en las muestras
    assert r["descriptores"] is None
    assert "no trae los descriptores del renderer" in (tmp_path / "informe.md").read_text()


def test_el_informe_dice_que_sigue_en_cada_caso(tmp_path):
    _, v = evaluar(tmp_path / "ok")
    assert "hito 3" in (tmp_path / "ok" / "informe.md").read_text()
    _, v = evaluar(tmp_path / "mal", hilos=lambda t: 8.0)
    md = (tmp_path / "mal" / "informe.md").read_text()
    assert "plan B" in md and "obs_ws" in md
    _, v = evaluar(tmp_path / "corto", horas=0.5)
    assert "Todavía no" in (tmp_path / "corto" / "informe.md").read_text()


def test_el_informe_reparte_la_cpu_por_programa(tmp_path):
    r, _ = evaluar(tmp_path)
    assert r["por_programa"]["chromium"]["cpu_hilos"] == pytest.approx(2.0, abs=0.05)
    assert r["por_programa"]["ffmpeg"]["cpu_hilos"] == pytest.approx(1.0, abs=0.05)
    assert "| chromium |" in (tmp_path / "informe.md").read_text()


def test_el_informe_se_puede_recalcular_con_otros_umbrales_sin_volver_a_medir(tmp_path):
    evaluar(tmp_path, hilos=lambda t: 5.0)                                            # 31 %: no pasa con 25
    _, v = informe.generar(tmp_path, umbrales=Umbrales(cpu_max_pct=35.0),
                           cocina_csv=tmp_path / "anfitrion.csv")
    assert v.resultado == APROBADO


def test_una_linea_cortada_por_un_apagon_no_invalida_lo_demas(tmp_path):
    correr_simulacion(tmp_path, horas=HORAS)
    with open(tmp_path / "muestras.jsonl", "a") as f:
        f.write('{"epoch_ms": 17660000')
    r = informe.resumir(tmp_path)
    assert r["muestras"] >= 720 and r["duracion_s"] == pytest.approx(7200, abs=20)


def test_una_carpeta_vacia_no_se_aprueba(tmp_path):
    _, v = informe.generar(tmp_path)
    assert v.resultado == NO_CONCLUYENTE


# ── el comando ───────────────────────────────────────────────────────

def test_el_comando_informe_sale_con_el_codigo_del_veredicto(tmp_path, capsys):
    ok, mal, corto = tmp_path / "ok", tmp_path / "mal", tmp_path / "corto"
    for carpeta, kw in ((ok, {}), (mal, {"hilos": lambda t: 8.0}), (corto, {"horas": 0.5})):
        horas = kw.pop("horas", HORAS)
        correr_simulacion(carpeta, horas=horas, **kw)
        t0 = json.loads((carpeta / "meta.json").read_text())["inicio_epoch_ms"] / 1000
        csv_de_la_pc(carpeta / "pc.csv", t0, horas=horas)
    assert cli.main(["pod", "informe", str(ok), "--cocina", str(ok / "pc.csv")]) == 0
    assert cli.main(["pod", "informe", str(mal), "--cocina", str(mal / "pc.csv")]) == 1
    assert cli.main(["pod", "informe", str(corto), "--cocina", str(corto / "pc.csv")]) == 2
    assert "VEREDICTO: NO APROBADO" in capsys.readouterr().out
    # los umbrales se ajustan desde la línea de comandos
    assert cli.main(["pod", "informe", str(mal), "--cocina", str(mal / "pc.csv"), "--cpu-max", "60"]) == 0


# ── piezas de la estadística ────────────────────────────────────────

def test_la_pendiente_es_de_minimos_cuadrados():
    assert informe.pendiente([0, 1, 2, 3], [1, 3, 5, 7]) == pytest.approx(2.0)
    assert informe.pendiente([1, 1, 1], [1, 2, 3]) == 0.0
    assert informe.pendiente([0, 1, 2, 3, 4], [5, 5, 5, 5, 5]) == 0.0


def intervalos(valores, paso=10.0):
    """Hilos por intervalo de `paso` s → (inicio, fin, µs de CPU)."""
    return [(i * paso, (i + 1) * paso, v * paso * 1e6) for i, v in enumerate(valores)]


def test_la_peor_ventana_es_la_de_mas_cpu():
    iv = intervalos([1.0] * 30 + [5.0] * 30 + [1.0] * 30)                       # 900 s, un tramo de 300 s a 5 hilos
    hilos, largo = informe.peor_ventana(iv, 300.0)
    assert hilos == pytest.approx(5.0, abs=0.01) and largo == 300.0
    hilos, _ = informe.peor_ventana(intervalos([1.0] * 30 + [5.0] * 15 + [1.0] * 30), 300.0)
    assert hilos == pytest.approx(3.0, abs=0.01)                                # 150 s a 5 y 150 s a 1


def test_si_se_midio_menos_que_una_ventana_vale_todo_lo_medido():
    hilos, largo = informe.peor_ventana(intervalos([2.0] * 10), 300.0)
    assert hilos == pytest.approx(2.0) and largo == pytest.approx(100.0)
    assert informe.peor_ventana([], 300.0) is None


# ── la forma de la memoria: ¿fuga o calentamiento? (informativo: el veredicto no cambia) ──

import math  # noqa: E402


def test_un_calentamiento_lento_se_ve_en_las_mitades_pero_el_veredicto_sigue_la_regla(tmp_path):
    """Sube rápido y se asienta (constante de 30 min): la primera mitad crece mucho y la segunda casi nada."""
    r, v = evaluar(tmp_path, mem_mb=lambda t: 800 + 400 * (1 - math.exp(-t / 1800)))
    primera, segunda = r["memoria"]["crecimiento_pct_h_mitades"]
    assert primera > 20 and segunda < 5
    assert v.resultado == NO_APROBADO and prueba(v, "memoria_estable").estado == "falla"      # la regla no se ablanda sola
    md = (tmp_path / "informe.md").read_text()
    assert "ya crece dentro del límite" in md and "sigue creciendo por encima" not in md
    tramos = r["memoria"]["tramos_mb"]
    assert len(tramos) == 9 and tramos[0] < tramos[4] < tramos[8] and tramos[8] - tramos[7] < 10


def test_una_fuga_constante_crece_igual_en_las_dos_mitades(tmp_path):
    r, _ = evaluar(tmp_path, mem_mb=lambda t: 600 + 84 * t / 3600)
    primera, segunda = r["memoria"]["crecimiento_pct_h_mitades"]
    assert primera == pytest.approx(13.6, abs=0.5) and segunda == pytest.approx(12.1, abs=0.5)
    md = (tmp_path / "informe.md").read_text()
    assert "sigue creciendo por encima" in md and "ya crece dentro del límite" not in md


def test_el_informe_dice_que_programa_y_que_componente_crecen(tmp_path):
    r, _ = evaluar(tmp_path, mem_mb=lambda t: 600 + 84 * t / 3600,
                   rss_mb=lambda g, t: {"chromium": 900 + 60 * t / 3600, "ffmpeg": 250.0}[g],
                   detalle_mb=lambda t: {"anon": 400 + 80 * t / 3600, "archivo": 100.0, "compartida": 50.0})
    assert r["por_programa"]["chromium"].get("rss_pendiente_mb_h") == pytest.approx(60.0, abs=0.5)
    assert r["por_programa"]["ffmpeg"].get("rss_pendiente_mb_h") == pytest.approx(0.0, abs=0.5)
    assert r["memoria"]["componentes_mb_h"].get("anon") == pytest.approx(80.0, abs=0.5)
    assert r["memoria"]["componentes_mb_h"].get("archivo") == pytest.approx(0.0, abs=0.5)
    md = (tmp_path / "informe.md").read_text()
    assert "| chromium | 12 | 2.00 | 1020 | +60 |" in md and "| ffmpeg | 1 | 1.00 | 250 | +0 |" in md
    assert "memoria de los programas (anon) | +80 |" in md


def test_una_medicion_vieja_sin_desglose_no_se_rompe(tmp_path):
    r, _ = evaluar(tmp_path)                                              # sin `detalle` en el cgroup
    assert r["memoria"]["componentes_mb_h"] == {}
    assert "no trae el desglose de la memoria" in (tmp_path / "informe.md").read_text()


def test_el_informe_muestra_cuando_estuvo_activa_la_cocina_y_cuando_no(tmp_path):
    """Una cocina que se para a los 50 min: la lista por tramos de 15 min dice cuándo, y la condición no pasa."""
    r, v = evaluar(tmp_path, cocina=lambda t: 40.0 if t < 3000 else 0.5)
    tramos = r["cocina"]["activa_pct_tramos"]
    assert tramos[:3] == [100.0, 100.0, 100.0] and tramos[4:] == [0.0] * 5 and 30 < tramos[3] < 36
    assert r["cocina"]["activa_pct_tiempo"] == pytest.approx(41.7, abs=0.5)
    assert prueba(v, "cocina_activa").estado == "falla" and v.resultado == NO_CONCLUYENTE
    assert "por tramos de 15 min" in (tmp_path / "informe.md").read_text()


def test_una_medicion_de_dos_horas_con_la_primera_muestra_unos_milisegundos_tarde_cuenta_como_completa(tmp_path):
    """El caso real del 16 dic: `medir --horas 2` dejó la medición apenas por debajo de las 2 h y el informe decía «prueba corta» con «120 min»."""
    import shutil
    evaluar(tmp_path / "base")
    muestras = informe.cargar_jsonl(tmp_path / "base" / "muestras.jsonl")
    inicio = muestras[0]["epoch_ms"]
    muestras[0]["epoch_ms"] = inicio + 30                              # la primera muestra, 30 ms después de arrancar
    muestras[-1]["epoch_ms"] = inicio + 7_200_000 - 10                 # la última, 10 ms antes de las 2 h exactas
    carpeta = tmp_path / "justo"
    shutil.copytree(tmp_path / "base", carpeta)
    (carpeta / "muestras.jsonl").write_text("".join(json.dumps(m) + "\n" for m in muestras))
    r, v = informe.generar(carpeta)
    assert 7199.9 < r["duracion_s"] < 7200.0, "el caso tiene que quedar justo por debajo de las 2 h"
    assert prueba(v, "duracion").estado == "ok"


# ── 3 h con la primera hora de calentamiento y la cocina por ventanas de 10 min (decisión del 17 dic) ──

def escalon(t):
    """Como el del 16 dic: plano en 630 MB, sube 130 MB entre el min 34.5 y el 39.5 y se queda ahí."""
    return 630 + 130 * min(max((t - 2070) / 300, 0.0), 1.0)


def cocina_a_rachas(t):
    """5 min cocinando y 6 min casi parada, otra vez: 45 % de las muestras sueltas, pero siempre trabajando."""
    return 40.0 if (t % 660) < 300 else 0.5


def test_el_escalon_de_memoria_en_la_primera_hora_no_cuenta_si_la_hora_se_declaro_de_calentamiento(tmp_path):
    r, v = evaluar(tmp_path / "con", horas=3.0, calentamiento_min=60, mem_mb=escalon, cocina=cocina_a_rachas)
    assert v.resultado == APROBADO, v.razones
    assert r["evaluar_desde_s"] == 3600.0 and r["memoria"]["crecimiento_pct_h"] == pytest.approx(0.0, abs=0.1)
    assert prueba(v, "duracion").valor == "120.0 min"
    _, v = evaluar(tmp_path / "sin", horas=3.0, calentamiento_min=0, mem_mb=escalon, cocina=cocina_a_rachas)
    assert v.resultado == NO_APROBADO and prueba(v, "memoria_estable").estado == "falla", "sin calentamiento, el escalón sí se nota"


def test_el_calentamiento_no_esconde_un_crecimiento_que_sigue_despues(tmp_path):
    """Una hora de calentamiento no perdona una fuga que sigue en las horas que cuentan."""
    _, v = evaluar(tmp_path, horas=3.0, calentamiento_min=60, mem_mb=lambda t: 630 + 84 * t / 3600, cocina=cocina_a_rachas)
    assert v.resultado == NO_APROBADO and prueba(v, "memoria_estable").estado == "falla"


def test_las_dos_horas_que_cuentan_son_dos_horas_aunque_se_midieran_tres(tmp_path):
    r, v = evaluar(tmp_path / "corta", horas=2.5, calentamiento_min=60, cocina=cocina_a_rachas)      # 1.5 h evaluadas
    assert v.resultado == NO_CONCLUYENTE and prueba(v, "duracion").estado == "falla"
    assert "90.0 min" in prueba(v, "duracion").detalle and "calentamiento" in prueba(v, "duracion").detalle
    r, v = evaluar(tmp_path / "justa", horas=3.0, calentamiento_min=60, cocina=cocina_a_rachas)
    assert prueba(v, "duracion").estado == "ok"


def test_el_calentamiento_se_declara_al_medir_y_queda_en_meta_pero_se_puede_pedir_otro_al_evaluar(tmp_path):
    evaluar(tmp_path, horas=3.0, calentamiento_min=60, mem_mb=escalon, cocina=cocina_a_rachas)
    assert json.loads((tmp_path / "meta.json").read_text())["plan"]["calentamiento_s"] == 3600
    r, v = informe.generar(tmp_path, umbrales=Umbrales(evaluar_desde_s=0.0), cocina_csv=tmp_path / "anfitrion.csv")
    assert r["evaluar_desde_s"] == 0.0 and v.resultado == NO_APROBADO, "con otro valor pedido al evaluar, manda ese (y se nota)"


def test_la_cocina_que_baja_a_casi_cero_entre_etapas_sigue_activa_por_ventanas(tmp_path):
    r, v = evaluar(tmp_path / "rachas", cocina=cocina_a_rachas)
    assert r["cocina"]["activa_pct_tiempo"] < 50 and r["cocina"].get("activa_pct_ventanas") == 100.0
    assert prueba(v, "cocina_activa").estado == "ok" and v.resultado == APROBADO


def test_una_cocina_parada_media_medicion_no_pasa_por_ventanas(tmp_path):
    r, v = evaluar(tmp_path, cocina=lambda t: 40.0 if t < 2700 else 0.5)                # 37 % del tiempo
    assert r["cocina"].get("activa_pct_ventanas", 100.0) < 50
    assert prueba(v, "cocina_activa").estado == "falla" and v.resultado == NO_CONCLUYENTE


def test_la_linea_de_comandos_acepta_el_calentamiento_al_medir_y_al_evaluar(tmp_path):
    evaluar(tmp_path, horas=3.0, calentamiento_min=60, mem_mb=escalon, cocina=cocina_a_rachas)
    pc = str(tmp_path / "anfitrion.csv")
    assert cli.main(["pod", "informe", str(tmp_path), "--cocina", pc]) == 0                         # lo declarado al medir
    assert cli.main(["pod", "informe", str(tmp_path), "--cocina", pc, "--evaluar-desde-min", "0"]) == 1
    assert cli.main(["pod", "informe", str(tmp_path), "--cocina", pc, "--evaluar-desde-min", "60"]) == 0


def test_un_pico_de_cpu_en_la_hora_de_calentamiento_no_cuenta_y_uno_despues_si(tmp_path):
    pico = lambda desde: (lambda t: 12.0 if desde <= t < desde + 600 else 3.0)               # 10 min a 75 % de la máquina
    _, v = evaluar(tmp_path / "antes", horas=3.0, calentamiento_min=60, hilos=pico(1800), cocina=cocina_a_rachas)
    assert v.resultado == APROBADO, "el pico fue en la hora de calentamiento"
    _, v = evaluar(tmp_path / "despues", horas=3.0, calentamiento_min=60, hilos=pico(5400), cocina=cocina_a_rachas)
    assert v.resultado == NO_APROBADO and prueba(v, "cpu_sostenida").estado == "falla"


# ── el registro de la PC sin encabezado o con marca de orden de bytes ───────────────────────────────

def verificar_el_registro_sin_encabezado_o_con_bom_se_lee_igual(tmp_path):
    """Con el encabezado perdido, la primera fila de datos se tomaba por los nombres de las columnas y el informe decía
    «no hay registro de la PC» teniéndolo delante (corrida real del 17 dic)."""
    con = csv_de_la_pc(tmp_path / "con.csv", 1_000_000.0, horas=0.1)
    texto = con.read_text()
    (tmp_path / "sin.csv").write_text(texto.split("\n", 1)[1])
    (tmp_path / "bom.csv").write_bytes(b"\xef\xbb\xbf" + texto.encode())
    (tmp_path / "crlf.csv").write_bytes(texto.replace("\n", "\r\n").encode())
    esperado = informe.cargar_cocina(con)
    assert len(esperado) > 30 and esperado[0].get("cpu_cocina") == 40.0
    for nombre in ("sin", "bom", "crlf"):
        assert informe.cargar_cocina(tmp_path / f"{nombre}.csv") == esperado, nombre


def test_el_registro_sin_encabezado_o_con_bom_se_lee_igual(tmp_path):
    verificar_el_registro_sin_encabezado_o_con_bom_se_lee_igual(tmp_path)


def verificar_un_registro_sin_encabezado_cuenta_como_registro_de_la_pc(tmp_path):
    reloj = correr_simulacion(tmp_path, horas=HORAS)
    t0 = json.loads((tmp_path / "meta.json").read_text())["inicio_epoch_ms"] / 1000
    con = csv_de_la_pc(tmp_path / "con.csv", t0, horas=HORAS)
    sin = tmp_path / "anfitrion.csv"
    sin.write_text(con.read_text().split("\n", 1)[1])
    r, v = informe.generar(tmp_path, cocina_csv=sin)
    assert prueba(v, "cocina_activa").estado == "ok" and v.resultado == APROBADO, v.razones


def test_un_registro_sin_encabezado_cuenta_como_registro_de_la_pc(tmp_path):
    verificar_un_registro_sin_encabezado_cuenta_como_registro_de_la_pc(tmp_path)


# ── la lectura final del desfase: mediana, dispersión y respaldo ─────────────────────────────────

def verificar_la_lectura_final_ruidosa_se_dice_y_se_respalda_con_las_ultimas(tmp_path):
    ruido = lambda t: 70.0 if t > 7000 else 3.0                       # solo la lectura final sale dispersa
    r, v = evaluar(tmp_path, desfase=lambda t: -48.0 if t > 7000 else -12.0, dispersion=ruido)
    d = r["desfase"]
    assert d["final_pares"] == 12 and d["final_dispersion_ms"] == 70.0 and d["respaldo_lecturas"] == 3, d
    assert d["respaldo_ms"] == -12.0, d                              # la mediana de las tres últimas: -12, -12, -48
    p = prueba(v, "desfase_audio_video")
    assert p.estado == "ok" and "ruidosa" in p.detalle and "12 pares" in p.detalle, p.detalle
    assert "ruidosa" in (tmp_path / "informe.md").read_text()
    # si lo que respalda tampoco pasa, no se aprueba
    r2, v2 = evaluar(tmp_path / "malo", desfase=lambda t: -48.0 if t > 7000 else -150.0, dispersion=ruido)
    assert prueba(v2, "desfase_audio_video").estado == "falla" and v2.resultado == NO_APROBADO


def test_la_lectura_final_ruidosa_se_dice_y_se_respalda_con_las_ultimas(tmp_path):
    verificar_la_lectura_final_ruidosa_se_dice_y_se_respalda_con_las_ultimas(tmp_path)


def test_una_lectura_final_limpia_no_menciona_ruido(tmp_path):
    r, v = evaluar(tmp_path, desfase=lambda t: -20.0)
    assert prueba(v, "desfase_audio_video").estado == "ok" and "ruidosa" not in prueba(v, "desfase_audio_video").detalle
    assert r["desfase"]["final_dispersion_ms"] == 3.0


# ── páginas enormes (THP) y el escalón de FFmpeg (issue 15) ──────────

def _sube(t, desde, dura):
    """0 antes de `desde`, 1 después de `desde + dura`, y una rampa entre los dos."""
    return min(max((t - desde) / dura, 0.0), 1.0)


def _pod_con_escalon(thp_es_del_escalon=True, extra_ffmpeg=lambda t: 0.0):
    """FFmpeg sube 135 MB entre el min 50 y el 54; `thp_es_del_escalon`: 130 de ellos están en páginas enormes."""
    return dict(
        rss_mb=lambda g, t: {"chromium": 900.0, "ffmpeg": 250.0 + 135 * _sube(t, 3000, 240) + extra_ffmpeg(t)}[g],
        thp_mb=lambda g, t: (130 * _sube(t, 3000, 240) if thp_es_del_escalon else 0.0) if g == "ffmpeg" else 0.0,
        thp_sistema=lambda t: {"colapsos": int(65 * _sube(t, 3000, 240)) if thp_es_del_escalon else 0, "fallos": 40, "paginas": 48},
        detalle_mb=lambda t: {"anon": 600.0, "anon_thp": 130 * _sube(t, 3000, 240) if thp_es_del_escalon else 0.0})


KERNEL = {"modo": "madvise", "khugepaged_pausa_ms": 10000, "khugepaged_paginas": 4096}


def evaluar_con_kernel(tmp_path, config=KERNEL, **kw):
    """Lo mismo que `evaluar`, con la configuración de páginas enormes que se diga en vez de la del equipo que corre la prueba."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(medir, "leer_thp", lambda *a: dict(config))
        return evaluar(tmp_path, **kw)


def verificar_el_informe_dice_si_el_escalon_de_ffmpeg_es_de_paginas_enormes(tmp_path):
    r, _ = evaluar_con_kernel(tmp_path, **_pod_con_escalon())
    assert r["thp"]["configuracion"] == KERNEL
    salto = r["thp"]["salto_ffmpeg"]
    assert salto["mb"] == pytest.approx(135, abs=2), salto
    assert salto.get("thp_mb") == pytest.approx(130, abs=2) and salto.get("colapsos") == pytest.approx(65, abs=2), salto
    assert 49 <= salto["desde_min"] <= 51 and 53 <= salto["hasta_min"] <= 55, salto
    assert r["thp"]["ffmpeg_thp_mb"] == [pytest.approx(0, abs=1), pytest.approx(130, abs=1)]
    assert r["thp"]["contenedor_thp_mb"] == [pytest.approx(0, abs=1), pytest.approx(130, abs=1)]
    assert r["thp"]["colapsos"] == pytest.approx(65, abs=2)
    md = (tmp_path / "informe.md").read_text()
    assert "## Páginas enormes (THP)" in md and "no cambia el veredicto" in md
    assert "(96 % del salto)" in md and "≈ 130 MB" in md and "es de páginas enormes" in md
    assert "ffmpeg 385 (de ellos 130)" in md
    assert "modo `madvise`; `khugepaged` revisa cada 10 s, 4096 páginas por vuelta" in md


def test_el_informe_dice_si_el_escalon_de_ffmpeg_es_de_paginas_enormes(tmp_path):
    verificar_el_informe_dice_si_el_escalon_de_ffmpeg_es_de_paginas_enormes(tmp_path)


def verificar_un_escalon_que_no_es_de_paginas_enormes_se_dice_tambien(tmp_path):
    r, _ = evaluar_con_kernel(tmp_path, **_pod_con_escalon(thp_es_del_escalon=False))
    salto = r["thp"]["salto_ffmpeg"]
    assert salto["mb"] == pytest.approx(135, abs=2) and salto.get("thp_mb") == pytest.approx(0, abs=1) and salto.get("colapsos") == 0, salto
    assert "(0 % del salto)" in (tmp_path / "informe.md").read_text()


def test_un_escalon_que_no_es_de_paginas_enormes_se_dice_tambien(tmp_path):
    verificar_un_escalon_que_no_es_de_paginas_enormes_se_dice_tambien(tmp_path)


def verificar_una_subida_lenta_no_es_un_escalon(tmp_path):
    """20 MB/h de FFmpeg (una fuga lenta, 40 MB en toda la medición) no es un salto: en 6 min sube 2 MB."""
    r, _ = evaluar_con_kernel(tmp_path, rss_mb=lambda g, t: {"chromium": 900.0, "ffmpeg": 250.0 + 20 * t / 3600}[g],
                   thp_mb=lambda g, t: 0.0, thp_sistema=lambda t: {"colapsos": 0, "fallos": 40, "paginas": 48})
    assert "salto_ffmpeg" not in r["thp"], r["thp"]
    assert "ningún salto de 20 MB" in (tmp_path / "informe.md").read_text()


def test_una_subida_lenta_no_es_un_escalon(tmp_path):
    verificar_una_subida_lenta_no_es_un_escalon(tmp_path)


def test_el_escalon_de_ffmpeg_en_paginas_enormes_no_cambia_el_veredicto(tmp_path):
    """Es informativo: el escalón dentro de la hora de calentamiento no cuenta, con o sin THP; el veredicto es el mismo."""
    _, con = evaluar(tmp_path / "con", calentamiento_min=60, **_pod_con_escalon())
    _, sin = evaluar(tmp_path / "sin", calentamiento_min=60, rss_mb=lambda g, t: {"chromium": 900.0, "ffmpeg": 250.0 + 135 * _sube(t, 3000, 240)}[g])
    assert con.resultado == sin.resultado
    assert [(p.nombre, p.estado) for p in con.pruebas] == [(p.nombre, p.estado) for p in sin.pruebas]


def verificar_una_medicion_sin_datos_de_paginas_enormes_no_trae_la_seccion(tmp_path):
    r, _ = evaluar_con_kernel(tmp_path, config={})                        # como las dos primeras corridas largas
    assert r["thp"] is None
    assert "Páginas enormes" not in (tmp_path / "informe.md").read_text()


def test_una_medicion_sin_datos_de_paginas_enormes_no_trae_la_seccion(tmp_path):
    verificar_una_medicion_sin_datos_de_paginas_enormes_no_trae_la_seccion(tmp_path)


def test_el_salto_se_calcula_tambien_en_una_medicion_vieja_sin_paginas_enormes(tmp_path):
    """Las dos corridas largas ya hechas (sin THP) igual dicen cuánto fue el salto de FFmpeg y cuándo."""
    r, _ = evaluar_con_kernel(tmp_path, config={}, rss_mb=lambda g, t: {"chromium": 900.0, "ffmpeg": 250.0 + 135 * _sube(t, 3000, 240)}[g])
    assert r["thp"]["salto_ffmpeg"]["mb"] == pytest.approx(135, abs=2) and "thp_mb" not in r["thp"]["salto_ffmpeg"]
    md = (tmp_path / "informe.md").read_text()
    assert "Mayor salto de la memoria de FFmpeg: +135 MB entre el minuto 50 y el 54" in md and "% del salto" not in md
