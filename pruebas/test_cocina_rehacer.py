"""`vtshow cocina rehacer-letra` (#60): solo la letra de lo ya cocinado, sin tocar el audio. Letras inventadas."""
import json
import wave

import pytest
from fastapi.testclient import TestClient

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.cli import main
from vtshow.cocina.cliente import ClienteHttp
from vtshow.cocina.letra_internet import Encontrada, LetraNoDisponible, parsear_lrc
from vtshow.cocina.rehacer import rehacer
from vtshow.errores import InvarianteRota, Rechazado, SinPermiso

from cocina_comun import adaptador, pedir
from conftest import en_vivo
from test_cocina_adaptador import cancion, cliente, raiz  # noqa: F401  (fixtures)
from test_cocina_alineacion import perfecto
from test_cocina_letra_internet import LetrasFalsas, lineas_de, lrc
from test_cocina_letra_oida import cancion_con_voz, lo_oido_en_archivo, lo_que_oyo_whisper


@pytest.fixture
def lista(nucleo, p, raiz, cliente, monkeypatch, tmp_path):
    """Una canción ya cocinada SIN letra de internet (quedó la de la cocina) y con su voz original en la PC."""
    letra, _, verdad, voc = cancion_con_voz(desfase=1.7)
    lo_oido_en_archivo(tmp_path, monkeypatch, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6))
    monkeypatch.setenv("COCINA_FALSA", "guia-cantada")
    cid = pedir(p, titulo="Amor eterno", artista="Alguien")
    a = adaptador(raiz, cliente)
    a.servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista"
    kid = 1001
    voz = a.cfg.ruta_voz_original(kid)
    voz.parent.mkdir(parents=True, exist_ok=True)
    voz.write_bytes(b"RIFF")
    return {"cid": cid, "kid": kid, "cfg": a.cfg, "letra": letra, "verdad": verdad, "antes": lineas_de(p, cid)}


def forzar(verdad):
    return lambda voz, textos: perfecto(verdad, 0.2)(textos)


def test_rehace_solo_la_letra_y_el_audio_no_cambia(nucleo, p, cliente, lista):
    antes = dict(cancion(p, lista["cid"]))
    r = rehacer(lista["cfg"], cliente, LetrasFalsas(lista["letra"]), forzar(lista["verdad"]))
    assert r["estados"] == {"rehecha": 1} and r["canciones"][0]["modo"] == "forzada", r
    ls = lineas_de(p, lista["cid"])
    assert ls != lista["antes"] and abs(ls[0]["inicio_ms"] - (lista["verdad"][0][0] + 0.2) * 1000) <= 5
    assert all(len(x["texto"]) <= 44 for x in ls) and dict(cancion(p, lista["cid"])) == antes
    assert "hannehan" not in json.dumps(r) and lista["verdad"][0][2] not in json.dumps(r), "el informe no trae letra"


def test_el_ensayo_dice_y_no_cambia_nada(p, cliente, lista):
    r = rehacer(lista["cfg"], cliente, LetrasFalsas(lista["letra"]), forzar(lista["verdad"]), ensayo=True)
    assert r["ensayo"] and r["estados"] == {"rehecha": 1} and lineas_de(p, lista["cid"]) == lista["antes"]


@pytest.mark.parametrize("caso, estado", [("sin_voz", "sin_voz_original"), ("voz_de_otra", "sin_voz_original"),
                                          ("otra_mezcla", "sin_sus_archivos"),
                                          ("sin_oido", "sin_sus_archivos"), ("sin_red", "internet_no_respondio"),
                                          ("rara", "fallo")])
def test_lo_que_no_se_puede_rehacer_se_queda_como_estaba(p, cliente, lista, caso, estado):
    cfg, kid = lista["cfg"], lista["kid"]
    letras = LetrasFalsas(lista["letra"])
    if caso == "sin_voz":
        cfg.ruta_voz_original(kid).unlink()
    elif caso == "voz_de_otra":                                  # la carpeta de trabajo se reusó con otra canción
        with wave.open(str(cfg.ruta_voz_original(kid)), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000), w.writeframes(bytes(2 * 8000 * 3))
    elif caso == "otra_mezcla":
        (cfg.canciones / f"cancion-{kid}-completa.mp3").write_bytes(b"otra cancion con el mismo numero")
    elif caso == "sin_oido":
        (cfg.canciones / f"cancion-{kid}-letra.json").unlink()
    elif caso == "sin_red":
        letras = LetrasFalsas(error=LetraNoDisponible("LRCLIB respondió 500"))
    else:
        letras = LetrasFalsas(error=RuntimeError("boom"))
    r = rehacer(cfg, cliente, letras, forzar(lista["verdad"]))
    assert r["estados"] == {estado: 1} and lineas_de(p, lista["cid"]) == lista["antes"], r


def test_si_ninguna_letra_se_puede_comprobar_queda_sin_letra(p, cliente, lista):
    ajena = Encontrada(parsear_lrc(lrc([(100 + 1.1 * k, f"kumo {k}") for k in range(30)])), 180.0)
    r = rehacer(lista["cfg"], cliente, LetrasFalsas(ajena), forzar(lista["verdad"]))
    assert r["estados"] == {"sin_letra": 1} and lineas_de(p, lista["cid"]) == []


def test_se_puede_pedir_una_sola(p, cliente, lista):
    r = rehacer(lista["cfg"], cliente, LetrasFalsas(lista["letra"]), solo={lista["cid"] + 100})
    assert r["canciones"] == [] and lineas_de(p, lista["cid"]) == lista["antes"]


def test_lo_que_ya_esta_en_la_fila_canta_con_la_letra_nueva(nucleo, p, reloj, cliente, lista):
    en_vivo(p, reloj)
    c = cancion(p, lista["cid"])
    tid = p.encolar_receta("cancion", tipo="cancion", prioridad=3, clave="c1", cancion_id=lista["cid"],
                           variables={"titulo": c["titulo"], "artista": "", "nombre": "alguien", "archivo": c["archivo_ref"],
                                      "duracion_ms": c["duracion_ms"]})
    r = nucleo.cocina_letra("pixela", lista["cid"], [{"inicio_ms": 1000, "fin_ms": 2000, "texto": "kumo"}])
    paso = p.db.uno("SELECT parametros FROM pasos WHERE tarea_id = ? AND tipo = 'cantar'", (tid,))
    assert r["replaneadas"] == 1 and [x["texto"] for x in json.loads(paso["parametros"])["plan"]["letra"]] == ["kumo"]


@pytest.mark.parametrize("lineas", [[{"inicio_ms": 5000, "fin_ms": 6000, "texto": "b"}, {"inicio_ms": 1000, "fin_ms": 2000, "texto": "a"}],
                                    [{"inicio_ms": 1000, "fin_ms": 999_999, "texto": "a"}],
                                    [{"inicio_ms": 1000, "fin_ms": 1000, "texto": "a"}],
                                    [{"inicio_ms": 1000, "fin_ms": 2000, "texto": "  "}]])
def test_una_letra_mala_se_rechaza_y_la_anterior_sigue(nucleo, p, lista, lineas):
    with pytest.raises(Rechazado):
        nucleo.cocina_letra("pixela", lista["cid"], lineas)
    assert lineas_de(p, lista["cid"]) == lista["antes"]


def test_solo_una_cancion_lista_cambia_de_letra(nucleo, p, lista):
    otra = pedir(p, titulo="Sin cocinar")
    for cid in (otra, 999):
        with pytest.raises(InvarianteRota):
            nucleo.cocina_letra("pixela", cid, [{"inicio_ms": 1000, "fin_ms": 2000, "texto": "kumo"}])


def test_por_http_solo_con_el_token_de_la_cocina_y_de_ese_personaje(nucleo, p, lista):
    tokens = Tokens()
    app = crear_app(nucleo, tokens, programar_cada_s=None)

    def como(cliente, personajes):
        return ClienteHttp("http://x", tokens.nuevo(cliente, personajes), cliente=TestClient(app))
    buena = como("cocina", ["pixela"])
    assert [(c["personaje"], c["cancion_id"], c["titulo"]) for c in buena.canciones()] == [("pixela", lista["cid"], "Amor eterno")]
    assert buena.letra("pixela", lista["cid"], [{"inicio_ms": 1000, "fin_ms": 2000, "texto": "kumo"}])["lineas"] == 1
    assert [x["texto"] for x in lineas_de(p, lista["cid"])] == ["kumo"]
    with pytest.raises(SinPermiso):
        como("muse", ["pixela"]).canciones()
    ajena = como("cocina", ["otra"])
    assert ajena.canciones() == []
    with pytest.raises(SinPermiso):
        ajena.letra("pixela", lista["cid"], [])


def test_el_comando_sin_token_o_con_la_letra_apagada_no_hace_nada(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("VTSHOW_TOKEN_COCINA", raising=False)
    ruta = tmp_path / "cocina-pc.yaml"
    base = (f"api: http://nas:8770\nscript: {tmp_path}/x.py\ntrabajo: {tmp_path}/t\ncanciones: {tmp_path}/c\n"
            f"con_nombre: {tmp_path}/n\nestado: {tmp_path}/e\nguia: '{{trabajo}}/x.wav'\n")
    ruta.write_text(base, encoding="utf-8")
    assert main(["cocina", "rehacer-letra", "--config", str(ruta)]) == 2 and "token" in capsys.readouterr().out
    monkeypatch.setenv("VTSHOW_TOKEN_COCINA", "x" * 40)
    ruta.write_text(base + "letra_por_internet: false\n", encoding="utf-8")
    assert main(["cocina", "rehacer-letra", "--config", str(ruta)]) == 2 and "apagada" in capsys.readouterr().out
