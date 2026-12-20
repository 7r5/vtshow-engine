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
    import re
    respaldo = COMPOSE["services"]["respaldo"]
    texto = _texto_del_test(respaldo)
    assert "/respaldos" in texto and ".db" in texto, "su salud es que haya respaldos"
    comando = [str(p) for p in respaldo["command"]]
    cada_min = int(comando[comando.index("--cada-min") + 1])
    tope = int(re.search(r"-mmin -(\d+)", texto).group(1))
    assert tope >= 2 * cada_min, (
        f"el tope del healthcheck ({tope} min) tiene que ser al menos el doble de --cada-min "
        f"({cada_min}): un ciclo perdido se tolera, dos no; si cambias uno, cambia el otro"
    )


def test_el_respaldo_espera_a_que_el_nucleo_este_healthy():
    depende = COMPOSE["services"]["respaldo"]["depends_on"]
    assert depende["nucleo"]["condition"] == "service_healthy", (
        "si respaldo arranca antes de que el Núcleo cree sus .db, respalda 0 archivos "
        "y duerme su primera hora entera"
    )


def test_el_cerebro_se_vigila_por_el_latido_de_su_bucle_no_por_su_proceso():
    for nombre in ("cerebro", "cerebro-meta"):
        texto = _texto_del_test(COMPOSE["services"][nombre])
        assert "vtshow-cerebro-latido" in texto and "-mmin" in texto, (
            f"{nombre} no escucha en ningún puerto: se vigila la edad del latido que su bucle toca"
        )
        assert "/proc/1/cmdline" not in texto, (
            "mirar el cmdline del PID 1 no puede fallar nunca con el comando en forma exec: "
            "si el proceso muere, el contenedor se detiene, no sale unhealthy"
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


@pytest.mark.skipif(os.name != "posix" or shutil.which("find") is None, reason="el comando de salud usa find y sh")
def test_el_comando_del_cerebro_distigue_latido_fresco_viejo_y_ausente(tmp_path):
    comando = _texto_del_test(COMPOSE["services"]["cerebro"]).removeprefix("CMD-SHELL ")
    reemplazos = {"/tmp": str(tmp_path)}
    assert _correr(comando, reemplazos) == 1, "sin latido no puede salir healthy"
    latido = tmp_path / "vtshow-cerebro-latido"
    latido.touch()
    assert _correr(comando, reemplazos) == 0, "un latido de ahora lo deja healthy"
    hace_10_min = time.time() - 10 * 60
    os.utime(latido, (hace_10_min, hace_10_min))
    assert _correr(comando, reemplazos) == 1, "un latido de hace 10 min es un Cerebro colgado: unhealthy"


def test_el_ciclo_del_cerebro_toca_su_latido(tmp_path):
    """El archivo que el healthcheck mira lo toca el bucle de verdad, al completar el ciclo."""
    from vtshow.cerebro.trabajador import Cerebro

    class Backend:
        def latido(self, estado):
            pass

    c = Cerebro.__new__(Cerebro)
    c.latido = tmp_path / "vtshow-cerebro-latido"
    c.turno = lambda: None
    c.backend = Backend()
    c._ciclo()
    assert c.latido.exists()
