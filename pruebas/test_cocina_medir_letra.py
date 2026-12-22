"""`vtshow cocina medir-letra` (#60): con canciones ya cocinadas, cuenta en cuántas se usaría la letra de internet y
cuántas ajenas dejaría pasar. Solo imprime números: nunca títulos, artistas ni palabras de una letra."""
import json
import random
import re

import pytest

from vtshow.cli import main
from vtshow.cocina import medir_letra as ml
from vtshow.cocina.letra_internet import Encontrada, LetraNoDisponible, parsear_lrc
from vtshow.cocina.pc import ConfigPC

import cocina_datos
import test_cocina_letra_oida as t
from test_cocina_letra_internet import cantada, lrc

CANCIONES = {                      # kid → (título, artista, ráfagas de la voz, desfase del LRC, semilla)
    1001: ("Primera inventada", "Grupo Uno", cantada(), 0.0, 1),
    1002: ("Segunda inventada", "Grupo Dos", cantada(desde=18.0, cada=5.8, largo=3.0, n=28), 1.2, 2),
    1003: ("Tercera inventada", "Grupo Tres", cantada(desde=25.0, cada=4.3, largo=2.6, n=34), -2.0, 3),
}


class LetrasPorTitulo:
    def __init__(self, respuestas):
        self.respuestas = respuestas

    def candidatas(self, titulo, artista, duracion_s):
        r = self.respuestas[titulo]
        if isinstance(r, Exception):
            raise r
        return [] if r is None else r if isinstance(r, list) else [r]


@pytest.fixture()
def pc(tmp_path):
    """Una carpeta `canciones` con la guía y lo que Whisper oyó de cada canción, y las letras verdaderas de internet."""
    carpeta = tmp_path / "canciones"
    carpeta.mkdir()
    letras, palabras_de_letras = {}, set()
    for kid, (titulo, _, raf, desfase, semilla) in CANCIONES.items():
        voc, azar = t.vocabulario(semilla), random.Random(semilla)
        verdad = [(a, b, t.frase(azar, voc)) for a, b in raf]
        cocina_datos.escribir_guia(carpeta / f"cancion-{kid}-guia.wav", duracion_s=180.0, rafagas=raf)
        oido = t.lo_que_oyo_whisper(verdad, semilla + 10, voc, acierto=0.6)
        (carpeta / f"cancion-{kid}-letra.json").write_text(json.dumps(
            {"idioma": "es", "lineas": [{"inicio": o.inicio_s, "fin": o.fin_s, "texto": o.texto} for o in oido]}), encoding="utf-8")
        letras[titulo] = Encontrada(parsear_lrc(lrc([(a - desfase, texto) for a, _, texto in verdad])), 180.0)
        palabras_de_letras |= {w for _, _, texto in verdad for w in texto.split()}
    cfg = ConfigPC(api="http://nas.test", script=tmp_path / "x.py", trabajo=tmp_path / "trabajo", canciones=carpeta,
                   con_nombre=tmp_path / "con-nombre", estado=tmp_path / "estado", guia="{trabajo}/x.wav")
    return cfg, letras, palabras_de_letras


def fugas(texto, palabras_de_letras):
    """Lo que salió y no debía: un título, un artista o una palabra (entera) de las letras; las comunes («que», «con»)
    no cuentan porque están en cualquier texto."""
    sueltas = (set(re.findall(r"\w+", texto.casefold())) & {p.casefold() for p in palabras_de_letras}) - set(t.COMUNES)
    return sorted(sueltas) + [x for c in CANCIONES.values() for x in c[:2] if x in texto]


def lista(*kids):
    return [ml.Cancion(k, CANCIONES[k][0], CANCIONES[k][1]) for k in kids]


def test_cuenta_las_verdaderas_y_ninguna_ajena_pasa_y_no_sale_ningun_texto(pc):
    cfg, letras, palabras_de_letras = pc
    informe = ml.medir(cfg, lista(1001, 1002, 1003), LetrasPorTitulo(letras))
    v, a = informe["verdaderas"], informe["ajenas"]
    assert informe["estados"] == {"medida": 3}
    assert (v["medidas"], v["aceptadas"], v["por_voz"], v["por_texto"]) == (3, 3, 3, 0), informe["canciones"]
    assert v["veredictos_del_texto"] == {"confirma": 3}, "con lo que Whisper oyó, las tres se confirman"
    assert a["pares"] == 6 and a["aceptadas"] == 0, a
    assert 0 <= a["mayor_cobertura"] < 0.10 and a["mayor_coincidencia"] < 0.35, "lo más cerca que estuvo una ajena"
    fila = informe["canciones"][1]
    assert fila["kid"] == 1002 and abs(fila["desfase_s"] - 1.2) <= 0.1 and fila["modo"] == "voz"
    assert (fila["candidatas"], fila["elegida"], fila["aceptada"], fila["lineas"]) == (1, 1, True, 28)
    assert fila["oido_en_la_letra"]["cobertura"] >= 0.3
    assert fila["pedazos"] >= fila["lineas"] and 0 < fila["largo_max"] <= 44 and fila["mas_corto_s"] >= 1.0 and fila["destellos"] == 0, fila
    assert fugas(json.dumps(informe, ensure_ascii=False), palabras_de_letras) == [], "el informe es solo números"
    una = next(w for w in sorted(palabras_de_letras) if w not in t.COMUNES)
    assert fugas(f"Primera inventada {una}", palabras_de_letras) == [una, "Primera inventada"], "la revisión de fugas sí ve una fuga"


def test_cada_cancion_dice_por_que_no_se_pudo_medir_y_las_demas_siguen(pc):
    cfg, letras, _ = pc
    (cfg.canciones / "cancion-1005-guia.wav").write_bytes(random.Random(1).randbytes(5000))
    cocina_datos.escribir_guia(cfg.canciones / "cancion-1006-guia.wav", duracion_s=180.0, rafagas=CANCIONES[1001][2])
    cocina_datos.escribir_guia(cfg.canciones / "cancion-1007-guia.wav", duracion_s=180.0, rafagas=CANCIONES[1001][2])
    cocina_datos.escribir_guia(cfg.canciones / "cancion-1008-guia.wav", duracion_s=180.0, rafagas=CANCIONES[1001][2])
    respuestas = {**letras, "sin guia": None, "ilegible": None, "no hay": None,
                  "red": LetraNoDisponible("LRCLIB respondió 500"), "rara": RuntimeError("boom")}
    cancs = [ml.Cancion(1001, "Primera inventada", "Grupo Uno"), ml.Cancion(1004, "sin guia", "x"),
             ml.Cancion(1005, "ilegible", "x"), ml.Cancion(1006, "no hay", "x"), ml.Cancion(1007, "red", "x"),
             ml.Cancion(1008, "rara", "x")]
    informe = ml.medir(cfg, cancs, LetrasPorTitulo(respuestas))
    assert [(f["kid"], f["estado"]) for f in informe["canciones"]] == [
        (1001, "medida"), (1004, "sin_guia"), (1005, "guia_ilegible"), (1006, "sin_letra_en_internet"),
        (1007, "internet_no_respondio"), (1008, "internet_fallo")]
    assert informe["verdaderas"]["medidas"] == 1 and informe["ajenas"]["pares"] == 0


def test_la_misma_cancion_cocinada_dos_veces_no_cuenta_como_ajena(pc):
    cfg, letras, _ = pc
    for archivo in ("guia.wav", "letra.json"):                     # kid 1009 = otra cocinada de la primera
        (cfg.canciones / f"cancion-1009-{archivo}").write_bytes((cfg.canciones / f"cancion-1001-{archivo}").read_bytes())
    cancs = lista(1001, 1002, 1003) + [ml.Cancion(1009, "Primera inventada", "Grupo Uno")]
    informe = ml.medir(cfg, cancs, LetrasPorTitulo(letras))
    assert informe["ajenas"]["pares"] == 4 * 3 - 2, "los pares 1001↔1009 (los dos sentidos) no son ajenos"
    assert informe["ajenas"]["aceptadas"] == 0 and informe["verdaderas"]["aceptadas"] == 4


def test_sin_lo_que_whisper_oyo_vale_solo_la_voz(pc):
    cfg, letras, _ = pc
    (cfg.canciones / "cancion-1001-letra.json").unlink()
    informe = ml.medir(cfg, lista(1001, 1002), LetrasPorTitulo(letras))
    fila = informe["canciones"][0]
    assert fila["oidas"] == 0 and "texto" not in fila and fila["aceptada"] and fila["modo"] == "voz"
    assert informe["verdaderas"]["veredictos_del_texto"] == {"confirma": 1}


def test_prueba_las_candidatas_en_orden_como_al_cocinar(pc):
    cfg, letras, _ = pc
    varias = {**letras, "Primera inventada": [letras["Segunda inventada"], letras["Primera inventada"]],
              "Segunda inventada": [letras["Tercera inventada"]]}
    una, otra = ml.medir(cfg, lista(1001, 1002), LetrasPorTitulo(varias))["canciones"]
    assert (una["candidatas"], una["elegida"], una["aceptada"]) == (2, 2, True)
    assert (otra["candidatas"], otra["elegida"], otra["aceptada"], otra["lineas"]) == (1, 0, False, 0)


def test_la_lista_se_lee_con_tabuladores_y_se_queja_con_la_linea_que_falla(tmp_path):
    ok = tmp_path / "ok.tsv"
    ok.write_text("\ufeff# kid\ttitulo\tartista\n1001\tUna, con coma\tAlguien\n\n1002\tOtra\tOtro grupo\n", encoding="utf-8")
    assert ml.leer_lista(ok) == [ml.Cancion(1001, "Una, con coma", "Alguien"), ml.Cancion(1002, "Otra", "Otro grupo")]
    for contenido, queja in [("1001\tsolo titulo\n", "línea 1"), ("x\ta\tb\n", "línea 1"), ("1001\ta\tb\n1001\tc\td\n", "repetido"),
                             ("1001\t\tb\n", "línea 1"), ("1001 a b\n", "línea 1")]:
        mala = tmp_path / "mala.tsv"
        mala.write_text(contenido, encoding="utf-8")
        with pytest.raises(ValueError, match=queja):
            ml.leer_lista(mala)


def test_dice_que_canciones_hay_con_guia_y_transcripcion(pc):
    cfg, _, _ = pc
    (cfg.canciones / "cancion-1010-guia.wav").write_bytes(b"x")                         # sin transcripción
    (cfg.canciones / "cancion-1011-letra.json").write_text("{}", encoding="utf-8")      # sin guía
    (cfg.canciones / "cancion-abc-guia.wav").write_bytes(b"x")
    assert ml.disponibles(cfg) == [1001, 1002, 1003]


def test_el_comando_imprime_solo_numeros_y_guarda_el_informe(pc, tmp_path, monkeypatch, capsys):
    cfg, letras, palabras_de_letras = pc
    ruta = tmp_path / "cocina-pc.yaml"
    ruta.write_text(f"api: http://nas:8770\nscript: {tmp_path}/x.py\ntrabajo: {tmp_path}/t\ncanciones: {cfg.canciones}\n"
                    f"con_nombre: {tmp_path}/n\nestado: {tmp_path}/e\nguia: '{{trabajo}}/x.wav'\n", encoding="utf-8")
    assert main(["cocina", "medir-letra", "--config", str(ruta)]) == 0
    assert json.loads(capsys.readouterr().out) == {"kid_con_guia_y_transcripcion": [1001, 1002, 1003]}
    entrada = tmp_path / "canciones.tsv"
    entrada.write_text("".join(f"{k}\t{c[0]}\t{c[1]}\n" for k, c in CANCIONES.items()), encoding="utf-8")
    monkeypatch.setattr("vtshow.cli._letras", lambda cfg_, siempre=False: LetrasPorTitulo(letras))
    salida = tmp_path / "informe.json"
    assert main(["cocina", "medir-letra", "--config", str(ruta), "--lista", str(entrada), "--salida", str(salida)]) == 0
    impreso = capsys.readouterr().out
    assert json.loads(impreso) == json.loads(salida.read_text(encoding="utf-8"))
    assert json.loads(impreso)["verdaderas"]["aceptadas"] == 3
    assert fugas(impreso, palabras_de_letras) == [] and fugas(salida.read_text(encoding="utf-8"), palabras_de_letras) == []
    entrada.write_text("esto no es una lista\n", encoding="utf-8")
    assert main(["cocina", "medir-letra", "--config", str(ruta), "--lista", str(entrada)]) == 2
    assert "la lista no sirve" in capsys.readouterr().out
