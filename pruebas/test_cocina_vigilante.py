"""El adaptador de la cocina no se queda muerto ni muere callado (#191): el vigilante lo vuelve a levantar y cada salida
deja escrito su motivo."""
import logging
import os
import shutil
import subprocess
import sys
import sysconfig
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from vtshow import cli
from vtshow.cocina import vigilante
from vtshow.cocina.pc import DiarioDanado

from cocina_comun import adaptador


@pytest.fixture(autouse=True)
def _sin_manejadores_colgados(tmp_path):
    """`cocina servir` agrega su archivo de registro al registro raíz: se quita al terminar cada prueba."""
    yield
    for h in list(logging.getLogger().handlers):
        if getattr(h, "baseFilename", "").startswith(str(tmp_path)):
            logging.getLogger().removeHandler(h)
            h.close()


def _correr(codigos, *, cada_s: float = 1.0):
    """Corre el vigilante con un adaptador de mentira que sale con esos códigos, uno por arranque."""
    codigos, ahora, pausas, arranques = list(codigos), [0.0], [], []

    def lanzar(orden_):
        arranques.append(orden_)
        ahora[0] += cada_s
        return codigos.pop(0)

    fin = vigilante.vigilar(["adaptador"], lanzar=lanzar, reloj=lambda: ahora[0], esperar=pausas.append)
    return fin, len(arranques), pausas


def test_si_se_cae_lo_vuelve_a_levantar_esperando_cada_vez_un_poco_mas(caplog):
    caplog.set_level(logging.INFO, logger="vtshow.cocina")
    fin, arranques, pausas = _correr([1, 3221225477, -9, 0])
    assert (fin, arranques, pausas) == (0, 4, [5.0, 15.0, 60.0])
    assert "(código 3221225477 (0xC0000005)); lo levanto en 15 s" in caplog.text
    assert "el adaptador terminó" in caplog.text


@pytest.mark.parametrize("codigo", [2, vigilante.NO_LEVANTAR])
def test_lo_que_arregla_una_persona_no_se_reintenta(codigo, caplog):
    fin, arranques, pausas = _correr([codigo])
    assert (fin, arranques, pausas) == (codigo, 1, [])
    assert "hay que arreglar a mano" in caplog.text


def test_cinco_caidas_en_media_hora_y_ya_no_insiste(caplog):
    fin, arranques, pausas = _correr([1] * 5)
    assert (fin, arranques, pausas) == (1, 5, [5.0, 15.0, 60.0, 120.0])
    assert "no lo levanto más" in caplog.text


def test_las_caidas_viejas_no_cuentan():
    fin, arranques, _ = _correr([1] * 8 + [0], cada_s=600.0)        # una cada 10 minutos: nunca hay 5 en media hora
    assert (fin, arranques) == (0, 9)


def test_la_orden_avisa_quien_vigila_y_conserva_el_archivo_del_token():
    o = vigilante.orden("cocina-pc.yaml", "token.txt")
    assert o[:3] == [sys.executable, "-c", vigilante.ARRANQUE] and o[4:6] == ["cocina", "servir"]
    assert o[6:] == ["--config", "cocina-pc.yaml", "--vigilado-por", str(os.getpid()), "--token-archivo", "token.txt"]
    assert "--token-archivo" not in vigilante.orden("cocina-pc.yaml")


def test_lanza_de_verdad_y_regresa_el_codigo():
    assert vigilante.lanzar_y_esperar([sys.executable, "-c", "raise SystemExit(7)"]) == 7


def test_si_detienen_al_vigilante_no_deja_al_adaptador_suelto(monkeypatch):
    hechos = []

    class Hijo:
        def __init__(self, *a, **kw):
            self.fin = None

        def wait(self, timeout=None):
            if timeout == 1.0:
                raise KeyboardInterrupt
            return 0

        def poll(self):
            return self.fin

        def terminate(self):
            hechos.append("terminado")

    monkeypatch.setattr(subprocess, "Popen", Hijo)
    with pytest.raises(KeyboardInterrupt):
        vigilante.lanzar_y_esperar(["x"])
    assert hechos == ["terminado"]


def test_el_adaptador_sabe_si_su_vigilante_sigue(caplog):
    assert vigilante.sigue_vivo(os.getpid())() is True
    muerto = subprocess.Popen([sys.executable, "-c", "pass"])
    muerto.wait()
    assert vigilante.sigue_vivo(muerto.pid)() is False
    assert "el vigilante ya no está" in caplog.text


def test_sin_vigilante_el_adaptador_deja_de_servir(tmp_path):
    class Nadie:
        def tomar(self, dueno):
            raise AssertionError("no debe pedir trabajo")

    a = adaptador(tmp_path, Nadie())
    a.sigue = lambda: False
    assert a.servir() == 0


def test_una_falla_de_bajo_nivel_queda_escrita(tmp_path):
    codigo = ("import ctypes, pathlib, sys; from vtshow.cocina import vigilante; "
              "f = vigilante.caja_negra(pathlib.Path(sys.argv[1])); ctypes.string_at(0)")
    r = subprocess.run([sys.executable, "-c", codigo, str(tmp_path / "estado")], capture_output=True, timeout=60)
    assert r.returncode != 0
    texto = (tmp_path / "estado" / "adaptador-caida.log").read_text(encoding="utf-8", errors="replace")
    assert "--- arranque " in texto and ("Fatal Python error" in texto or "Windows fatal exception" in texto)


def _config(carpeta, **cambios) -> str:
    datos = {"api": "http://nas:8770", "script": "x.py", "trabajo": "t", "canciones": "c", "con_nombre": "n",
             "estado": str(carpeta / "estado"), "guia": "g", "yt_dlp": "yt-dlp", "token_archivo": str(carpeta / "no-hay.txt")}
    ruta = carpeta / "cocina-pc.yaml"
    ruta.write_text(yaml.safe_dump(datos | cambios), encoding="utf-8")
    return str(ruta)


def test_servir_vigila_y_con_una_vez_no(tmp_path, monkeypatch):
    vistas = []
    monkeypatch.setattr(vigilante, "vigilar", lambda o: vistas.append(o) or 0)
    ruta = _config(tmp_path)
    assert cli.main(["cocina", "servir", "--config", ruta]) == 0
    assert vistas[0][-2:] == ["--vigilado-por", str(os.getpid())]
    assert (tmp_path / "estado" / "vigilante.log").exists() and not (tmp_path / "estado" / "adaptador.log").exists()
    assert cli.main(["cocina", "servir", "--config", ruta, "--una-vez"]) == 2      # corre directo y ve que no hay token
    assert len(vistas) == 1


def test_de_punta_a_punta_sin_token_no_se_reinicia_y_queda_escrito(tmp_path):
    """El vigilante y el adaptador de verdad, como los lanza la tarea."""
    ruta = _config(tmp_path)
    entorno = {k: v for k, v in os.environ.items() if k != "VTSHOW_TOKEN_COCINA"}
    r = subprocess.run([sys.executable, "-m", "vtshow.cli", "cocina", "servir", "--config", ruta], env=entorno,
                       capture_output=True, timeout=120)
    assert r.returncode == 2, r.stderr
    vigila = (tmp_path / "estado" / "vigilante.log").read_text(encoding="utf-8")
    assert vigila.count("vigilante en marcha") == 1 and "código 2" in vigila and "lo levanto" not in vigila
    assert "no arranco: no existe el archivo del token" in (tmp_path / "estado" / "adaptador.log").read_text(encoding="utf-8")


class _Rechaza(BaseHTTPRequestHandler):
    """Un Núcleo que no reconoce el token."""

    def do_POST(self):
        self.send_response(401)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


def test_de_punta_a_punta_desde_la_carpeta_de_la_cocina(tmp_path):
    """Como en la PC: la carpeta actual tiene una subcarpeta `vtshow\\` que no es el paquete. El adaptador arranca,
    pide trabajo, le rechazan el token y no se reinicia; los dos registros dicen por qué."""
    (tmp_path / "vtshow").mkdir()
    (tmp_path / "vtshow" / "token.txt").write_text("abc\n", encoding="utf-8")
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), _Rechaza)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        ruta = _config(tmp_path, api=f"http://127.0.0.1:{servidor.server_address[1]}",
                       token_archivo=str(tmp_path / "vtshow" / "token.txt"), trabajo=str(tmp_path / "trabajo"))
        (tmp_path / "trabajo").mkdir()
        raiz = str(Path(vigilante.__file__).resolve().parents[2])
        r = subprocess.run([sys.executable, "-c", vigilante.ARRANQUE, raiz, "cocina", "servir", "--config", ruta],
                           cwd=tmp_path, capture_output=True, timeout=120)
    finally:
        servidor.shutdown()
        servidor.server_close()
    assert r.returncode == vigilante.NO_LEVANTAR, r.stderr
    assert "el adaptador se detiene: la API rechazó el token" in (tmp_path / "estado" / "adaptador.log").read_text(encoding="utf-8")
    vigila = (tmp_path / "estado" / "vigilante.log").read_text(encoding="utf-8")
    assert "código 3" in vigila and "lo levanto" not in vigila
    assert "--- arranque " in (tmp_path / "estado" / "adaptador-caida.log").read_text(encoding="utf-8")


def _sin_token(tmp_path) -> tuple[str, dict]:
    return _config(tmp_path), {k: v for k, v in os.environ.items() if k != "VTSHOW_TOKEN_COCINA"}


def _dejo_registro(tmp_path):
    assert "código 2" in (tmp_path / "estado" / "vigilante.log").read_text(encoding="utf-8")
    assert "no arranco: no existe el archivo del token" in _registro(tmp_path)


def test_sin_consola_no_hay_stdout_y_aun_asi_vigila_y_registra(tmp_path):
    """Lo que ve un programa sin consola (`pythonw`, `vtshoww`): `sys.stdout` y `sys.stderr` son None."""
    ruta, entorno = _sin_token(tmp_path)
    codigo = ("import sys; sys.stdout = sys.stderr = None; from vtshow.cli import main; "
              "raise SystemExit(main(sys.argv[1:]))")
    r = subprocess.run([sys.executable, "-c", codigo, "cocina", "servir", "--config", ruta], env=entorno, timeout=120)
    assert r.returncode == 2
    _dejo_registro(tmp_path)


def test_vtshoww_no_abre_consola(tmp_path):
    """El comando que usa la tarea: en Windows es un ejecutable sin consola, espera a que termine y da su código."""
    exe = shutil.which("vtshoww", path=sysconfig.get_path("scripts"))
    assert exe, "no está instalado: pip install -e ."
    if sys.platform == "win32":
        datos = Path(exe).read_bytes()
        pe = int.from_bytes(datos[0x3C:0x40], "little")
        assert int.from_bytes(datos[pe + 92:pe + 94], "little") == 2, "es un ejecutable de consola"    # 2: sin consola
    ruta, entorno = _sin_token(tmp_path)
    r = subprocess.run([exe, "cocina", "servir", "--config", ruta], env=entorno, timeout=120)
    assert r.returncode == 2
    _dejo_registro(tmp_path)


def _servir_vigilado(tmp_path, monkeypatch, al_servir):
    class Falso:
        def __init__(self, *a, **kw):
            self.parar = SimpleNamespace(set=lambda: None)

        def servir(self, una_vez=False):
            al_servir(self)

    monkeypatch.setattr("vtshow.cocina.adaptador.Adaptador", Falso)
    monkeypatch.setattr(vigilante, "caja_negra", lambda estado: None)
    token = tmp_path / "token.txt"
    token.write_text("abc\n", encoding="utf-8")
    ruta = _config(tmp_path, token_archivo=str(token))
    return cli.main(["cocina", "servir", "--config", ruta, "--vigilado-por", str(os.getpid())])


def _registro(tmp_path) -> str:
    return (tmp_path / "estado" / "adaptador.log").read_text(encoding="utf-8")


def test_vigilado_sigue_mientras_viva_su_vigilante(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="vtshow.cocina")   # bajo pytest, `basicConfig` no fija el nivel
    vistos = []
    assert _servir_vigilado(tmp_path, monkeypatch, lambda a: vistos.append(a.sigue())) == 0
    assert vistos == [True]
    assert "adaptador en marcha (pid" in _registro(tmp_path) and "el adaptador terminó" in _registro(tmp_path)


def test_una_parada_a_proposito_queda_escrita_y_pide_no_levantarlo(tmp_path, monkeypatch):
    def revienta(_):
        raise SystemExit("la API rechazó el token de la cocina")

    assert _servir_vigilado(tmp_path, monkeypatch, revienta) == vigilante.NO_LEVANTAR
    assert "el adaptador se detiene: la API rechazó el token de la cocina" in _registro(tmp_path)


@pytest.mark.parametrize("error", [DiarioDanado("no puedo leer el diario"), GeneratorExit("algo que no es Exception")])
def test_un_error_no_previsto_queda_escrito_con_su_pila_y_se_reintenta(tmp_path, monkeypatch, error):
    def revienta(_):
        raise error                 # el diario puede fallar una vez (otro programa lo tenía abierto): se reintenta

    with pytest.raises(type(error)):
        _servir_vigilado(tmp_path, monkeypatch, revienta)
    assert "CRITICAL el adaptador se cae" in _registro(tmp_path) and "Traceback" in _registro(tmp_path)


def test_si_no_se_puede_rotar_el_registro_no_se_queda_mudo(tmp_path, monkeypatch):
    """En Windows no se puede renombrar un log que otro proceso tiene abierto."""
    def ocupado(*a):
        raise PermissionError("en uso")

    h = cli._log_a_archivo(SimpleNamespace(estado=tmp_path), "adaptador.log")
    h.maxBytes = 200
    monkeypatch.setattr(os, "rename", ocupado)      # `rotate` y las copias viejas usan `os.rename`
    registro = logging.getLogger("vtshow.cocina")
    for i in range(10):
        registro.warning("línea %s de la cocina, con relleno para pasar el tope", i)
    assert h.maxBytes > 1_000_000, "no se reintenta en cada línea: cada intento recorre las copias viejas"
    h.flush()
    texto = (tmp_path / "adaptador.log").read_text(encoding="utf-8")
    assert all(f"línea {i} de la cocina" in texto for i in range(10))
