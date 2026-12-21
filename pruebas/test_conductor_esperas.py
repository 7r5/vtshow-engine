"""Cuánto tarda en arrancar cada canción (#133): el Conductor lo anota, el resumen dice si `espera_canto_ms` está corta o sobra."""
import json
import logging

import pytest
import yaml

from vtshow.cli import main
from vtshow.conductor import esperas
from vtshow.conductor.esperas import RegistroEsperas
from vtshow.pod import arranque
from vtshow.pod.config import Config
from vtshow.reloj import SEGUNDO

from conftest import RAIZ, Mundo, cancion_en_fila, en_vivo


def reg(arranque_ms, espera_ms=5000, resultado="arranco"):
    return {"arranque_ms": arranque_ms, "espera_ms": espera_ms, "resultado": resultado}


# ── el archivo ───────────────────────────────────────────────────────

def test_el_registro_agrega_una_linea_por_cancion_y_crea_la_carpeta(tmp_path):
    ruta = tmp_path / "medicion" / "esperas.jsonl"
    anotar = RegistroEsperas(ruta)
    anotar(reg(1250))
    anotar(reg(900))
    assert [r["arranque_ms"] for r in esperas.leer(ruta)] == [1250, 900]


def test_si_no_se_puede_escribir_avisa_una_vez_y_no_levanta(tmp_path, caplog):
    estorbo = tmp_path / "es_un_archivo"
    estorbo.write_text("x")
    anotar = RegistroEsperas(estorbo / "adentro.jsonl")        # una carpeta que en realidad es un archivo
    with caplog.at_level(logging.WARNING, logger="vtshow.conductor"):
        anotar(reg(1))
        anotar(reg(2))
    assert len([r for r in caplog.records if "no se pudo anotar" in r.getMessage()]) == 1


def test_una_linea_rota_a_medias_se_salta(tmp_path):
    ruta = tmp_path / "e.jsonl"
    ruta.write_text(json.dumps(reg(1000)) + '\n{"arranque_ms": 12\n\nnada\n' + json.dumps(reg(2000)) + "\n", encoding="utf-8")
    assert [r["arranque_ms"] for r in esperas.leer(ruta)] == [1000, 2000]


# ── el resumen ───────────────────────────────────────────────────────

def test_las_cifras_con_diez_canciones():
    r = esperas.resumir([reg(x) for x in (800, 900, 1000, 1000, 1100, 1200, 1300, 1400, 1500, 4000)])
    assert (r["n"], r["minimo_ms"], r["mediana_ms"], r["p95_ms"], r["maximo_ms"]) == (10, 800, 1150, 4000, 4000)
    assert r["limite_ms"] == 5000 and r["p95_pct"] == 80


def test_mediana_de_pocos_y_percentil_por_rango():
    assert esperas.mediana([3, 1, 2]) == 2 and esperas.mediana([1, 2, 3, 4]) == 2.5
    assert esperas.percentil(list(range(1, 21)), 95) == 19 and esperas.percentil([7], 95) == 7


@pytest.mark.parametrize("arranques, veredicto", [
    ([4000] * 10, "corta"),                 # p95 = 80 % de 5 s: subir o precargar antes
    ([3001] * 10, "corta"),                 # justo por encima del 60 %
    ([3000] * 10, "bien"),                  # el 60 % justo todavía cabe
    ([1000] * 10, "bien"),                  # el 20 % justo no sobra
    ([999] * 10, "holgada"),                # menos del 20 %: se puede bajar
])
def test_el_veredicto_sale_del_p95_contra_el_60_y_el_20_por_ciento(arranques, veredicto):
    assert esperas.resumir([reg(a) for a in arranques])["veredicto"].startswith(veredicto)


def test_una_cancion_agotada_siempre_dice_corta_aunque_el_p95_sea_bajo():
    r = esperas.resumir([reg(500)] * 9 + [reg(5000, resultado="agotada")], limite_ms=60000)
    assert r["agotadas"] == 1 and r["veredicto"].startswith("corta")


def test_el_limite_por_defecto_es_la_espera_anotada_y_se_puede_forzar():
    assert esperas.resumir([reg(100, espera_ms=3000)] * 3)["limite_ms"] == 3000
    assert esperas.resumir([reg(100, espera_ms=3000)] * 3, limite_ms=10000)["limite_ms"] == 10000


def test_con_menos_de_diez_canciones_avisa_que_no_alcanza():
    assert "menos de 10" in esperas.texto(esperas.resumir([reg(1000)] * 9))
    assert "menos de 10" not in esperas.texto(esperas.resumir([reg(1000)] * 10))
    assert esperas.texto(esperas.resumir([])) == "Sin canciones anotadas todavía."


# ── el Conductor ─────────────────────────────────────────────────────

def _cantar_con(p, reloj, arranque_lento_ms, **kw):
    """Una canción cuya página tarda `arranque_lento_ms` en decir «reproduciendo»; devuelve lo que el Conductor anotó."""
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)
    original = m.escena.canto_estado

    def lento(clave):
        c = m.escena._cantos.get(clave)
        if c and reloj.ahora() - c["inicio"] < arranque_lento_ms:
            return {"estado": "cargando"}
        return original(clave)
    m.escena.canto_estado = lento
    anotadas: list[dict] = []
    c = m.conductor(registro_esperas=anotadas.append, **kw)
    reloj.dormir(5 * SEGUNDO)              # pasa la gracia de la redacción
    for _ in range(50):
        if c.ejecutar_una() is None:
            break
    return anotadas


def test_el_conductor_anota_cuanto_tardo_en_arrancar_la_cancion(p, reloj):
    anotadas = _cantar_con(p, reloj, 1200, espera_canto_ms=5000)
    assert len(anotadas) == 1
    a = anotadas[0]
    assert a["resultado"] == "arranco" and a["espera_ms"] == 5000 and a["paso"] and a["tarea"]
    assert 1200 <= a["arranque_ms"] <= 1200 + 250, "la resolución es el sondeo del Conductor (250 ms)"
    assert a["desde_precarga_ms"] >= a["arranque_ms"], "la precarga se manda antes que `cantar`, al tomar la tarea"
    assert isinstance(a["hora_epoch_ms"], int)


def test_una_cancion_que_no_arranca_se_anota_como_agotada(p, reloj):
    anotadas = _cantar_con(p, reloj, 10 * 60 * SEGUNDO, espera_canto_ms=1000)
    assert anotadas and all(a["resultado"] == "agotada" for a in anotadas)
    assert 1000 <= anotadas[0]["arranque_ms"] <= 1000 + 250


def test_si_el_registro_revienta_la_cancion_sigue(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)

    def revienta(_):
        raise RuntimeError("disco lleno")
    c = m.conductor(registro_esperas=revienta)
    reloj.dormir(5 * SEGUNDO)
    for _ in range(50):
        if c.ejecutar_una() is None:
            break
    assert p.fila.detalle(tid)["estado"] == "hecha"


def test_sin_registro_el_conductor_no_anota_nada_ni_guarda_claves(p, reloj):
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)
    c = m.conductor()
    reloj.dormir(5 * SEGUNDO)
    for _ in range(50):
        if c.ejecutar_una() is None:
            break
    assert c.registro_esperas is None and c._precargada_en == {}


# ── la CLI y el pod ──────────────────────────────────────────────────

def test_la_cli_resume_el_archivo(tmp_path, capsys):
    ruta = tmp_path / "e.jsonl"
    anotar = RegistroEsperas(ruta)
    for x in (800, 900, 1000, 1000, 1100, 1200, 1300, 1400, 1500, 1600):
        anotar(reg(x))
    assert main(["conductor-esperas", str(ruta)]) == 0
    salida = capsys.readouterr().out
    assert "10 canción(es)" in salida and "mediana 1150 ms" in salida and "p95 1600 ms" in salida and "el 32 %" in salida
    assert "bien" in salida and "menos de 10" not in salida
    assert main(["conductor-esperas", str(ruta), "--limite-ms", "20000"]) == 0
    assert "holgada" in capsys.readouterr().out


def test_la_cli_sin_archivo_o_vacio_lo_dice(tmp_path, capsys):
    assert main(["conductor-esperas", str(tmp_path / "no_existe.jsonl")]) == 2
    assert "--registro-esperas" in capsys.readouterr().err
    vacio = tmp_path / "v.jsonl"
    vacio.write_text("")
    assert main(["conductor-esperas", str(vacio)]) == 1
    assert "Sin canciones" in capsys.readouterr().out


def test_el_pod_pasa_la_ruta_del_registro_solo_si_se_pidio():
    base = dict(conductor=True, conductor_personaje="pixela", conductor_token_archivo="/run/secrets/t", api_url="http://nucleo:8770")
    assert "--registro-esperas" not in arranque.argv_conductor(Config(**base))
    argv = arranque.argv_conductor(Config(**base, conductor_esperas="/medicion/esperas-canto.jsonl"))
    assert argv[argv.index("--registro-esperas") + 1] == "/medicion/esperas-canto.jsonl"
    c = Config.desde_entorno({"VTSHOW_POD_CONDUCTOR": "1", "VTSHOW_PERSONAJE": "pixela", "VTSHOW_API_URL": "http://nucleo:8770",
                              "VTSHOW_POD_CONDUCTOR_TOKEN_ARCHIVO": "/run/secrets/t",
                              "VTSHOW_POD_CONDUCTOR_ESPERAS": "/medicion/e.jsonl"})
    assert c.conductor_esperas == "/medicion/e.jsonl"


def test_el_compose_del_pod_deja_la_variable_vacia_por_defecto():
    compose = yaml.safe_load((RAIZ / "despliegue" / "pod" / "compose.escenas.yaml").read_text("utf-8"))
    entorno = next(s["environment"] for s in compose["services"].values() if "VTSHOW_POD_CONDUCTOR" in s.get("environment", {}))
    assert entorno["VTSHOW_POD_CONDUCTOR_ESPERAS"] == "${VTSHOW_POD_CONDUCTOR_ESPERAS:-}"
