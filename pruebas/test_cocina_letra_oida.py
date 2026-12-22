"""La segunda señal de la letra de internet (#59): lo que Whisper sí oyó, con sus tiempos, confirma o desmiente el desfase
de la envolvente. Las letras y lo «oído» son inventados (palabras sin sentido): ninguna letra real vive en el repo."""
import json
import random
from collections import Counter

import pytest

from vtshow.cocina import letra_oida as lo
from vtshow.cocina.letra_internet import (TEXTO, VOZ, Encontrada, LetraRechazada, alinear, evaluar,
                                          parsear_lrc)
from vtshow.cocina.letra_oida import Oida, contrastar, oidas_de, palabras
from vtshow.cocina.partir import cortar

from cocina_comun import pedir
from test_cocina_adaptador import alarmas, cancion, cliente, raiz  # noqa: F401  (fixtures)
from test_cocina_letra_internet import (LetrasFalsas, cantada, entregar, envolvente, letra_de, lineas_de,  # noqa: F401
                                        lrc)

SILABAS = ["ka", "mi", "to", "ra", "lu", "ne", "so", "vi", "da", "pe", "fu", "gi", "bo", "ze", "han", "mor", "tal", "quen"]
COMUNES = ["que", "como", "para", "con", "por", "los", "las", "una", "pero", "cuando", "todo", "solo"]


def vocabulario(semilla, n=300):
    azar = random.Random(semilla)
    return sorted({"".join(azar.choice(SILABAS) for _ in range(azar.randint(2, 3))) for _ in range(n)})


def frase(azar, voc, comunes=0.3):
    return " ".join(azar.choice(COMUNES) if azar.random() < comunes else azar.choice(voc) for _ in range(azar.randint(4, 8)))


def letra_inventada(semilla, voc, lineas=40, comunes=0.3):
    """(inicio, fin, texto) de una canción de frases de 2.5 a 5 s con una pausa larga cada 10."""
    azar, t, out = random.Random(semilla), 15.0, []
    for k in range(lineas):
        d = azar.uniform(2.5, 5.0)
        out.append((t, t + d, frase(azar, voc, comunes)))
        t += d + azar.uniform(0.3, 1.0) + (azar.uniform(8, 18) if k % 10 == 9 else 0)
    return out


def lo_que_oyo_whisper(verdad, semilla, voc, acierto=0.45, comunes=0.3):
    """Whisper cantando: se salta una tercera parte de los bloques, acierta `acierto` de las palabras y el resto las
    cambia por otra (o las pierde); y sus tiempos tiemblan ±1 s."""
    azar, k, out = random.Random(semilla), 0, []
    while k < len(verdad):
        grupo, k = verdad[k:k + azar.randint(1, 4)], k + 0
        k += len(grupo)
        if azar.random() < 0.35:
            continue
        ws = []
        for _, _, texto in grupo:
            for w in texto.split():
                if azar.random() < acierto:
                    ws.append(w)
                elif azar.random() < 0.5:
                    ws.append(azar.choice(COMUNES) if azar.random() < comunes else azar.choice(voc))
        if ws:
            out.append(Oida(grupo[0][0] + azar.gauss(0, 1.0), grupo[-1][1] + azar.gauss(0, 1.0), " ".join(ws)))
    return out


def como_lrc(verdad, desfase=0.0):
    """Las líneas (inicio, texto) del LRC de internet: la grabación original va `desfase` s antes que esta mezcla."""
    return [(a - desfase, t) for a, _, t in verdad]


# ── las palabras ─────────────────────────────────────────────────────

def test_las_palabras_se_normalizan_sin_acentos_mayusculas_ni_signos_y_las_cortas_no_cuentan():
    assert palabras("¡Corazón, CORAZÓN! Ñandú; a y de el 123 ¿qué?") == ["corazon", "corazon", "nandu", "123", "que"]
    assert palabras("") == [] and palabras("♪ ... ♪") == []


def test_dos_palabras_son_la_misma_si_whisper_las_oye_casi_igual_pero_las_cortas_deben_ser_exactas():
    assert lo._parecidas("corazon", "corazon") and lo._parecidas("corazon", "corazones")
    assert not lo._parecidas("camino", "camisa"), "distintas aunque empiecen igual"
    assert not lo._parecidas("amor", "amar") and not lo._parecidas("sol", "sal"), "de menos de 5 letras: exactas o nada"
    assert not lo._parecidas("corazon", "corazonadas"), "con más de dos letras de diferencia no"


def test_cada_palabra_oida_tiene_su_hora_repartida_dentro_de_su_bloque():
    hs = lo._horas_de_las_palabras([Oida(10.0, 14.0, "uno dos tres cuatro"), Oida(20.0, 20.0, "solo")])
    assert [(round(h, 2), p) for h, p in hs] == [(10.5, "uno"), (11.5, "dos"), (12.5, "tres"), (13.5, "cuatro"), (20.0, "solo")]


def test_un_bucle_de_whisper_no_suma_palabras_mas_alla_de_unas_pocas_veces():
    bucle = [Oida(10.0 + 3 * k, 12.0 + 3 * k, "gracias por ver este video") for k in range(40)]
    hs = lo._horas_de_las_palabras(bucle)
    assert len(hs) == lo.MAX_REPETIDA * 5, "las cinco palabras del bloque, las primeras veces nada más"
    assert Counter(p for _, p in hs).most_common(1)[0][1] == lo.MAX_REPETIDA


def test_una_transcripcion_absurdamente_larga_se_corta_y_no_tarda():
    import time
    azar, voc = random.Random(1), vocabulario(1)
    enorme = [Oida(float(k), k + 1.0, " ".join(azar.choice(voc) for _ in range(40))) for k in range(300)]      # 12 000 palabras
    assert len(lo._horas_de_las_palabras(enorme)) == lo.MAX_PALABRAS
    ini = time.monotonic()
    assert contrastar(como_lrc(letra_inventada(1, voc)), enorme, 0.0).palabras == lo.MAX_PALABRAS
    assert time.monotonic() - ini < 15.0


def test_lo_que_dejo_la_cocina_se_lee_con_tolerancia_y_lo_roto_se_salta():
    assert oidas_de({"idioma": "es", "lineas": [
        {"inicio": 1, "fin": 3.5, "texto": "uno"}, {"inicio": 5, "fin": 4, "texto": "fin antes del inicio"},
        {"inicio": -1, "fin": 2, "texto": "negativo"}, {"inicio": "1", "fin": 2, "texto": "texto como inicio"},
        {"inicio": float("nan"), "fin": 2, "texto": "nan"}, {"inicio": True, "fin": 2, "texto": "bool"},
        {"inicio": 1, "fin": 2, "texto": 7}, "no soy un dict", None]}) == [Oida(1.0, 3.5, "uno"), Oida(5.0, 5.0, "fin antes del inicio")]
    assert oidas_de(None) == [] and oidas_de({"lineas": "x"}) == [] and oidas_de([]) == []
    assert oidas_de([{"inicio": 0, "fin": 1, "texto": "sin la llave lineas"}]) == [Oida(0.0, 1.0, "sin la llave lineas")]


# ── el contraste ─────────────────────────────────────────────────────

@pytest.mark.parametrize("semilla", range(6))
@pytest.mark.parametrize("desfase", [0.0, 2.2, -3.1])
def test_lo_que_whisper_oyo_confirma_la_letra_verdadera_con_el_desfase_de_la_voz(semilla, desfase):
    voc = vocabulario(semilla)
    verdad = letra_inventada(semilla, voc)
    c = contrastar(como_lrc(verdad, desfase), lo_que_oyo_whisper(verdad, semilla + 1, voc, acierto=0.6), desfase)
    assert c.veredicto == lo.CONFIRMA, c
    assert c.coincidencia >= 0.5 and c.pico >= 5.0 and c.palabras >= 60, c
    assert abs(c.desfase_texto_s - desfase) <= 2.5, "el texto, por su cuenta, también cae cerca de donde la voz (es una señal gruesa)"


@pytest.mark.parametrize("semilla", range(10))
def test_una_letra_de_otra_cancion_nunca_se_confirma(semilla):
    voc, voc_ajena = vocabulario(semilla), vocabulario(semilla + 500)
    verdad, ajena = letra_inventada(semilla, voc), letra_inventada(semilla + 500, voc_ajena)
    c = contrastar(como_lrc(ajena), lo_que_oyo_whisper(verdad, semilla + 1, voc), 0.0)
    assert c.veredicto == lo.NO_CONFIRMA and c.coincidencia < lo.COINCIDE_MIN and c.pico < lo.PICO_TEXTO_MIN, c


@pytest.mark.parametrize("semilla", range(6))
def test_si_el_texto_coincide_mucho_mejor_con_otro_desfase_la_letra_se_contradice(semilla):
    """La envolvente dijo +9.2 s pero lo que Whisper oyó cae en +2.2 s: es otra edición o la envolvente se equivocó."""
    voc = vocabulario(semilla)
    verdad = letra_inventada(semilla, voc)
    c = contrastar(como_lrc(verdad, 2.2), lo_que_oyo_whisper(verdad, semilla + 1, voc, acierto=0.6), 9.2)
    assert c.veredicto == lo.CONTRADICE, c
    assert abs(c.desfase_texto_s - 2.2) <= 2.5 and c.coincidencia < lo.COINCIDE_MIN <= c.coincidencia_texto, c


def test_las_palabras_comunes_coinciden_con_cualquier_letra_y_eso_no_prueba_nada():
    """Una letra y un oído hechos solo de «que, como, para…»: la coincidencia es altísima con CUALQUIER desfase, así que
    no hay pico y no se cree (la coincidencia sola no vale: se compara con los demás desfases)."""
    azar = random.Random(4)
    verdad = [(15.0 + 4 * k, 18.0 + 4 * k, " ".join(azar.choice(COMUNES) for _ in range(6))) for k in range(40)]
    oidas = [Oida(a, b, " ".join(azar.choice(COMUNES) for _ in range(6))) for a, b, _ in verdad]
    c = contrastar(como_lrc(verdad), oidas, 0.0)
    assert c.coincidencia >= 0.7, "coincide la mayoría…"
    assert c.veredicto == lo.NO_CONFIRMA and c.pico < lo.PICO_TEXTO_MIN, c


def test_unas_pocas_palabras_que_caen_justo_no_bastan_aunque_sobresalgan():
    """Una palabra cierta por línea entre cinco ajenas: cae justo donde debe (el pico pasa de 4) pero es el 20 % de lo oído;
    con tan poco no se confirma: hace falta COINCIDE_MIN además del pico."""
    for semilla in range(4):
        voc, ajeno = vocabulario(semilla), vocabulario(semilla + 700)
        verdad, azar = letra_inventada(semilla, voc), random.Random(semilla)
        oidas = [Oida(a, b, " ".join(texto.split()[:1] + [azar.choice(ajeno) for _ in range(5)])) for a, b, texto in verdad]
        c = contrastar(como_lrc(verdad), oidas, 0.0)
        assert c.pico >= lo.PICO_TEXTO_MIN > 0 and c.coincidencia < lo.COINCIDE_MIN and c.veredicto == lo.NO_CONFIRMA, c


def test_los_bloques_de_whisper_son_flojos_y_un_retraso_de_dos_segundos_no_desmiente_la_letra():
    for semilla in range(4):
        voc = vocabulario(semilla)
        verdad = letra_inventada(semilla, voc)
        oidas = [Oida(o.inicio_s + 2.0, o.fin_s + 2.0, o.texto) for o in lo_que_oyo_whisper(verdad, semilla + 1, voc, acierto=0.6)]
        assert contrastar(como_lrc(verdad), oidas, 0.0).veredicto == lo.CONFIRMA


def test_si_el_otro_desfase_coincide_apenas_un_poco_mas_no_se_contradice():
    """La coincidencia no cae de golpe al correr la letra: a 4.5 s del desfase verdadero todavía coincide casi igual
    (los bloques de Whisper son flojos). Una ventaja de 12 puntos no basta para desmentir a la voz."""
    voc = vocabulario(0, 120)[:120]
    verdad = letra_inventada(0, voc, comunes=0.4)
    oidas = lo_que_oyo_whisper(verdad, 1, voc, acierto=0.25, comunes=0.4)
    c = contrastar(como_lrc(verdad), oidas, 4.5)
    assert 0 < c.coincidencia_texto - c.coincidencia < lo.VENTAJA_CONTRADICE, c
    assert c.pico_texto >= lo.PICO_TEXTO_MIN and abs(c.desfase_texto_s) * 1 < 3.0, "el pico del texto sí está donde debe"
    assert c.veredicto == lo.NO_CONFIRMA, c


def test_con_poco_oido_no_se_dice_nada():
    voc = vocabulario(1)
    verdad = letra_inventada(1, voc)
    oidas = lo_que_oyo_whisper(verdad, 2, voc, acierto=1.0)
    assert len(palabras(" ".join(o.texto for o in oidas))) >= 100
    pocas = [Oida(oidas[0].inicio_s, oidas[0].fin_s, " ".join(oidas[0].texto.split()[:lo.MIN_PALABRAS - 1]))]
    c = contrastar(como_lrc(verdad), pocas, 0.0)
    assert c.veredicto == lo.SIN_DATOS and c.palabras == len(palabras(pocas[0].texto))
    assert contrastar(como_lrc(verdad), [], 0.0).veredicto == lo.SIN_DATOS
    assert contrastar([(10.0, "♪"), (20.0, "")], oidas, 0.0).veredicto == lo.SIN_DATOS, "una letra sin palabras no se contrasta"
    assert contrastar(como_lrc(verdad), oidas, 0.0).veredicto == lo.CONFIRMA, "con todo lo oído sí"


def test_whisper_que_oyo_bien_pero_otra_cosa_no_confirma_nada():
    """Oyó mucho (hay palabras de sobra) y todas de otro vocabulario: ni confirma ni contradice."""
    verdad = letra_inventada(1, vocabulario(1))
    oidas = lo_que_oyo_whisper(letra_inventada(2, vocabulario(2)), 3, vocabulario(2), acierto=1.0)
    c = contrastar(como_lrc(verdad), oidas, 0.0)
    assert c.palabras >= lo.MIN_PALABRAS and c.veredicto == lo.NO_CONFIRMA, c


def test_una_palabra_oida_cuenta_solo_si_esta_en_una_linea_cerca_de_su_hora():
    """La misma letra con el oído corrido 20 s (más que MARGEN_S y que el alcance de ±15 s del desfase): no coincide."""
    voc = vocabulario(5)
    verdad = letra_inventada(5, voc)
    oidas = [Oida(o.inicio_s + 20, o.fin_s + 20, o.texto) for o in lo_que_oyo_whisper(verdad, 6, voc)]
    assert contrastar(como_lrc(verdad), oidas, 0.0).veredicto != lo.CONFIRMA


# ── dentro de `alinear` ──────────────────────────────────────────────

def cancion_con_voz(semilla=3, desfase=2.2):
    """La voz canta en `cantada()` (30 líneas) y el LRC trae frases inventadas con el desfase dado; (letra, envolvente, verdad)."""
    voc = vocabulario(semilla)
    azar = random.Random(semilla)
    raf = cantada()
    verdad = [(a, b, frase(azar, voc)) for a, b in raf]
    ls = [(a - desfase, texto) for a, _, texto in verdad]
    return Encontrada(parsear_lrc(lrc(ls)), 180.0), envolvente(raf), verdad, voc


def test_si_el_texto_oido_la_confirma_se_acepta_y_el_resultado_lo_dice():
    letra, boca, verdad, voc = cancion_con_voz()
    oidas = lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6)
    al = alinear(letra, boca, 180_000, oidas)
    assert abs(al.desfase_s - 2.2) <= 0.1 and al.contraste is not None and al.contraste.veredicto == lo.CONFIRMA, al.contraste
    assert len(al.lineas) == 30


def test_si_la_segunda_senal_falla_vale_la_voz_sola_y_se_deja_en_el_log(monkeypatch, caplog):
    """Una ayuda nunca echa a perder la letra que la voz sí acepta."""
    letra, boca, verdad, voc = cancion_con_voz()

    def falla(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(lo, "contrastar", falla)
    with caplog.at_level("ERROR", logger="vtshow.cocina"):
        al = alinear(letra, boca, 180_000, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6))
    assert abs(al.desfase_s - 2.2) <= 0.1 and al.contraste is None and len(al.lineas) == 30
    assert "segunda señal" in caplog.text and "boom" in caplog.text



def test_si_el_texto_oido_desmiente_el_desfase_de_la_voz_los_tiempos_salen_de_lo_oido():
    """La voz acepta con +2.2 s (puntaje y pico de sobra), pero lo que Whisper oyó cae 8 s más allá: manda lo oído."""
    letra, boca, verdad, voc = cancion_con_voz()
    desplazadas = [Oida(o.inicio_s + 8.0, o.fin_s + 8.0, o.texto) for o in lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6)]
    sin = alinear(letra, boca, 180_000)                             # sin el oído: se acepta, como siempre
    assert abs(sin.desfase_s - 2.2) <= 0.1 and sin.contraste is None and sin.modo == VOZ
    al = alinear(letra, boca, 180_000, desplazadas)
    assert al.modo == TEXTO and al.contraste.veredicto == lo.CONTRADICE and abs(al.desfase_s - 10.2) <= 1.5, al.desfase_s


def test_aunque_la_voz_encaje_una_letra_de_otra_cancion_no_pasa():
    letra, boca, _, _ = cancion_con_voz()
    voc = vocabulario(77)
    otra = [(a, b, frase(random.Random(k), voc)) for k, (a, b) in enumerate(cantada())]     # se canta otra cosa
    oidas = lo_que_oyo_whisper(otra, 9, voc, acierto=0.6)
    assert alinear(letra, boca, 180_000).modo == VOZ, "la voz sola la aceptaría"
    with pytest.raises(LetraRechazada, match="lo que Whisper oyó es otra cosa"):
        alinear(letra, boca, 180_000, oidas)


def test_lo_oido_dentro_de_la_letra_dice_que_es_ella_y_lo_de_otra_cancion_que_es_otra():
    voc, voc_ajena = vocabulario(8), vocabulario(508)
    verdad, ajena = letra_inventada(8, voc), letra_inventada(508, voc_ajena)
    oidas = lo_que_oyo_whisper(verdad, 9, voc, acierto=0.45)
    corrida = [(t + 40.0, texto) for t, texto in como_lrc(verdad)]          # sin mirar las horas: vale para un cover
    suya, otra = lo.emparejar(corrida, oidas), lo.emparejar(como_lrc(ajena), oidas)
    assert suya.es_esta_letra and not suya.es_otra_letra and suya.cobertura >= lo.COBERTURA_MIN
    assert otra.es_otra_letra and not otra.es_esta_letra and otra.cobertura < lo.COBERTURA_AJENA


def test_una_palabra_suelta_que_coincide_no_cuenta():
    voc, ajeno = vocabulario(8), vocabulario(508)
    verdad, azar = letra_inventada(8, voc), random.Random(8)
    oidas = [Oida(a, b, " ".join([texto.split()[0]] + [azar.choice(ajeno) for _ in range(5)])) for a, b, texto in verdad]
    e = lo.emparejar(como_lrc(verdad), oidas)
    assert e.palabras >= 100 and e.cobertura < lo.COBERTURA_AJENA, e


def test_con_poco_oido_no_se_dice_que_sea_otra_letra():
    voc = vocabulario(8)
    e = lo.emparejar(como_lrc(letra_inventada(8, voc)), [Oida(20.0, 23.0, "tres palabras sueltas")])
    assert not e.es_otra_letra and not e.es_esta_letra


def test_con_poco_oido_o_sin_oido_vale_solo_la_voz_como_antes():
    letra, boca, verdad, voc = cancion_con_voz()
    poco = [Oida(20.0, 23.0, "tres palabras sueltas")]
    for oidas in (None, [], poco):
        al = alinear(letra, boca, 180_000, oidas)
        assert abs(al.desfase_s - 2.2) <= 0.1 and len(al.lineas) == 30
    assert alinear(letra, boca, 180_000, poco).contraste.veredicto == lo.SIN_DATOS



def test_si_la_voz_la_rechaza_pero_lo_oido_esta_en_ella_se_usa_con_los_tiempos_de_lo_oido():
    voc = vocabulario(3)
    azar = random.Random(3)
    raf = cantada()
    verdad = [(a, b, frase(azar, voc)) for a, b in raf]
    # otra versión: dentro de cada estrofa los tiempos cuadran, pero de una estrofa a otra el desfase cambia
    otra = [(a - (12.0, 3.5, -7.5)[k // 10], texto) for k, (a, _, texto) in enumerate(verdad)]
    letra = Encontrada(parsear_lrc(lrc(otra)), 180.0)
    boca = envolvente(raf, sucio=0.15)
    oidas = [Oida(a, b, texto) for a, b, texto in verdad]                       # se oye donde de verdad se canta
    assert evaluar(letra, boca, 180_000).rechazo, "sin lo oído, los tiempos del LRC no se creen"
    ev = evaluar(letra, boca, 180_000, oidas)
    assert ev.rechazo_voz and ev.rechazo is None and ev.modo == TEXTO, ev
    al = alinear(letra, boca, 180_000, oidas)
    cerca = [min(abs(x["inicio"] - a) for a, _, t in verdad if t == x["texto"]) for x in al.lineas]
    assert len(al.lineas) >= 25 and sum(c <= 1.5 for c in cerca) >= 0.85 * len(cerca), (len(al.lineas), cerca)


def test_evaluar_nunca_levanta_y_dice_todos_los_numeros():
    letra, boca, verdad, voc = cancion_con_voz()
    ev = evaluar(letra, boca, 180_000, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6))
    assert ev.rechazo is None and ev.rechazo_voz is None and abs(ev.desfase_s - 2.2) <= 0.1
    assert ev.puntaje >= 0.4 and ev.pico >= 6 and min(ev.mitades) >= 0.3 and ev.contraste.veredicto == lo.CONFIRMA
    roto = evaluar(letra, {"paso_ms": 20, "niveles": "AAAA"}, 180_000)
    assert roto.rechazo and "no sirve para validarla" in roto.rechazo and roto.contraste is None
    assert evaluar(letra, envolvente([]), 180_000).rechazo.startswith("la voz casi no tiene")


# ── en el adaptador ──────────────────────────────────────────────────

def lo_oido_en_archivo(tmp_path, monkeypatch, oidas):
    ruta = tmp_path / "oido.json"
    ruta.write_text(json.dumps([{"inicio": o.inicio_s, "fin": o.fin_s, "texto": o.texto} for o in oidas]), encoding="utf-8")
    monkeypatch.setenv("COCINA_FALSA_OIDO", str(ruta))


def test_en_la_entrega_lo_que_whisper_oyo_confirma_la_letra_de_internet_y_se_avisa(nucleo, p, raiz, cliente, monkeypatch, tmp_path):
    letra, _, verdad, voc = cancion_con_voz(desfase=1.7)
    lo_oido_en_archivo(tmp_path, monkeypatch, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6))
    cid = pedir(p, titulo="Amor eterno", artista="Alguien")
    entregar(raiz, cliente, nucleo, monkeypatch, LetrasFalsas(letra))
    assert cancion(p, cid)["estado"] == "lista"
    assert [x["texto"] for x in lineas_de(p, cid)] == [c for _, _, t in verdad for c in cortar(t)], "las 30, en pedazos"
    avisos = alarmas(p)
    assert any("30 líneas alineadas con la voz (desfase +1.70 s); lo que Whisper oyó la confirma (coincide " in a for a in avisos), avisos



def test_en_la_entrega_si_lo_oido_cae_en_otro_sitio_la_letra_de_internet_se_pone_donde_se_oye(nucleo, p, raiz, cliente,
                                                                                         monkeypatch, tmp_path):
    letra, _, verdad, voc = cancion_con_voz(desfase=1.7)
    oido = [Oida(o.inicio_s + 8.0, o.fin_s + 8.0, o.texto) for o in lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6)]
    lo_oido_en_archivo(tmp_path, monkeypatch, oido)
    cid = pedir(p, titulo="Amor eterno", artista="Alguien")
    entregar(raiz, cliente, nucleo, monkeypatch, LetrasFalsas(letra))
    ls = lineas_de(p, cid)
    assert cancion(p, cid)["estado"] == "lista" and {x["texto"] for x in ls} <= {c for _, _, t in verdad for c in cortar(t)}
    assert abs(ls[0]["inicio_ms"] - (verdad[0][0] + 8.0) * 1000) <= 1600, ls[0]
    assert any("con los tiempos puestos según lo que Whisper oyó" in a for a in alarmas(p)), alarmas(p)


def test_en_la_entrega_con_poco_oido_el_aviso_no_habla_del_texto(nucleo, p, raiz, cliente, monkeypatch):
    cid = pedir(p, titulo="Amor eterno", artista="Alguien")
    entregar(raiz, cliente, nucleo, monkeypatch, LetrasFalsas(letra_de(cantada(), desfase=1.7)))
    avisos = [a for a in alarmas(p) if "letra de internet (LRCLIB)" in a]
    assert avisos and all("Whisper" not in a for a in avisos), avisos
    assert len(lineas_de(p, cid)) == 30
