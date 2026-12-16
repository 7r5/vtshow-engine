"""Romper cada regla del Cerebro a propósito, para ver que su prueba lo detecta.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada caso copia el repo a una carpeta temporal, cambia UNA
cosa del código (la regla rota), y corre la prueba que debería notarlo: tiene que fallar. Si no falla, esa regla
solo parecía protegida.

Es lento (cada caso arranca su propio pytest), así que no corre con el `pytest` de todos los días:

    pytest -m mutacion            # todas
    pytest -m mutacion -k presupuesto

Y se agrega una regla nueva así: una línea en MUTACIONES con el texto exacto que la cumple (debe aparecer una sola
vez), cómo se rompe, y el nombre de la prueba que debe gritar.
"""
import os
import py_compile
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import RAIZ

pytestmark = pytest.mark.mutacion

COPIAR = ["vtshow", "pruebas", "personajes", "pyproject.toml"]
OPENAI = "pruebas/test_cerebro_openai.py"
SERVICIOS = "pruebas/test_cerebro_servicios.py"
MEMORIA = "pruebas/test_memoria.py"


@dataclass(frozen=True)
class Mutacion:
    id: str
    regla: str                  # la regla que se rompe, en palabras
    archivo: str
    viejo: str                  # el texto que cumple la regla (aparece una sola vez)
    nuevo: str                  # lo mismo, pero roto
    pruebas: tuple[str, ...]    # las pruebas que deben notarlo


MUTACIONES = [
    # ── presupuesto y corta-circuito: nunca gastar de más ni insistir en una caída ──
    Mutacion("presupuesto_sin_revisar", "se pregunta el presupuesto antes de cada llamada", "vtshow/cerebro/guardia.py",
             'if not estado["permitido"]:', "if False:",
             (f"{OPENAI}::test_con_el_tope_diario_alcanzado_no_se_hace_ninguna_llamada",)),
    Mutacion("tope_diario_en_el_centavo_exacto", "llegar al tope ya es no poder gastar más", "vtshow/nucleo/consumo.py",
             "if dia + estimado_microusd >= tope_dia:", "if dia + estimado_microusd > tope_dia:",
             (f"{OPENAI}::test_otro_dia_vuelve_el_tope_diario_pero_el_mensual_no_se_borra",)),
    Mutacion("sin_tope_mensual", "el tope mensual manda aunque hoy no se haya gastado", "vtshow/nucleo/consumo.py",
             "elif mes + estimado_microusd >= tope_mes:", "elif False:",
             (f"{OPENAI}::test_el_tope_mensual_manda_aunque_hoy_no_se_haya_gastado",)),
    Mutacion("sin_ritmo_por_minuto", "no más de N llamadas por minuto", "vtshow/nucleo/consumo.py",
             "elif len(ultimo_minuto) >= cfg.llamadas_por_minuto:", "elif False:",
             (f"{OPENAI}::test_el_ritmo_por_minuto_y_por_hora_frenan_aunque_sobre_presupuesto",)),
    Mutacion("sin_aviso_del_80", "el manager recibe aviso al 80 % del tope", "vtshow/nucleo/consumo.py",
             "elif gastado >= tope * cfg.alarma_en:", "elif False:",
             (f"{OPENAI}::test_el_manager_recibe_una_alarma_al_80_por_ciento_y_otra_critica_al_tope",)),
    Mutacion("sin_aviso_del_tope", "el manager recibe alarma crítica al llegar al tope", "vtshow/nucleo/consumo.py",
             "        if gastado >= tope:\n", "        if False:\n",
             (f"{OPENAI}::test_el_manager_recibe_una_alarma_al_80_por_ciento_y_otra_critica_al_tope",)),
    Mutacion("circuito_siempre_cerrado", "tras 4 fallas seguidas se deja de insistir", "vtshow/cerebro/guardia.py",
             "if not self.circuito.permite():", "if False:",
             (f"{OPENAI}::test_cuatro_fallas_seguidas_abren_el_circuito_con_alarma_y_se_deja_de_insistir",)),
    Mutacion("prompt_gigante_se_manda", "un prompt que no cabe no se manda", "vtshow/cerebro/guardia.py",
             "if entrada_est > tope:", "if False:",
             (f"{OPENAI}::test_una_redaccion_que_no_cabe_en_el_tope_de_tokens_tampoco_se_manda",)),
    Mutacion("turno_gigante_se_manda", "un turno que no cabe ni recortado no se manda", "vtshow/cerebro/trabajador.py",
             "except prompt.PromptDemasiado:", "except ZeroDivisionError:",
             (f"{OPENAI}::test_un_prompt_que_no_cabe_ni_recortado_no_se_manda_y_avisa_una_sola_vez",)),

    # ── el costo se calcula en el Núcleo y nunca se subestima ──
    Mutacion("costo_sin_redondear_arriba", "una fracción de micro-USD cuenta como entera", "vtshow/nucleo/consumo.py",
             "return math.ceil(", "return int(",
             (f"{OPENAI}::test_el_costo_nunca_se_subestima",)),
    Mutacion("cache_cobrada_dos_veces", "los tokens cacheados cuestan menos, no más", "vtshow/nucleo/consumo.py",
             "(entrada - cacheados) * precio.entrada", "entrada * precio.entrada",
             (f"{OPENAI}::test_cada_llamada_deja_su_fila_con_el_costo_que_calcula_el_nucleo",
              f"{OPENAI}::test_el_costo_nunca_se_subestima")),
    Mutacion("estimar_de_menos", "el estimado de tokens nunca queda corto", "vtshow/cerebro/prompt.py",
             "CHARS_POR_TOKEN = 3 ", "CHARS_POR_TOKEN = 12 ",
             (f"{OPENAI}::test_el_prompt_estima_de_mas_nunca_de_menos",)),

    # ── nunca llamar en vacío (2026-12-14: 8,515 llamadas sin nada que decir) ──
    Mutacion("llamar_sin_trabajo", "sin mensajes, tema ni línea que seguir no se llama", "vtshow/cerebro/prompt.py",
             '        return Trabajo("continuar", continua=seguir["tarea_id"])\n    return None',
             '        return Trabajo("continuar", continua=seguir["tarea_id"])\n    return Trabajo("mensajes", mensaje_ids=())',
             (f"{OPENAI}::test_cien_ciclos_sin_nada_que_decir_no_hacen_ninguna_llamada",)),
    Mutacion("llamar_en_pausa", "con el Cerebro en pausa no se llama", "vtshow/cerebro/prompt.py",
             ' or contexto.get("pausado"):', ":",
             (f"{OPENAI}::test_fuera_del_show_en_pausa_o_con_una_linea_en_camino_no_se_llama",)),
    Mutacion("llamar_con_linea_en_camino", "la voz es una: con una línea suya en camino no se llama", "vtshow/cerebro/prompt.py",
             'if contexto.get("cerebro_ocupado"):', "if False:",
             (f"{OPENAI}::test_fuera_del_show_en_pausa_o_con_una_linea_en_camino_no_se_llama",)),
    Mutacion("repetir_el_mismo_trabajo", "un trabajo ya resuelto no se vuelve a pedir", "vtshow/cerebro/trabajador.py",
             "if self._resuelto(trabajo, firma):", "if False:",
             (f"{OPENAI}::test_el_modelo_que_se_calla_deja_los_mensajes_donde_estan_y_no_vuelve_a_gastar",)),
    Mutacion("tema_en_cada_ciclo", "un tema del manager con el chat callado: una vez cada 10 min", "vtshow/cerebro/trabajador.py",
             'self.config["tema_cada_min"] * MINUTO:', "0:",
             (f"{OPENAI}::test_con_tema_del_manager_y_chat_callado_a_lo_mas_una_llamada_cada_diez_minutos",)),
    Mutacion("mensajes_atorados", "tras agotar los intentos los mensajes se sueltan", "vtshow/cerebro/trabajador.py",
             "self._ignorar(firma, list(trabajo.mensaje_ids))", "pass",
             (f"{OPENAI}::test_una_salida_inservible_se_anota_y_los_mensajes_no_se_quedan_atorados",)),

    # ── la caché de OpenAI: la parte fija va primero y no cambia ──
    Mutacion("reloj_en_la_parte_fija", "la parte fija del prompt no depende del reloj", "vtshow/cerebro/prompt.py",
             'personaje="\\n".join(quien), jerarquia=',
             'personaje="\\n".join(quien) + f" Ya van {contexto[\'sesion\'][\'minutos\']} min.", jerarquia=',
             (f"{OPENAI}::test_la_parte_fija_es_la_misma_en_cada_llamada_sea_turno_o_redaccion",
              f"{OPENAI}::test_la_prueba_de_la_parte_fija_detecta_un_prompt_que_cambia_con_el_reloj")),

    # ── el contrato con la API de OpenAI ──
    Mutacion("guardar_en_openai", "store:false: lo que dice el personaje no se guarda", "vtshow/cerebro/cliente_openai.py",
             '"store": False,', '"store": True,',
             (f"{OPENAI}::test_la_peticion_cumple_el_contrato_de_la_api_de_respuestas",)),
    Mutacion("salida_no_estricta", "la salida es JSON estricto", "vtshow/cerebro/cliente_openai.py",
             '"strict": True, "schema": esquema', '"strict": False, "schema": esquema',
             (f"{OPENAI}::test_la_peticion_cumple_el_contrato_de_la_api_de_respuestas",)),

    # ── lo que el modelo no debe ver ni repetir ──
    Mutacion("devolver_lo_que_el_filtro_bloqueo", "lo bloqueado por el filtro no se le devuelve al modelo", "vtshow/cerebro/trabajador.py",
             'if e.codigo != "filtro_salida":', "if True:",
             (f"{OPENAI}::test_lo_que_el_filtro_bloquea_no_se_le_devuelve_al_modelo",)),
    Mutacion("memoria_sin_terminos_protegidos", "el nombre real del creador no entra a la memoria", "vtshow/nucleo/memoria.py",
             "texto, n = redactar_protegidos(texto, protegidos)", "n = 0",
             (f"{OPENAI}::test_ni_un_dm_ni_un_termino_protegido_viajan_a_openai", f"{MEMORIA}")),
    Mutacion("memoria_sin_excluir_dms", "un DM nunca entra a la memoria", "vtshow/nucleo/memoria.py",
             "if any(rx.search(bloque) for rx in excluir):", "if False:",
             (f"{OPENAI}::test_ni_un_dm_ni_un_termino_protegido_viajan_a_openai", f"{MEMORIA}")),

    # ── la API key ──
    Mutacion("llave_visible_en_repr", "la llave no se deja imprimir", "vtshow/cerebro/secretos.py",
             'return "Llave(<oculta>)"', 'return f"Llave({self._valor})"',
             (f"{OPENAI}::test_la_llave_no_se_deja_imprimir_ni_copiar_ni_serializar",)),
    Mutacion("ocultar_no_tacha_la_forma", "cualquier cosa con forma de key queda tachada", "vtshow/cerebro/secretos.py",
             "return PATRON_DE_LLAVE.sub(MARCA, texto)", "return texto",
             (f"{OPENAI}::test_ocultar_tacha_la_key_conocida_y_cualquier_cosa_con_su_forma",)),
    Mutacion("ocultar_no_tacha_la_conocida", "la key conocida queda tachada tal cual", "vtshow/cerebro/secretos.py",
             "texto = texto.replace(llave.valor(), MARCA)", "texto = texto",
             (f"{OPENAI}::test_ocultar_tacha_la_key_conocida_y_cualquier_cosa_con_su_forma",)),
    Mutacion("archivo_de_llave_legible_por_todos", "el archivo de la key es solo del dueño", "vtshow/cerebro/secretos.py",
             "ruta.chmod(0o600)", "ruta.chmod(0o644)",
             (f"{OPENAI}::test_leer_y_guardar_la_llave",)),
    Mutacion("alarma_con_key", "una key en un mensaje jamás llega a la base", "vtshow/api/app.py",
             'mensaje = consumo.LLAVE.sub("«key»", cuerpo.mensaje)', "mensaje = cuerpo.mensaje",
             (f"{SERVICIOS}::test_las_alarmas_del_cerebro_llevan_su_prefijo_no_se_duplican_y_nunca_traen_una_key",)),

    # ── el libro del gasto y quién ve qué ──
    Mutacion("libro_que_se_puede_corregir", "el libro del gasto solo se agrega", "vtshow/db/migraciones/personaje/0008_cerebro_llm.sql",
             "CREATE TRIGGER tr_consumo_no_se_corrige BEFORE UPDATE ON consumo_llm\n"
             "BEGIN SELECT RAISE(ABORT, 'consumo: el libro del gasto solo se agrega'); END;",
             "CREATE TRIGGER tr_consumo_no_se_corrige BEFORE UPDATE ON consumo_llm\nBEGIN SELECT 1; END;",
             (f"{OPENAI}::test_el_libro_solo_se_agrega",)),
    Mutacion("el_cerebro_ve_el_gasto", "el gasto lo ve el manager, no el Cerebro", "vtshow/api/app.py",
             "def gasto_llm(p: NucleoPersonaje = Depends(observar_)):", "def gasto_llm(p: NucleoPersonaje = Depends(cerebro_)):",
             (f"{SERVICIOS}::test_el_gasto_lo_ve_el_manager_y_no_el_cerebro_ni_la_ingesta",)),
]


def _copiar(destino: Path) -> Path:
    ignorar = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "*.db", "*.db-wal", "*.db-shm")
    for nombre in COPIAR:
        origen = RAIZ / nombre
        if origen.is_dir():
            shutil.copytree(origen, destino / nombre, ignore=ignorar)
        else:
            shutil.copy2(origen, destino / nombre)
    return destino


def _pytest(carpeta: Path, nodos: tuple[str, ...]) -> subprocess.CompletedProcess:
    # Con `python -m`, la carpeta de trabajo va primero en sys.path: se importa la copia, no el repo instalado.
    entorno = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": ""}
    return subprocess.run([sys.executable, "-m", "pytest", "-x", "-p", "no:cacheprovider", *nodos],
                          cwd=carpeta, env=entorno, capture_output=True, text=True, timeout=600)


def _cola(r: subprocess.CompletedProcess, lineas: int = 25) -> str:
    return "\n".join((r.stdout + r.stderr).strip().splitlines()[-lineas:])


def test_las_mutaciones_tienen_ids_unicos_y_apuntan_a_pruebas_que_existen():
    ids = [m.id for m in MUTACIONES]
    assert len(ids) == len(set(ids))
    for m in MUTACIONES:
        assert (RAIZ / m.archivo).is_file(), f"{m.id}: no existe {m.archivo}"
        assert (RAIZ / m.archivo).read_text(encoding="utf-8").count(m.viejo) == 1, \
            f"{m.id}: el texto a romper debe aparecer exactamente una vez en {m.archivo}"
        assert m.viejo != m.nuevo
        for nodo in m.pruebas:
            archivo, _, prueba = nodo.partition("::")
            assert (RAIZ / archivo).is_file()
            assert not prueba or f"def {prueba}(" in (RAIZ / archivo).read_text(encoding="utf-8"), f"{m.id}: {nodo}"


@pytest.fixture(scope="module")
def sin_mutar(tmp_path_factory) -> Path:
    return _copiar(tmp_path_factory.mktemp("sin_mutar"))


def test_la_copia_sin_mutar_usa_su_propio_codigo_y_pasa_todas_las_pruebas_que_vigilan(sin_mutar):
    sonda = subprocess.run([sys.executable, "-c", "import vtshow; print(vtshow.__file__)"], cwd=sin_mutar,
                           env={**os.environ, "PYTHONPATH": ""}, capture_output=True, text=True)
    assert sonda.stdout.strip().startswith(str(sin_mutar)), "si no, las mutaciones no tocarían el código que se prueba"
    nodos = tuple(dict.fromkeys(n for m in MUTACIONES for n in m.pruebas))
    r = _pytest(sin_mutar, nodos)
    assert r.returncode == 0, "las pruebas que vigilan deben pasar sin mutar:\n" + _cola(r)


@pytest.mark.parametrize("m", MUTACIONES, ids=[m.id for m in MUTACIONES])
def test_romper_la_regla_hace_fallar_su_prueba(m: Mutacion, tmp_path):
    copia = _copiar(tmp_path / "copia")
    ruta = copia / m.archivo
    ruta.write_text(ruta.read_text(encoding="utf-8").replace(m.viejo, m.nuevo, 1), encoding="utf-8")
    if ruta.suffix == ".py":
        py_compile.compile(str(ruta), doraise=True, cfile=str(tmp_path / "x.pyc"))   # rota la regla, no el archivo
    r = _pytest(copia, m.pruebas)
    assert r.returncode == 1, (f"«{m.regla}» se rompió y ninguna prueba lo notó "
                               f"(pytest salió con {r.returncode}):\n{_cola(r)}")
    assert "failed" in r.stdout, f"debe ser una prueba que falla, no un error de importación:\n{_cola(r)}"
