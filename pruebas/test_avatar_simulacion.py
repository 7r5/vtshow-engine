"""Una canción completa, cuadro a cuadro, en el motor del avatar (pruebas/avatar/simulacion.mjs), con el plan
que arma el Núcleo de verdad: 3-4 minutos a 60 fps, para cada género, con letra, BPM y caras reales de pixela.

Lo que una prueba corta no ve: que el reloj aguanta los minutos, que la cara cambia cada 14 s sin repetirse,
que el balanceo va al BPM de cada tramo sin saltos, que el avatar nunca se sale del cuadro ni le falta una
imagen en memoria, y que al final queda quieto para el cierre. Después se rompe a propósito para ver que la
simulación se entera."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from avatar_mundo import envolvente_de, preparar_arte
from conftest import cancion_en_fila, en_vivo
from vtshow.nucleo import canto
from vtshow.reloj import MINUTO

RAIZ = Path(__file__).resolve().parents[1]
SIMULACION = RAIZ / "pruebas" / "avatar" / "simulacion.mjs"
WEB = RAIZ / "vtshow" / "avatar" / "web"


def _node() -> str:
    node = shutil.which("node")
    if not node:
        if os.environ.get("VTSHOW_EXIGIR_NAVEGADOR") == "1":
            pytest.fail("falta node: la simulación del avatar no puede correr")
        pytest.skip("falta node")
    return node


@pytest.fixture(scope="module")
def arte(tmp_path_factory):
    return preparar_arte(tmp_path_factory.mktemp("arte-sim"))


def correr(tmp_path, arte, plan, cada_expresion_s, motor: Path | None = None, avatar_extra=None) -> dict:
    capas = json.loads(next((arte.datos / "arte" / "pixela").glob("*/avatar_capas.json")).read_text(encoding="utf-8"))
    avatar = arte.paquete.avatar.model_dump()
    avatar.update(avatar_extra or {})
    entrada = tmp_path / "entrada.json"
    entrada.write_text(json.dumps({"capas": capas, "avatar": avatar, "plan": plan, "cada_expresion_s": cada_expresion_s}), encoding="utf-8")
    r = subprocess.run([_node(), str(SIMULACION), str(entrada)], capture_output=True, text=True, timeout=180, cwd=RAIZ,
                       env={**os.environ, **({"VTSHOW_MOTOR": str(motor)} if motor else {})})
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


def plan_de(p, reloj, genero, duracion_ms, **extra):
    en_vivo(p, reloj)
    cid = cancion_en_fila(p, reloj, titulo=f"Simulada {genero}", duracion_ms=duracion_ms, genero=genero, **extra)
    return canto.plan(p, cid)


@pytest.mark.parametrize("genero, minutos", [("ranchera", 4), ("cumbia", 3), ("rock", 3.5), ("metal", 3), (None, 4)])
def test_una_cancion_completa_sale_bien_de_principio_a_fin(p, reloj, arte, tmp_path, genero, minutos):
    plan = plan_de(p, reloj, genero, int(minutos * MINUTO))
    salida = correr(tmp_path, arte, plan, p.paquete.canto.cada_expresion_s)
    r = salida["resumen"]
    assert salida["problemas"] == [], "\n".join(salida["problemas"])
    assert r["cuadros"] >= minutos * 60 * 60, "recorrió la canción entera cuadro a cuadro"
    assert r["caras"] == [e["expresion"] for e in plan["expresiones"]] and len(r["caras"]) >= 12
    assert r["lineas"] == [1, 2, 3, 4, 5, 6] and r["aperturas_de_boca"] == 6
    assert r["sin_imagen"] == 0
    # el avatar nunca se movió más de lo que el encuadre le dejó de lugar
    assert r["peor_desplazamiento"]["x"] <= r["holgura"]["x"] + 1e-6 and r["peor_desplazamiento"]["y"] <= r["holgura"]["y"] + 1e-6
    # con el presupuesto justo, si todas las caras no caben a la vez la memoria se recicla y aun así nunca falta una
    c = r["cache"]
    assert c["usado"] <= c["presupuesto"]
    assert (c["liberadas"] > 0) == (c["todas_las_caras"] > c["presupuesto"]), "suelta imágenes si y solo si no caben todas"
    assert len(r["vaivenes"]) == len(r["caras"])


def con_envolvente(plan: dict, **extra) -> dict:
    """El plan como lo deja la cocina: la boca medida una sola vez (una ráfaga por línea de la letra)."""
    rafagas = [(l["inicio_ms"] / 1000, l["fin_ms"] / 1000, 200) for l in plan["letra"]]
    return {**plan, "boca_por": "envolvente", "boca": envolvente_de(rafagas, plan["duracion_ms"] / 1000), "boca_adelanto_ms": 0, **extra}


@pytest.mark.parametrize("ajuste_ms", [0, 150, -100])
def test_una_cancion_completa_con_la_boca_por_la_envolvente_de_la_cocina(p, reloj, arte, tmp_path, ajuste_ms):
    plan = con_envolvente(plan_de(p, reloj, "ranchera", 4 * MINUTO), boca_adelanto_ms=ajuste_ms)
    salida = correr(tmp_path, arte, plan, p.paquete.canto.cada_expresion_s)
    assert salida["problemas"] == [], "\n".join(salida["problemas"])
    r = salida["resumen"]
    assert r["boca_por"] == "envolvente" and r["aperturas_de_boca"] == 6 and r["lineas"] == [1, 2, 3, 4, 5, 6]


def test_sin_bpm_la_cancion_se_canta_igual_sin_balanceo(p, reloj, arte, tmp_path):
    plan = plan_de(p, reloj, "ranchera", 3 * MINUTO, bpm=None, desfase_ms=None)
    assert plan["balanceo"] is None
    salida = correr(tmp_path, arte, plan, p.paquete.canto.cada_expresion_s)
    assert salida["problemas"] == [], "\n".join(salida["problemas"])
    assert salida["resumen"]["peor_desplazamiento"]["x"] <= salida["resumen"]["holgura"]["x"]


def test_una_cancion_de_3_a_4_minutos_se_simula_en_segundos(p, reloj, arte, tmp_path):
    import time
    plan = plan_de(p, reloj, "ranchera", 4 * MINUTO)
    t0 = time.monotonic()
    correr(tmp_path, arte, plan, p.paquete.canto.cada_expresion_s)
    assert time.monotonic() - t0 < 30, "la simulación entera tiene que ser rápida para correrla en cada CI"


# ── romper a propósito: la simulación tiene que enterarse ─────────────────────────────

MOTOR_ROTO = [
    ("el balanceo no se apaga al final", "const sale = duracionMs === undefined ? 1 : (duracionMs - cursorMs) / (2 * tiempo);",
     "const sale = 1;", r"no queda quieto"),
    ("el balanceo va al doble de BPM", "const tiempo = 60000 / bal.bpm", "const tiempo = 30000 / bal.bpm", r"vaivenes|saltó"),
    ("el balanceo da saltos", "const fase = (cursorMs - (bal.desfase_ms ?? 0)) / periodo;",
     "const fase = (cursorMs - (bal.desfase_ms ?? 0)) / periodo + Math.floor(cursorMs / 1000) * 0.37;", r"saltó"),
    ("la cara cambia tarde", "if (e.desde_ms <= ms) cara = e.expresion;", "if (e.desde_ms <= ms - 100) cara = e.expresion;", r"de diferencia"),
    ("la letra aparece tarde", "if (l.inicio_ms <= ms && ms < l.fin_ms) actual = l;", "if (l.inicio_ms + 200 <= ms && ms < l.fin_ms) actual = l;", r"después de su inicio"),
    ("el karaoke no avanza", "progreso: (ms - actual.inicio_ms) / (actual.fin_ms - actual.inicio_ms)", "progreso: 0", r"no recorre toda"),
    ("la boca sin adelanto de histéresis", "this.umbral - this.histeresis", "this.umbral + 5", r"boca"),
    ("la envolvente corrida un paso", "const i = Math.floor(ms / boca.paso_ms);", "const i = Math.floor(ms / boca.paso_ms) + 50;", r"la boca (abrió|cerró)"),
    ("la envolvente con el paso equivocado", "const i = Math.floor(ms / boca.paso_ms);", "const i = Math.floor(ms / (boca.paso_ms * 2));", r"la boca"),
    ("el balanceo se sale de su amplitud", "rampa * (perfil.amplitud_px ?? 0) * Math.sin", "rampa * 2 * (perfil.amplitud_px ?? 0) * Math.sin", r"pasa de la amplitud"),
    ("el rebote hacia abajo", "const y = -rampa", "const y = rampa", r"rebote"),
    ("la caché suelta lo fijado", "!this.fijadas.has(k) && (!viejo", "(!viejo", r"soltó lo que debía|cierre|sin su imagen"),
]


@pytest.mark.mutacion
@pytest.mark.parametrize("nombre, antes, despues, delata", MOTOR_ROTO, ids=[m[0] for m in MOTOR_ROTO])
def test_la_simulacion_atrapa_un_motor_roto_a_proposito(p, reloj, arte, tmp_path, nombre, antes, despues, delata):
    import re
    original = (WEB / "motor.js").read_text(encoding="utf-8")
    assert original.count(antes) == 1, f"«{nombre}»: el texto a romper aparece {original.count(antes)} veces (tiene que ser 1)"
    roto = tmp_path / "motor.js"
    roto.write_text(original.replace(antes, despues, 1), encoding="utf-8")
    plan = plan_de(p, reloj, "ranchera", 4 * MINUTO)
    if nombre.startswith("la envolvente"):
        plan = con_envolvente(plan)
    salida = correr(tmp_path, arte, plan, p.paquete.canto.cada_expresion_s, motor=roto)
    assert salida["problemas"], f"SOBREVIVIÓ a la simulación: «{nombre}»"
    assert re.search(delata, " | ".join(salida["problemas"])), f"«{nombre}»: la simulación se quejó de otra cosa:\n" + "\n".join(salida["problemas"][:6])
