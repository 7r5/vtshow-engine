"""`vtshow cocina revisar`: lo que se ve antes de la primera canción real."""
import subprocess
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
                     "no puedo correr ffprobe", "falta el token de la cocina", "VTSHOW_TOKEN_COCINA"):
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


def _pc_de_prueba(tmp_path, monkeypatch):
    raiz = tmp_path / "pc"
    raiz.mkdir()
    monkeypatch.setenv("COCINA_FALSA_RAIZ", str(raiz))
    monkeypatch.setenv("COCINA_FALSA", "ok")
    return raiz


def test_probar_ignora_el_resto_de_una_prueba_anterior_cortada_y_no_toca_el_diario_del_servicio(tmp_path, monkeypatch):
    """En la PC real: una prueba cortada dejó su diario; la siguiente lo «retomó», descartó la prueba nueva sin cocinar
    y salió con error. Una prueba tiene SU diario y el del servicio no es suyo."""
    import json
    from vtshow.cocina.prueba import probar
    from cocina_comun import URL, RAIZ_PERSONAJES
    raiz = _pc_de_prueba(tmp_path, monkeypatch)
    cfg = config(raiz)
    viejo = cfg.estado / "probar" / "trabajo-en-curso.json"
    viejo.parent.mkdir(parents=True)
    viejo.write_text(json.dumps({"trabajo_id": 1, "pid": 99999999, "inicio": 1.0}))
    del_servicio = cfg.estado / "trabajo-en-curso.json"
    del_servicio.write_text(json.dumps({"trabajo_id": 7, "pid": 99999998, "inicio": 2.0}))
    r = probar(cfg, MetadatosFalsos(), titulo="Amor eterno", artista="X", link=URL, personajes=RAIZ_PERSONAJES)
    assert r["estado"] == "lista" and r["trabajo"] == "lista"
    assert not viejo.exists() and json.loads(del_servicio.read_text())["trabajo_id"] == 7

    viejo.write_text("{esto no es json")                       # un diario dañado de una prueba tampoco la frena
    assert probar(cfg, MetadatosFalsos(), titulo="Otra", artista="X", link=URL, personajes=RAIZ_PERSONAJES)["estado"] == "lista"


def test_probar_cierra_las_bases_aunque_algo_falle_para_poder_borrar_la_carpeta_temporal_en_windows(tmp_path, monkeypatch):
    from vtshow.cocina import prueba
    from vtshow.nucleo.app import Nucleo
    from cocina_comun import URL, RAIZ_PERSONAJES
    raiz = _pc_de_prueba(tmp_path, monkeypatch)
    cerradas = []
    original = Nucleo.cerrar
    monkeypatch.setattr(Nucleo, "cerrar", lambda self: (cerradas.append(self), original(self)))
    prueba.probar(config(raiz), MetadatosFalsos(), titulo="Amor eterno", artista="X", link=URL, personajes=RAIZ_PERSONAJES)
    assert len(cerradas) == 1

    def revienta(*a, **kw):
        raise RuntimeError("falla inesperada")
    monkeypatch.setattr(prueba.Adaptador, "ciclo", revienta)
    with pytest.raises(RuntimeError, match="falla inesperada"):
        prueba.probar(config(raiz), MetadatosFalsos(), titulo="Otra", artista="X", link=URL, personajes=RAIZ_PERSONAJES)
    assert len(cerradas) == 2, "se cierra también cuando la prueba revienta"


def test_probar_no_espera_para_siempre_si_otra_cocina_tiene_el_candado_y_lo_dice(tmp_path, monkeypatch):
    from vtshow.cocina.prueba import probar
    from cocina_comun import URL, RAIZ_PERSONAJES
    raiz = _pc_de_prueba(tmp_path, monkeypatch)
    cfg = config(raiz)
    with OtroConElCandado(cfg.estado / "cocina.lock"):
        r = probar(cfg, MetadatosFalsos(), titulo="Amor eterno", artista="X", link=URL, personajes=RAIZ_PERSONAJES)
    assert r["trabajo"] == "pendiente" and r["estado"] != "lista"
    assert "no tomó el trabajo" in r["nota"] and "probar.log" in r["nota"]
    assert not (raiz / "recibido.txt").exists(), "no se cocinó nada"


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


def test_revisar_avisa_de_un_python_que_no_puede_mirar_y_se_calla_si_la_carpeta_esta_quieta(pc, nucleo, monkeypatch):
    from test_cocina_pc import archivo_de_hace, procesos_ciegos_en
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    procesos_ciegos_en(monkeypatch, "python.exe")
    archivo_de_hace(cfg.trabajo, 20)
    todo = "\n".join(textos(revisar(cfg, con_api(nucleo), None)))
    assert "✗ hay una cocina viva" in todo and "no se tomará nada" in todo
    archivo_de_hace(cfg.trabajo, 5000)
    todo = "\n".join(textos(revisar(cfg, con_api(nucleo), None)))
    assert "✓ no hay ninguna cocina viva" in todo and "ojo: no puedo mirar 1 proceso(s) de python" in todo


def test_el_registro_en_archivo_guarda_lo_que_pasa_y_si_no_puede_abrirlo_no_tumba_a_la_cocina(pc, caplog):
    import logging
    from vtshow.cli import _log_a_archivo
    cfg = config(pc)
    h = _log_a_archivo(cfg, "adaptador.log")
    try:
        logging.getLogger("vtshow.cocina").warning("trabajo 5: algo pasó")
        h.flush()
    finally:
        logging.getLogger().removeHandler(h)
        h.close()
    texto = (cfg.estado / "adaptador.log").read_text(encoding="utf-8")
    assert "WARNING trabajo 5: algo pasó" in texto and h.maxBytes == 1_000_000 and h.backupCount == 3
    (pc / "es-un-archivo").write_text("x")
    cfg2 = config(pc, estado=pc / "es-un-archivo")              # `estado` apunta a un archivo: no se puede crear la carpeta
    with caplog.at_level(logging.WARNING, logger="vtshow.cocina"):
        assert _log_a_archivo(cfg2, "x.log") is None
    assert "no puedo escribir el log" in caplog.text


def test_revisar_prueba_tambien_la_busqueda_de_la_letra_con_la_duracion_del_video(pc):
    from vtshow.cocina.letra_internet import LetraNoDisponible
    from test_cocina_letra_internet import LetrasFalsas, cantada, letra_de
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    m = MetadatosFalsos(resultados=[Candidato("dQw4w9WgXcQ", "Amor eterno", "Rocío Dúrcal - Topic", 190.0)])
    buscar = ("Amor eterno", "Rocío Dúrcal")
    falsas = LetrasFalsas(letra_de(cantada()))
    bien = textos(revisar(cfg, None, m, buscar, letras=falsas))
    assert any(t.startswith("✓ letra por internet") and "30 líneas con tiempos" in t and "el video, 190 s" in t for t in bien), bien
    assert falsas.pedidos == [("Amor eterno", "Rocío Dúrcal", 190.0)]
    nada = textos(revisar(cfg, None, m, buscar, letras=LetrasFalsas(None)))
    assert any(t.startswith("✗ letra por internet: LRCLIB no tiene una letra con tiempos") for t in nada)
    caida = textos(revisar(cfg, None, m, buscar, letras=LetrasFalsas(error=LetraNoDisponible("LRCLIB respondió 500"))))
    assert any("✗ letra por internet: no pude consultar LRCLIB (LRCLIB respondió 500)" in t for t in caida)
    sin_artista = LetrasFalsas(letra_de(cantada()))
    revisar(cfg, None, m, ("Amor eterno", None), letras=sin_artista)
    assert sin_artista.pedidos == [], "sin artista no se busca"
    apagada = textos(revisar(config(pc, yt_dlp=sys.executable, ffprobe=sys.executable, letra_por_internet=False), None, m, buscar))
    assert any("letra por internet apagada en la configuración" in t for t in apagada)


class DesafiosFalsos:
    """Los desafíos de YouTube de mentiras: regresa las líneas dadas y anota qué python y qué yt-dlp le pidieron."""
    def __init__(self, lineas):
        self.lineas, self.pedidos = lineas, []
    def comprobar(self, python, yt_dlp=None):
        self.pedidos.append((python, yt_dlp))
        return list(self.lineas)


def test_revisar_comprueba_los_desafios_de_youtube_en_el_python_de_la_cocina(pc):
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable)
    falsos = DesafiosFalsos([(True, "yt-dlp-ejs está en el python de la cocina"), (True, "node responde: v24.0.0")])
    todo = textos(revisar(cfg, None, None, desafios=falsos))
    assert falsos.pedidos == [(cfg.python, cfg.yt_dlp)], "se comprueba contra el yt-dlp y el python de la configuración, no otros"
    assert any(t.startswith("✓ yt-dlp-ejs está") for t in todo) and any(t.startswith("✓ node responde") for t in todo)
    faltan = DesafiosFalsos([(False, "falta yt-dlp-ejs en el python de la cocina"), (False, "falta Node")])
    todo = textos(revisar(cfg, None, None, desafios=faltan))
    assert any(t.startswith("✗ falta yt-dlp-ejs") for t in todo) and any(t.startswith("✗ falta Node") for t in todo)
    assert textos(revisar(cfg, None, None)) and not any("yt-dlp-ejs" in t for t in textos(revisar(cfg, None, None))), \
        "sin el comprobador no se inventa la línea"


def _correr_falso(resultados):
    """Un subprocess.run de mentiras: decide por el comando (`yt-dlp -v`, el código de ejs, o node).

    Cada resultado es (código, stdout) o (código, stdout, stderr): la salida `-v` de yt-dlp va a stderr."""
    def correr(cmd, **kw):
        class R:
            returncode, stdout, stderr = 0, "", ""
        r = R()
        if "-v" in cmd:
            clave = "ytdlp"
        elif "yt_dlp_ejs" in " ".join(map(str, cmd)):
            clave = "ejs"
        else:
            clave = "node"
        datos = resultados[clave]
        r.returncode, r.stdout = datos[0], datos[1]
        r.stderr = datos[2] if len(datos) > 2 else ""
        return r
    return correr


SALIDA_V = ("[debug] Optional libraries: certifi-2024.01, yt_dlp_ejs-0.3.2\n"
            "[debug] JS runtimes: node-24.13.0\n")


def test_desafios_js_dice_si_falta_el_paquete_o_node():
    from vtshow.cocina.revision import DesafiosJS
    bien = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "v24.22.1\n")}), cual=lambda n: "/usr/bin/node")
    lineas = bien.comprobar(sys.executable)
    assert lineas == [(True, "yt-dlp-ejs está en el python de la cocina"), (True, "node responde: v24.22.1")]
    sin_ejs = DesafiosJS(correr=_correr_falso({"ejs": (1, ""), "node": (0, "v24.22.1\n")}), cual=lambda n: "/usr/bin/node")
    malas = [t for ok, t in sin_ejs.comprobar(sys.executable) if not ok]
    assert len(malas) == 1 and "falta yt-dlp-ejs" in malas[0] and "-m pip install yt-dlp-ejs" in malas[0]
    sin_node = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "")}), cual=lambda n: None)
    malas = [t for ok, t in sin_node.comprobar(sys.executable) if not ok]
    assert malas == ["falta Node: yt-dlp-ejs lo necesita para resolver los desafíos de YouTube"]


def test_desafios_js_pregunta_al_yt_dlp_real_y_no_al_python_ni_al_path():
    """Review del PR #95 (1 y 2): la verdad es la salida `-v` del binario `cfg.yt_dlp`, no `cfg.python` ni el PATH."""
    from vtshow.cocina.revision import DesafiosJS
    # El python de la cocina NO tiene ejs y node SÍ está en el PATH, pero el yt-dlp real sí ve ejs y a node:
    # manda lo que dice yt-dlp (la descarga puede correr en otro intérprete/binario que ese python).
    d = DesafiosJS(correr=_correr_falso({"ejs": (1, ""), "node": (0, "v24.13.0\n"), "ytdlp": (2, "", SALIDA_V)}),
                   cual=lambda n: "/usr/bin/node")
    lineas = d.comprobar("python-equivocado", "yt-dlp-real")
    assert lineas[0] == (True, "yt-dlp-ejs 0.3.2 según el yt-dlp real (yt-dlp-real -v)"), lineas
    assert lineas[1][0] and "node-24.13.0" in lineas[1][1], lineas
    assert lineas[2] == (True, "node responde: v24.13.0"), lineas
    # Y al revés: python con ejs y node en el PATH no salvan a un yt-dlp que no ve ni ejs ni runtime
    # («JS runtimes: none» es el falso positivo que la review señala: yt-dlp no usa node solo por estar en el PATH).
    sin = "[debug] Optional libraries: certifi-2024.01\n[debug] JS runtimes: none\n"
    d2 = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "v24.13.0\n"), "ytdlp": (2, "", sin)}),
                    cual=lambda n: "/usr/bin/node")
    lineas2 = d2.comprobar(sys.executable, "yt-dlp-real")
    assert not lineas2[0][0] and "no lista yt-dlp-ejs" in lineas2[0][1], lineas2
    assert not lineas2[1][0] and "no ve ningún runtime JS" in lineas2[1][1], lineas2
    # Un runtime presente pero «unsupported» tampoco vale.
    viejo = SALIDA_V.replace("node-24.13.0", "node-20.18.1 (unsupported)")
    d3 = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "v24.13.0\n"), "ytdlp": (0, "", viejo)}),
                    cual=lambda n: "/usr/bin/node")
    lineas3 = d3.comprobar(sys.executable, "yt-dlp-real")
    assert not lineas3[1][0] and "ninguno soportado" in lineas3[1][1], lineas3


def test_desafios_js_rechaza_runtimes_none_desactivados_o_desconocidos():
    """Review de seguimiento del PR #95 (1): «none (disabled)» / «none (unknown)» y un runtime marcado
    (disabled)/(unknown) NO son un runtime usable, aunque la lista no sea exactamente ["none"]."""
    from vtshow.cocina.revision import DesafiosJS

    def con_runtimes(linea):
        salida = ("[debug] Optional libraries: certifi-2024.01, yt_dlp_ejs-0.3.2\n"
                  f"[debug] JS runtimes: {linea}\n")
        d = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "v24.13.0\n"), "ytdlp": (0, "", salida)}),
                       cual=lambda n: "/usr/bin/node")
        return d.comprobar(sys.executable, "yt-dlp-real")

    for linea in ("none (disabled)", "none (unknown)"):
        lineas = con_runtimes(linea)
        assert not lineas[1][0] and "no ve ningún runtime JS" in lineas[1][1], (linea, lineas)
    for linea in ("node-24.13.0 (disabled)", "deno-2.5.2 (unknown)", "node-20.18.1 (unsupported)"):
        lineas = con_runtimes(linea)
        assert not lineas[1][0] and "ninguno soportado" in lineas[1][1], (linea, lineas)
    # Un «none (disabled)» junto a un runtime usable no arrastra el ✓ al «none»: pasa solo el usable.
    lineas = con_runtimes("none (disabled), node-24.13.0")
    assert lineas[1][0] and "node-24.13.0" in lineas[1][1] and "none" not in lineas[1][1], lineas


def test_desafios_js_exige_node_20_o_mayor_leyendo_la_version():
    """Review del PR #95 (3): cualquier salida de `--version` ya no pasa; se lee vMAYOR y se exige ≥ 20."""
    from vtshow.cocina.revision import DesafiosJS
    viejo = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "v18.19.0\n")}), cual=lambda n: "/usr/bin/node")
    malas = [t for ok, t in viejo.comprobar(sys.executable) if not ok]
    assert len(malas) == 1 and "v18.19.0" in malas[0] and "Node 20 o mayor" in malas[0], malas
    justo = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "v20.0.0\n")}), cual=lambda n: "/usr/bin/node")
    assert justo.comprobar(sys.executable)[-1] == (True, "node responde: v20.0.0")
    raro = DesafiosJS(correr=_correr_falso({"ejs": (0, ""), "node": (0, "¿qué?\n")}), cual=lambda n: "/usr/bin/node")
    malas = [t for ok, t in raro.comprobar(sys.executable) if not ok]
    assert len(malas) == 1 and "no puedo leer su versión" in malas[0], malas


def test_desafios_js_en_windows_todo_va_sin_ventana(monkeypatch):
    """Review del PR #95 (4): en ejecución (no solo la guarda AST), cada llamada de DesafiosJS lleva
    creationflags == CREATE_NO_WINDOW: la de ejs/`yt-dlp -v` y la de node."""
    from vtshow.cocina import sinventana
    from vtshow.cocina.revision import DesafiosJS
    monkeypatch.setattr(sinventana, "ES_WINDOWS", True)
    llamadas = []

    def correr(cmd, **kw):
        llamadas.append((cmd, kw))
        return _correr_falso({"ejs": (0, ""), "node": (0, "v24.13.0\n"), "ytdlp": (0, "", SALIDA_V)})(cmd, **kw)

    d = DesafiosJS(correr=correr, cual=lambda n: "/usr/bin/node")
    d.comprobar(sys.executable)                       # python (ejs) + node
    d.comprobar(sys.executable, "yt-dlp-real")        # yt-dlp -v + node
    assert len(llamadas) == 4, llamadas
    assert all(kw.get("creationflags") == sinventana.CREATE_NO_WINDOW for _, kw in llamadas), llamadas


def test_desafios_js_aguanta_timeout_y_oserror_de_correr():
    """Review del PR #95 (4): las ramas TimeoutExpired y OSError de `correr` se dicen como líneas ✗, sin tumbarse."""
    from vtshow.cocina.revision import DesafiosJS

    def a_tiempo(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 30))

    def roto(cmd, **kw):
        raise OSError("no existe")

    for correr, marca in ((a_tiempo, "timed out"), (roto, "no existe")):
        lineas = DesafiosJS(correr=correr, cual=lambda n: "/usr/bin/node").comprobar(sys.executable)
        assert len(lineas) == 2 and all(not ok for ok, _ in lineas) and all(marca in t for _, t in lineas), lineas
        lineas = DesafiosJS(correr=correr, cual=lambda n: "/usr/bin/node").comprobar(sys.executable, "yt-dlp-real")
        assert len(lineas) == 3 and all(not ok for ok, _ in lineas), lineas
        assert "no puedo preguntarle al yt-dlp" in lineas[0][1] and "no puedo correr node" in lineas[-1][1], lineas


def test_la_letra_por_internet_viene_prendida_y_el_cli_la_apaga_con_la_configuracion(pc):
    from vtshow.cli import _letras
    from vtshow.cocina.letra_internet import LetrasLRCLIB
    assert isinstance(_letras(config(pc)), LetrasLRCLIB)
    assert _letras(config(pc, letra_por_internet=False)) is None
    assert _letras(config(pc, contacto="manager@example.org")).cabeceras["User-Agent"].endswith("( manager@example.org )")
