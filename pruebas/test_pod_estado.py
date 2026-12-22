"""El estado vivo de la medición (#160): el `estado.json` que el propio runner escribe y su lector.

Antes de esto, una medición en curso era una caja negra: no había forma programática de saber
si ya había empezado, en qué minuto iba o si se había quedado congelada.
"""
import json
from pathlib import Path

import pytest

from pod_comun import FuentesFalsas, correr_simulacion
from vtshow import cli
from vtshow.pod import estado, informe, medir
from vtshow.pod.config import Config
from vtshow.reloj import HORA, MINUTO, RelojFalso, RelojReal


def leer_estado(carpeta) -> dict:
    return json.loads((Path(carpeta) / "estado.json").read_text())


# ── el archivo nace antes de que arranque el reloj ──────────────────

def test_preparar_crea_el_archivo_en_preparando_y_sin_inicio(tmp_path):
    e = estado.Estado(tmp_path, duracion_ms=45 * MINUTO, muestra_ms=10_000, calentamiento_ms=0)
    e.preparar(1_000_000)
    d = leer_estado(tmp_path)
    assert d["fase"] == "preparando" and d["inicio_epoch_ms"] is None and d["fin_estimado_epoch_ms"] is None
    assert d["duracion_s"] == 2700 and d["muestra_s"] == 10 and d["log"] == "medir.log"
    assert d["ultimo_dato"] is None and d["veredicto"] is None
    assert not list(tmp_path.glob("*.tmp"))          # se escribe a un temporal y se reemplaza: no queda ninguno


def test_el_estado_ya_existe_cuando_el_runner_toma_la_primera_muestra(tmp_path):
    reloj = RelojFalso()
    vistos = {}

    class Espia(FuentesFalsas):
        def escena(self):
            if "primera" not in vistos:
                vistos["primera"] = leer_estado(tmp_path)     # lo que el lector vería en ese instante
            return super().escena()

    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=5 * MINUTO), Espia(reloj), reloj, Config())
    primera = vistos["primera"]
    assert primera["fase"] == "midiendo" and primera["inicio_epoch_ms"] is not None
    assert primera["ultimo_dato"] is None                     # la primera muestra aún no se volcaba al estado


# ── las fases y el último dato a lo largo de la medición ────────────

def test_las_fases_pasan_por_calentando_midiendo_y_terminado(tmp_path):
    reloj = RelojFalso()
    fases = {}

    class Espia(FuentesFalsas):
        def escena(self):
            fases.setdefault(leer_estado(tmp_path)["fase"], self._t())
            return super().escena()

    t0 = reloj.ahora()
    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=60 * MINUTO, calentamiento_ms=30 * MINUTO),
                 Espia(reloj), reloj, Config())
    assert fases["calentando"] < 60 and fases["midiendo"] >= 1800
    d = leer_estado(tmp_path)
    assert d["fase"] == "terminado" and d["transcurrido_s"] == 3600
    assert d["inicio_epoch_ms"] == t0 and d["fin_estimado_epoch_ms"] == t0 + 3600 * 1000


def test_el_ultimo_dato_es_el_de_la_ultima_muestra(tmp_path):
    correr_simulacion(tmp_path, horas=0.25)
    muestras = [json.loads(l) for l in (tmp_path / "muestras.jsonl").read_text().splitlines() if l]
    d = leer_estado(tmp_path)
    assert d["ultimo_dato"]["muestras"] == len(muestras)
    assert d["ultimo_dato"]["pagina_edad_ms"] == 120 and d["ultimo_dato"]["pod_estado"] == "transmitiendo"
    assert d["ultimo_dato"]["pagina_viva"] is True
    assert d["ultimo_dato"]["epoch_ms"] == muestras[-1]["epoch_ms"]


def test_si_el_runner_falla_el_estado_queda_en_error(tmp_path):
    reloj = RelojFalso()

    class Revienta(FuentesFalsas):
        def sonda(self):
            raise RuntimeError("se cayó ffprobe")

    with pytest.raises(RuntimeError):
        medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=HORA), Revienta(reloj), reloj, Config())
    d = leer_estado(tmp_path)
    assert d["fase"] == "error" and "se cayó ffprobe" in d["error"]


# ── el resumen del lector: minuto, fin estimado y congelado ─────────

def _datos(**kw) -> dict:
    base = {"fase": "midiendo", "inicio_epoch_ms": 1_000_000, "duracion_s": 2700, "muestra_s": 10,
            "transcurrido_s": 0, "fin_estimado_epoch_ms": 1_000_000 + 2700_000,
            "actualizado_epoch_ms": 1_000_000, "ultimo_dato": None, "veredicto": None, "error": None}
    return {**base, **kw}


def test_el_resumen_dice_el_minuto_transcurrido_y_el_fin_estimado():
    ahora = 1_000_000 + 37 * 60_000 + 5_000
    r = estado.resumen(_datos(actualizado_epoch_ms=ahora - 5_000), ahora)
    assert r["minuto"] == 37 and r["transcurrido_s"] == 37 * 60 + 5
    assert r["fin_estimado_epoch_ms"] == 1_000_000 + 2700_000 and not r["congelado"]


def test_el_minuto_no_pasa_del_fin_estimado_aunque_el_runner_se_demore():
    ahora = 1_000_000 + 3 * 3_600_000
    r = estado.resumen(_datos(actualizado_epoch_ms=ahora - 5_000), ahora)
    assert r["transcurrido_s"] == 2700 and r["minuto"] == 45


def test_una_tarea_larga_no_hace_pasar_al_runner_por_congelado(tmp_path):
    """El runner hace una tarea a la vez. La captura, la sonda y el desfase tardan segundos y cada 30 min
    coinciden: si en ese rato no se toca el estado, el lector daría por congelada una medición sana."""
    reloj = RelojFalso()
    edades = []

    class Lentas(FuentesFalsas):
        def _tarda(self, s):
            reloj.dormir(s * 1000)
            edades.append(reloj.ahora() - leer_estado(tmp_path)["actualizado_epoch_ms"])    # lo que vería el lector

        def captura(self, destino):
            ok = super().captura(destino)
            self._tarda(2)
            return ok

        def sonda(self):
            r = super().sonda()
            self._tarda(14)
            return r

        def desfase(self, final=False):
            r = super().desfase(final=final)
            self._tarda(16)
            return r

    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=HORA), Lentas(reloj), reloj, Config())
    limite = estado.CICLOS_PARA_CONGELADO * 10_000
    assert edades and max(edades) <= limite, f"el estado llegó a tener {max(edades) / 1000:.0f} s sin actualizarse"


def test_congelado_es_no_actualizar_por_mas_de_tres_ciclos_de_muestra():
    ahora = 1_000_000 + 600_000
    assert estado.resumen(_datos(actualizado_epoch_ms=ahora - 31_000), ahora)["congelado"]        # 31 s > 3 × 10 s
    assert not estado.resumen(_datos(actualizado_epoch_ms=ahora - 30_000), ahora)["congelado"]    # justo en el límite: aún vivo
    assert not estado.resumen(_datos(fase="terminado", actualizado_epoch_ms=0), ahora)["congelado"]   # terminado no se congela
    assert not estado.resumen(_datos(fase="error", actualizado_epoch_ms=0), ahora)["congelado"]       # ni el error: ya acabó


# ── el veredicto se sella en el mismo archivo ───────────────────────

def test_el_informe_sella_el_veredicto_en_el_estado(tmp_path):
    correr_simulacion(tmp_path, horas=2)
    assert leer_estado(tmp_path)["fase"] == "terminado" and leer_estado(tmp_path)["veredicto"] is None
    _, v = informe.generar(tmp_path)
    d = leer_estado(tmp_path)
    assert d["veredicto"]["resultado"] == v.resultado


def test_el_informe_no_sella_sobre_una_medicion_en_curso(tmp_path):
    e = estado.Estado(tmp_path, duracion_ms=HORA, muestra_ms=10_000)
    e.preparar(1_000_000)
    e.arrancar(1_000_000)
    assert not estado.anotar_veredicto(tmp_path, {"resultado": "aprobado"}, 2_000_000)
    assert leer_estado(tmp_path)["veredicto"] is None


# ── el subcomando `vtshow pod estado` ───────────────────────────────

def test_el_comando_estado_responde_sobre_una_medicion_terminada(tmp_path, capsys):
    correr_simulacion(tmp_path, horas=0.25)
    assert cli.main(["pod", "estado", str(tmp_path)]) == 0
    salida = capsys.readouterr().out
    assert "fase: terminado" in salida and "minuto 15 de 15" in salida


def test_el_comando_estado_sin_archivo_avisa_y_no_inventa(tmp_path, capsys):
    assert cli.main(["pod", "estado", str(tmp_path)]) == 2
    assert "sin estado" in capsys.readouterr().out


def test_el_comando_estado_ve_vivo_al_runner_que_actualiza(tmp_path, capsys):
    ahora = RelojReal().ahora()
    e = estado.Estado(tmp_path, duracion_ms=45 * MINUTO, muestra_ms=10_000)
    e.preparar(ahora)
    e.arrancar(ahora - 60_000)
    e.muestra(ahora, muestras=6, escena={"edad_ms": 100, "pagina_viva": True}, pod={"estado": "transmitiendo"})
    assert cli.main(["pod", "estado", str(tmp_path)]) == 0
    salida = capsys.readouterr().out
    assert "vivo" in salida and "6 muestras" in salida and "minuto 1 de 45" in salida


def test_el_comando_estado_detecta_el_congelado(tmp_path, capsys):
    ahora = RelojReal().ahora()
    e = estado.Estado(tmp_path, duracion_ms=45 * MINUTO, muestra_ms=10_000)
    e.preparar(ahora - 600_000)
    e.arrancar(ahora - 600_000)               # arrancó hace 10 min y no ha vuelto a actualizar
    assert cli.main(["pod", "estado", str(tmp_path)]) == 1
    assert "CONGELADO" in capsys.readouterr().out
