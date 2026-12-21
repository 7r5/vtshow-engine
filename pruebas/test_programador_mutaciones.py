"""Cada regla de `reprogramar_inicio` (#27) se rompe a propósito para ver que su prueba lo nota.

Una prueba que nunca ha fallado no demuestra nada. Aquí cada regla se rompe
con un parche (la «mutación») y se vuelve a correr la verificación que la
cuida: con la regla rota tiene que fallar, y sin parche tiene que pasar.
Cada verificación arma su propio Núcleo, para que la corrida con la regla
rota no herede la sesión de la corrida buena.
"""
from datetime import datetime

import pytest

from vtshow.nucleo.programador import Programador
from vtshow.reloj import HORA, MINUTO, RelojFalso

from conftest import Mundo, nuevo_nucleo

pytestmark = pytest.mark.mutacion


def detecta(parche, verificacion, *args):
    """La verificación pasa sola, y con la regla rota (el parche) falla."""
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((Exception, pytest.fail.Exception)):
            verificacion(*args)


class Escenario27:
    """Un turno en 30 min, reprogramado +25 min con el modo dado, sobre un Núcleo propio."""

    def __init__(self, tmp_path, personajes_dir, modo):
        self.reloj = RelojFalso()
        self.nucleo = nuevo_nucleo(tmp_path / "datos", personajes_dir, self.reloj)
        self.nucleo.alta_personaje("pixela")
        self.p = self.nucleo.personaje("pixela")
        self.mundo = Mundo(self.p, self.reloj)
        self.nucleo.anfitrion.autorizar("pixela", desde=self.reloj.ahora() - HORA,
                                        hasta=self.reloj.ahora() + 6 * HORA)
        self.inicio = self.reloj.ahora() + 30 * MINUTO
        self.nucleo.anfitrion.programar_turno("pixela", self.inicio, self.inicio + HORA)
        self.nuevo = self.inicio + 25 * MINUTO
        hora = datetime.fromtimestamp(self.nuevo / 1000, self.p.paquete.tz).isoformat()
        r = self.nucleo.comandos["pixela"].recibir(clave=f"mut-{modo}", comando="reprogramar_inicio",
                                                   args={"hora": hora, "modo": modo})
        assert r["estado"] == "hecho", r

    def tick(self):
        self.p.fila.tomar("pod")          # el latido del Conductor que pide el preflight
        # El pod sano que pide el preflight del pod (#28, choque con #104 anotado por
        # Claudio): sin su reporte la sesión se queda en preflight y aborta al inicio.
        self.p.salud.reportar_pod({"pagina_ms": 120, "escena": "YA COMENZAMOS", "audio_db": -18.0,
                                   "mediamtx": True, "ffmpeg": True})
        self.nucleo.programador.tick()

    def avanzar_a(self, momento):
        self.reloj.avanzar(momento - self.reloj.ahora())


def _verificar_espera(tmp_path, personajes_dir):
    e = Escenario27(tmp_path / "espera", personajes_dir, "al_aire_en_espera")
    e.avanzar_a(e.inicio)
    e.tick()
    s = e.p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] == e.inicio
    assert e.p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?",
                      (f"apertura-{s['id']}",)) is None, "la apertura salió antes de la hora nueva"
    e.mundo.vaciar()
    assert e.mundo.escena.actual() == e.p.paquete.escenas["ESPERA"]
    e.avanzar_a(e.nuevo)
    e.tick()
    assert e.p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?",
                      (f"apertura-{s['id']}",)) is not None, "la apertura no llegó a la hora nueva"


def test_mutacion_salir_al_aire_directo_en_vez_de_en_espera(tmp_path, personajes_dir):
    """Mutación: a la hora de siempre se abre de verdad (apertura y EN VIVO)
    en vez de salir en la escena de espera → la apertura aparece antes de tiempo."""
    detecta(lambda mp: mp.setattr(Programador, "_al_aire_en_espera", Programador._al_aire),
            _verificar_espera, tmp_path, personajes_dir)


def test_mutacion_la_apertura_nunca_llega_a_la_hora_nueva(tmp_path, personajes_dir):
    """Mutación: `_abrir_de_verdad` no hace nada → a la hora nueva el show se
    queda para siempre en la escena de espera."""
    detecta(lambda mp: mp.setattr(Programador, "_abrir_de_verdad", lambda self, p_, s: None),
            _verificar_espera, tmp_path, personajes_dir)


def _verificar_abrir_tarde(tmp_path, personajes_dir):
    e = Escenario27(tmp_path / "tarde", personajes_dir, "abrir_tarde")
    e.avanzar_a(e.inicio + MINUTO)
    e.tick()
    s = e.p.fila.sesion_activa()
    assert s is None or s["estado"] == "espera", "con «abrir_tarde» nada sale al aire a la hora de siempre"
    assert e.p.db.valor("SELECT COUNT(*) FROM tareas WHERE clave_idempotencia LIKE 'espera-%'") == 0
    e.avanzar_a(e.nuevo)
    e.tick()
    assert e.p.fila.sesion_activa()["estado"] == "en_vivo"


def test_mutacion_abrir_tarde_que_guarda_aire_desde(tmp_path, personajes_dir):
    """Mutación: `reprogramar` guarda el modo «al_aire_en_espera» con su
    `aire_desde` también cuando el manager pidió «abrir_tarde» → algo sale al
    aire a la hora de siempre."""
    original = Programador.reprogramar

    def roto(self, slug, nuevo_inicio, *, modo, fin):
        r = original(self, slug, nuevo_inicio, modo=modo, fin=fin)
        turno = self.anfitrion.turno(r["turno_id"])
        self.anfitrion.mover_turno(turno["id"], turno["inicio"], turno["fin"],
                                   modo_inicio="al_aire_en_espera",
                                   aire_desde=turno["inicio"] - 25 * MINUTO)
        return r

    detecta(lambda mp: mp.setattr(Programador, "reprogramar", roto),
            _verificar_abrir_tarde, tmp_path, personajes_dir)
