"""El registro de la PC (vtshow pod anfitrion): con un psutil de mentira y, si hay psutil, con procesos de verdad."""
import csv
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from pod_comun import posix
from vtshow.pod import anfitrion


class ProcesoFalso:
    def __init__(self, pid, nombre, cmdline=(), cpu=0.0, hijos=(), nacio=0.0):
        self.pid, self._n, self._c, self.cpu, self._h, self._nacio = pid, nombre, list(cmdline), cpu, list(hijos), nacio

    def name(self): return self._n
    def cmdline(self): return self._c
    def children(self, recursive=True): return list(self._h)
    def cpu_times(self): return SimpleNamespace(user=self.cpu, system=0.0)
    def create_time(self): return self._nacio


class PsutilFalso:
    """Un reloj que avanza solo cuando el muestreador lo pide, y procesos que gastan CPU a la tasa que se les diga."""

    def __init__(self, procesos, hilos=8):
        self.procesos, self.hilos, self.t = procesos, hilos, 1000.0

    def cpu_count(self, logical=True): return self.hilos
    def cpu_percent(self, interval=None): return 55.0
    def virtual_memory(self): return SimpleNamespace(percent=61.0)
    def process_iter(self): return list(self.procesos)


def correr(psutil, patron="cocina_completa", n=3, cada=10.0, gasto=None):
    reloj = {"t": 1000.0}
    salida = []

    def dormir(s):
        reloj["t"] += s
        for p in psutil.procesos:
            for q in [p, *p.children()]:
                q.cpu += (gasto or {}).get(q.pid, 0.0) * s
    m = anfitrion.Muestreador(psutil, patron, "vmmem", ahora=lambda: reloj["t"])
    for _ in range(n):
        dormir(cada)
        salida.append(m.muestrear())
    return salida


def test_la_cocina_incluye_a_sus_hijos_y_no_cuenta_otros_programas():
    hijo = ProcesoFalso(11, "demucs", ["python", "-m", "demucs"], nacio=900)
    cocina = ProcesoFalso(10, "python.exe", ["python", "cocina_completa.py"], hijos=[hijo], nacio=900)
    otro = ProcesoFalso(20, "chrome.exe", ["chrome"], nacio=900)
    ps = PsutilFalso([cocina, otro, ProcesoFalso(30, "vmmem", [], nacio=900)])
    # 4 hilos de 8 para el hijo (demucs), 1 para la cocina, 2 para Chrome, 3 para vmmem
    filas = correr(ps, gasto={10: 1.0, 11: 4.0, 20: 2.0, 30: 3.0}, n=3)
    ultima = filas[-1]
    assert ultima["cpu_cocina"] == pytest.approx((1 + 4) / 8 * 100, abs=0.1)
    assert ultima["cpu_wsl"] == pytest.approx(3 / 8 * 100, abs=0.1)
    assert ultima["cpu_total"] == 55.0 and ultima["mem_total"] == 61.0


def test_sin_la_cocina_corriendo_la_cpu_de_cocina_es_cero():
    ps = PsutilFalso([ProcesoFalso(20, "chrome.exe", ["chrome"], nacio=900)])
    assert correr(ps, gasto={20: 3.0})[-1]["cpu_cocina"] == 0.0


def test_un_proceso_que_no_se_deja_leer_no_tumba_el_registro():
    class Terco(ProcesoFalso):
        def name(self): raise PermissionError("acceso denegado")
    ps = PsutilFalso([Terco(1, "x"), ProcesoFalso(10, "python", ["cocina_completa.py"], nacio=900)])
    assert correr(ps, gasto={10: 2.0})[-1]["cpu_cocina"] == pytest.approx(25.0, abs=0.1)


def test_un_proceso_recien_nacido_cuenta_lo_que_gasto_en_la_ventana():
    """Un yt-dlp que dura 5 s entre dos muestras no se escapa del registro."""
    ps = PsutilFalso([ProcesoFalso(10, "python", ["cocina_completa.py"], cpu=4.0, nacio=1005.0)])
    m = anfitrion.Muestreador(ps, "cocina_completa", ahora=lambda: 1010.0)
    m._t = 1000.0
    assert m.muestrear()["cpu_cocina"] == pytest.approx(4.0 / 10.0 / 8 * 100, abs=0.1)


def test_escribe_el_csv_con_las_columnas_que_lee_el_informe(tmp_path):
    ps = PsutilFalso([ProcesoFalso(10, "python", ["cocina_completa.py"], nacio=0)])
    tiempo = {"t": 100.0}
    ruta = tmp_path / "anfitrion.csv"
    n = anfitrion.registrar(ruta, "cocina_completa", cada_s=10, duracion_s=45, psutil=ps,
                            dormir=lambda s: tiempo.__setitem__("t", tiempo["t"] + s), ahora=lambda: tiempo["t"])
    filas = list(csv.DictReader(open(ruta)))
    assert n == len(filas) == 5 and list(filas[0]) == anfitrion.CAMPOS
    # sigue en el mismo archivo si se vuelve a correr, sin repetir el encabezado
    anfitrion.registrar(ruta, "cocina_completa", cada_s=10, duracion_s=15, psutil=ps,
                        dormir=lambda s: tiempo.__setitem__("t", tiempo["t"] + s), ahora=lambda: tiempo["t"])
    assert open(ruta).read().count("epoch") == 1


def verificar_un_archivo_que_ya_existia_vacio_recibe_el_encabezado(tmp_path):
    """El 17 dic, una corrida real de 3 h dejó el registro sin encabezado: el archivo ya existía (vacío) al arrancar."""
    ps = PsutilFalso([ProcesoFalso(10, "python", ["cocina_completa.py"], nacio=0)])
    tiempo = {"t": 100.0}
    ruta = tmp_path / "anfitrion.csv"
    ruta.write_text("")                                      # como lo deja `New-Item` o una redirección vacía
    anfitrion.registrar(ruta, "cocina_completa", cada_s=10, duracion_s=25, psutil=ps,
                        dormir=lambda s: tiempo.__setitem__("t", tiempo["t"] + s), ahora=lambda: tiempo["t"])
    filas = list(csv.DictReader(open(ruta)))
    assert len(filas) == 3 and list(filas[0]) == anfitrion.CAMPOS, "el encabezado tiene que ser la primera línea"


def test_un_archivo_que_ya_existia_vacio_recibe_el_encabezado(tmp_path):
    verificar_un_archivo_que_ya_existia_vacio_recibe_el_encabezado(tmp_path)


def test_un_archivo_con_datos_no_repite_el_encabezado_ni_se_pisa(tmp_path):
    ruta = tmp_path / "a.csv"
    ruta.write_text("epoch,cpu_total,cpu_cocina,cpu_wsl,mem_total\n1.0,2.0,3.0,4.0,5.0\n")
    assert anfitrion.hace_falta_encabezado(ruta) is False
    assert anfitrion.hace_falta_encabezado(tmp_path / "no_existe.csv") is True


def test_lo_que_escribe_lo_lee_el_informe(tmp_path):
    from vtshow.pod import informe
    ps = PsutilFalso([ProcesoFalso(10, "python", ["cocina_completa.py"], nacio=0)])
    tiempo = {"t": 100.0}

    def dormir(s):
        tiempo["t"] += s
        ps.procesos[0].cpu += 2.0 * s
    ruta = tmp_path / "a.csv"
    anfitrion.registrar(ruta, "cocina_completa", cada_s=10, duracion_s=60, psutil=ps, dormir=dormir, ahora=lambda: tiempo["t"])
    filas = informe.cargar_cocina(ruta)
    assert len(filas) == 6 and all(f["cpu_cocina"] == pytest.approx(25.0, abs=0.5) for f in filas[1:])
    c = informe._cocina(filas, 0, 1e9, informe.Umbrales())
    assert c["activa_pct_tiempo"] >= 80


def test_detener_corta_el_registro(tmp_path):
    ps = PsutilFalso([])
    cuenta = {"n": 0}

    def detener():
        cuenta["n"] += 1
        return cuenta["n"] > 3
    n = anfitrion.registrar(tmp_path / "a.csv", "x", psutil=ps, dormir=lambda s: None, detener=detener, ahora=lambda: 0.0)
    assert n == 3


def test_sin_psutil_dice_que_instalar(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)
    with pytest.raises(SystemExit, match="psutil"):
        anfitrion.registrar(tmp_path / "a.csv", "x", duracion_s=1)


# ── con psutil de verdad ─────────────────────────────────────────────

@posix
def test_ve_a_un_proceso_ocupado_por_su_linea_de_comando(tmp_path):
    psutil = pytest.importorskip("psutil")
    codigo = "import time\nfin = time.time() + 20\nwhile time.time() < fin: sum(range(10000))\n# cocina_completa_de_mentira"
    p = subprocess.Popen([sys.executable, "-c", codigo, "cocina_completa_de_mentira"])
    try:
        time.sleep(0.5)
        m = anfitrion.Muestreador(psutil, "cocina_completa_de_mentira")
        time.sleep(1.0)
        m.muestrear()                                  # la primera fila de un proceso que ya existía no tiene con qué compararse
        time.sleep(2.0)
        fila = m.muestrear()
        assert fila["cpu_cocina"] > 100 / m.hilos * 0.5, fila                  # medio hilo al menos
        assert 0 <= fila["cpu_total"] <= 100 and 0 < fila["mem_total"] <= 100
    finally:
        p.kill(); p.wait()
