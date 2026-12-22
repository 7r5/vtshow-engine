"""El paso del CI del pod que cuenta los descriptores del renderer de Chromium (#116): que sepa leer /proc y que no se
deje engañar por un renderer auxiliar que nace o muere ni calle una fuga."""
import importlib.util
import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_descriptores", RAIZ / "despliegue" / "pod" / "ci_descriptores.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


def _proc(base: Path, procesos: dict) -> Path:
    """Un /proc de mentiras: {pid: (cmdline, [destino de cada descriptor])}; los descriptores son enlaces de verdad."""
    for pid, (cmd, destinos) in procesos.items():
        carpeta = base / str(pid)
        (carpeta / "fd").mkdir(parents=True)
        (carpeta / "cmdline").write_bytes(cmd)
        for i, destino in enumerate(destinos):
            os.symlink(destino, carpeta / "fd" / str(i))
    return base


def test_lee_solo_los_renderer_y_cuenta_la_memoria_compartida(tmp_path):
    proc = _proc(tmp_path, {
        10: (b"/usr/lib/chromium/chromium\0--type=renderer\0--lang=es", ["/memfd:a (deleted)", "/memfd:b (deleted)", "socket:[1]"]),
        11: (b"/usr/lib/chromium/chromium --type=renderer --lang=es", ["pipe:[2]"]),   # título reescrito: una sola cadena
        12: (b"/usr/lib/chromium/chromium\0--type=gpu-process", ["/memfd:c (deleted)"]),
        13: (b"ffmpeg\0-i\0x", ["/memfd:d (deleted)"]),
    })
    (tmp_path / "self").mkdir()
    assert ci.leer(str(proc)) == {10: (3, 2), 11: (1, 0)}


def test_una_fuga_se_nota_y_un_renderer_auxiliar_no_la_tapa_ni_la_inventa():
    antes = {10: (300, 150), 11: (30, 0)}
    assert ci.evaluar(antes, {10: (310, 150), 11: (30, 0)}, 40) == []
    problemas = ci.evaluar(antes, {10: (660, 510), 11: (30, 0)}, 40)
    assert len(problemas) == 1 and "300 a 660" in problemas[0] and "+360" in problemas[0] and "360 de ellos" in problemas[0]
    # un auxiliar que muere en medio (el total baja) no oculta la fuga de la página...
    assert ci.evaluar(antes, {10: (660, 510)}, 40) != []
    # ...y uno que nace (el total sube) no la inventa
    assert ci.evaluar(antes, {10: (300, 150), 11: (30, 0), 12: (500, 0)}, 40) == []


def test_sin_renderer_o_con_el_de_la_pagina_caido_es_una_falla():
    assert "ningún renderer" in ci.evaluar({}, {10: (30, 0)}, 40)[0]
    assert "ya no existe" in ci.evaluar({10: (300, 150)}, {12: (30, 0)}, 40)[0]
