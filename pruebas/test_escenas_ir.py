"""`vtshow escenas ir`: pide una escena al servidor y solo da la orden por cumplida cuando la PÁGINA la reporta.
(Se usa para revisar las escenas dentro del pod y para medir con el avatar en pantalla.)"""
import threading
import time

import httpx
import pytest

from avatar_mundo import puerto_libre, servidor_vivo
from escenas_mundo import mundo_escenas
from vtshow.cli import main
from vtshow.escenas.servidor import desde_paquete


@pytest.fixture(scope="module")
def mundo(tmp_path_factory):
    return mundo_escenas(tmp_path_factory.mktemp("escenas-ir"), webm=b"un video de mentiras")


@pytest.fixture
def servidor(mundo):
    with servidor_vivo(desde_paquete(mundo.paquete, mundo.datos)) as url:
        yield url


class PaginaFalsa:
    """Una página que obedece: cada 100 ms reporta la última escena pedida (lo que hace la de verdad, más lenta)."""

    def __init__(self, url, *, sorda=False):
        self.url, self.sorda = url, sorda
        self._fin = threading.Event()
        self._hilo = threading.Thread(target=self._bucle, daemon=True)

    def _bucle(self):
        while not self._fin.is_set():
            if not self.sorda:
                pedida = httpx.get(f"{self.url}/escenario.json").json()["escena_pedida"]
                httpx.post(f"{self.url}/v1/estado", json={"escena": pedida, "listo": True})
            time.sleep(0.1)

    def __enter__(self):
        self._hilo.start()
        return self

    def __exit__(self, *_):
        self._fin.set()
        self._hilo.join(5)


def test_con_la_pagina_abierta_confirma_que_la_muestra(servidor, capsys):
    with PaginaFalsa(servidor):
        assert main(["escenas", "ir", "EN VIVO", "--url", servidor, "--espera", "5"]) == 0
    assert "✓ la página muestra «EN VIVO»" in capsys.readouterr().out
    assert httpx.get(f"{servidor}/escenario.json").json()["escena_pedida"] == "EN VIVO"      # y al recargar vuelve ahí


def test_sin_pagina_la_orden_llega_pero_no_se_da_por_cumplida(servidor, capsys):
    assert main(["escenas", "ir", "CANTO", "--url", servidor, "--espera", "1"]) == 1
    salida = capsys.readouterr().out
    assert "la orden llegó" in salida and "no reporta" in salida


def test_una_pagina_que_no_obedece_no_cuenta(servidor, capsys):
    """La página reporta, pero sigue en otra escena: no basta con que reporte, tiene que ser la pedida."""
    httpx.post(f"{servidor}/v1/estado", json={"escena": "YA COMENZAMOS", "listo": True})
    stop = threading.Event()

    def sorda():
        while not stop.is_set():
            httpx.post(f"{servidor}/v1/estado", json={"escena": "YA COMENZAMOS", "listo": True})
            time.sleep(0.1)
    hilo = threading.Thread(target=sorda, daemon=True)
    hilo.start()
    try:
        assert main(["escenas", "ir", "EN VIVO", "--url", servidor, "--espera", "1"]) == 1
    finally:
        stop.set()
        hilo.join(5)
    assert "muestra «YA COMENZAMOS»" in capsys.readouterr().out


def test_una_escena_que_no_existe_se_rechaza_y_dice_cual(servidor, capsys):
    assert main(["escenas", "ir", "NO EXISTE", "--url", servidor, "--espera", "1"]) == 1
    salida = capsys.readouterr().out
    assert "no aceptó la escena «NO EXISTE»" in salida and "escena_desconocida" in salida


def test_sin_servidor_sale_con_2(capsys):
    assert main(["escenas", "ir", "EN VIVO", "--url", f"http://127.0.0.1:{puerto_libre()}", "--espera", "1"]) == 2
    assert "no llegó la orden" in capsys.readouterr().out


def test_un_reporte_viejo_no_cuenta_aunque_diga_la_escena_pedida(servidor, capsys):
    """La página reportó «EN VIVO» y se cerró: tres segundos después ya no hay nadie que la muestre."""
    httpx.post(f"{servidor}/v1/estado", json={"escena": "EN VIVO", "listo": True})
    time.sleep(3.2)
    assert main(["escenas", "ir", "EN VIVO", "--url", servidor, "--espera", "1"]) == 1
    assert "no reporta" in capsys.readouterr().out
