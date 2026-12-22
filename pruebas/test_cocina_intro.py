"""#173: no cocinar (ni entregar) un video con un intro que no es la canción.

El caso: la cocina bajó el video musical, que abre con un diálogo; la transcripción lo metió a la letra y la canción
salió mal de punta a punta.
"""
import json
import random

import httpx
import pytest

from vtshow.cocina import fuente, intro, letra_oida
from vtshow.cocina.fuente import Candidato
from vtshow.cocina.letra_internet import Encontrada, Entrada, LetrasLRCLIB, Referencia

from cocina_comun import MetadatosFalsos, adaptador, pedir
from test_cocina_adaptador import cliente, raiz  # noqa: F401  (fixtures)

AUDIO, VIDEO, OTRO = "aaaaaaaaaaa", "vvvvvvvvvvv", "ooooooooooo"


def cand(titulo, vid, dur=200.0, canal="Artista"):
    return Candidato(vid, titulo, canal, dur)


# ── qué video se elige ─────────────────────────────────────────────

VIDEO_OFICIAL = cand("Artista - Amor eterno (Video Oficial)", VIDEO, 240.0)
EL_AUDIO = cand("Artista - Amor eterno (Audio)", AUDIO, 180.0)


def test_el_audio_le_gana_al_video_oficial_aunque_el_video_se_vea_mas_oficial():
    assert fuente.puntuar("Amor eterno", "Artista", VIDEO_OFICIAL) > fuente.puntuar("Amor eterno", "Artista", EL_AUDIO)
    assert fuente.elegir("Amor eterno", "Artista", [VIDEO_OFICIAL, EL_AUDIO]).id == AUDIO


def test_un_video_con_la_letra_no_cuenta_como_video_clip():
    assert not fuente.es_video_clip(cand("Amor eterno (Video Lyric Oficial)", AUDIO))
    assert fuente.es_video_clip(cand("Amor eterno [MV]", AUDIO))


def test_entre_dos_oficiales_gana_la_que_dura_como_la_grabacion():
    larga, justa = cand("Amor eterno", OTRO, 260.0, "Artista - Topic"), cand("Amor eterno", AUDIO, 182.0, "Artista - Topic")
    assert fuente.elegir("Amor eterno", "Artista", [larga, justa]).id == OTRO
    assert fuente.elegir("Amor eterno", "Artista", [larga, justa], duraciones=(180.0,)).id == AUDIO


def test_si_solo_salio_el_video_se_pregunta_por_el_audio():
    class PorConsulta(MetadatosFalsos):
        def buscar(self, consulta, cuantos):
            self.consultas.append(("buscar", consulta))
            return [EL_AUDIO] if consulta.endswith(" audio") else [VIDEO_OFICIAL]

    m = PorConsulta()
    assert fuente.resolver("Amor eterno", "Artista", None, m).id == AUDIO
    assert [c for _, c in m.consultas] == ["Artista Amor eterno", "Artista Amor eterno audio"]


def test_el_video_sirve_si_no_hay_otra_cosa():
    m = MetadatosFalsos(resultados=[VIDEO_OFICIAL])
    assert fuente.resolver("Amor eterno", "Artista", None, m).id == VIDEO


def test_si_la_pregunta_por_el_audio_falla_se_queda_con_lo_que_habia():
    class SoloUna(MetadatosFalsos):
        def buscar(self, consulta, cuantos):
            if consulta.endswith(" audio"):
                raise fuente.FuenteNoDisponible("sin red")
            return [VIDEO_OFICIAL]

    assert fuente.resolver("Amor eterno", "Artista", None, SoloUna()).id == VIDEO


def test_un_link_que_ya_se_rechazo_se_cambia_por_una_busqueda():
    m = MetadatosFalsos(resultados=[EL_AUDIO])
    c = fuente.resolver("Amor eterno", "Artista", f"https://youtu.be/{VIDEO}", m, evitar=frozenset({VIDEO}))
    assert c.id == AUDIO and all(x[0] == "buscar" for x in m.consultas)
    with pytest.raises(fuente.NoEncontrada):
        fuente.resolver("Amor eterno", "Artista", None, m, evitar=frozenset({AUDIO}))


# ── la revisión de lo cocinado ─────────────────────────────────────

def _palabras_al_azar(n, semilla):
    azar = random.Random(semilla)
    return ["".join(azar.choice("bcdfglmnprstvz") + azar.choice("aeiou") for _ in range(4)) for _ in range(n)]


def letra(dura_s=150.0, semilla=1) -> Encontrada:
    """24 líneas de cuatro palabras que no se parecen entre sí, una cada 5 s desde el segundo 10."""
    w = _palabras_al_azar(96, semilla)
    return Encontrada([Entrada(10.0 + 5 * k, " ".join(w[4 * k:4 * k + 4])) for k in range(24)], dura_s)


def oido(lineas: Encontrada, desfase=0.0) -> list[dict]:
    return [{"inicio": e.inicio_s + desfase, "fin": e.inicio_s + desfase + 3.5, "texto": e.texto} for e in lineas.entradas]


def dialogo(n=10, semilla=9) -> list[dict]:
    w = _palabras_al_azar(4 * n, semilla)
    return [{"inicio": 1.0 + 2.5 * k, "fin": 3.0 + 2.5 * k, "texto": " ".join(w[4 * k:4 * k + 4])} for k in range(n)]


def motivo(oidas, dura_s=180.0, letras=None, duraciones=(150.0, 150.0, 149.0)):
    ref = Referencia(duraciones, (letra(),) if letras is None else letras)
    return intro.sobra_al_principio(ref, dura_s, letra_oida.oidas_de(oidas))


def test_la_letra_que_se_oye_tarde_delata_el_intro():
    assert "30 s más tarde" in motivo(oido(letra(), desfase=30.0))


def test_un_dialogo_al_principio_que_no_esta_en_la_letra_delata_el_intro():
    assert "algo que no está en la letra" in motivo(dialogo())


def test_si_sobra_al_final_pero_la_letra_cae_donde_debe_se_acepta():
    assert motivo(oido(letra()), dura_s=200.0) is None


def test_si_dura_como_la_grabacion_no_se_juzga():
    assert motivo(dialogo(), dura_s=160.0) is None


def test_sin_letra_con_que_comparar_o_sin_haber_oido_nada_no_se_juzga():
    assert motivo(dialogo(), letras=()) is None
    assert motivo([]) is None
    assert motivo(dialogo(n=1)) is None


def test_cuadrar_con_cualquiera_de_las_versiones_conocidas_basta():
    otra = Encontrada([Entrada(e.inicio_s + 30, e.texto) for e in letra().entradas], 180.0)
    assert motivo(oido(letra(), desfase=30.0), letras=(letra(), otra)) is None


def test_la_referencia_junta_las_grabaciones_de_esa_cancion_y_ninguna_mas():
    lrc = "\n".join(f"[{(10 + 5 * k) // 60:02d}:{(10 + 5 * k) % 60:02d}.00] verso {k}" for k in range(20))

    def r(dura, nombre="Amor eterno", artista="Artista", sync=lrc):
        return {"trackName": nombre, "artistName": artista, "duration": dura, "syncedLyrics": sync}

    filas = [r(150), r(152, sync=None), r(240), r(151), r(90, nombre="Otra cosa"), r(90, artista="Nadie"), r(None)]
    http = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, json=filas)))
    ref = LetrasLRCLIB(cliente=http, espera_s=0).referencia("Amor eterno", "Artista")
    assert sorted(ref.duraciones) == [150, 151, 152, 240] and ref.tipica_s == 151.5
    assert [x.duracion_s for x in ref.letras] == [151, 150, 240], "las de duración más típica primero"


# ── de punta a punta, en el adaptador ──────────────────────────────

class Grabaciones:
    def buscar(self, titulo, artista, duracion_s):
        return None

    def candidatas(self, titulo, artista, duracion_s):
        return [letra()]

    def referencia(self, titulo, artista):
        return Referencia((150.0, 150.0), (letra(),))


class DosFuentes(MetadatosFalsos):
    """El link del manager es el video; la búsqueda encuentra además el audio."""

    def __init__(self, resultados):
        super().__init__(ver=VIDEO_OFICIAL, resultados=resultados)


def cocinar(nucleo, p, raiz, cliente, monkeypatch, oidos: dict, resultados):
    ruta = raiz / "oido.json"
    ruta.write_text(json.dumps(oidos), encoding="utf-8")
    monkeypatch.setenv("COCINA_FALSA_OIDO", str(ruta))
    cid = pedir(p, url=f"https://youtu.be/{VIDEO}")
    a = adaptador(raiz, cliente, DosFuentes(resultados), letras=Grabaciones())
    a.servir(una_vez=True)
    return cid, dict(p.db.uno("SELECT * FROM canciones WHERE id = ?", (cid,)))


def avisos(p) -> str:
    return " | ".join(a["mensaje"] for a in p.db.todos("SELECT mensaje FROM alarmas"))


def test_la_fuente_con_intro_no_llega_a_lista_y_se_cocina_la_otra(nucleo, p, raiz, cliente, monkeypatch):
    cid, c = cocinar(nucleo, p, raiz, cliente, monkeypatch,
                     {VIDEO: dialogo() + oido(letra(), desfase=30.0), AUDIO: oido(letra())}, [EL_AUDIO])
    assert c["estado"] == "lista"
    assert (raiz / "recibido.txt").read_text(encoding="utf-8").endswith(AUDIO), "lo entregado salió del audio"
    textos = [x["texto"] for x in p.db.todos("SELECT texto FROM letras WHERE cancion_id = ? ORDER BY n", (cid,))]
    assert textos and textos[0] == letra().entradas[0].texto, "nada del diálogo"
    assert "se cocinó de la fuente 2" in avisos(p)
    assert (raiz / "canciones" / "cancion-1001-letra.json.descartada").exists()
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists()


def test_si_ninguna_fuente_sirve_no_queda_lista_y_se_pide_el_link(nucleo, p, raiz, cliente, monkeypatch):
    _, c = cocinar(nucleo, p, raiz, cliente, monkeypatch,
                   {VIDEO: dialogo(), AUDIO: dialogo(semilla=11)}, [EL_AUDIO])
    assert c["estado"] == "espera_link" and c["archivo_ref"] is None
    t = nucleo.anfitrion.db.uno("SELECT estado, error FROM trabajos_cocina")
    assert t["estado"] == "fallida" and t["error"] == "no_encontrada"
    assert "mándame el link" in avisos(p)


def test_si_no_hay_otra_fuente_tampoco_se_entrega_la_mala(nucleo, p, raiz, cliente, monkeypatch):
    _, c = cocinar(nucleo, p, raiz, cliente, monkeypatch, {VIDEO: dialogo()}, [])
    assert c["estado"] == "espera_link" and c["archivo_ref"] is None
