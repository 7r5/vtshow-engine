"""La letra de internet (LRCLIB), alineada con la voz: se cree solo si encaja con ESTA canción. Las respuestas son de
la forma documentada de la API (https://lrclib.net/docs); la red real no se toca aquí."""
import json
import random

import httpx
import pytest

from vtshow.cocina import letra_internet as li
from vtshow.cocina.letra_internet import (Encontrada, Entrada, LetraNoDisponible, LetraRechazada, LetrasLRCLIB,
                                          alinear, parsear_lrc, MAX_CANDIDATAS, elegir, sin_coletillas)
from vtshow.nucleo import boca as boca_mod

from cocina_comun import adaptador, pedir
from test_cocina_adaptador import alarmas, cancion, cliente, raiz  # noqa: F401  (fixtures)

PASO = 20


def lrc(lineas, desfase=0.0):
    """Un LRC con `lineas` = [(inicio_s, texto)]; texto vacío = marca de pausa."""
    out = []
    for t, texto in lineas:
        t += desfase
        out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}] {texto}".rstrip())
    return "\n".join(out)


def verso(k):
    return f"verso numero {k} del coro"


def cantada(dura_s=180.0, desde=20.0, cada=5.0, largo=3.5, n=30):
    """Las líneas verdaderas (inicio, fin) de una canción que canta `largo` s cada `cada` s."""
    return [(desde + cada * k, desde + cada * k + largo) for k in range(n)]


def envolvente(rafagas, dura_s=180.0, sucio=0.0, semilla=3):
    """La boca (un byte por 20 ms) de una voz que suena en `rafagas`; `sucio` = fracción de pasos con restos de voz fuera."""
    azar = random.Random(semilla)
    n = round(dura_s * 1000 / PASO)
    niveles = bytearray(n)
    for i in range(n):
        t = i * PASO / 1000
        if any(a <= t < b for a, b in rafagas):
            niveles[i] = 40 + azar.randrange(200)
        elif sucio and azar.random() < sucio:
            niveles[i] = 10
    return boca_mod.codificar(bytes(niveles))


def letra_de(rafagas, desfase=0.0, con_pausas=False):
    """La letra de esas ráfagas, con `desfase`: el LRC de la grabación original frente a la mezcla."""
    ls = []
    for k, (a, b) in enumerate(rafagas):
        ls.append((a - desfase, verso(k)))
        if con_pausas:
            ls.append((b - desfase, ""))
    return Encontrada(parsear_lrc(lrc(ls)), 180.0)


# ── el formato LRC ───────────────────────────────────────────────────

def test_el_lrc_se_lee_con_todas_sus_variantes():
    e = parsear_lrc("\n".join([
        "[ar:Alguien]", "[ti:Algo]", "[length: 03:00]",
        "[00:12.34] Primera línea", "[00:20.3]   con   espacios  ", "[00:25:50] fracción con dos puntos", "[00:30] sin fracción",
        "[01:02.5][02:10.25] se repite", "[00:40.00] <00:40.10>palabra <00:40.50>a palabra", "[00:45.00]", "[00:50.00] ♪",
        "esto no es una línea", "", "[00:51.00] ... ", "[100:00.00] fuera de lugar pero válida"]))
    assert [(round(x.inicio_s, 2), x.texto) for x in e] == [
        (12.34, "Primera línea"), (20.3, "con espacios"), (25.5, "fracción con dos puntos"), (30.0, "sin fracción"),
        (40.0, "palabra a palabra"), (45.0, ""), (50.0, ""), (51.0, ""), (62.5, "se repite"), (130.25, "se repite"),
        (6000.0, "fuera de lugar pero válida")], "ordenadas por tiempo; sin letra o solo símbolos = pausa; sin las marcas por palabra"


def test_el_ajuste_offset_del_lrc_se_aplica_en_el_sentido_del_formato():
    e = parsear_lrc("[offset: +500]\n[00:10.00] sale medio segundo antes\n[00:00.20] y no pasa de cero")
    assert [(round(x.inicio_s, 2), x.texto) for x in e] == [(0.0, "y no pasa de cero"), (9.5, "sale medio segundo antes")]
    e = parsear_lrc("[offset:-250]\n[00:10.00] sale después")
    assert round(e[0].inicio_s, 2) == 10.25


@pytest.mark.parametrize("texto", ["", "   ", "nada que ver", "[ar:x]\n[ti:y]", None, 12])
def test_un_lrc_vacio_o_raro_no_da_entradas_ni_revienta(texto):
    assert parsear_lrc(texto) == []


# ── el servicio ──────────────────────────────────────────────────────

def registro(titulo="Amor eterno", artista="Rocío Dúrcal", dura=180.0, sinc=None, **extra):
    sinc = sinc if sinc is not None else lrc([(20 + 5 * k, verso(k)) for k in range(30)])
    return {"id": 7, "trackName": titulo, "artistName": artista, "albumName": "Disco", "duration": dura,
            "instrumental": False, "plainLyrics": "texto plano", "syncedLyrics": sinc, **extra}


class Servicio:
    """LRCLIB de mentiras: `get` y `search` por ruta; cuenta lo que le piden."""

    def __init__(self, get=None, buscar=None, estados=None, cabeceras=None):
        self.get, self.buscar, self.estados, self.cabeceras = get, buscar, list(estados or []), cabeceras or {}
        self.pedidos: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.pedidos.append(req)
        if self.estados:
            estado = self.estados.pop(0)
            if isinstance(estado, Exception):
                raise estado
            if estado != 200:
                return httpx.Response(estado, text="no", headers=self.cabeceras)
        ruta = req.url.path.removeprefix("/api/")
        if ruta == "get":
            if self.get is None:
                return httpx.Response(404, json={"code": 404, "name": "TrackNotFound", "message": "Failed to find specified track"})
            return httpx.Response(200, content=self.get if isinstance(self.get, bytes) else json.dumps(self.get))
        if ruta == "search":
            return httpx.Response(200, content=json.dumps(self.buscar if self.buscar is not None else []))
        return httpx.Response(404)


class Reloj:
    def __init__(self):
        self.t, self.dormidos = 1000.0, []

    def ahora(self):
        return self.t

    def dormir(self, s):
        self.dormidos.append(s)
        self.t += s


def lr(servicio, **kw):
    r = Reloj()
    return LetrasLRCLIB(cliente=httpx.Client(transport=httpx.MockTransport(servicio)), dormir=r.dormir, ahora=r.ahora,
                        **kw), r


def test_pide_la_letra_exacta_por_titulo_artista_y_duracion_y_nada_mas():
    s = Servicio(get=registro())
    g, _ = lr(s)
    r = g.buscar("Amor eterno", "Rocío Dúrcal", 179.6)
    assert r is not None and len(r.entradas) == 30 and r.duracion_s == 180.0 and r.fuente == "LRCLIB"
    assert [q.url.path for q in s.pedidos] == ["/api/get"], "con la exacta no hace falta buscar"
    assert dict(s.pedidos[0].url.params) == {"track_name": "Amor eterno", "artist_name": "Rocío Dúrcal", "duration": "180"}


def test_si_no_hay_exacta_busca_y_se_queda_con_la_que_dura_lo_mismo_que_la_mezcla():
    s = Servicio(buscar=[registro(dura=185.0, id=1), registro(dura=178.0, id=2), registro(dura=180.5, id=3),
                         registro(dura=240.0, id=4), registro(titulo="Otra canción", dura=180.0, id=5),
                         registro(dura=182.0, id=6)])
    g, _ = lr(s)
    r = g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)
    assert [q.url.path for q in s.pedidos] == ["/api/get", "/api/search"]
    assert r is not None and r.duracion_s == 180.5, "la más cercana en duración, no la primera"
    # a igual duración, la de más líneas
    corta = lrc([(20 + 5 * k, verso(k)) for k in range(20)])
    g, _ = lr(Servicio(buscar=[registro(dura=180.0, sinc=corta), registro(dura=180.0)]))
    assert len(g.buscar("Amor eterno", "Rocío Dúrcal", 180.0).entradas) == 30
    assert dict(s.pedidos[1].url.params) == {"track_name": "Amor eterno", "artist_name": "Rocío Dúrcal"}


@pytest.mark.parametrize("cambio", [
    {"duration": 190.0},                                         # otra edición: no dura lo mismo
    {"trackName": "Otra canción distinta"}, {"artistName": "Otro Artista"},
    {"instrumental": True}, {"syncedLyrics": None}, {"syncedLyrics": "   "}, {"syncedLyrics": 5},
    {"syncedLyrics": lrc([(20 + 5 * k, verso(k)) for k in range(15)])},     # muy pocas líneas
    {"syncedLyrics": lrc([(20 + k, verso(k)) for k in range(16)])},         # abarca menos de 20 s
    {"duration": "180"}, {"duration": True}, {"trackName": None}, {"artistName": 3},
])
def test_una_respuesta_que_no_es_esta_cancion_o_no_trae_letra_sincronizada_no_sirve(cambio):
    s = Servicio(get={**registro(), **cambio})
    g, _ = lr(s)
    assert g.buscar("Amor eterno", "Rocío Dúrcal", 180.0) is None


def test_una_duracion_que_no_es_un_numero_no_sirve_ni_por_casualidad():
    g, _ = lr(Servicio(get={**registro(), "duration": True}))
    assert g.buscar("Amor eterno", "Rocío Dúrcal", 1.0) is None, "True vale 1 para Python: ¡no es una duración!"


def test_respuestas_raras_de_la_busqueda_no_revientan():
    for cuerpo in ({"no": "es lista"}, [None, 5, "x", {"a": 1}], []):
        g, _ = lr(Servicio(buscar=cuerpo))
        assert g.buscar("Amor eterno", "Rocío Dúrcal", 180.0) is None


def test_se_identifica_con_un_agente_propio_sin_inventar_contacto_y_espacia_las_peticiones():
    s = Servicio(buscar=[])
    g, reloj = lr(s)
    g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)
    agentes = {q.headers["user-agent"] for q in s.pedidos}
    assert len(agentes) == 1 and next(iter(agentes)).startswith("vtshow-cocina/") and "(" not in next(iter(agentes))
    assert len(reloj.dormidos) == 1 and reloj.dormidos[0] >= 0.5
    s2 = Servicio(get=registro())
    g2, _ = lr(s2, contacto="manager@example.org")
    g2.buscar("Amor eterno", "Rocío Dúrcal", 180.0)
    assert s2.pedidos[0].headers["user-agent"].endswith("( manager@example.org )")


def test_respeta_retry_after_con_un_tope_y_no_insiste_para_siempre():
    s = Servicio(get=registro(), estados=[429, 200], cabeceras={"Retry-After": "4"})
    g, reloj = lr(s)
    assert g.buscar("Amor eterno", "Rocío Dúrcal", 180.0) is not None
    assert 4.0 in reloj.dormidos
    s = Servicio(get=registro(), estados=[503, 200], cabeceras={"Retry-After": "9999"})
    g, reloj = lr(s)
    g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)
    assert max(reloj.dormidos) == g.max_retry_s, "un Retry-After enorme se topa"
    s = Servicio(get=registro(), estados=[429, 429, 429, 429], cabeceras={"Retry-After": "abc"})
    g, _ = lr(s)
    with pytest.raises(LetraNoDisponible, match="limitando"):
        g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)
    assert len(s.pedidos) == 3


@pytest.mark.parametrize("estados, texto", [([500], "respondió 500"), ([httpx.ConnectError("sin red")], "ConnectError"),
                                            ([401], "respondió 401")])
def test_si_el_servicio_falla_se_dice_y_no_se_inventa_nada(estados, texto):
    g, _ = lr(Servicio(get=registro(), estados=estados))
    with pytest.raises(LetraNoDisponible, match=texto):
        g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)


def test_respuesta_que_no_es_json_y_tiempo_maximo():
    g, _ = lr(Servicio(get=b"<html>no soy json</html>"))
    with pytest.raises(LetraNoDisponible, match="no es JSON"):
        g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)
    s = Servicio(get=registro(), estados=[429, 429, 429], cabeceras={"Retry-After": "10"})
    g, _ = lr(s, max_s=15.0)
    with pytest.raises(LetraNoDisponible, match="tardó demasiado"):
        g.buscar("Amor eterno", "Rocío Dúrcal", 180.0)


# ── alinear con la voz ───────────────────────────────────────────────

@pytest.mark.parametrize("desfase", [0.0, 2.4, -3.1, 7.77, 14.0])
def test_encuentra_el_desfase_entre_el_lrc_y_esta_mezcla_con_voz_sucia(desfase):
    """El LRC es de la grabación original; el video trae `desfase` s más al principio. La voz tiene restos fuera de las líneas."""
    rafagas = cantada()
    al = alinear(letra_de(rafagas, desfase=desfase), envolvente(rafagas, sucio=0.15), 180_000)
    assert abs(al.desfase_s - desfase) <= 0.1, al
    assert al.puntaje >= li.PUNTAJE_MIN and al.pico >= li.PICO_MIN
    assert len(al.lineas) == 30
    for (a, b), l in zip(rafagas, al.lineas):
        assert abs(l["inicio"] - a) <= 0.1, "cada línea queda donde se canta, con el desfase ya aplicado"
        assert abs(l["fin"] - b) <= 0.4, "y acaba donde la voz se calla"
    assert [l["texto"] for l in al.lineas] == [verso(k) for k in range(30)]


def test_el_fin_de_cada_linea_sale_de_la_voz_o_de_la_pausa_que_marca_el_lrc():
    rafagas = cantada()
    sin = alinear(letra_de(rafagas), envolvente(rafagas), 180_000)
    assert all(abs(l["fin"] - b) <= 0.1 for (a, b), l in zip(rafagas, sin.lineas))
    con = alinear(letra_de(rafagas, con_pausas=True), envolvente(rafagas), 180_000)
    assert all(abs(l["fin"] - b) <= 0.1 for (a, b), l in zip(rafagas, con.lineas))
    assert len(con.lineas) == 30, "las pausas no son líneas"


def test_una_letra_que_no_tiene_que_ver_con_la_voz_se_rechaza():
    rafagas = cantada()
    azar = random.Random(11)
    otras = [(azar.uniform(0, 170), 0) for _ in range(30)]
    otras = sorted((a, a + 1) for a, _ in otras)
    ajena = Encontrada(parsear_lrc(lrc([(a, verso(k)) for k, (a, _) in enumerate(otras)])), 180.0)
    with pytest.raises(LetraRechazada, match="no encaja"):
        alinear(ajena, envolvente(rafagas, sucio=0.15), 180_000)


def test_otra_edicion_con_la_velocidad_distinta_se_rechaza_por_que_el_desfase_cambia():
    rafagas = cantada()
    # el LRC va 3 % más rápido que la mezcla: al principio encaja con un desfase y al final con otro
    ls = [(a / 1.03, verso(k)) for k, (a, _) in enumerate(rafagas)]
    with pytest.raises(LetraRechazada, match="no es la misma edición|no encaja"):
        alinear(Encontrada(parsear_lrc(lrc(ls)), 180.0), envolvente(rafagas), 180_000)


def test_con_la_voz_en_silencio_o_una_envolvente_rota_se_rechaza_y_dice_por_que():
    rafagas = cantada()
    with pytest.raises(LetraRechazada, match="casi no tiene comienzos"):
        alinear(letra_de(rafagas), envolvente([]), 180_000)
    with pytest.raises(LetraRechazada, match="no sirve para validarla"):
        alinear(letra_de(rafagas), {"paso_ms": 20, "niveles": "AAAA"}, 180_000)
    with pytest.raises(LetraRechazada, match="no sirve para validarla"):
        alinear(letra_de(rafagas), envolvente(rafagas, dura_s=100.0), 180_000)


def test_una_letra_con_muy_pocas_lineas_no_se_alinea():
    rafagas = cantada()
    poca = Encontrada(parsear_lrc(lrc([(a, verso(k)) for k, (a, _) in enumerate(rafagas[:15])])), 180.0)
    with pytest.raises(LetraRechazada, match="muy pocas"):
        alinear(poca, envolvente(rafagas), 180_000)


def cancion_realista(semilla, lineas=60, pausas=(0.25, 0.6)):
    """Frases de 2 a 5 s con respiraciones cortas, y una pausa larga (estrofa, instrumental) cada 12: (inicio, fin) y lo que dura."""
    azar, t, raf = random.Random(semilla), 15.0, []
    for k in range(lineas):
        d = azar.uniform(2.0, 5.0)
        raf.append((t, t + d))
        t += d + azar.uniform(*pausas)
        if k % 12 == 11:
            t += azar.uniform(8, 20)
    return raf, t + 10


@pytest.mark.parametrize("semilla", range(5))
@pytest.mark.parametrize("pausas", [(0.25, 0.6), (0.1, 0.3)])
def test_alinea_una_cancion_realista_aunque_el_lrc_este_corrido_y_tiemble_unas_decimas(semilla, pausas):
    """Los tiempos de un LRC los pone una persona: tiemblan ±0.2 s. Con respiraciones de 0.1 a 0.3 s o de 0.25 a 0.6 s."""
    raf, dura = cancion_realista(semilla, pausas=pausas)
    azar = random.Random(semilla + 100)
    lrc_ = Encontrada(parsear_lrc(lrc([(a + azar.gauss(0, 0.2) - 2.2, verso(k)) for k, (a, _) in enumerate(raf)])), dura)
    al = alinear(lrc_, envolvente(raf, dura_s=dura, sucio=0.01), round(dura * 1000))
    assert abs(al.desfase_s - 2.2) <= 0.15, al


@pytest.mark.parametrize("semilla", range(6))
def test_una_letra_de_otra_cancion_nunca_encaja_con_esta_voz(semilla):
    raf, dura = cancion_realista(semilla)
    otra, _ = cancion_realista(semilla + 50)
    ajena = Encontrada(parsear_lrc(lrc([(a, verso(k)) for k, (a, _) in enumerate(otra)])), dura)
    with pytest.raises(LetraRechazada, match="no encaja|no es la misma"):
        alinear(ajena, envolvente(raf, dura_s=dura, sucio=0.01), round(dura * 1000))


@pytest.mark.parametrize("semilla", [0, 2])
def test_una_letra_donde_solo_encajan_unas_pocas_lineas_no_se_usa_aunque_el_pico_sea_claro(semilla):
    """Un tercio de las líneas encaja (pico claro) y el resto no: es otra edición o está mal partida. Mejor la de la cocina."""
    raf, dura = cancion_realista(semilla)
    azar = random.Random(semilla + 7)
    reales = [a + azar.gauss(0, 0.2) - 2.2 for a, _ in raf][::3]
    falsas = [azar.uniform(10, dura - 10) for _ in range(40)]
    ent = parsear_lrc(lrc([(t, verso(k)) for k, t in enumerate(sorted(reales + falsas))]))
    with pytest.raises(LetraRechazada, match=r"no encaja con la voz \(puntaje 0\.[23]"):
        alinear(Encontrada(ent, dura), envolvente(raf, dura_s=dura, sucio=0.01), round(dura * 1000))


@pytest.mark.parametrize("semilla", range(3))
def test_con_una_voz_de_comienzos_muy_densos_cualquier_letra_parece_encajar_y_no_se_cree(semilla):
    """Si hay un comienzo de voz cada 0.6 s, casi cualquier desfase da puntaje alto: sin un pico claro no se cree."""
    azar = random.Random(semilla)
    raf = [(10 + 0.6 * k, 10 + 0.6 * k + 0.3) for k in range(100)]
    ent = parsear_lrc(lrc(sorted((azar.uniform(10, 68), verso(k)) for k in range(100))))
    with pytest.raises(LetraRechazada, match=r"no encaja con la voz \(puntaje 0\.[6-9]\d, pico [0-5]\."):
        alinear(Encontrada(ent, 80.0), envolvente(raf, dura_s=80.0), 80_000)


@pytest.mark.parametrize("semilla", range(3))
def test_si_la_primera_mitad_encaja_y_la_segunda_no_es_otra_edicion(semilla):
    raf, dura = cancion_realista(semilla)
    azar = random.Random(semilla + 9)
    t = [a + azar.gauss(0, 0.2) - 2.2 for a, _ in raf]
    cola = [azar.uniform(t[40], dura - 10) for _ in range(20)]
    ent = parsear_lrc(lrc([(x, verso(k)) for k, x in enumerate(sorted(t[:40] + cola))]))
    with pytest.raises(LetraRechazada, match=r"no es la misma edición: .* la primera mitad encaja 0\.[56]\d y la segunda 0\.[12]"):
        alinear(Encontrada(ent, dura), envolvente(raf, dura_s=dura, sucio=0.01), round(dura * 1000))


@pytest.mark.parametrize("semilla", [0, 1])
def test_si_a_media_cancion_el_lrc_se_corre_3_s_es_otra_edicion_aunque_el_global_encaje(semilla):
    """Dos tercios de las líneas encajan con un desfase y el último tercio con otro 3 s más allá (un corte en la edición):
    en conjunto parece una letra buena, pero la segunda mitad no encaja con ese desfase y no se cree."""
    raf, dura = cancion_realista(semilla)
    azar = random.Random(semilla + 9)
    t = [a + azar.gauss(0, 0.2) - 2.2 for a, _ in raf]
    t = t[:40] + [x - 3.0 for x in t[40:]]
    ent = parsear_lrc(lrc([(x, verso(k)) for k, x in enumerate(t)]))
    with pytest.raises(LetraRechazada, match=r"no es la misma edición: con el desfase \+2\.\d s la primera mitad encaja 0\.[56]\d y la segunda 0\.[12]"):
        alinear(Encontrada(ent, dura), envolvente(raf, dura_s=dura, sucio=0.01), round(dura * 1000))


def test_los_comienzos_de_voz_incluyen_el_del_principio_y_no_cuentan_destellos_ni_respiraciones():
    paso = 0.02
    voz = bytes([200] * 50 + [0] * 100 + [10] * 2 + [0] * 8 + [200] * 50 + [0] * 5 + [200] * 50)
    assert li._inicios_de_voz(voz, paso) == [0.0, round(160 * paso, 2)], "el del principio; el destello (2 pasos) no; la respiración de 0.1 s tampoco"


def test_el_fin_de_la_linea_no_se_corta_en_una_respiracion_y_no_pasa_de_la_linea_siguiente():
    # una línea de 3 s con respiración de 0.4 s en medio, y otra pegada que sigue cantando sin pausa
    paso = 0.02
    voz = bytearray(round(40 / paso))
    for a, b in ((10.0, 11.5), (11.9, 13.4), (13.4, 20.0)):
        voz[round(a / paso):round(b / paso)] = bytes([200]) * (round(b / paso) - round(a / paso))
    voz = li.boca_mod.codificar(bytes(voz))
    ent = [Entrada(10.0, "uno"), Entrada(13.4, "dos"), Entrada(16.0, "tres"), Entrada(30.0, "cuatro")]
    lineas = li._lineas(ent, li.boca_mod.decodificar(voz), paso, 0.0, 40.0)
    assert [(l["inicio"], l["fin"]) for l in lineas][:3] == [(10.0, 13.4), (13.4, 16.0), (16.0, 20.0)]
    assert lineas[3]["fin"] == 32.0, "sin voz en esa línea: dura 2 s"


def test_si_el_lrc_marca_una_pausa_esa_manda_sobre_donde_se_calla_la_voz():
    paso = 0.02
    voz = bytearray(round(30 / paso))
    voz[round(10 / paso):round(11.2 / paso)] = bytes([200]) * round(1.2 / paso)       # la voz se calla en 11.2…
    ent = [Entrada(10.0, "uno"), Entrada(13.0, ""), Entrada(20.0, "dos")]            # …y el LRC dice que la línea acaba en 13
    lineas = li._lineas(ent, bytes(voz), paso, 0.0, 30.0)
    assert lineas[0] == {"inicio": 10.0, "fin": 13.0, "texto": "uno"}
    assert lineas[1]["inicio"] == 20.0 and lineas[1]["fin"] == 22.0, "sin voz: 2 s"


def test_las_lineas_que_el_desfase_saca_de_la_cancion_no_revientan_ni_salen_negativas():
    rafagas = cantada(desde=3.0, n=20)
    al = alinear(letra_de(rafagas, desfase=-2.0), envolvente(rafagas, dura_s=180.0), 180_000)
    assert all(0 <= l["inicio"] < l["fin"] <= 180.0 for l in al.lineas)


# ── en el adaptador ──────────────────────────────────────────────────

class LetrasFalsas:
    def __init__(self, resultado=None, error=None):
        self.resultado, self.error, self.pedidos = resultado, error, []

    def buscar(self, titulo, artista, duracion_s):
        self.pedidos.append((titulo, artista, duracion_s))
        if self.error:
            raise self.error
        return self.resultado

    def candidatas(self, titulo, artista, duracion_s):
        hallada = self.buscar(titulo, artista, duracion_s)
        return [] if hallada is None else [hallada]

    def referencia(self, titulo, artista):
        return None


def letras_de_la_guia_cantada(desfase=1.7):
    return letra_de(cantada(), desfase=desfase)


def entregar(raiz, cliente, nucleo, monkeypatch, letras, modo="guia-cantada", **kw):
    monkeypatch.setenv("COCINA_FALSA", modo)
    a = adaptador(raiz, cliente, letras=letras, **kw)
    a.servir(una_vez=True)


def lineas_de(p, cid):
    return [dict(x) for x in p.db.todos("SELECT inicio_ms, fin_ms, texto FROM letras WHERE cancion_id = ? ORDER BY n", (cid,))]


def test_la_letra_de_internet_alineada_reemplaza_a_la_que_transcribio_la_cocina(nucleo, p, raiz, cliente, monkeypatch):
    cid = pedir(p, titulo="Amor eterno", artista="Rocío Dúrcal")
    letras = LetrasFalsas(letras_de_la_guia_cantada())
    entregar(raiz, cliente, nucleo, monkeypatch, letras)
    assert cancion(p, cid)["estado"] == "lista"
    ls = lineas_de(p, cid)
    assert len(ls) == 30 and ls[0]["texto"] == verso(0) and abs(ls[0]["inicio_ms"] - 20_000) <= 100
    assert abs(ls[-1]["inicio_ms"] - 165_000) <= 100 and ls[-1]["fin_ms"] <= 180_000
    assert letras.pedidos == [("Amor eterno", "Rocío Dúrcal", 180.0)]
    avisos = alarmas(p)
    assert any("letra de internet (LRCLIB)" in a and "30 líneas" in a and "+1.70 s" in a for a in avisos), avisos
    assert "primer verso" not in str(ls), "la transcripción de la cocina ya no está"


def test_si_la_letra_de_internet_no_se_puede_comprobar_la_cancion_sale_sin_letra(nucleo, p, raiz, cliente, monkeypatch):
    cid = pedir(p)
    ajena = Encontrada(parsear_lrc(lrc([(100 + 1.1 * k, verso(k)) for k in range(30)])), 180.0)
    entregar(raiz, cliente, nucleo, monkeypatch, LetrasFalsas(ajena))
    assert cancion(p, cid)["estado"] == "lista" and lineas_de(p, cid) == [], "ni la ajena ni la transcripción"
    avisos = alarmas(p)
    assert any("letra de internet descartada" in a and "no encaja con la voz" in a for a in avisos), avisos
    assert any("sin letra en pantalla" in a for a in avisos), avisos


@pytest.mark.parametrize("letras, esperado", [
    (LetrasFalsas(None), None),                                                    # no hay en internet
    (LetrasFalsas(error=LetraNoDisponible("LRCLIB respondió 500")), "letra de internet: LRCLIB respondió 500"),
    (LetrasFalsas(error=RuntimeError("boom")), "letra de internet: falló la búsqueda (RuntimeError)"),
])
def test_si_internet_no_da_letra_la_entrega_sigue_sin_letra_y_se_dice(nucleo, p, raiz, cliente, monkeypatch, letras, esperado):
    cid = pedir(p)
    entregar(raiz, cliente, nucleo, monkeypatch, letras)
    assert cancion(p, cid)["estado"] == "lista" and lineas_de(p, cid) == []
    avisos = " | ".join(alarmas(p))
    assert "sin letra en pantalla" in avisos and (esperado is None or esperado in avisos), avisos


def test_sin_envolvente_no_se_busca_porque_no_hay_con_que_validar(nucleo, p, raiz, cliente, monkeypatch):
    cid = pedir(p)
    letras = LetrasFalsas(letras_de_la_guia_cantada())
    entregar(raiz, cliente, nucleo, monkeypatch, letras, modo="sin-guia")
    assert letras.pedidos == [] and lineas_de(p, cid) == []
    assert any("letra de internet sin buscar" in a and "sin envolvente" in a for a in alarmas(p))


def test_sin_artista_se_busca_por_el_titulo_y_sin_servicio_queda_la_de_la_cocina(nucleo, p, raiz, cliente, monkeypatch):
    letras = LetrasFalsas(letras_de_la_guia_cantada())
    cid = pedir(p, artista=None)
    entregar(raiz, cliente, nucleo, monkeypatch, letras)
    assert [(t, a) for t, a, _ in letras.pedidos] == [("Amor eterno", None)] and cancion(p, cid)["estado"] == "lista"
    cid2 = pedir(p, titulo="Otra", artista="Alguien")
    entregar(raiz, cliente, nucleo, monkeypatch, None)
    assert cancion(p, cid2)["estado"] == "lista" and lineas_de(p, cid2)[0]["texto"] == "primer verso"


def test_si_la_cocina_no_dejo_letra_la_de_internet_la_cubre(nucleo, p, raiz, cliente, monkeypatch):
    cid = pedir(p)
    monkeypatch.setenv("COCINA_FALSA_GUIA", "cantada")
    entregar(raiz, cliente, nucleo, monkeypatch, LetrasFalsas(letras_de_la_guia_cantada()), modo="sin-letra")
    assert len(lineas_de(p, cid)) == 30
    assert not any("sin letra" in a for a in alarmas(p)), "con la de internet ya no falta letra"


def test_la_letra_de_internet_tambien_pasa_por_los_avisos_de_calidad_de_la_letra(nucleo, p, raiz, cliente, monkeypatch):
    """Una letra que acaba mucho antes de la canción se entrega y se avisa, venga de donde venga."""
    cid = pedir(p)
    corta = letra_de(cantada()[:20])                                                    # solo hasta 1:58 de 3:00
    entregar(raiz, cliente, nucleo, monkeypatch, LetrasFalsas(corta))
    assert len(lineas_de(p, cid)) == 20 and any("termina en 1:58" in a for a in alarmas(p)), alarmas(p)


def test_apagar_la_letra_de_internet_vale_desde_la_siguiente_cancion_sin_reiniciar(nucleo, p, raiz, cliente, monkeypatch):
    letras = LetrasFalsas(letras_de_la_guia_cantada())
    encendido = {"si": False}
    cid1 = pedir(p, titulo="Una", artista="Alguien")
    entregar(raiz, cliente, nucleo, monkeypatch, letras, letras_activas=lambda: encendido["si"])
    assert letras.pedidos == [] and lineas_de(p, cid1)[0]["texto"] == "primer verso"
    assert not any("letra de internet" in a for a in alarmas(p)), "apagada a propósito no es un aviso"
    encendido["si"] = True
    cid2 = pedir(p, titulo="Otra", artista="Alguien")
    entregar(raiz, cliente, nucleo, monkeypatch, letras, letras_activas=lambda: encendido["si"])
    assert len(letras.pedidos) == 1 and lineas_de(p, cid2)[0]["texto"] == verso(0)
    assert lineas_de(p, cid1)[0]["texto"] == "primer verso", "la que ya se entregó no cambia"


# ── las candidatas: esta edición, otra duración, un cover ────────────

def otra_sinc(paso):
    return lrc([(20 + paso * k, verso(k)) for k in range(30)])


def test_sin_coletillas_quita_lo_que_va_entre_parentesis_o_corchetes():
    assert sin_coletillas("Amor eterno (En vivo) [Remaster]") == "Amor eterno"
    assert sin_coletillas("José José (cover IA)") == "José José"
    assert sin_coletillas("(Sin título)") == "(Sin título)" and sin_coletillas(None) == ""


def test_con_la_exacta_de_esta_edicion_la_primera_candidata_no_pide_nada_mas():
    s = Servicio(get=registro())
    g, _ = lr(s)
    primera = next(iter(g.candidatas("Amor eterno (En vivo)", "Rocío Dúrcal (oficial)", 180.0)))
    assert primera.misma_edicion and [q.url.path for q in s.pedidos] == ["/api/get"]
    assert s.pedidos[0].url.params["track_name"] == "Amor eterno" and s.pedidos[0].url.params["artist_name"] == "Rocío Dúrcal"


def test_las_candidatas_van_de_esta_edicion_a_otra_duracion_y_al_final_otro_artista_sin_repetirse():
    misma = registro(dura=180.0, sinc=otra_sinc(5.0))
    larga = registro(dura=250.0, sinc=otra_sinc(5.2))
    cover = registro(artista="Otra voz", dura=181.0, sinc=otra_sinc(5.4))
    ajena = registro(titulo="Otra canción", dura=180.0, sinc=otra_sinc(5.6))
    s = Servicio(get=misma, buscar=[larga, misma, cover, ajena])
    g, _ = lr(s)
    r = list(g.candidatas("Amor eterno", "Rocío Dúrcal", 180.0))
    assert [(x.misma_edicion, x.artista, x.duracion_s) for x in r] == \
        [(True, "Rocío Dúrcal", 180.0), (False, "Rocío Dúrcal", 250.0), (False, "Otra voz", 181.0)]
    assert [dict(q.url.params).get("artist_name") for q in s.pedidos] == ["Rocío Dúrcal", "Rocío Dúrcal", None]


def test_sin_artista_las_candidatas_salen_de_buscar_el_titulo():
    s = Servicio(buscar=[registro(artista="Quien sea")])
    g, _ = lr(s)
    r = list(g.candidatas("Amor eterno", "", 180.0))
    assert [x.misma_edicion for x in r] == [False] and [q.url.path for q in s.pedidos] == ["/api/search"]


def test_de_cada_busqueda_se_prueban_pocas():
    s = Servicio(buscar=[registro(dura=200.0 + k, sinc=otra_sinc(5 + k / 100)) for k in range(12)])
    g, _ = lr(s)
    assert len(list(g.candidatas("Amor eterno", "", 180.0))) == MAX_CANDIDATAS


def test_se_elige_la_primera_candidata_que_se_puede_comprobar():
    ajena = Encontrada(parsear_lrc(lrc([(100 + 1.1 * k, verso(k)) for k in range(30)])), 180.0, artista="ajena")
    buena = letras_de_la_guia_cantada()
    boca = envolvente(cantada())
    hallada, alineada = elegir([ajena, buena], boca, 180_000)
    assert hallada is buena and abs(alineada.desfase_s - 1.7) <= 0.1
    assert elegir([], boca, 180_000) is None
    with pytest.raises(LetraRechazada):
        elegir([ajena], boca, 180_000)
