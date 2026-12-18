"""Las escenas web sin navegador: qué se acepta en escenario.yaml, que las del personaje estén completas, que el
arte entre a datos/ solo si es exactamente el registrado, y las órdenes."""
import copy
import re
import struct

import pytest
import yaml

from escenas_mundo import CARPETA_ARTE, RAIZ, escenario_de_prueba, mundo_escenas, png
from vtshow.cli import main
from vtshow.escenas import config as cfg
from vtshow.escenas.medidas import medir
from vtshow.personajes import cargar, validar

PIXELA = RAIZ / "personajes" / "pixela"
LAS_DE_OBS = ["YA COMENZAMOS", "EN VIVO", "MODERADORES", "FUNDADORES", "BRB", "DIFICULTADES TECNICAS", "CANTO", "MODO GAMER",
              "SONIDERA", "REACCION", "GRACIAS", "PRESENTACION-1", "PRESENTACION-2", "PRESENTACION-3", "PRESENTACION-4",
              "PRESENTACION-5"]


# ── las escenas del personaje ─────────────────────────────────────

def test_las_escenas_de_pixela_estan_completas_y_son_las_de_obs():
    assert validar(PIXELA) == []
    m = cfg.cargar(PIXELA)
    assert [e.nombre for e in m.escenario.escenas] == LAS_DE_OBS
    paquete = cargar(PIXELA)
    assert set(paquete.escenas.values()) <= set(LAS_DE_OBS), "cada nombre lógico apunta a una escena que existe"
    for escena in m.escenario.escenas:
        assert escena.capas, escena.nombre
        tipos = [c.tipo for c in escena.capas]
        assert ("avatar" in tipos) == (escena.nombre in {"EN VIVO", "CANTO", "SONIDERA", "REACCION", "MODO GAMER"}), escena.nombre
    assert [t for t in [c.tipo for c in next(e for e in m.escenario.escenas if e.nombre == "CANTO").capas]].count("letra") == 1
    # las recetas y los efectos piden música y sonidos por su nombre: cada uno tiene su archivo
    for receta in paquete.recetas.values():
        for paso in receta.pasos:
            if paso.tipo == "musica":
                assert paso.argumento in m.escenario.medios, paso.argumento
    assert "celebracion" in m.escenario.medios


def test_el_manifiesto_de_pixela_registra_cada_archivo_que_las_paginas_piden():
    m = cfg.cargar(PIXELA)
    registrados = set(m.manifiesto.por_nombre())
    pedidos = set()
    for f in (PIXELA / "escenas" / "paginas").iterdir():
        texto = f.read_text(encoding="utf-8")
        pedidos.update(re.findall(r"""url\(["']((?:fonts|splash)/[^"')]+)""", texto))
        pedidos.update(re.findall(r"""file:\s*["']((?:fonts|splash)/[^"']+)""", texto))
    assert pedidos and pedidos <= registrados, pedidos - registrados


def test_las_paginas_no_piden_nada_fuera_de_su_maquina():
    for f in (PIXELA / "escenas" / "paginas").iterdir():
        texto = f.read_text(encoding="utf-8")
        assert not re.search(r"""(src|href)=["'](https?:)?//|url\(["']?(https?:)?//|fetch\(|EventSource|WebSocket|importScripts""", texto), f.name
        if f.suffix == ".html":
            assert '<html lang="es">' in texto, f.name


def _problemas(tmp_path, cambiar=None, escenas_yaml=None, manifiesto=None):
    m = mundo_escenas(tmp_path)
    if cambiar:
        e = copy.deepcopy(escenario_de_prueba())
        cambiar(e)
        (m.ruta / "escenas" / "escenario.yaml").write_text(yaml.safe_dump(e, allow_unicode=True), encoding="utf-8")
    if manifiesto:
        ruta = m.ruta / "escenas" / "manifiesto.yaml"
        d = yaml.safe_load(ruta.read_text(encoding="utf-8"))
        manifiesto(d)
        ruta.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    return "\n".join(cfg.validar(m.ruta, escenas_yaml))


def test_el_mundo_de_prueba_es_valido(tmp_path):
    m = mundo_escenas(tmp_path)
    assert validar(m.ruta) == [] and cfg.revisar_arte(m.montaje, m.datos) == []


@pytest.mark.parametrize("cambiar, dice", [
    (lambda e: e["escenas"][0]["capas"][0].update(archivo="otro.png"), "«otro.png» no está en el manifiesto"),
    (lambda e: e["escenas"][1]["capas"][2].update(archivo="../../secreto.webm"), "ruta no permitida"),
    (lambda e: e["escenas"][0]["capas"][1].update(archivo="no-esta.html"), "falta la página paginas/no-esta.html"),
    (lambda e: e["chat"].update(archivo="sin-chat.html"), "falta la página paginas/sin-chat.html"),
    (lambda e: e["escenas"][1].update(id="ya-comenzamos"), "id repetido"),
    (lambda e: e["escenas"][1].update(nombre="YA COMENZAMOS"), "nombre repetido"),
    (lambda e: e.update(inicial="NADA"), "inicial «NADA» no existe"),
    (lambda e: e["escenas"][0].update(musica="rock"), "no está declarada"),
    (lambda e: e.update(fuente_letra="fuentes/no-esta.ttf"), "«fuentes/no-esta.ttf» no está en el manifiesto"),
    (lambda e: e.update(fuente_letra="../fuente.ttf"), "ruta no permitida"),
    (lambda e: e["escenas"][1]["capas"].append({"tipo": "avatar", "x": 1, "y": 1, "escala": 1}), "dos capas «avatar»"),
    (lambda e: e["escenas"][1]["capas"].append({"tipo": "chat"}), "dos capas «chat»"),
    (lambda e: e["escenas"][0]["capas"][0].update(escla=2), "escla"),
    (lambda e: e["escenas"][0]["capas"][0].update(tipo="navegador"), "navegador"),
    (lambda e: e["escenas"][0].update(id="Ya Comenzamos"), "id"),
], ids=["archivo sin registrar", "ruta que se sale", "página que falta", "chat sin página", "id repetido", "nombre repetido",
        "inicial que no existe", "música sin declarar", "fuente de la letra sin registrar", "fuente de la letra con ruta que se sale",
        "dos avatares", "dos chats", "clave mal escrita", "tipo desconocido", "id que no sirve de URL"])
def test_un_escenario_a_medias_se_rechaza(tmp_path, cambiar, dice):
    assert dice in _problemas(tmp_path, cambiar)


def test_una_imagen_sin_medidas_o_un_manifiesto_repetido_se_rechazan(tmp_path):
    def sin_ancho(d):
        next(a for a in d["archivos"] if a["archivo"] == "cuadro.png").pop("ancho")
    assert "«cuadro.png» necesita ancho y alto" in _problemas(tmp_path / "a", manifiesto=sin_ancho)
    assert "repetidos" in _problemas(tmp_path / "b", manifiesto=lambda d: d["archivos"].append(dict(d["archivos"][0])))


def test_cada_nombre_logico_de_escenas_yaml_tiene_su_escena(tmp_path):
    assert "BRB apunta a «BRB»" in _problemas(tmp_path, escenas_yaml={"EN_VIVO": "EN VIVO", "BRB": "BRB"})


def test_la_fuente_de_la_letra_que_falta_o_cambio_en_datos_se_dice_cual_es(tmp_path):
    m = mundo_escenas(tmp_path)
    fuente = m.arte / "fuentes" / "letra-prueba.ttf"
    fuente.unlink()
    assert cfg.revisar_arte(m.montaje, m.datos) == [f"falta {fuente}"]
    fuente.write_bytes(b"otra fuente, no la registrada")
    problemas = cfg.revisar_arte(m.montaje, m.datos)
    assert len(problemas) == 1 and str(fuente) in problemas[0] and "SHA-256" in problemas[0]


def test_sin_los_archivos_de_las_escenas_se_dice_cual_falta(tmp_path):
    m = mundo_escenas(tmp_path)
    (m.ruta / "escenas" / "manifiesto.yaml").unlink()
    assert cfg.validar(m.ruta) == ["falta escenas/manifiesto.yaml"]


@pytest.mark.parametrize("ruta", ["", "../a", "a/../b", "/a", "c:/a", "a\\b", "a//b", "./a", "a/", "a?b"])
def test_una_ruta_que_no_es_relativa_y_limpia_se_rechaza(ruta):
    with pytest.raises(ValueError):
        cfg.ruta_segura(ruta)


def test_una_ruta_normal_se_acepta():
    for ruta in ("fondo.png", "musica/Happy Time (1).mp3", "música/ñandú_2.ogg"):
        assert cfg.ruta_segura(ruta) == ruta


@pytest.mark.parametrize("nombre, contenido", [
    ("escenas/paginas/video.webm", b"x"), ("escenas/paginas/letra.WOFF2", b"x"), ("escenas/fondo.PNG", b"x"),
    ("escenas/paginas/clave.js", b'const k = "sk-' + b"a" * 24 + b'";'),
    ("escenas/paginas/chat.css", b"/* Bearer " + b"A1b2" * 8 + b" */"),
], ids=["video", "fuente", "imagen en mayúsculas", "key en una página", "token en un estilo"])
def test_en_el_paquete_no_entran_binarios_ni_secretos(tmp_path, nombre, contenido):
    m = mundo_escenas(tmp_path)
    (m.ruta / nombre).write_bytes(contenido)
    problemas = validar(m.ruta)
    assert problemas and nombre.split("/")[-1] in problemas[0], problemas


# ── medidas ───────────────────────────────────────────────────────

def _ebml(ident: int, cuerpo: bytes, largo_desconocido: bool = False) -> bytes:
    cabeza = ident.to_bytes((ident.bit_length() + 7) // 8, "big")
    largo = b"\x01\xff\xff\xff\xff\xff\xff\xff" if largo_desconocido else b"\x10" + len(cuerpo).to_bytes(3, "big")
    return cabeza + largo + cuerpo


def _caja(tipo: bytes, cuerpo: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(cuerpo), tipo) + cuerpo


WEBM = (_ebml(0x1A45DFA3, b"\x00" * 12) + _ebml(0x18538067, _ebml(0x1549A966, b"\x00" * 20) + _ebml(0x1654AE6B, _ebml(
    0xAE, _ebml(0x83, b"\x01") + _ebml(0xE0, _ebml(0xB0, (518).to_bytes(2, "big")) + _ebml(0xBA, bytes([170]))))), True))
MP4 = (_caja(b"ftyp", b"isom\x00\x00\x02\x00") + _caja(b"mdat", b"\x00" * 40) + _caja(b"moov", _caja(b"mvhd", b"\x00" * 100)
       + _caja(b"trak", _caja(b"tkhd", b"\x00" * 76 + struct.pack(">II", 0, 0)))      # la de audio: sin medidas
       + _caja(b"trak", _caja(b"tkhd", b"\x00" * 76 + struct.pack(">II", 360 << 16, 640 << 16)))))
JPEG = (b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"\x00" * 14 + b"\xff\xc0" + struct.pack(">HBHH", 17, 8, 240, 320) + b"\x00" * 12)
WEBPX = b"RIFF\x00\x00\x00\x00WEBPVP8X" + struct.pack("<I", 10) + b"\x00" * 4 + (1919).to_bytes(3, "little") + (1071).to_bytes(3, "little")
WEBPL = b"RIFF\x00\x00\x00\x00WEBPVP8L" + struct.pack("<I", 5) + b"\x2f" + (99 | (49 << 14)).to_bytes(4, "little") + b"\x00" * 8
WEBPS = b"RIFF\x00\x00\x00\x00WEBPVP8 " + struct.pack("<I", 20) + b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 64, 32) + b"\x00" * 8


@pytest.mark.parametrize("contenido, medidas", [
    (png(33, 7), (33, 7)), (JPEG, (320, 240)), (WEBPX, (1920, 1072)), (WEBPL, (100, 50)), (WEBPS, (64, 32)),
    (WEBM, (518, 170)), (MP4, (360, 640)), (b"ID3\x04 no es imagen", None),
], ids=["png", "jpeg", "webp extendido", "webp sin pérdida", "webp con pérdida", "webm", "mp4", "otra cosa"])
def test_las_medidas_se_leen_de_la_cabecera(tmp_path, contenido, medidas):
    ruta = tmp_path / "a.bin"
    ruta.write_bytes(contenido)
    assert medir(ruta) == medidas


# ── el arte en datos/ ─────────────────────────────────────────────

def _cli(m, *resto):
    return main(["--datos", str(m.datos), "--personajes", str(m.personajes), "escenas", *resto, "--personaje", "pixela"])


def test_traer_copia_solo_lo_registrado_y_no_toca_el_origen(tmp_path, capsys):
    m = mundo_escenas(tmp_path, webm=b"un video")
    origen = tmp_path / "origen"
    m.arte.rename(origen)                                   # los archivos están «en la carpeta de OBS»
    antes = {p: p.read_bytes() for p in origen.rglob("*") if p.is_file()}
    assert _cli(m, "verificar") == 1
    assert _cli(m, "traer", "--desde", str(origen)) == 0
    assert _cli(m, "verificar") == 0
    assert {p: p.read_bytes() for p in origen.rglob("*") if p.is_file()} == antes
    assert not list(m.arte.rglob("*.parcial"))

    cambiado = bytearray((m.arte / "cuadro.png").read_bytes())      # alguien lo cambió en datos/ (mismo tamaño)
    cambiado[-1] ^= 1
    (m.arte / "cuadro.png").write_bytes(bytes(cambiado))
    assert _cli(m, "verificar") == 1
    assert "SHA-256" in capsys.readouterr().out
    (origen / "cuadro.png").write_bytes(png(10, 10))        # …y en el origen también cambió: no se copia
    assert _cli(m, "traer", "--desde", str(origen)) == 1
    assert (m.arte / "cuadro.png").read_bytes() != png(10, 10)
    assert "cambió desde que se registró" in capsys.readouterr().out
    (origen / "musica" / "a.wav").unlink()
    (m.arte / "musica" / "a.wav").unlink()
    assert _cli(m, "traer", "--desde", str(origen)) == 1
    assert "falta en el origen" in capsys.readouterr().out


def test_el_origen_puede_tener_otro_nombre(tmp_path):
    m = mundo_escenas(tmp_path)
    ruta = m.ruta / "escenas" / "manifiesto.yaml"
    d = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    next(a for a in d["archivos"] if a["archivo"] == "musica/a.wav")["origen"] = "jpop/Happy Time.mp3"
    ruta.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    origen = tmp_path / "origen"
    (origen / "jpop").mkdir(parents=True)
    (m.arte / "musica" / "a.wav").rename(origen / "jpop" / "Happy Time.mp3")
    assert cfg.traer(m.montaje, origen, m.datos) == [f"falta en el origen: {origen / a}" for a in ()]
    assert cfg.revisar_arte(m.montaje, m.datos) == []


def test_registrar_vuelve_a_calcular_un_archivo_que_cambio_a_proposito(tmp_path, capsys):
    m = mundo_escenas(tmp_path)
    origen = tmp_path / "origen"
    m.arte.rename(origen)
    (origen / "cuadro.png").write_bytes(png(20, 30))
    assert _cli(m, "traer", "--desde", str(origen), "--registrar") == 0
    assert "cuadro.png" in capsys.readouterr().out
    entrada = m.montaje.manifiesto.por_nombre()["cuadro.png"]
    assert (entrada.ancho, entrada.alto, entrada.bytes) == (20, 30, len(png(20, 30)))
    assert _cli(m, "verificar") == 0 and m.montaje.manifiesto.carpeta == CARPETA_ARTE
