"""El género por internet: se busca en MusicBrainz, solo se cree una canción que COINCIDE, y el género que puso
el manager siempre gana. Las respuestas son de la forma documentada de la API (la red real no se toca aquí)."""
import json

import httpx
import pytest

from vtshow.cocina import genero
from vtshow.cocina.genero import GenerosMusicBrainz, GenerosNoDisponible, mismo_artista, mismo_titulo
from vtshow.nucleo import canto

from cocina_comun import adaptador, pedir
from test_cocina_adaptador import alarmas, cancion, cliente, raiz  # noqa: F401  (fixtures)


def grabacion(id_="rec-1", titulo="Amor eterno", artista="Rocío Dúrcal", puntaje=100, id_artista="art-1"):
    return {"id": id_, "score": puntaje, "title": titulo,
            "artist-credit": [{"name": artista, "artist": {"id": id_artista, "name": artista, "sort-name": artista}}]}


BUSQUEDA = {"created": "2026-12-16T00:00:00Z", "count": 2, "offset": 0, "recordings": [grabacion()]}
CANCION = {"id": "rec-1", "title": "Amor eterno",
           "genres": [{"id": "g1", "name": "ranchera", "count": 4}],
           "tags": [{"name": "Ranchera", "count": 3}, {"name": "mexican", "count": 1}, {"name": "pop", "count": 0}]}
ARTISTA = {"id": "art-1", "name": "Rocío Dúrcal", "genres": [{"name": "bolero", "count": 10}],
           "tags": [{"name": "latin", "count": 2}]}


class Servicio:
    """MusicBrainz de mentiras: responde por ruta, y cuenta lo que le piden."""

    def __init__(self, busqueda=BUSQUEDA, cancion=CANCION, artista=ARTISTA, estados=None):
        self.respuestas = {"recording": busqueda, "recording/rec-1": cancion, "artist/art-1": artista}
        self.estados = list(estados or [])
        self.pedidos: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.pedidos.append(req)
        if self.estados:
            estado = self.estados.pop(0)
            if isinstance(estado, Exception):
                raise estado
            if estado != 200:
                return httpx.Response(estado, text="no")
        ruta = req.url.path.removeprefix("/ws/2/")
        if ruta not in self.respuestas:
            return httpx.Response(404, json={"error": "Not Found"})
        cuerpo = self.respuestas[ruta]
        return httpx.Response(200, content=cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo))


class Reloj:
    """El tiempo de mentiras: dormir lo avanza, así la cortesía con el servicio se prueba sin esperar."""

    def __init__(self):
        self.t, self.dormidos = 1000.0, []

    def ahora(self):
        return self.t

    def dormir(self, s):
        self.dormidos.append(s)
        self.t += s


def mb(servicio, **kw):
    r = Reloj()
    g = GenerosMusicBrainz(cliente=httpx.Client(transport=httpx.MockTransport(servicio)), dormir=r.dormir,
                           ahora=r.ahora, **kw)
    return g, r


# ── la búsqueda ──────────────────────────────────────────────────────

def test_junta_las_etiquetas_de_la_cancion_y_las_del_artista_sumando_votos():
    s = Servicio()
    g, _ = mb(s)
    r = g.buscar("Amor eterno", "Rocío Dúrcal")
    assert r == [{"nombre": "ranchera", "votos": 7, "de": "cancion"},     # género 4 + etiqueta 3 (sin mayúsculas)
                 {"nombre": "mexican", "votos": 1, "de": "cancion"},
                 {"nombre": "pop", "votos": 0, "de": "cancion"},
                 {"nombre": "bolero", "votos": 10, "de": "artista"},
                 {"nombre": "latin", "votos": 2, "de": "artista"}]
    assert [q.url.path for q in s.pedidos] == ["/ws/2/recording", "/ws/2/recording/rec-1", "/ws/2/artist/art-1"]
    assert dict(s.pedidos[1].url.params) == {"inc": "genres+tags", "fmt": "json"}


def test_pide_con_cortesia_un_agente_propio_sin_inventar_contacto_y_un_pedido_por_segundo():
    s = Servicio()
    g, reloj = mb(s)
    g.buscar("Amor eterno", "Rocío Dúrcal")
    agentes = {q.headers["user-agent"] for q in s.pedidos}
    assert len(agentes) == 1 and next(iter(agentes)).startswith("vtshow-cocina/") and "(" not in next(iter(agentes))
    assert len(reloj.dormidos) == 2 and all(d >= 1.0 for d in reloj.dormidos), "una petición por segundo"

    s2 = Servicio()
    g2, _ = mb(s2, contacto="manager@example.org")
    g2.buscar("Amor eterno", "Rocío Dúrcal")
    assert s2.pedidos[0].headers["user-agent"].endswith("( manager@example.org )")


def test_la_busqueda_va_entre_comillas_y_lo_que_escriba_un_fan_no_la_rompe():
    s = Servicio()
    g, _ = mb(s)
    g.buscar('Mi "canción" \\ OR artist:*', 'Los "Tigres" \\')
    q = s.pedidos[0].url.params["query"]
    assert q == 'recording:"Mi  canción    OR artist:*" AND artist:"Los  Tigres   "'
    assert q.count('"') == 4 and "\\" not in q


def test_solo_cree_una_cancion_que_coincide_y_si_no_regresa_vacio_sin_pedir_mas():
    for busqueda in (
        {"recordings": [grabacion(puntaje=80)]},                                 # puntaje bajo
        {"recordings": [grabacion(titulo="Otra cosa")]},                         # otro título
        {"recordings": [grabacion(titulo="Amor")]},                              # le faltan palabras
        {"recordings": [grabacion(artista="Alguien Más")]},                      # otro artista
        {"recordings": [grabacion(titulo="Amor eterno en vivo desde la plaza de toros")]},   # otra versión larga
        {"recordings": []}, {}, {"recordings": "no soy lista"},
        {"recordings": ["texto", 7, None, {"id": 3}, {"id": "x", "title": "Amor eterno", "score": "100"}]},
    ):
        s = Servicio(busqueda=busqueda)
        g, _ = mb(s)
        assert g.buscar("Amor eterno", "Rocío Dúrcal") == [], busqueda
        assert len(s.pedidos) == 1, "sin una canción segura no se pide nada más"


def test_se_salta_la_que_no_coincide_y_toma_la_que_si():
    s = Servicio(busqueda={"recordings": [grabacion("rec-x", artista="Otro"), grabacion("rec-1")]})
    g, _ = mb(s)
    assert g.buscar("Amor eterno", "Rocío Dúrcal")[0]["nombre"] == "ranchera"


def test_reglas_de_coincidencia():
    assert mismo_artista("Tigres del Norte", "Los Tigres del Norte") and mismo_artista("Luis Miguel", "luis  MIGUEL")
    assert not mismo_artista("Juan", "Juan Gabriel"), "con una sola palabra no basta"
    assert not mismo_artista("Los Tigres", "Los Temerarios") and not mismo_artista("", "x")
    assert mismo_titulo("amor eterno", "Amor Eterno (Remasterizado)") and not mismo_titulo("Amor eterno", "Amor")
    assert mismo_titulo("La Bamba", "La bamba"), "mayúsculas y acentos no cuentan"


def test_descarta_etiquetas_raras_y_no_confia_en_los_votos():
    raras = {"id": "rec-1", "genres": [{"name": "x" * 80, "count": 5}, {"name": "<script>alert(1)</script>", "count": 9},
                                        {"name": "rock\x00", "count": 2}, {"name": "", "count": 3}, {"count": 4}, "rock", None],
             "tags": [{"name": "rock", "count": "muchos"}, {"name": "pop rock", "count": True}, {"name": "cumbia", "count": 3}]}
    s = Servicio(cancion=raras, artista={})
    g, _ = mb(s)
    r = g.buscar("Amor eterno", "Rocío Dúrcal")
    assert {e["nombre"]: e["votos"] for e in r} == {"rock": 0, "pop rock": 0, "cumbia": 3}


# ── cuando no se puede ───────────────────────────────────────────────

def test_el_limite_del_servicio_se_espera_una_vez_y_luego_se_dice():
    s = Servicio(estados=[503, 200])
    g, reloj = mb(s)
    assert g.buscar("Amor eterno", "Rocío Dúrcal")
    assert max(reloj.dormidos) >= 3, "tras un 503 espera un rato antes de reintentar"

    s = Servicio(estados=[503, 503, 503])
    g, _ = mb(s)
    with pytest.raises(GenerosNoDisponible, match="limitando"):
        g.buscar("Amor eterno", "Rocío Dúrcal")


@pytest.mark.parametrize("fallo,frase", [
    (500, "500"), (httpx.ConnectError("sin red"), "ConnectError"), (httpx.ReadTimeout("lento"), "ReadTimeout"),
])
def test_si_no_se_puede_consultar_se_dice_y_no_se_inventa(fallo, frase):
    g, _ = mb(Servicio(estados=[fallo]))
    with pytest.raises(GenerosNoDisponible, match=frase):
        g.buscar("Amor eterno", "Rocío Dúrcal")


def test_respuestas_que_no_son_json_o_no_son_un_objeto_se_dicen():
    for crudo in (b"<html>", b"[1, 2]", b'"hola"'):
        g, _ = mb(Servicio(busqueda=crudo))
        with pytest.raises(GenerosNoDisponible):
            g.buscar("Amor eterno", "Rocío Dúrcal")


def test_no_se_queda_esperando_para_siempre():
    s = Servicio(estados=[503, 503, 503])
    g, reloj = mb(s, max_s=2.0, reintento_s=5.0)
    with pytest.raises(GenerosNoDisponible, match="tardó demasiado"):
        g.buscar("Amor eterno", "Rocío Dúrcal")
    assert len(s.pedidos) == 1


# ── de la cocina al personaje ────────────────────────────────────────

class GenerosFalsos:
    def __init__(self, etiquetas=None, error=None):
        self.etiquetas, self.error, self.llamadas = etiquetas, error, []

    def buscar(self, titulo, artista):
        self.llamadas.append((titulo, artista))
        if self.error:
            raise self.error
        return self.etiquetas


def e(nombre, votos, de="cancion"):
    return {"nombre": nombre, "votos": votos, "de": de}


def cocinar(nucleo, p, raiz, cliente, generos, **pedido):
    cid = pedir(p, **pedido)
    adaptador(raiz, cliente, generos=generos).servir(una_vez=True)
    return cid, cancion(p, cid)


def resultado_de(nucleo, cid):
    t = nucleo.anfitrion.db.uno("SELECT resultado FROM trabajos_cocina WHERE cancion_ref = ?", (cid,))
    return json.loads(t["resultado"])


def test_el_genero_de_internet_queda_en_la_cancion_con_su_fuente_y_el_plan_lo_usa(nucleo, p, raiz, cliente):
    g = GenerosFalsos([e("pop", 9), e("ranchera", 3), e("cumbia", 50, "artista")])
    cid, c = cocinar(nucleo, p, raiz, cliente, g)
    assert g.llamadas == [("Amor eterno", "Artista")]
    assert c["estado"] == "lista" and c["genero"] == "ranchera" and c["genero_fuente"] == "internet"
    pl = canto.plan(p, cid)
    assert pl["genero_rotacion"] == "ranchera" and not any("género" in a for a in canto.avisos_del_plan(pl))
    r = resultado_de(nucleo, cid)
    assert r["genero"] == "ranchera" and r["genero_fuente"] == "internet" and r["generos_vistos"] == ["pop", "ranchera", "cumbia"]


def test_las_etiquetas_de_la_cancion_pesan_mas_que_las_del_artista_y_se_usan_si_son_las_unicas(nucleo, p, raiz, cliente):
    g = GenerosFalsos([e("regional mexicano", 1, "artista"), e("cumbia", 40, "artista"), e("rock", 1)])
    _, c = cocinar(nucleo, p, raiz, cliente, g)
    assert c["genero"] == "rock", "una etiqueta de la canción con 1 voto le gana a una del artista con 40"

    g = GenerosFalsos([e("latin", 5), e("cumbia", 40, "artista"), e("Regional Mexicano", 9, "artista")])
    _, c = cocinar(nucleo, p, raiz, cliente, g, titulo="Otra")
    assert c["genero"] == "cumbia", "si la canción no trae nada con rotación propia, valen las del artista, por votos"


def test_si_ninguna_etiqueta_tiene_rotacion_no_se_inventa_pero_se_dice_cuales_vio(nucleo, p, raiz, cliente):
    g = GenerosFalsos([e("pop", 9), e("latin", 3), e("pop", 4, "artista")])
    cid, c = cocinar(nucleo, p, raiz, cliente, g)
    assert c["estado"] == "lista" and c["genero"] is None and c["genero_fuente"] is None
    assert any("«pop»" in a and "«latin»" in a and "genero_cancion" in a for a in alarmas(p))
    assert any("pendiente de género" in a for a in canto.avisos_del_plan(canto.plan(p, cid)))
    assert resultado_de(nucleo, cid)["generos_vistos"] == ["pop", "latin"]


@pytest.mark.parametrize("etiquetas,error,frase", [
    (None, GenerosNoDisponible("MusicBrainz está limitando las peticiones"), "limitando"),
    (None, RuntimeError("boom"), "RuntimeError"),
    ([], None, "no encontré esta canción con certeza"),
])
def test_si_no_se_pudo_averiguar_la_cancion_se_entrega_igual_con_un_aviso(nucleo, p, raiz, cliente, etiquetas, error, frase):
    g = GenerosFalsos(etiquetas, error)
    cid, c = cocinar(nucleo, p, raiz, cliente, g)
    assert c["estado"] == "lista" and c["genero"] is None and c["boca"] and c["guia_ref"], "lo demás se entrega completo"
    assert any("género sin averiguar" in a and frase in a for a in alarmas(p))


def test_sin_artista_no_se_busca_a_ciegas(nucleo, p, raiz, cliente):
    g = GenerosFalsos([e("ranchera", 9)])
    _, c = cocinar(nucleo, p, raiz, cliente, g, artista=None)
    assert g.llamadas == [] and c["genero"] is None
    assert any("no trae artista" in a for a in alarmas(p))


def test_sin_servicio_de_generos_todo_sigue_como_antes(nucleo, p, raiz, cliente):
    _, c = cocinar(nucleo, p, raiz, cliente, None)
    assert c["estado"] == "lista" and c["genero"] is None


def test_el_genero_que_puso_el_manager_antes_de_cocinar_ni_se_busca(nucleo, p, raiz, cliente):
    cid = pedir(p)
    canto.poner_genero(p, cid, "cumbia")
    g = GenerosFalsos([e("rock", 99)])
    adaptador(raiz, cliente, generos=g).servir(una_vez=True)
    c = cancion(p, cid)
    assert g.llamadas == [], "no se gasta una consulta en lo que el manager ya decidió"
    assert c["genero"] == "cumbia" and c["genero_fuente"] == "manager"


@pytest.mark.parametrize("etiquetas,de_la_cocina", [
    ([e("rock", 99), e("metal", 50)], None),                 # internet trae algo con rotación propia
    ([e("pop", 5), e("latin", 3)], None),                    # internet trae algo que no sirve
    (None, "rock"),                                          # la propia cocina trae un género
    ([e("rock", 99)], "metal"),                              # las dos
])
def test_el_genero_que_pone_el_manager_mientras_se_cocina_le_gana_a_todo_lo_que_llegue(
        nucleo, p, raiz, cliente, etiquetas, de_la_cocina):
    cid = pedir(p)
    t = cliente.tomar("pc")                        # la cocina ya empezó…
    canto.poner_genero(p, cid, "corrido", [{"desde_ms": 60_000, "genero": "cumbia"}])   # …y el manager decide
    cliente.resultado(t["id"], "pc", ok=True, archivo_ref="canciones/x.mp3", sha256="a" * 64, duracion_ms=180_000,
                      generos=etiquetas, tramos=[{"desde_ms": 10_000, "genero": "rock"}], genero=de_la_cocina)
    c = cancion(p, cid)
    assert c["genero"] == "corrido" and c["genero_fuente"] == "manager"
    assert json.loads(c["tramos"]) == [{"desde_ms": 60_000, "genero": "cumbia"}]
    assert resultado_de(nucleo, cid)["genero_fuente"] == "manager"
    assert resultado_de(nucleo, cid)["genero"] == "corrido", "el informe dice lo que quedó, no lo que llegó"
    assert not any("género: en internet" in a for a in alarmas(p)), "no se avisa de lo que no se usó"


def test_el_manager_puede_cambiar_el_de_internet_y_ese_ya_no_se_toca(nucleo, p, raiz, cliente):
    cid, c = cocinar(nucleo, p, raiz, cliente, GenerosFalsos([e("ranchera", 3)]))
    assert c["genero_fuente"] == "internet"
    canto.poner_genero(p, cid, "cumbia")
    c = cancion(p, cid)
    assert c["genero"] == "cumbia" and c["genero_fuente"] == "manager"
    assert canto.plan(p, cid)["genero_rotacion"] == "cumbia"


def test_un_genero_que_trae_la_propia_cocina_cuenta_como_de_la_cocina_y_no_busca_en_internet(nucleo, p, raiz, cliente, monkeypatch):
    # La cocina real hoy no mide género; si algún día lo trae, se respeta y no se pregunta afuera.
    from vtshow.cocina import adaptador as modulo
    original = modulo.ultimo_json

    def con_genero(texto, clave=None):
        r = original(texto, clave)
        return {**r, "genero": "corrido"} if r and r.get("ok") else r

    monkeypatch.setattr(modulo, "ultimo_json", con_genero)
    g = GenerosFalsos([e("rock", 9)])
    _, c = cocinar(nucleo, p, raiz, cliente, g)
    assert g.llamadas == [] and c["genero"] == "corrido" and c["genero_fuente"] == "cocina"


def test_la_migracion_marca_como_del_manager_los_generos_que_ya_existian():
    import sqlite3
    from vtshow.db.migraciones import _archivos
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys = ON")
    for nombre, sql in _archivos("personaje"):
        if nombre.startswith("0008"):
            db.execute("INSERT INTO canciones (id, titulo, genero, creada_en) VALUES (1, 'Vieja', 'ranchera', 1)")
            db.execute("INSERT INTO canciones (id, titulo, creada_en) VALUES (2, 'Sin género', 1)")
        db.executescript(sql)
    assert [tuple(f) for f in db.execute("SELECT id, genero_fuente FROM canciones ORDER BY id")] == [(1, "manager"), (2, None)]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE canciones SET genero_fuente = 'adivinado' WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE canciones SET boca = 'no es json' WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE canciones SET boca = '[1]' WHERE id = 1")
