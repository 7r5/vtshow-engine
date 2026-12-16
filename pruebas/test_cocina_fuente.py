"""De dónde se baja la canción: solo una versión verificada, nunca «un link cualquiera»."""
import json
import subprocess

import pytest

from vtshow.cocina import fuente
from vtshow.cocina.fuente import Candidato, FuenteNoDisponible, NoEncontrada, MetadatosYtDlp

from cocina_comun import MetadatosFalsos

ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize("url", [
    f"https://www.youtube.com/watch?v={ID}", f"https://youtube.com/watch?v={ID}&list=PLx&index=3&t=30s",
    f"https://m.youtube.com/watch?v={ID}", f"https://music.youtube.com/watch?v={ID}", f"http://youtu.be/{ID}?t=4",
    f"https://www.youtube.com/shorts/{ID}", f"https://www.youtube.com/live/{ID}",
])
def test_los_links_de_youtube_de_un_video_valen(url):
    assert fuente.id_de_url(url) == ID


@pytest.mark.parametrize("url", [
    "https://evil.com/watch?v=" + ID, f"https://youtube.com.evil.com/watch?v={ID}", f"https://notyoutube.com/watch?v={ID}",
    f"https://youtube.com@evil.com/watch?v={ID}", f"https://user:pw@www.youtube.com/watch?v={ID}",
    f"https://www.youtube.com:8443/watch?v={ID}", f"ftp://www.youtube.com/watch?v={ID}", f"file:///watch?v={ID}",
    "javascript:alert(1)", "-oexec:calc", "--exec", "https://www.youtube.com/playlist?list=PLx",
    "https://www.youtube.com/watch", "https://www.youtube.com/watch?v=corto", f"https://www.youtube.com/watch?v={ID}x",
    f"https://www.youtube.com/watch?v={ID}\nhttps://evil.com", f"https://www.youtube.com/watch?v={ID} -o x",
    "https://www.youtube.com/watch?v=" + "a" * 400, "", None, 42,
])
def test_cualquier_otra_cosa_no_es_una_fuente(url):
    assert fuente.id_de_url(url) is None


def cand(titulo, canal, dur=200.0, vid=ID, vivo=False):
    return Candidato(vid, titulo, canal, dur, vivo)


def test_elige_la_subida_oficial_y_no_el_cover_ni_el_karaoke():
    r = [cand("Amor eterno (Cover) - Juanita", "Juanita Canta", vid="aaaaaaaaaa1"),
         cand("Amor eterno - Karaoke", "Karaoke Latino", vid="aaaaaaaaaa2"),
         cand("Amor eterno - Rocío Dúrcal (En vivo)", "Rocío Dúrcal", vid="aaaaaaaaaa3"),
         cand("Amor eterno", "Rocío Dúrcal - Topic", vid="aaaaaaaaaa4"),
         cand("Amor Eterno (Remix)", "Rocío Dúrcal", vid="aaaaaaaaaa5")]
    assert fuente.elegir("Amor eterno", "Rocio Durcal", r).id == "aaaaaaaaaa4"


def test_sin_senal_de_oficial_no_se_elige_aunque_el_titulo_coincida():
    r = [cand("Amor eterno - Rocío Dúrcal (letra)", "Canal de letras", vid="aaaaaaaaaa1"),
         cand("amor eterno rocio durcal", "alguien", vid="aaaaaaaaaa2")]
    assert fuente.elegir("Amor eterno", "Rocío Dúrcal", r) is None


@pytest.mark.parametrize("c", [
    cand("Amor eterno", "Rocío Dúrcal - Topic", dur=20),            # demasiado corto
    cand("Amor eterno", "Rocío Dúrcal - Topic", dur=3 * 3600),      # una hora de «éxitos»
    cand("Amor eterno", "Rocío Dúrcal - Topic", dur=None),          # sin duración no se verifica
    cand("Amor eterno", "Rocío Dúrcal - Topic", vivo=True),         # transmisión en vivo
    cand("Eterno", "Rocío Dúrcal - Topic"),                         # el título pedido no está completo
    cand("Amor eterno", "Otra Artista - Topic"),                    # es de otro artista
])
def test_lo_que_no_se_puede_verificar_no_vale(c):
    assert fuente.elegir("Amor eterno", "Rocío Dúrcal", [c]) is None


def test_si_el_fan_pide_la_version_en_vivo_o_el_remix_si_vale():
    r = [cand("Amor eterno (En vivo)", "Rocío Dúrcal - Topic")]
    assert fuente.elegir("Amor eterno en vivo", "Rocío Dúrcal", r) is not None
    assert fuente.elegir("Amor eterno", "Rocío Dúrcal", r) is None


def test_al_artista_de_tres_palabras_se_le_tolera_una_que_falte_pero_no_a_los_de_dos_ni_dos_faltantes():
    topic = [cand("Secreto de amor", "Joan Sebastian - Topic")]
    assert fuente.elegir("Secreto de amor", "Joan Sebastian el", topic)               # falta 1 de 3
    assert fuente.elegir("Secreto de amor", "Joan Sebastian el Rey", topic) is None  # faltan 2 de 4
    assert fuente.elegir("Secreto de amor", "Joan Manuel", topic) is None            # de dos palabras, las dos
    assert fuente.elegir("Secreto de amor", "Joan Sebastian", [cand("Secreto de amor", "Alejandro - Topic")]) is None


def test_sin_artista_basta_el_titulo_pero_sigue_pidiendo_senal_de_oficial():
    assert fuente.elegir("Amor eterno", None, [cand("Amor eterno", "Alguien - Topic")])
    assert fuente.elegir("Amor eterno", None, [cand("Amor eterno", "Alguien")]) is None


def test_si_empatan_gana_el_primero_de_la_busqueda():
    a, b = cand("Amor eterno", "X - Topic", vid="aaaaaaaaaa1"), cand("Amor eterno", "X - Topic", vid="aaaaaaaaaa2")
    assert fuente.elegir("Amor eterno", "X", [a, b]).id == "aaaaaaaaaa1"


def test_resolver_un_link_lo_normaliza_y_lo_verifica():
    m = MetadatosFalsos(ver=cand("Lo que sea", "Cualquiera", 200))
    c = fuente.resolver("Amor eterno", "X", f"https://youtu.be/{ID}?t=40&si=rastreo", m)
    assert c.url == f"https://www.youtube.com/watch?v={ID}"
    assert m.consultas == [("ver", f"https://www.youtube.com/watch?v={ID}")], "se consulta el link limpio, no el del fan"


@pytest.mark.parametrize("url", ["https://evil.com/x", "-oexec", f"https://www.youtube.com/watch?v={ID}\n-o x"])
def test_un_link_ajeno_ni_se_consulta(url):
    m = MetadatosFalsos()
    with pytest.raises(NoEncontrada, match="no es de un video de YouTube"):
        fuente.resolver("X", "Y", url, m)
    assert m.consultas == []


@pytest.mark.parametrize("c", [cand("Mix 10 horas", "X", 36000), cand("Directo", "X", 5000, vivo=True), cand("Corto", "X", 5)])
def test_un_link_que_no_dura_lo_de_una_cancion_pide_otro(c):
    with pytest.raises(NoEncontrada, match="no dura lo de una canción"):
        fuente.resolver("X", "Y", f"https://youtu.be/{ID}", MetadatosFalsos(ver=c))


def test_sin_link_se_busca_con_artista_y_titulo():
    m = MetadatosFalsos(resultados=[cand("Amor eterno", "Rocío Dúrcal - Topic")])
    assert fuente.resolver("Amor eterno", "Rocío Dúrcal", None, m).id == ID
    assert m.consultas == [("buscar", "Rocío Dúrcal Amor eterno")]
    with pytest.raises(NoEncontrada, match="claramente la versión oficial"):
        fuente.resolver("Amor eterno", "Rocío Dúrcal", None, MetadatosFalsos(resultados=[]))
    with pytest.raises(NoEncontrada, match="no hay título"):
        fuente.resolver("¿¿??", None, None, m)


# ── yt-dlp ──────────────────────────────────────────────────────────

class Corredor:
    def __init__(self, salida="", codigo=0, error=None):
        self.llamadas, self.salida, self.codigo, self.error = [], salida, codigo, error

    def __call__(self, args, **kw):
        self.llamadas.append((args, kw))
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(args, self.codigo, self.salida, "boom" if self.codigo else "")


def test_ytdlp_recibe_todo_como_argumentos_y_el_link_detras_de_dos_guiones():
    c = Corredor(json.dumps({"id": ID, "title": "T", "channel": "C", "duration": 200.5}))
    cand_ = MetadatosYtDlp("yt-dlp", correr=c).ver(f"https://www.youtube.com/watch?v={ID}")
    args, kw = c.llamadas[0]
    assert args[0] == "yt-dlp" and args[-2:] == ["--", f"https://www.youtube.com/watch?v={ID}"]
    assert "--no-playlist" in args and "--skip-download" in args
    assert not kw.get("shell") and kw["timeout"] > 0
    assert (cand_.id, cand_.titulo, cand_.canal, cand_.duracion_s, cand_.en_vivo) == (ID, "T", "C", 200.5, False)


def test_la_busqueda_va_como_un_solo_argumento_aunque_el_fan_escriba_opciones():
    c = Corredor(json.dumps({"entries": [{"id": ID, "title": "A", "channel": "B", "duration": 100},
                                         {"id": "corto", "title": "id malo"}, "no es dict",
                                         {"id": "aaaaaaaaaa1", "title": "En vivo", "live_status": "is_live"}]}))
    r = MetadatosYtDlp("yt-dlp", correr=c).buscar("--exec calc & del *", 8)
    args, _ = c.llamadas[0]
    assert args[-1] == "ytsearch8:--exec calc & del *" and args.count("--exec calc & del *") == 0
    assert [x.id for x in r] == [ID, "aaaaaaaaaa1"] and r[1].en_vivo


@pytest.mark.parametrize("corredor", [Corredor(codigo=1), Corredor("no es json"), Corredor("[1, 2]"),
                                      Corredor(error=subprocess.TimeoutExpired("yt-dlp", 90)),
                                      Corredor(error=FileNotFoundError("yt-dlp"))])
def test_si_youtube_no_responde_es_una_falla_no_un_no_encontrada(corredor):
    with pytest.raises(FuenteNoDisponible):
        MetadatosYtDlp("yt-dlp", correr=corredor).buscar("algo", 8)
