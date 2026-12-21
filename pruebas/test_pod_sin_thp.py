"""El lanzador que apaga las páginas enormes (THP) de FFmpeg (issue #15)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from vtshow.pod import sin_thp

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_THP_DISABLE es de Linux")


def _status_tiene_thp() -> bool:
    try:
        return "THP_enabled:" in Path("/proc/self/status").read_text()
    except OSError:
        return False


def verificar_apagar_thp_pone_la_marca():
    """En un hijo de este proceso (fork: hereda cualquier parche), `apagar_thp` deja la marca puesta.
    `prctl` se resuelve antes del fork: el hijo solo hace la llamada al kernel y sale."""
    sin_thp._prctl()
    lectura, escritura = os.pipe()
    pid = os.fork()
    if pid == 0:                                    # el hijo: pone la marca y cuenta si quedó
        try:
            sin_thp.apagar_thp()
            ok = sin_thp.thp_apagado()
        except BaseException:
            ok = False
        os.write(escritura, b"1" if ok else b"0")
        os._exit(0)
    os.close(escritura)
    try:
        dato = os.read(lectura, 1)
    finally:
        os.close(lectura)
        os.waitpid(pid, 0)
    assert dato == b"1", "apagar_thp no dejó puesta la marca PR_SET_THP_DISABLE"


@linux
@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_apagar_thp_pone_la_marca():
    verificar_apagar_thp_pone_la_marca()


@linux
@pytest.mark.skipif(not _status_tiene_thp(), reason="este kernel no muestra THP_enabled")
def test_el_programa_lanzado_nace_sin_thp_y_su_hijo_tambien():
    # El programa lanzado es `sh`, que lee su propio estado y el de un hijo suyo: la marca pasa por execve y por fork.
    r = subprocess.run([sys.executable, "-m", "vtshow.pod.sin_thp", "--", "sh", "-c",
                        "grep THP_enabled /proc/self/status; sh -c 'grep THP_enabled /proc/self/status'"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["THP_enabled:", "0", "THP_enabled:", "0"], r.stdout


@linux
def test_el_lanzador_conserva_el_pid_y_el_codigo_de_salida():
    # execvp reemplaza al lanzador: el supervisor ve el pid y el código del programa, no los del lanzador.
    r = subprocess.run([sys.executable, "-m", "vtshow.pod.sin_thp", "--", "sh", "-c", "echo $$; exit 7"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 7
    p = subprocess.Popen([sys.executable, "-m", "vtshow.pod.sin_thp", "--", "sh", "-c", "echo $$"],
                         stdout=subprocess.PIPE, text=True)
    salida, _ = p.communicate(timeout=30)
    assert int(salida.strip()) == p.pid


def test_si_el_kernel_no_deja_el_programa_arranca_igual(monkeypatch, capsys):
    def niega():
        raise OSError(1, "Operation not permitted")
    lanzado = []
    monkeypatch.setattr(sin_thp, "apagar_thp", niega)
    monkeypatch.setattr(sin_thp.os, "execvp", lambda prog, args: lanzado.append((prog, list(args))))
    assert sin_thp.main(["--", "ffmpeg", "-version"]) == 0
    assert lanzado == [("ffmpeg", ["ffmpeg", "-version"])]
    assert "no se pudieron apagar las páginas enormes" in capsys.readouterr().err


def test_sin_programa_dice_como_se_usa(capsys):
    assert sin_thp.main([]) == 2 and sin_thp.main(["--"]) == 2
    assert "uso:" in capsys.readouterr().err


@linux
def test_un_programa_que_no_existe_sale_con_127():
    r = subprocess.run([sys.executable, "-m", "vtshow.pod.sin_thp", "--", "/no/existe/ffmpeg"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 127 and "no se pudo ejecutar" in r.stderr
