"""La letra en milisegundos y la entrega verificada: lo que la cocina no puede entregar a medias."""
import os
from pathlib import Path

import pytest

from vtshow.cocina import entrega, letra
from vtshow.cocina.entrega import EntregaRota

DUR = 180_000


# ── letra ───────────────────────────────────────────────────────────

def test_los_segundos_de_whisper_se_vuelven_milisegundos():
    lineas, avisos = letra.a_milisegundos({"idioma": "es", "lineas": [
        {"inicio": 12.34, "fin": 15.0, "texto": "  primer   verso "}]}, DUR)
    assert lineas == [{"inicio_ms": 12_340, "fin_ms": 15_000, "texto": "primer verso"}]
    assert avisos == []


def test_la_letra_sale_en_orden_y_dentro_de_la_cancion():
    lineas, avisos = letra.a_milisegundos([
        {"inicio": 20.5, "fin": 24.0, "texto": "segunda"},
        {"inicio": 12.0, "fin": 15.0, "texto": "primera"},
        {"inicio": 30.0, "fin": 30.0, "texto": "sin duración"},                  # Whisper la dejó en cero
        {"inicio": 179.9, "fin": 185.0, "texto": "pasa del final"},              # se recorta al final de la canción
        {"inicio": 181.0, "fin": 183.0, "texto": "después del final"},           # ruido: se descarta
        {"inicio": -1, "fin": 2, "texto": "tiempo negativo"},
        {"inicio": 5, "fin": 6, "texto": "   "},
        {"inicio": float("nan"), "fin": 6, "texto": "nan"},
        "no es una línea"], DUR)
    assert [x["texto"] for x in lineas] == ["primera", "segunda", "sin duración", "pasa del final"]
    assert [x["inicio_ms"] for x in lineas] == sorted(x["inicio_ms"] for x in lineas)
    assert all(0 <= x["inicio_ms"] < x["fin_ms"] <= DUR for x in lineas)
    assert lineas[2]["fin_ms"] - lineas[2]["inicio_ms"] == letra.MIN_LINEA_MS
    assert lineas[3]["fin_ms"] == DUR
    assert any("descartadas" in a for a in avisos), "lo que se tira se avisa, no desaparece en silencio"


def test_una_linea_larguisima_se_recorta_en_una_palabra_y_se_avisa():
    texto = " ".join(["palabra"] * 60)
    lineas, avisos = letra.a_milisegundos([{"inicio": 1, "fin": 5, "texto": texto}], DUR)
    assert len(lineas[0]["texto"]) <= letra.MAX_TEXTO and lineas[0]["texto"].endswith("palabra")
    assert any("recortadas" in a for a in avisos)


def test_mas_de_400_lineas_no_se_mandan_a_medias():
    crudo = [{"inicio": i * 0.3, "fin": i * 0.3 + 0.25, "texto": f"v{i}"} for i in range(401)]
    lineas, avisos = letra.a_milisegundos(crudo, DUR)
    assert lineas == [] and "no habrá karaoke" in avisos[-1]


@pytest.mark.parametrize("crudo", [None, "texto", {"lineas": "x"}, {}, [], {"lineas": []}])
def test_sin_letra_utilizable_se_dice_por_que(crudo):
    lineas, avisos = letra.a_milisegundos(crudo, DUR)
    assert lineas == [] and avisos


def test_la_letra_convertida_la_acepta_la_base(nucleo, p):
    """Lo que sale de aquí nunca rompe el disparador `letra_en_orden` de la base, venga como venga de Whisper."""
    from vtshow.nucleo import canto, pedidos
    pid = pedidos.desde_manager(p, titulo="Revuelta", artista="X", url=None, cuando="ya", comando_id=None)
    cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
    crudo = [{"inicio": 100 - i, "fin": 101 - i + 0.2, "texto": f"v{i}"} for i in range(0, 90, 3)] + \
            [{"inicio": 179.8, "fin": 200, "texto": "pasa"}]
    lineas, _ = letra.a_milisegundos(crudo, DUR)
    pedidos.cancion_lista(p, cid, archivo_ref="c.mp3", sha256="a" * 64, duracion_ms=DUR, letra=lineas)
    assert p.db.valor("SELECT COUNT(*) FROM letras WHERE cancion_id = ?", (cid,)) == len(lineas)
    assert canto.plan(p, cid)["letra"][-1]["fin_ms"] == DUR


# ── nombres ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("titulo, esperado", [
    ("Amor eterno", "Amor eterno"),
    ('¿Qué "será"? <3', "¿Qué será 3"),
    ("../../Windows/System32/evil", "WindowsSystem32evil"),
    ("a\\b/c:d*e|f", "abcdef"),
    ("CON", "Canción 7"), ("nul.txt", "Canción 7"), ("lpt1", "Canción 7"),
    ("  ...  ", "Canción 7"), ("", "Canción 7"), (None, "Canción 7"),
    ("línea\nnueva\ttab\x00nul", "línea nueva tabnul"),
    ("x" * 300, "x" * entrega.MAX_TITULO),
])
def test_el_titulo_de_un_fan_nunca_sale_de_su_carpeta(titulo, esperado):
    assert entrega.titulo_legible(titulo, 7) == esperado
    nombre = entrega.nombre_con_titulo(7, titulo)
    assert nombre.startswith("07 - ") and nombre.endswith(" (completa).mp3")
    assert "/" not in nombre and "\\" not in nombre and Path(nombre).name == nombre


# ── entrega ─────────────────────────────────────────────────────────

def mezcla(tmp_path, contenido=b"cancion" * 5000):
    sistema = tmp_path / "canciones" / "cancion-1007-completa.mp3"
    sistema.parent.mkdir()
    sistema.write_bytes(contenido)
    return sistema, tmp_path / "con-nombre"


def test_dos_copias_con_el_mismo_sha256(tmp_path):
    sistema, nombre = mezcla(tmp_path)
    m = entrega.entregar_mezcla(sistema, nombre, 1007, "Amor eterno")
    assert m.con_nombre == nombre / "1007 - Amor eterno (completa).mp3"
    assert m.sha256 == entrega.sha256_archivo(sistema) == entrega.sha256_archivo(m.con_nombre)
    assert not list(nombre.glob("*.tmp")) and not list(nombre.glob(".*")), "ningún temporal se queda"


def test_si_la_copia_no_sale_igual_no_hay_entrega(tmp_path, monkeypatch):
    sistema, nombre = mezcla(tmp_path)

    def copia_mala(origen, destino):
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(origen.read_bytes()[:-1] + b"X")     # un solo byte distinto

    monkeypatch.setattr(entrega, "copiar_atomico", copia_mala)
    with pytest.raises(EntregaRota, match="no coinciden"):
        entrega.entregar_mezcla(sistema, nombre, 1007, "Amor eterno")


def test_una_copia_vieja_con_el_mismo_nombre_se_rehace_una_vez(tmp_path):
    sistema, nombre = mezcla(tmp_path)
    nombre.mkdir()
    (nombre / "1007 - Amor eterno (completa).mp3").write_bytes(b"de otra corrida")
    m = entrega.entregar_mezcla(sistema, nombre, 1007, "Amor eterno")
    assert entrega.sha256_archivo(m.con_nombre) == m.sha256


def test_la_copia_suelta_de_la_cocina_se_renombra_y_no_queda_un_duplicado(tmp_path):
    sistema, nombre = mezcla(tmp_path)
    nombre.mkdir()
    suelta = nombre / "1007 - Canción 1007 (completa).mp3"
    suelta.write_bytes(sistema.read_bytes())
    m = entrega.entregar_mezcla(sistema, nombre, 1007, "Amor eterno", copia_previa=suelta)
    assert sorted(x.name for x in nombre.iterdir()) == ["1007 - Amor eterno (completa).mp3"]
    assert entrega.sha256_archivo(m.con_nombre) == m.sha256


def test_no_se_renombra_un_archivo_que_no_es_de_este_trabajo(tmp_path):
    sistema, nombre = mezcla(tmp_path)
    nombre.mkdir()
    ajena = nombre / "36 - Otra canción (completa).mp3"
    ajena.write_bytes(b"de la cocina vieja")
    entrega.entregar_mezcla(sistema, nombre, 1007, "Amor eterno", copia_previa=ajena)
    assert ajena.read_bytes() == b"de la cocina vieja" and (nombre / "1007 - Amor eterno (completa).mp3").is_file()


def test_la_mezcla_de_sistema_tiene_que_ser_la_original(tmp_path):
    sistema, nombre = mezcla(tmp_path)
    original = tmp_path / "cancion-1007-completa.mp3"
    original.write_bytes(b"otra cosa")
    with pytest.raises(EntregaRota, match="no es la mezcla original"):
        entrega.entregar_mezcla(sistema, nombre, 1007, "X", origen=original)
    original.write_bytes(sistema.read_bytes())
    entrega.entregar_mezcla(sistema, nombre, 1007, "X", origen=original)


@pytest.mark.parametrize("vacia", [True, False])
def test_sin_mezcla_o_vacia_no_hay_entrega(tmp_path, vacia):
    sistema = tmp_path / "x.mp3"
    if vacia:
        sistema.write_bytes(b"")
    with pytest.raises(EntregaRota, match="falta la mezcla"):
        entrega.entregar_mezcla(sistema, tmp_path / "n", 1, "X")


def test_la_voz_guia_se_copia_y_se_verifica(tmp_path, monkeypatch):
    origen = tmp_path / "guia-seca.wav"
    origen.write_bytes(os.urandom(5000))
    destino = tmp_path / "canciones" / "cancion-1-guia.wav"
    assert entrega.entregar_guia(origen, destino) == entrega.sha256_archivo(origen) == entrega.sha256_archivo(destino)
    monkeypatch.setattr(entrega, "copiar_atomico", lambda o, d: d.write_bytes(b"truncada"))
    with pytest.raises(EntregaRota, match="no coincide"):
        entrega.entregar_guia(origen, tmp_path / "otra.wav")
    with pytest.raises(EntregaRota, match="falta la voz guía"):
        entrega.entregar_guia(tmp_path / "no-existe.wav", tmp_path / "z.wav")
