"""El resumen del workflow nocturno de estabilidad (#126): cuenta qué pruebas fallan al menos una vez."""
import importlib.util
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("resumen_estabilidad", RAIZ / ".github" / "scripts" / "resumen_estabilidad.py")
resumen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(resumen)


def _junit(carpeta, n, casos):
    cuerpo = ""
    for clase, nombre, resultado in casos:
        hijo = {"ok": "", "falla": '<failure message="el balanceo va 81 ms fuera del ritmo">traza larga</failure>',
                "error": '<error message="no arrancó">x</error>', "salta": "<skipped/>"}[resultado]
        cuerpo += f'<testcase classname="{clase}" name="{nombre}">{hijo}</testcase>'
    (carpeta / f"rep-{n}.xml").write_text(f'<?xml version="1.0"?><testsuites><testsuite name="pytest">{cuerpo}</testsuite></testsuites>',
                                          encoding="utf-8")


def test_cinco_corridas_limpias_no_reportan_nada(tmp_path):
    for n in range(1, 6):
        _junit(tmp_path, n, [("pruebas.test_a", "test_uno", "ok"), ("pruebas.test_a", "test_dos", "salta")])
    texto, hubo = resumen.resumir(tmp_path)
    assert hubo is False and "Las 5 corridas pasaron enteras" in texto


def test_una_prueba_que_falla_una_sola_vez_de_cinco_se_reporta(tmp_path):
    for n in range(1, 6):
        _junit(tmp_path, n, [("pruebas.test_a", "test_uno", "falla" if n == 3 else "ok"), ("pruebas.test_a", "test_dos", "ok")])
    texto, hubo = resumen.resumir(tmp_path)
    assert hubo is True
    assert "| `pruebas.test_a::test_uno` | 1 de 5 (corridas 3) | el balanceo va 81 ms fuera del ritmo |" in texto
    assert "test_dos" not in texto


def test_los_errores_cuentan_y_la_que_mas_falla_va_primero(tmp_path):
    for n in range(1, 6):
        _junit(tmp_path, n, [("pruebas.test_a", "rara", "falla" if n == 1 else "ok"),
                             ("pruebas.test_a", "seguido", "error" if n in (2, 3, 4) else "ok")])
    texto, _ = resumen.resumir(tmp_path)
    assert texto.index("seguido") < texto.index("rara") and "3 de 5" in texto
    assert "**2 prueba(s) fallaron al menos una vez.**" in texto


def test_sin_resultados_o_con_un_junit_roto_tambien_es_rojo(tmp_path):
    texto, hubo = resumen.resumir(tmp_path)
    assert hubo is True and "No hay resultados" in texto
    (tmp_path / "rep-1.xml").write_text("<testsuite", encoding="utf-8")
    texto, hubo = resumen.resumir(tmp_path)
    assert hubo is True and "no dejó un junit legible" in texto


def test_el_script_sale_con_1_si_algo_fallo_y_escribe_el_resumen_de_github(tmp_path, monkeypatch):
    _junit(tmp_path, 1, [("pruebas.test_a", "test_uno", "falla")])
    destino = tmp_path / "resumen.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(destino))
    assert resumen.main(["x", str(tmp_path)]) == 1
    assert "test_uno" in destino.read_text("utf-8")
    for xml in tmp_path.glob("rep-*.xml"):
        xml.unlink()
    _junit(tmp_path, 1, [("pruebas.test_a", "test_uno", "ok")])
    assert resumen.main(["x", str(tmp_path)]) == 0


def test_el_workflow_corre_la_suite_5_veces_de_noche_y_a_mano():
    flujo = yaml.safe_load((RAIZ / ".github" / "workflows" / "estabilidad.yml").read_text("utf-8"))
    disparadores = flujo.get("on", flujo.get(True))
    assert "schedule" in disparadores and "workflow_dispatch" in disparadores
    assert flujo["permissions"] == {"contents": "read"}
    pasos = flujo["jobs"]["suite-cinco-veces"]["steps"]
    suite = next(p for p in pasos if p.get("name", "").startswith("La suite completa"))
    assert "seq" not in suite["run"] and "for i in 1 2 3 4 5" in suite["run"] and "-n logical" in suite["run"]
    assert "|| true" in suite["run"], "una corrida que falla no detiene a las demás"
    assert suite["env"]["VTSHOW_EXIGIR_NAVEGADOR"] == "1"
    assert any("resumen_estabilidad.py" in p.get("run", "") for p in pasos)
