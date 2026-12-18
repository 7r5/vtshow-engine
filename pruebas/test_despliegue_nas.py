"""El despliegue del NAS: que ningún servicio herede un healthcheck que no le sirve.

La imagen `vtshow-nucleo` trae un HEALTHCHECK que mira el API en el 8770. Solo
el servicio `nucleo` escucha ahí: cualquier otro servicio con esa imagen que no
declare su propio healthcheck sale `unhealthy` para siempre (le pasó a
`respaldo`, #66), y una alarma siempre encendida no avisa el día que importa.
"""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
DESPLIEGUE = RAIZ / "despliegue"
COMPOSE = yaml.safe_load((DESPLIEGUE / "compose.yaml").read_text("utf-8"))
DOCKERFILE = (DESPLIEGUE / "Dockerfile").read_text("utf-8")


def _usa_la_imagen_del_nucleo(servicio: dict) -> bool:
    return str(servicio.get("image", "")).startswith("vtshow-nucleo") or "build" in servicio


def _sirve_el_api(servicio: dict) -> bool:
    """Sin `command` manda el CMD de la imagen (`vtshow servir`); si no, el comando lo dice."""
    comando = servicio.get("command")
    if comando is None:
        return True
    return "servir" in [str(p) for p in comando]


def _texto_del_test(servicio: dict) -> str:
    test = (servicio.get("healthcheck") or {}).get("test") or []
    return " ".join(str(p) for p in test)


def verificar_ningun_servicio_sin_api_hereda_el_healthcheck_del_8770():
    assert "127.0.0.1:8770" in DOCKERFILE, "la premisa: el healthcheck de la imagen mira el 8770"
    for nombre, servicio in COMPOSE["services"].items():
        if not _usa_la_imagen_del_nucleo(servicio) or _sirve_el_api(servicio):
            continue
        assert "healthcheck" in servicio, (
            f"{nombre} usa la imagen del Núcleo pero no sirve el API: heredaría el "
            "healthcheck del 8770 y saldría unhealthy para siempre"
        )
        assert "8770" not in _texto_del_test(servicio), (
            f"el healthcheck de {nombre} mira el 8770, donde ese servicio no escucha nada"
        )


def test_ningun_servicio_sin_api_hereda_el_healthcheck_del_8770():
    verificar_ningun_servicio_sin_api_hereda_el_healthcheck_del_8770()


def test_el_nucleo_es_el_unico_que_puede_heredar_el_healthcheck_de_la_imagen():
    nucleo = COMPOSE["services"]["nucleo"]
    assert _sirve_el_api(nucleo), "el nucleo sí escucha en el 8770: el de la imagen le sirve"


def test_el_respaldo_se_vigila_por_la_edad_de_su_ultimo_respaldo():
    texto = _texto_del_test(COMPOSE["services"]["respaldo"])
    assert "/respaldos" in texto and ".db" in texto, "su salud es que haya respaldos"
    assert "120" in texto, "con --cada-min 60, el tope es ~2 h sin un respaldo nuevo"


def test_el_cerebro_se_vigila_por_su_proceso_no_por_un_puerto():
    for nombre in ("cerebro", "cerebro-meta"):
        texto = _texto_del_test(COMPOSE["services"][nombre])
        assert "/proc/1/cmdline" in texto and "cerebro" in texto, (
            f"{nombre} no escucha en ningún puerto: se vigila que su proceso siga vivo"
        )


def _correr(test: str, reemplazos: dict) -> int:
    for viejo, nuevo in reemplazos.items():
        test = test.replace(viejo, nuevo)
    return subprocess.run(["sh", "-c", test], capture_output=True).returncode


@pytest.mark.skipif(os.name != "posix" or shutil.which("find") is None, reason="el comando de salud usa find y sh")
def test_el_comando_del_respaldo_distigue_respaldo_fresco_viejo_y_ausente(tmp_path):
    comando = _texto_del_test(COMPOSE["services"]["respaldo"]).removeprefix("CMD-SHELL ")
    carpeta = tmp_path / "anfitrion"
    carpeta.mkdir()
    reemplazos = {"/respaldos": str(tmp_path)}
    assert _correr(comando, reemplazos) == 1, "sin ningún respaldo no puede salir healthy"
    fresco = carpeta / "anfitrion-20261218T000000000000Z.db"
    fresco.write_bytes(b"SQLite format 3\0")
    assert _correr(comando, reemplazos) == 0, "un respaldo de ahora lo deja healthy"
    hace_3_h = time.time() - 3 * 3600
    os.utime(fresco, (hace_3_h, hace_3_h))
    assert _correr(comando, reemplazos) == 1, "el último respaldo tiene 3 h: unhealthy, como debe ser"


def test_el_comando_del_cerebro_distigue_su_proceso_de_otro(tmp_path):
    script = [p for p in COMPOSE["services"]["cerebro"]["healthcheck"]["test"] if "cmdline" in str(p)][0]
    suyo = tmp_path / "cmdline-cerebro"
    suyo.write_bytes(b"python\0/usr/local/bin/vtshow\0cerebro\0--api\0http://nucleo:8770\0")
    ajeno = tmp_path / "cmdline-otro"
    ajeno.write_bytes(b"python\0/usr/local/bin/vtshow\0servir\0--puerto\08770\0")
    for ruta, esperado in ((suyo, 0), (ajeno, 1)):
        codigo = script.replace("/proc/1/cmdline", str(ruta))
        r = subprocess.run(["python3", "-c", codigo], capture_output=True)
        assert r.returncode == esperado, f"cmdline de {ruta.name}: esperaba {esperado}"
