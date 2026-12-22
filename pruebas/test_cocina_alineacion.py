"""Los tiempos de la letra contra la voz ORIGINAL (alineación forzada, #60) y las líneas largas en pedazos cortos.
Las letras son palabras inventadas; el alineador de stable-ts es de mentiras (aquí no hay modelo)."""
import json
import sys
from pathlib import Path

import pytest

from vtshow.cocina import alinear_voz, partir
from vtshow.cocina.adaptador import Adaptador
from vtshow.cocina.alinear_trabajador import palabras_por_linea
from vtshow.cocina.alinear_voz import AlineacionFallida, Alineador, Palabra
from vtshow.cocina.letra_internet import FORZADA, VOZ, LetraRechazada, alinear
from vtshow.cocina.letra_oida import Oida
from vtshow.cocina.revision import revisar

from cocina_comun import adaptador, config, pedir
from test_cocina_adaptador import alarmas, cancion, cliente, raiz  # noqa: F401  (fixtures)
from test_cocina_letra_internet import LetrasFalsas, lineas_de
from test_cocina_letra_oida import cancion_con_voz, lo_oido_en_archivo, lo_que_oyo_whisper


def como_palabras(texto: str, inicio: float, dura: float) -> list[Palabra]:
    """Lo que daría el alineador para una línea que se canta de `inicio` en `dura` s, palabra por palabra."""
    ps = texto.split()
    return [Palabra(inicio + dura * k / len(ps), inicio + dura * (k + 1) / len(ps), len(w) + 1) for k, w in enumerate(ps)]


def perfecto(verdad, corrimiento=0.0, excepto=None):
    """Un alineador que pone cada línea donde de verdad se canta (con `excepto`: {línea: inicio, dura} mal puestas)."""
    def forzar(textos):
        assert textos == [t for _, _, t in verdad], "le llega TODA la letra, en orden"
        out = []
        for n, (a, b, t) in enumerate(verdad):
            ini, dura = (excepto or {}).get(n, (a + corrimiento, b - a))
            out.append(como_palabras(t, ini, dura))
        return out
    return forzar


# ── dentro de `alinear` ──────────────────────────────────────────────

def test_los_tiempos_salen_de_la_voz_original_y_no_del_lrc():
    letra, boca, verdad, voc = cancion_con_voz()
    al = alinear(letra, boca, 180_000, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6), perfecto(verdad, 0.1))
    assert al.modo == FORZADA and al.aviso == "" and len(al.lineas) == 30
    assert all(abs(x["inicio"] - (a + 0.1)) < 0.01 for x, (a, _, _) in zip(al.lineas, verdad))
    assert all(x["fin"] <= y["inicio"] for x, y in zip(al.lineas, al.lineas[1:]))
    assert al.lineas[0]["palabras"][0][:2] == [0, pytest.approx(verdad[0][0] + 0.1)]


def test_lo_amontonado_lo_que_no_tiene_voz_y_lo_lejos_de_donde_se_oyo_se_quita():
    letra, boca, verdad, voc = cancion_con_voz()
    oidas = [Oida(a, b, t) for a, b, t in verdad]      # aquí Whisper oyó todo, cada línea en su sitio
    mal = {3: (verdad[3][0], 0.05),                    # amontonada: no dura nada
           7: (verdad[6][0] + 0.1, 3.0),               # encima de la anterior
           0: (12.0, 3.0),                             # donde nadie canta (antes de que empiece la voz)
           **{n: (verdad[n][0] + 20.0, 3.0) for n in range(20, 30)}}      # 20 s después de donde se oyen
    al = alinear(letra, boca, 180_000, oidas, perfecto(verdad, excepto=mal))
    assert [x["texto"] for x in al.lineas] == [t for n, (_, _, t) in enumerate(verdad) if n not in mal]


def test_si_la_alineacion_no_logra_colocar_la_letra_se_descarta():
    letra, boca, verdad, voc = cancion_con_voz()

    def amontona(textos):
        return [como_palabras(t, 20.0, 0.1) for t in textos]
    with pytest.raises(LetraRechazada, match="solo se pudieron colocar . de 30"):
        alinear(letra, boca, 180_000, lo_que_oyo_whisper(verdad, 9, voc), amontona)


def test_la_alineacion_no_decide_si_la_letra_es_de_la_cancion():
    letra, boca, verdad, voc = cancion_con_voz()
    otra, _, ajena, _ = cancion_con_voz(semilla=55)
    llamadas = []
    with pytest.raises(LetraRechazada):
        alinear(otra, boca, 180_000, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6), llamadas.append)
    assert not llamadas, "a una letra ajena ni se le buscan tiempos"


def test_si_no_se_puede_alinear_quedan_los_tiempos_aproximados_y_se_dice():
    letra, boca, verdad, voc = cancion_con_voz()

    def falla(textos):
        raise AlineacionFallida("no está la voz original separada")
    al = alinear(letra, boca, 180_000, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6), falla)
    assert al.modo == VOZ and len(al.lineas) == 30 and "no está la voz original" in al.aviso


# ── el programa aparte ───────────────────────────────────────────────

def test_las_palabras_alineadas_se_reparten_entre_sus_lineas_sin_texto():
    lineas = ["uno  dos", "", "tres", "cuatro cinco"]
    palabras = [(1.0, 1.5, " uno"), (1.5, 2.0, " dos"), (3.0, 4.0, " tres"), (5.0, 5.5, " cua"), (5.5, 6.0, "tro"), (6.0, 7.0, " cinco")]
    r = palabras_por_linea(lineas, palabras)
    assert [[p[0] for p in linea] for linea in r] == [[1.0, 1.5], [], [3.0], [5.0, 5.5, 6.0]]
    assert [p[2] for p in r[3]] == [4, 3, 6]
    with pytest.raises(ValueError):
        palabras_por_linea(lineas, palabras[:2])


STABLE_DE_MENTIRAS = '''
import token                                   # el de la biblioteca estándar, no el de vtshow/cocina
assert hasattr(token, "tok_name")
from types import SimpleNamespace as N

class Modelo:
    def align(self, audio, texto, *, language, original_split, verbose):
        assert language == "es" and original_split is True and verbose is None
        assert audio == "muestras de vocals.wav", "a stable-ts le llegan muestras, no una ruta (con ruta pide ffmpeg)"
        print("ruido de la biblioteca")
        palabras, t = [], 1.0
        for linea in texto.split("\\n"):
            for w in linea.split():
                palabras.append(N(start=t, end=t + 0.5, word=" " + w))
                t += 1.0
        return N(segments=[N(words=palabras)])

def load_faster_whisper(modelo, **kw):
    assert kw == {"device": "cpu", "compute_type": "int8"}
    if modelo == "roto":
        raise OSError("aquí podría venir texto de la letra")
    return Modelo()
'''


def bibliotecas_de_mentiras(carpeta) -> None:
    """`stable_whisper` y `faster_whisper` de mentiras en `carpeta`, para ponerla en PYTHONPATH."""
    (carpeta / "stable_whisper.py").write_text(STABLE_DE_MENTIRAS, encoding="utf-8")
    (carpeta / "faster_whisper").mkdir()
    (carpeta / "faster_whisper" / "__init__.py").write_text("", encoding="utf-8")
    (carpeta / "faster_whisper" / "audio.py").write_text(
        "import os\n\ndef decode_audio(ruta, sampling_rate):\n    assert sampling_rate == 16000\n"
        "    if os.environ.get('PYAV_DE_OTRA_VERSION'):\n        raise TypeError('open() got an unexpected keyword')\n"
        "    return f'muestras de {os.path.basename(ruta)}'\n", encoding="utf-8")


@pytest.fixture()
def stable(tmp_path, monkeypatch):
    bibliotecas_de_mentiras(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    voz = tmp_path / "vocals.wav"
    voz.write_bytes(b"RIFF")
    return voz


def test_el_alineador_corre_aparte_y_regresa_las_palabras_de_cada_linea(stable):
    r = Alineador(sys.executable)(stable, ["canción número uno", "ñandú"])
    assert [[(p.inicio_s, p.largo) for p in linea] for linea in r] == [[(1.0, 8), (2.0, 7), (3.0, 4)], [(4.0, 6)]]


@pytest.mark.parametrize("caso, motivo", [("sin_voz", "no está la voz original"), ("roto", r"el alineador falló \(OSError\)"),
                                          ("sin_python", "no pude correr el alineador"), ("lento", "no pude correr el alineador")])
def test_cuando_el_alineador_no_puede_lo_dice_sin_la_letra(stable, caso, motivo):
    a = {"sin_voz": Alineador(sys.executable), "roto": Alineador(sys.executable, modelo="roto"),
         "sin_python": Alineador(str(stable.parent / "no-hay-python")), "lento": Alineador(sys.executable, espera_s=0.001)}[caso]
    voz = stable.parent / "otra.wav" if caso == "sin_voz" else stable
    with pytest.raises(AlineacionFallida, match=motivo) as e:
        a(voz, ["palabra secreta"])
    assert "secreta" not in str(e.value) and "texto de la letra" not in str(e.value)


def test_la_letra_viaja_por_la_entrada_y_no_en_los_argumentos(stable, monkeypatch):
    visto = {}

    def corre(argumentos, **kw):
        visto.update(argumentos=argumentos, **kw)
        raise OSError("no")
    monkeypatch.setattr(alinear_voz.subprocess, "run", corre)
    with pytest.raises(AlineacionFallida):
        Alineador("py")(stable, ["palabra secreta"])
    assert visto["argumentos"] == ["py", str(alinear_voz.TRABAJADOR)]
    assert "palabra secreta" in json.loads(visto["input"])["lineas"]


# ── las líneas largas ────────────────────────────────────────────────

def test_una_linea_corta_no_se_toca():
    assert partir.cortar("apenas unas palabras") == ["apenas unas palabras"] and partir.cortar("") == []


def test_una_larga_se_corta_en_la_coma_en_pedazos_que_caben_y_sin_perder_nada():
    texto = "kalu mira tove desde la orilla del agua, y nadie supo nunca lo que dijo"
    pedazos = partir.cortar(texto)
    assert pedazos == ["kalu mira tove desde la orilla del agua,", "y nadie supo nunca lo que dijo"]


@pytest.mark.parametrize("semilla", range(20))
def test_nunca_pasa_del_maximo_ni_deja_una_palabra_sola(semilla):
    import random
    azar = random.Random(semilla)
    ps = ["".join(azar.choice("aeioumnrst") for _ in range(azar.randint(1, 9))) for _ in range(azar.randint(10, 40))]
    pedazos = partir.cortar(" ".join(ps))
    assert " ".join(pedazos).split() == ps
    assert all(len(x) <= partir.MAX_PEDAZO and len(x.split()) >= 2 for x in pedazos), pedazos


def test_una_palabra_mas_larga_que_el_maximo_va_sola():
    assert partir.cortar("a" * 60 + " y ya") == ["a" * 60, "y ya"]


def test_entre_dos_cortes_posibles_prefiere_el_que_no_deja_colgando_un_articulo():
    pedazos = partir.cortar("morelia camina despacio por la montaña azul del norte")
    assert pedazos == ["morelia camina despacio", "por la montaña azul del norte"], "y no «…despacio por»"


def test_cada_pedazo_empieza_cuando_se_canta_su_primera_palabra():
    texto = "kalu mira tove desde la orilla del agua, y nadie supo nunca lo que dijo"
    marcas, pos = [], 0
    for k, w in enumerate(texto.split()):
        t = 10.0 + k + (5.0 if k >= 8 else 0.0)                         # una pausa antes de «y»
        marcas.append([pos, t, t + 0.9])
        pos += len(w) + 1
    r = partir.partir(texto, 10.0, 30.0, marcas)
    assert [(x["inicio"], x["fin"]) for x in r] == [(10.0, 23.0), (23.0, 30.0)]


def test_donde_la_voz_hace_una_pausa_es_mejor_cortar_que_en_medio():
    texto = "morelia camina despacio tulemo sagodi bamira catena norvi delta"
    marcas, pos, t = [], 0, 10.0
    for k, w in enumerate(texto.split()):
        t += 1.5 if k == 3 else 0.0                                     # respira antes de «tulemo»
        marcas.append([pos, t, t + 0.5])
        pos, t = pos + len(w) + 1, t + 0.5
    r = partir.partir(texto, 10.0, 20.0, marcas)
    assert r[0]["texto"] == "morelia camina despacio" and r[1]["inicio"] == 13.0, r
    assert partir.cortar(texto)[0] != "morelia camina despacio", "sin la pausa se cortaría por el largo parejo"


def test_sin_tiempos_por_palabra_se_reparte_por_letras_y_en_orden():
    texto = " ".join(["palabra"] * 20)
    r = partir.partir(texto, 0.0, 16.0)
    assert len(r) == 4 and r[0]["inicio"] == 0.0 and r[-1]["fin"] == 16.0
    assert all(abs((x["fin"] - x["inicio"]) - 4.0) < 0.3 for x in r), r
    corta = partir.partir(texto, 0.0, 0.5, [[0, 0.0, 0.1], [8, 9.0, 9.1]])
    assert all(a["inicio"] < a["fin"] == b["inicio"] for a, b in zip(corta, corta[1:]))


def lineas(*datos):
    return [{"inicio": a, "fin": b, "texto": t} for a, b, t in datos]


@pytest.mark.parametrize("antes, despues", [
    # se queda hasta que entra la siguiente
    ([(1.0, 1.3, "uno"), (5.0, 7.0, "dos")], [(1.0, 2.0, "uno"), (5.0, 7.0, "dos")]),
    # no hay sitio después: se adelanta en el silencio de antes
    ([(1.0, 2.0, "uno"), (4.0, 4.3, "dos"), (4.3, 7.0, "tres")], [(1.0, 2.0, "uno"), (3.3, 4.3, "dos"), (4.3, 7.0, "tres")]),
    # pegada por los dos lados: se junta con la siguiente
    ([(1.0, 4.0, "uno"), (4.0, 4.3, "dos"), (4.3, 7.0, "tres")], [(1.0, 4.0, "uno"), (4.0, 7.0, "dos tres")]),
    # con la siguiente no cabe: con la anterior
    ([(1.0, 4.0, "uno"), (4.0, 4.3, "dos"), (4.3, 7.0, "t" * 44)], [(1.0, 4.3, "uno dos"), (4.3, 7.0, "t" * 44)]),
    # no cabe con ninguna: le pide lo que le falta a la anterior, que ya se leyó
    ([(1.0, 4.0, "u" * 44), (4.0, 4.3, "dos"), (4.3, 7.0, "t" * 44)],
     [(1.0, 3.3, "u" * 44), (3.3, 4.3, "dos"), (4.3, 7.0, "t" * 44)]),
    # la anterior no tiene de sobra: entra un poco más tarde la que viene
    ([(1.0, 2.0, "u" * 44), (2.0, 2.3, "dos"), (2.3, 7.0, "t" * 44)],
     [(1.0, 2.0, "u" * 44), (2.0, 3.0, "dos"), (3.0, 7.0, "t" * 44)]),
    # nadie tiene de sobra: se queda como está
    ([(1.0, 2.0, "u" * 44), (2.0, 2.3, "dos"), (2.3, 3.3, "t" * 44)],
     [(1.0, 2.0, "u" * 44), (2.0, 2.3, "dos"), (2.3, 3.3, "t" * 44)]),
    # la última se queda su segundo
    ([(9.0, 9.3, "fin")], [(9.0, 10.0, "fin")]),
])
def test_ningun_pedazo_pasa_como_un_destello(antes, despues):
    assert partir.en_pedazos(lineas(*antes)) == lineas(*despues)


def test_los_pedazos_de_una_larga_duran_al_menos_un_segundo_aunque_las_marcas_vengan_amontonadas():
    texto = " ".join(["palabra"] * 15)
    r = partir.partir(texto, 0.0, 9.0, [[p, 0.0, 0.1] for p in range(0, len(texto), 8)])
    assert len(r) == 3 and all(x["fin"] - x["inicio"] >= 1.0 for x in r), r


def test_la_comprobacion_lee_un_audio_de_verdad_no_solo_importa(stable, monkeypatch):
    Alineador(sys.executable).probar()                              # sin modelo: el de mentiras «roto» no estorba
    Alineador(sys.executable, modelo="roto").probar()
    monkeypatch.setenv("PYAV_DE_OTRA_VERSION", "1")
    with pytest.raises(AlineacionFallida, match=r"el alineador falló \(TypeError\)"):
        Alineador(sys.executable).probar()


def test_cocina_revisar_dice_si_el_alineador_lee_audio(stable, raiz, monkeypatch):
    cfg = config(raiz, alineador_python=sys.executable)

    def linea():
        return next((ok, t) for ok, t in revisar(cfg, None, None) if "alineador" in t)
    assert linea() == (True, f"alineador de la letra listo (importa y lee audio): {sys.executable}")
    monkeypatch.setenv("PYAV_DE_OTRA_VERSION", "1")
    ok, texto = linea()
    assert not ok and "no sirve" in texto and "TypeError" in texto and "docs/cocina-pc.md" in texto


def test_en_pedazos_respeta_la_forma_de_la_cocina_y_deja_pasar_lo_raro():
    larga = {"inicio": 1, "fin": 9, "texto": " ".join(["palabra"] * 10)}
    raras = [None, {"texto": larga["texto"]}, {"inicio": "1", "fin": 2, "texto": larga["texto"]},
             {"inicio": 3, "fin": 3, "texto": larga["texto"]}]
    r = partir.en_pedazos({"idioma": "es", "lineas": [larga, *raras]})
    assert r["idioma"] == "es" and len(r["lineas"]) == 2 + 4 and r["lineas"][2:] == raras
    assert partir.en_pedazos([larga])[0]["inicio"] == 1 and partir.en_pedazos(None) is None
    assert partir.en_pedazos({"lineas": 7}) == {"lineas": 7}


# ── de punta a punta, en el adaptador ────────────────────────────────

def test_en_la_entrega_los_tiempos_son_los_de_la_voz_original_de_ese_trabajo(nucleo, p, raiz, cliente, monkeypatch, tmp_path):
    letra, _, verdad, voc = cancion_con_voz(desfase=1.7)
    lo_oido_en_archivo(tmp_path, monkeypatch, lo_que_oyo_whisper(verdad, 9, voc, acierto=0.6))
    cid = pedir(p, titulo="Amor eterno", artista="Alguien")
    pedidos = []

    def alineador(voz, textos):
        pedidos.append(voz)
        return perfecto(verdad, 0.2)(textos)
    monkeypatch.setenv("COCINA_FALSA", "guia-cantada")
    a = adaptador(raiz, cliente, letras=LetrasFalsas(letra), alineador=alineador)
    a.servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista"
    ls = lineas_de(p, cid)
    assert abs(ls[0]["inicio_ms"] - (verdad[0][0] + 0.2) * 1000) <= 5 and all(len(x["texto"]) <= 44 for x in ls)
    assert pedidos == [a.cfg.ruta_voz_original(1001)] and pedidos[0].name == "vocals.wav"
    assert any("30 líneas, alineadas con la voz original" in x for x in alarmas(p)), alarmas(p)


def test_el_alineador_se_arma_solo_si_la_configuracion_dice_con_que_python(raiz, cliente):
    assert adaptador(raiz, cliente).alineador is None
    a = adaptador(raiz, cliente)
    cfg = a.cfg.model_copy(update={"alineador_python": "py", "alineador_modelo": "medium"})
    assert Adaptador(cfg, cliente, a.metadatos).alineador == Alineador("py", "medium")
