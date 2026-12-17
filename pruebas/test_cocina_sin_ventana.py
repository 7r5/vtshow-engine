"""Nada de lo que el adaptador lanza abre ventanas en Windows, y el interruptor de la letra se relee sin reiniciar."""
import ast
import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from vtshow.cli import main
from vtshow.cocina import fuente, sinventana
from vtshow.cocina.adaptador import Adaptador
from vtshow.cocina.fuente import MetadatosYtDlp
from vtshow.cocina.pc import Interruptor
from vtshow.cocina.revision import revisar
from vtshow.cocina.sinventana import CREATE_NO_WINDOW, sin_ventana

from cocina_comun import MetadatosFalsos, config

COCINA = Path(fuente.__file__).parent
SIN_VENTANA = 0x08000000


@pytest.fixture
def en_windows(monkeypatch):
    monkeypatch.setattr(sinventana, "ES_WINDOWS", True)


@pytest.fixture
def fuera_de_windows(monkeypatch):
    monkeypatch.setattr(sinventana, "ES_WINDOWS", False)


# ── la regla ──────────────────────────────────────────────────────────

def test_en_windows_cada_programa_va_sin_ventana(en_windows):
    assert sin_ventana() == {"creationflags": SIN_VENTANA}
    assert sin_ventana(0x200) == {"creationflags": SIN_VENTANA | 0x200}


def test_fuera_de_windows_no_se_agrega_nada(fuera_de_windows):
    assert sin_ventana() == {} and sin_ventana(0x200) == {}


def test_la_constante_es_la_de_windows():
    assert CREATE_NO_WINDOW == SIN_VENTANA
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        assert CREATE_NO_WINDOW == subprocess.CREATE_NO_WINDOW


# ── cada lugar donde se lanza algo ────────────────────────────────────

class Corredor:
    def __init__(self):
        self.llamadas = []

    def __call__(self, args, **kw):
        self.llamadas.append((args, kw))
        return subprocess.CompletedProcess(args, 0, json.dumps({"entries": [], "format": {"duration": "12.5"}}), "")


def test_yt_dlp_va_sin_ventana(en_windows):
    c = Corredor()
    MetadatosYtDlp("yt-dlp", correr=c).buscar("algo", 3)
    assert c.llamadas[0][1]["creationflags"] == SIN_VENTANA


def test_yt_dlp_en_linux_no_recibe_banderas_de_windows(fuera_de_windows):
    c = Corredor()
    MetadatosYtDlp("yt-dlp", correr=c).buscar("algo", 3)
    assert "creationflags" not in c.llamadas[0][1]


def test_ffprobe_va_sin_ventana(en_windows, monkeypatch):
    c = Corredor()
    monkeypatch.setattr(subprocess, "run", c)
    yo = SimpleNamespace(cfg=SimpleNamespace(ffprobe="ffprobe"))
    assert Adaptador._ffprobe(yo, Path("x.wav")) == 12.5
    assert c.llamadas[0][1]["creationflags"] == SIN_VENTANA


def test_revisar_corre_yt_dlp_y_ffprobe_sin_ventana(en_windows, monkeypatch, tmp_path):
    c = Corredor()
    monkeypatch.setattr(subprocess, "run", c)
    monkeypatch.setenv("VTSHOW_TOKEN_COCINA", "x")
    (tmp_path / "trabajo").mkdir()
    revisar(config(tmp_path, yt_dlp="yt-dlp", ffprobe="ffprobe"), None, MetadatosFalsos())
    versiones = [kw for args, kw in c.llamadas if args[0] in ("yt-dlp", "ffprobe")]
    assert len(versiones) == 2 and all(kw["creationflags"] == SIN_VENTANA for kw in versiones)


def _lanzamientos(arbol: ast.AST):
    for n in ast.walk(arbol):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        nombre = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        dueno = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
        if (dueno == "subprocess" and nombre in ("run", "Popen", "call", "check_call", "check_output")) \
                or nombre == "_correr":
            yield n


def test_ningun_programa_se_lanza_sin_decidir_lo_de_la_ventana():
    """Un `subprocess` nuevo en la cocina que olvide `**sin_ventana()` (o `creationflags`) hace parpadear una ventana."""
    huerfanos, vistos = [], 0
    for archivo in sorted(COCINA.glob("*.py")):
        for n in _lanzamientos(ast.parse(archivo.read_text(encoding="utf-8"))):
            vistos += 1
            claves = {k.arg for k in n.keywords if k.arg}
            dobles = [k.value for k in n.keywords if k.arg is None]
            ok = "creationflags" in claves or any(
                isinstance(v, ast.Call) and getattr(v.func, "id", "") == "sin_ventana" for v in dobles)
            if not ok:
                huerfanos.append(f"{archivo.name}:{n.lineno}")
    assert vistos >= 4, "el recorrido ya no ve los lugares donde se lanzan programas"
    assert huerfanos == []


# ── el interruptor de la letra ────────────────────────────────────────

def test_el_interruptor_relee_el_archivo_cada_vez(tmp_path):
    ruta = tmp_path / "c.yaml"
    ruta.write_text("api: x\nletra_por_internet: true\n", encoding="utf-8")
    i = Interruptor(ruta, "letra_por_internet", True)
    assert i() is True
    ruta.write_text("api: x\nletra_por_internet: false\n", encoding="utf-8")
    assert i() is False
    ruta.write_text("api: x\nletra_por_internet: true\n", encoding="utf-8")
    assert i() is True


def test_el_interruptor_aguanta_archivos_rotos_y_valores_raros(tmp_path):
    ruta = tmp_path / "c.yaml"
    ruta.write_text("letra_por_internet: false\n", encoding="utf-8")
    i = Interruptor(ruta, "letra_por_internet", True)
    assert i() is False
    for malo in ("letra_por_internet: [sin cerrar\n", "letra_por_internet: quizás\n", "- una\n- lista\n", "\x00\xff"):
        ruta.write_bytes(malo.encode("latin-1", errors="replace"))
        assert i() is False, f"un archivo malo no debe cambiar nada: {malo!r}"
    ruta.unlink()
    assert i() is False, "sin archivo vale el último valor bueno"


def test_el_interruptor_con_la_linea_borrada_vuelve_al_defecto(tmp_path):
    ruta = tmp_path / "c.yaml"
    ruta.write_text("letra_por_internet: false\n", encoding="utf-8")
    i = Interruptor(ruta, "letra_por_internet", True)
    assert i() is False
    ruta.write_text("api: x\n", encoding="utf-8")
    assert i() is True
    ruta.write_text("", encoding="utf-8")
    assert Interruptor(ruta, "letra_por_internet", False)() is False


def test_el_interruptor_arranca_con_el_valor_dado_y_avisa_cuando_cambia(tmp_path, caplog):
    ruta = tmp_path / "c.yaml"
    ruta.write_text("letra_por_internet: true\n", encoding="utf-8")
    i = Interruptor(ruta, "letra_por_internet", True, valor=False)
    assert i.valor is False
    with caplog.at_level(logging.INFO, logger="vtshow.cocina"):
        assert i() is True
        i()
    avisos = [r.getMessage() for r in caplog.records if "letra_por_internet" in r.getMessage()]
    assert avisos == ["letra_por_internet: ahora está encendido"]


# ── el comando `servir` lo conecta ────────────────────────────────────

def test_servir_conecta_el_interruptor_aunque_arranque_apagado(tmp_path, monkeypatch):
    for d in ("t", "c", "n", "e"):
        (tmp_path / d).mkdir()
    ruta = tmp_path / "cocina-pc.yaml"
    base = (f"api: http://nas:8770\nscript: {tmp_path}/no.py\ntrabajo: {tmp_path}/t\ncanciones: {tmp_path}/c\n"
            f"con_nombre: {tmp_path}/n\nestado: {tmp_path}/e\nguia: '{{trabajo}}/x.wav'\nyt_dlp: yt-dlp\n")
    ruta.write_text(base + "letra_por_internet: false\n", encoding="utf-8")
    monkeypatch.setenv("VTSHOW_TOKEN_COCINA", "x")
    vistos = {}

    class Falso:
        def __init__(self, cfg, cliente, metadatos, **kw):
            vistos.update(kw)
            self.parar = SimpleNamespace(set=lambda: None)

        def servir(self, una_vez=False):
            vistos["una_vez"] = una_vez

    monkeypatch.setattr("vtshow.cocina.adaptador.Adaptador", Falso)
    try:
        assert main(["cocina", "servir", "--config", str(ruta), "--una-vez"]) == 0
    finally:
        for h in list(logging.getLogger().handlers):
            if getattr(h, "baseFilename", "").startswith(str(tmp_path)):
                logging.getLogger().removeHandler(h)
                h.close()
    assert vistos["letras"] is not None, "el buscador existe aunque arranque apagado, por si lo encienden"
    assert vistos["letras_activas"]() is False
    ruta.write_text(base + "letra_por_internet: true\n", encoding="utf-8")
    assert vistos["letras_activas"]() is True
