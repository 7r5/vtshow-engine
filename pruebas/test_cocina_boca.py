"""La boca sobre el reloj de la mezcla: la envolvente se mide UNA vez al cocinar, así que no hay segunda
reproducción de la guía que arranque con otra latencia (el «−0.63 s» que se arreglaba a oído)."""
import json
import wave

import pytest

from vtshow.cocina import envolvente
from vtshow.cocina.envolvente import EnvolventeIlegible, desde_wav
from vtshow.nucleo import boca, canto
from vtshow.reloj import SEGUNDO

from cocina_comun import adaptador, pedir
from cocina_datos import DURACION_S, RAFAGAS_S, escribir_guia
from test_cocina_adaptador import alarmas, cancion, cliente, raiz  # noqa: F401  (fixtures)

DUR_MS = round(DURACION_S * 1000)


def niveles_de(ruta, dur_ms=DUR_MS) -> bytes:
    return boca.decodificar(desde_wav(ruta, dur_ms))


def primero_y_ultimo(niveles: bytes, desde_s: float, hasta_s: float) -> tuple[int, int]:
    """El primer y el último paso con boca abierta dentro de [desde, hasta] (en ms)."""
    ids = [i for i in range(int(desde_s * 50), int(hasta_s * 50)) if niveles[i] > 0]
    return ids[0] * boca.PASO_MS, (ids[-1] + 1) * boca.PASO_MS


# ── la medición ──────────────────────────────────────────────────────

def test_la_boca_abre_y_cierra_cuando_canta_la_voz_con_un_paso_de_precision(tmp_path):
    ruta = tmp_path / "guia.wav"
    escribir_guia(ruta)
    niveles = niveles_de(ruta)
    assert len(niveles) == round(DURACION_S * 1000 / boca.PASO_MS)
    for desde, hasta in RAFAGAS_S:
        inicio, fin = primero_y_ultimo(niveles, desde - 1, hasta + 1)
        assert abs(inicio - desde * 1000) <= boca.PASO_MS and abs(fin - hasta * 1000) <= boca.PASO_MS, (desde, hasta, inicio, fin)
        mitad = int((desde + hasta) / 2 * 50)
        assert niveles[mitad] >= 200, "con la voz fuerte la boca abre casi del todo"
    # y fuera de las ráfagas, cerrada
    abiertos = {i * boca.PASO_MS for i, n in enumerate(niveles) if n}
    dentro = {t for t in abiertos if any(d * 1000 - boca.PASO_MS <= t <= h * 1000 + boca.PASO_MS for d, h in RAFAGAS_S)}
    assert abiertos == dentro


def test_la_envolvente_sigue_el_reloj_del_archivo_no_uno_aparte(tmp_path):
    """Si la voz va 630 ms después, la boca también: no hay un adelanto fijo que arreglar por fuera."""
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    escribir_guia(a)
    escribir_guia(b, retardo_s=0.63)
    ini_a, _ = primero_y_ultimo(niveles_de(a), 1, 4)
    ini_b, _ = primero_y_ultimo(niveles_de(b), 1, 4)
    assert abs((ini_b - ini_a) - 630) <= boca.PASO_MS


@pytest.mark.parametrize("tasa,canales", [(44_100, 1), (11_025, 1), (16_000, 2), (22_050, 2)])
def test_da_lo_mismo_con_otra_tasa_de_muestreo_u_otros_canales_sin_acumular_deriva(tmp_path, tasa, canales):
    ruta = tmp_path / "guia.wav"
    escribir_guia(ruta, tasa=tasa, canales=canales, duracion_s=70.0, rafagas=[(2.0, 3.5), (60.0, 62.0)])
    niveles = niveles_de(ruta, 70_000)
    for desde, hasta in [(2.0, 3.5), (60.0, 62.0)]:
        inicio, fin = primero_y_ultimo(niveles, desde - 1, hasta + 1)
        assert abs(inicio - desde * 1000) <= boca.PASO_MS and abs(fin - hasta * 1000) <= boca.PASO_MS


def test_el_eco_bajito_no_abre_la_boca_pero_la_voz_si(tmp_path):
    ruta = tmp_path / "guia.wav"
    escribir_guia(ruta, ruido=0.02)                # ruido de fondo ~ −40 dB bajo la voz
    niveles = niveles_de(ruta)
    fuera = [niveles[i] for i in range(int(20 * 50), int(50 * 50))]
    assert max(fuera) == 0
    assert niveles[int(2.7 * 50)] >= 200


def test_una_guia_que_no_sirve_se_dice_en_vez_de_inventar_una_boca(tmp_path):
    def rechaza(ruta, dur_ms=DUR_MS, **frase):
        with pytest.raises(EnvolventeIlegible) as e:
            desde_wav(ruta, dur_ms)
        for trozo in frase.values():
            assert trozo in str(e.value), str(e.value)

    basura = tmp_path / "basura.wav"
    basura.write_bytes(b"no soy un wav" * 1000)
    rechaza(basura, motivo="WAV")

    corta = tmp_path / "corta.wav"
    escribir_guia(corta, duracion_s=60.0)
    rechaza(corta, motivo="no parece ser su voz")

    callada = tmp_path / "callada.wav"
    escribir_guia(callada, silencio=True)
    rechaza(callada, motivo="silencio")

    solo_ruido = tmp_path / "ruido.wav"
    escribir_guia(solo_ruido, silencio=True, ruido=0.001)
    rechaza(solo_ruido, motivo="silencio")

    de_8_bits = tmp_path / "8bits.wav"
    with wave.open(str(de_8_bits), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(8000)
        w.writeframes(bytes([128, 200] * 8000 * 90))
    rechaza(de_8_bits, 180_000, motivo="16 bits")

    rechaza(tmp_path / "no-existe.wav", motivo="WAV")


def test_el_formato_de_la_envolvente_se_valida_antes_de_guardarse():
    ok = boca.codificar(bytes([0, 10, 255] * 10))
    assert boca.decodificar(ok) == bytes([0, 10, 255] * 10)
    assert boca.nivel_en(ok, 40) == 255 and boca.nivel_en(ok, 0) == 0 and boca.nivel_en(ok, 10_000) == 0
    assert boca.nivel_en(ok, 0, adelanto_ms=20) == 10, "un adelanto positivo adelanta la boca"
    for malo in ({"paso_ms": 5, "niveles": ok["niveles"]}, {"paso_ms": 20, "niveles": "no es base64!"},
                 {"paso_ms": 20, "niveles": "AA!AA"}, {"paso_ms": 20, "niveles": "AAAA\n"},
                 {"paso_ms": 20, "niveles": ""}, {"paso_ms": "20", "niveles": ok["niveles"]}, {"niveles": ok["niveles"]},
                 [], {"paso_ms": True, "niveles": ok["niveles"]}):
        with pytest.raises(boca.BocaInvalida):
            boca.decodificar(malo)
    largo = boca.codificar(bytes(1000))                         # 1000 × 20 ms = 20 s
    boca.validar(largo, 20_000)
    boca.validar(largo, 20_000 + boca.TOLERANCIA_MS)
    with pytest.raises(boca.BocaInvalida):
        boca.validar(largo, 20_000 + boca.TOLERANCIA_MS + 1)


# ── de la cocina a la escena ─────────────────────────────────────────

def test_la_entrega_trae_la_envolvente_y_el_plan_la_usa_en_vez_de_la_guia_aparte(nucleo, p, raiz, cliente):
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    c = cancion(p, cid)
    pl = canto.plan(p, cid)
    assert c["estado"] == "lista" and c["guia_ref"] and pl["boca_por"] == "envolvente"
    assert pl["boca_adelanto_ms"] == 0 and pl["guia"], "la guía se queda de respaldo, pero no se toca aparte"
    niveles = boca.validar(pl["boca"], pl["duracion_ms"])
    inicio, fin = primero_y_ultimo(niveles, 1, 5)
    assert abs(inicio - 2000) <= boca.PASO_MS and abs(fin - 3500) <= boca.PASO_MS
    assert not any("envolvente" in a for a in canto.avisos_del_plan(pl))


@pytest.mark.parametrize("modo,motivo", [("guia-ilegible", "WAV"), ("guia-corta", "no parece ser su voz"),
                                         ("guia-silenciosa", "silencio")])
def test_si_la_guia_no_sirve_para_la_boca_se_entrega_igual_con_aviso_y_la_guia_de_respaldo(
        nucleo, p, raiz, cliente, monkeypatch, modo, motivo):
    monkeypatch.setenv("COCINA_FALSA", modo)
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    c = cancion(p, cid)
    pl = canto.plan(p, cid)
    assert c["estado"] == "lista" and c["boca"] is None and c["guia_ref"], "la canción no se pierde por la boca"
    assert pl["boca_por"] == "guia"
    assert any("sin envolvente de boca" in a and motivo in a for a in alarmas(p))
    assert any("desfasada" in a for a in canto.avisos_del_plan(pl))


def test_un_fallo_inesperado_midiendo_la_boca_no_echa_a_perder_la_cancion(nucleo, p, raiz, cliente, monkeypatch):
    def rota(*a, **k):
        raise MemoryError("la guía era enorme")
    monkeypatch.setattr(envolvente, "desde_wav", rota)
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    c = cancion(p, cid)
    assert c["estado"] == "lista" and c["boca"] is None and c["guia_ref"]
    assert any("falló la medición: MemoryError" in a for a in alarmas(p))


def test_el_nucleo_descarta_una_envolvente_que_no_cuadra_con_la_cancion_y_lo_avisa(nucleo, p, raiz, cliente):
    cid = pedir(p)
    t = cliente.tomar("pc")
    mala = boca.codificar(bytes(100))              # 2 s para una canción de 3 min
    cliente.resultado(t["id"], "pc", ok=True, archivo_ref="canciones/x.mp3", sha256="a" * 64, duracion_ms=180_000,
                      guia_ref="canciones/g.wav", guia_sha256="b" * 64, boca=mala)
    c = cancion(p, cid)
    assert c["estado"] == "lista" and c["boca"] is None
    assert canto.plan(p, cid)["boca_por"] == "guia"
    assert any("envolvente de la boca no sirve" in a for a in alarmas(p))


def test_la_api_rechaza_una_envolvente_malformada_y_acepta_la_buena(nucleo, p, raiz):
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    tokens = Tokens()
    web = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    cab = {"Authorization": f"Bearer {tokens.nuevo('cocina', ['pixela'])}"}
    pedir(p)
    t = web.post("/v1/cocina/tomar", json={"dueno": "pc"}, headers=cab).json()
    base = {"dueno": "pc", "ok": True, "archivo_ref": "canciones/x.mp3", "sha256": "a" * 64, "duracion_ms": 180_000}
    for malo in ({"paso_ms": 20, "niveles": "no es base64!"}, {"paso_ms": 1, "niveles": "AAAA"},
                 {"paso_ms": 20, "niveles": "A" * 100_004}, {"niveles": "AAAA"}):
        r = web.post(f"/v1/cocina/{t['id']}/resultado", json={**base, "boca": malo}, headers=cab)
        assert r.status_code == 422, (malo, r.status_code)
    buena = boca.codificar(bytes([0, 255]) * 4500)
    r = web.post(f"/v1/cocina/{t['id']}/resultado", json={**base, "boca": buena}, headers=cab)
    assert r.status_code == 200, r.text
    assert json.loads(p.db.valor("SELECT boca FROM canciones WHERE id = 1"))["paso_ms"] == 20


def test_la_escena_mueve_la_boca_con_el_cursor_de_la_mezcla_y_nunca_toca_la_guia(nucleo, p, raiz, cliente, reloj):
    """Un solo reloj: lo que abre la boca se lee del cursor de la mezcla, así que no hay latencia aparte que sumar."""
    from vtshow.adaptadores.falsos import EscenaFalsa
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    pl = canto.plan(p, cid)
    escena = EscenaFalsa(reloj)
    escena.cantar("c1", pl)
    inicio, bocas = reloj.ahora(), {}
    for seg in (1, 2.5, 3.0, 4.0, 10.3, 11.0, 61.0):
        reloj.avanzar(inicio + round(seg * SEGUNDO) - reloj.ahora())
        bocas[seg] = escena.canto_estado("c1")["boca"]
    assert bocas[1] == 0 and bocas[2.5] >= 200 and bocas[3.0] >= 200 and bocas[4.0] == 0
    assert bocas[10.3] >= 200 and bocas[11.0] == 0 and bocas[61.0] >= 200
