"""`vtshow cocina revisar`: lo que se ve antes de la primera canción real."""
import sys

import pytest
from fastapi.testclient import TestClient

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.cli import main
from vtshow.cocina.cliente import ClienteHttp
from vtshow.cocina.fuente import Candidato
from vtshow.cocina.revision import revisar

from cocina_comun import MetadatosFalsos, OtroConElCandado, config


@pytest.fixture
def pc(tmp_path, monkeypatch):
    monkeypatch.setenv("VTSHOW_TOKEN_COCINA", "se-reemplaza")
    (tmp_path / "trabajo").mkdir()
    return tmp_path


def con_api(nucleo, cliente="cocina"):
    tokens = Tokens()
    token = tokens.nuevo(cliente, ["pixela"])
    web = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    return ClienteHttp("http://nucleo.test", token, cliente=web)


def textos(lineas):
    return [("✓ " if ok else "✗ ") + t for ok, t in lineas]


def test_todo_en_orden_y_la_busqueda_de_prueba_dice_que_version_elegiria(pc, nucleo):
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    m = MetadatosFalsos(resultados=[Candidato("dQw4w9WgXcQ", "Amor eterno", "Rocío Dúrcal - Topic", 190.0)])
    lineas = revisar(cfg, con_api(nucleo), m, ("Amor eterno", "Rocío Dúrcal"))
    malas = [t for ok, t in lineas if not ok]
    assert [t for t in malas if "ffprobe" not in t] == [], "solo ffprobe falla: `python -version` no es ffprobe"
    todo = "\n".join(textos(lineas))
    assert "reconoce como «cocina» con alcance cocina" in todo
    assert "https://www.youtube.com/watch?v=dQw4w9WgXcQ" in todo and "Rocío Dúrcal - Topic" in todo


def test_dice_lo_que_falta_sin_tumbarse(pc, nucleo, monkeypatch):
    monkeypatch.delenv("VTSHOW_TOKEN_COCINA")
    cfg = config(pc, script=pc / "no-existe.py", trabajo=pc / "no-hay", yt_dlp=None, ffprobe=str(pc / "no-existe.exe"))
    lineas = textos(revisar(cfg, None, None))
    todo = "\n".join(lineas)
    for esperado in ("no existe la cocina", "no existe la carpeta de trabajo", "falta «yt-dlp»",
                     "no puedo correr ffprobe", "falta el token en la variable VTSHOW_TOKEN_COCINA"):
        assert esperado in todo, esperado


def test_avisa_si_otra_cocina_tiene_el_candado(pc, nucleo):
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    with OtroConElCandado(cfg.estado / "cocina.lock"):
        todo = "\n".join(textos(revisar(cfg, con_api(nucleo), None)))
    assert "✗ otra cocina tiene el candado de la PC" in todo


def test_un_token_de_otro_cliente_no_sirve_para_cocinar(pc, nucleo):
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    todo = "\n".join(textos(revisar(cfg, con_api(nucleo, "muse"), None)))
    assert "✗ el token no tiene alcance de cocina (es de «muse»)" in todo


def test_la_busqueda_de_prueba_sin_version_clara_se_marca(pc, nucleo):
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    todo = "\n".join(textos(revisar(cfg, con_api(nucleo), MetadatosFalsos(resultados=[]), ("Rarísima", "Nadie"))))
    assert "✗ búsqueda de prueba «Nadie Rarísima»: no hay versión clara" in todo


def test_el_comando_sale_con_error_si_algo_falla(pc, tmp_path, capsys):
    ruta = tmp_path / "cocina-pc.yaml"
    ruta.write_text(f"api: http://nas:8770\nscript: {pc}/no.py\ntrabajo: {pc}/t\ncanciones: {pc}/c\ncon_nombre: {pc}/n\n"
                    f"estado: {pc}/e\nguia: '{{trabajo}}/x.wav'\n", encoding="utf-8")
    assert main(["cocina", "revisar", "--config", str(ruta)]) == 1
    assert "✗ no existe la cocina" in capsys.readouterr().out


# ── probar: una canción de punta a punta, sin el NAS ───────────────

def test_probar_cocina_una_cancion_con_un_nucleo_efimero_y_deja_las_copias_en_la_pc(tmp_path, monkeypatch):
    from vtshow.cocina.prueba import probar
    from cocina_comun import ID, URL, RAIZ_PERSONAJES
    raiz = tmp_path / "pc"
    raiz.mkdir()
    monkeypatch.setenv("COCINA_FALSA_RAIZ", str(raiz))
    monkeypatch.setenv("COCINA_FALSA", "ok")
    cfg = config(raiz)
    r = probar(cfg, MetadatosFalsos(), titulo="Amor eterno", artista="Rocío Dúrcal", link=URL, personajes=RAIZ_PERSONAJES)
    assert r["estado"] == "lista" and r["trabajo"] == "lista" and r["cocina_n"] == 1001
    assert r["letra"]["lineas"] == 3 and r["letra"]["primeras"][0] == {"inicio_ms": 12340, "fin_ms": 15000, "texto": "primer verso"}
    assert r["bpm"] == 96.5 and r["duracion_ms"] == 180_000 and r["boca_por"] == "envolvente"
    assert r["boca_niveles"] == 9000 and r["genero"] is None and r["genero_fuente"] is None
    assert r["copias"] == ["1001 - Amor eterno (completa).mp3"]
    assert any("género" in a for a in r["avisos_del_plan"])
    assert (raiz / "canciones" / "cancion-1001-completa.mp3").is_file(), "lo cocinado se queda en la PC aunque la base se tira"


def test_probar_cuenta_cuando_la_cancion_no_se_pudo(tmp_path, monkeypatch):
    from vtshow.cocina.prueba import probar
    from cocina_comun import RAIZ_PERSONAJES
    raiz = tmp_path / "pc"
    raiz.mkdir()
    monkeypatch.setenv("COCINA_FALSA_RAIZ", str(raiz))
    r = probar(config(raiz), MetadatosFalsos(resultados=[]), titulo="Rarísima", artista="Nadie", link=None,
               personajes=RAIZ_PERSONAJES)
    assert r["estado"] == "espera_link" and r["error"] == "no_encontrada"


def test_probar_dice_el_genero_que_averiguo_y_de_donde(tmp_path, monkeypatch):
    from vtshow.cocina.prueba import probar
    from cocina_comun import URL, RAIZ_PERSONAJES
    from test_cocina_genero import GenerosFalsos, e
    raiz = tmp_path / "pc"
    raiz.mkdir()
    monkeypatch.setenv("COCINA_FALSA_RAIZ", str(raiz))
    monkeypatch.setenv("COCINA_FALSA", "ok")
    r = probar(config(raiz), MetadatosFalsos(), titulo="Amor eterno", artista="Rocío Dúrcal", link=URL,
               personajes=RAIZ_PERSONAJES, generos=GenerosFalsos([e("ranchera", 3)]))
    assert r["genero"] == "ranchera" and r["genero_fuente"] == "internet"
    assert not any("género" in a for a in r["avisos_del_plan"])


def test_revisar_prueba_tambien_la_consulta_de_genero_y_dice_si_esta_apagada(pc):
    from vtshow.cocina.genero import GenerosNoDisponible
    from test_cocina_genero import GenerosFalsos, e
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    m = MetadatosFalsos(resultados=[Candidato("dQw4w9WgXcQ", "Amor eterno", "Rocío Dúrcal - Topic", 190.0)])
    buscar = ("Amor eterno", "Rocío Dúrcal")
    bien = textos(revisar(cfg, None, m, buscar, generos=GenerosFalsos([e("ranchera", 7), e("bolero", 2, "artista")])))
    assert any(t.startswith("✓ género por internet") and "ranchera (7)" in t for t in bien)
    vacio = textos(revisar(cfg, None, m, buscar, generos=GenerosFalsos([])))
    assert any(t.startswith("✗ género por internet") and "no tiene etiquetas" in t for t in vacio)
    caido = textos(revisar(cfg, None, m, buscar, generos=GenerosFalsos(error=GenerosNoDisponible("sin red"))))
    assert any(t.startswith("✗ género por internet") and "sin red" in t for t in caido)
    apagado = textos(revisar(config(pc, genero_por_internet=False), None, m, buscar, generos=None))
    assert any(t.startswith("✓ género por internet apagado") for t in apagado)
