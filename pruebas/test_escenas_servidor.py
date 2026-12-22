"""El servidor de las escenas y su adaptador: solo sirve lo que está en el manifiesto y en paginas/, no acepta
órdenes que la página no podría cumplir, y el Conductor solo sabe lo que la página de verdad reportó."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from escenas_mundo import mundo_escenas
from vtshow.cli import main
from vtshow.escenas.cliente import EscenaWeb
from vtshow.escenas.config import EscenasIncompletas
from vtshow.escenas.servidor import crear_app, desde_paquete
from vtshow.reloj import RelojFalso


@pytest.fixture(scope="module")
def mundo(tmp_path_factory):
    return mundo_escenas(tmp_path_factory.mktemp("servidor"), webm=b"un video de mentiras")


def _app(mundo, **kw):
    return desde_paquete(mundo.paquete, mundo.datos, **kw)


@pytest.fixture
def cliente(mundo):
    reloj = RelojFalso()
    with TestClient(_app(mundo, reloj=reloj, avatar_url="http://127.0.0.1:8772")) as c:
        c.reloj = reloj
        yield c


def test_el_escenario_publico_lleva_url_medidas_y_escalas(cliente):
    d = cliente.get("/escenario.json").json()
    assert d["escena_pedida"] == d["inicial"] == "YA COMENZAMOS"
    assert d["zona_horaria"] == "America/Mexico_City"
    assert d["avatar"] == {"url": "http://127.0.0.1:8772/", "escala_maxima": 0.5}
    en_vivo = next(e for e in d["escenas"] if e["nombre"] == "EN VIVO")
    cuadro = en_vivo["capas"][1]
    assert cuadro["url"] == "/arte/cuadro.png" and (cuadro["ancho"], cuadro["alto"]) == (100, 50) and cuadro["escala"] == [-2, 3]
    pagina = en_vivo["capas"][-1]
    assert pagina["url"] == "/paginas/viva.html" and pagina["persistente"] and pagina["escala"] == [1, 1]
    assert d["transicion"]["url"] == "/arte/transicion.webm" and d["transicion"]["corte_ms"] == 500
    assert d["musica"]["fondo"]["pistas"] == ["/arte/musica/a.wav", "/arte/musica/b.wav"]
    assert d["medios"]["sonidero-fondo.mp3"] == {"url": "/arte/musica/cama.wav", "volumen": 0.8}
    assert d["chat"] == {"url": "/paginas/chat.html", "ancho": 400, "alto": 600}


def test_la_fuente_de_la_letra_se_anuncia_en_el_escenario_y_se_sirve_desde_el_arte(cliente, mundo):
    d = cliente.get("/escenario.json").json()
    assert d["fuente_letra"] == {"archivo": "fuentes/letra-prueba.ttf", "url": "/arte/fuentes/letra-prueba.ttf",
                                 "familia": "vtshow-letra"}
    r = cliente.get("/arte/fuentes/letra-prueba.ttf")
    assert r.status_code == 200 and r.headers["content-type"] == "font/ttf"
    assert r.content == (mundo.arte / "fuentes" / "letra-prueba.ttf").read_bytes()


def test_sin_avatar_no_se_pide_ninguno(mundo):
    with TestClient(_app(mundo)) as c:
        assert c.get("/escenario.json").json()["avatar"] is None


def test_solo_se_sirve_lo_del_manifiesto_y_las_paginas(cliente, mundo):
    (mundo.arte / "nota-suelta.txt").write_text("no registrada", encoding="utf-8")
    (mundo.datos / "secreto.txt").write_text("secreto", encoding="utf-8")
    assert cliente.get("/arte/cuadro.png").headers["content-type"] == "image/png"
    assert cliente.get("/arte/musica/a.wav").status_code == 200
    for mala in ("/arte/nota-suelta.txt", "/arte/..%2f..%2f..%2fsecreto.txt", "/arte/%2e%2e/%2e%2e/%2e%2e/secreto.txt",
                 "/paginas/..%2f..%2fpersonaje.yaml", "/paginas/%2e%2e/escenario.yaml", "/paginas/nota-suelta.txt",
                 "/web/escenario.html", "/web/..%2fservidor.py", "/escena/no-existe"):
        assert cliente.get(mala).status_code == 404, mala
    assert "espía" in cliente.get("/paginas/espia.html").text
    assert cliente.get("/paginas/cuadro.png").status_code == 200, "lo que una página pide y está en el manifiesto"
    r = cliente.get("/escena/en-vivo")
    assert r.status_code == 200 and '<html lang="es">' in r.text and 'content="notranslate"' in r.text
    assert r.headers["cache-control"] == "no-cache"
    for archivo in ("escenario.js", "motor.js", "estilo.css"):
        assert cliente.get(f"/web/{archivo}").status_code == 200


def test_una_orden_que_no_se_puede_cumplir_se_rechaza(cliente):
    def orden(**c):
        return cliente.post("/v1/ordenes", json=c)
    assert orden(tipo="escena", nombre="NADA").json()["detail"]["codigo"] == "escena_desconocida"
    assert orden(tipo="musica", clave="m", archivo="rock.mp3", nivel=1).status_code == 409
    assert orden(tipo="medio", clave="v", archivo="musica/a.wav").status_code == 409, "se pide por su nombre, no por archivo"
    assert orden(tipo="efecto", clave="e", nombre="bomba").status_code == 409
    for incompleta in ({"tipo": "escena"}, {"tipo": "musica", "clave": "m", "archivo": "clip"}, {"tipo": "volumen", "nivel": 1},
                       {"tipo": "chat"}, {"tipo": "borrar"}, {"tipo": "escena", "nombre": "CANTO", "extra": 1},
                       {"tipo": "volumen", "nivel": 2, "ms": 1}):
        assert orden(**incompleta).status_code == 422, incompleta
    assert cliente.get("/v1/ordenes").json() == {"seq": 0, "ordenes": []}, "nada de eso llegó a la página"


def test_nada_de_lo_que_la_pagina_pide_se_sirve_con_no_store(cliente):
    """#116: con `Cache-Control: no-store` el Chromium del pod deja abierta una memoria compartida de 2 MiB por CADA
    petición de la página (medido en el pod: ~500 descriptores por minuto sin meseta, el arte y los dos reportes de
    250 ms). `no-cache` pide lo mismo (revalidar siempre) y no la deja. Aquí solo se vigila la cabecera: el conteo real
    de descriptores del renderer lo vigila `pod.yml` con el Chromium de la imagen."""
    respuestas = [cliente.get(r) for r in ("/", "/escenario.json", "/escena/en-vivo", "/web/escenario.js", "/arte/cuadro.png",
                                           "/paginas/viva.html", "/v1/ordenes?desde=0", "/v1/estado", "/v1/salud")]
    respuestas.append(cliente.post("/v1/estado", json={"listo": True}))
    respuestas.append(cliente.post("/v1/ordenes", json={"tipo": "escena", "nombre": "CANTO"}))
    for r in respuestas:
        assert r.status_code == 200, (r.request.url, r.status_code)
        assert r.headers["cache-control"] == "no-cache", r.request.url


def test_la_pagina_que_se_recarga_vuelve_a_la_ultima_escena_pedida(cliente):
    assert cliente.post("/v1/ordenes", json={"tipo": "escena", "nombre": "CANTO"}).status_code == 200
    cliente.post("/v1/ordenes", json={"tipo": "escena", "nombre": "NADA"})
    assert cliente.get("/escenario.json").json()["escena_pedida"] == "CANTO"
    assert cliente.get("/v1/ordenes?desde=0").json()["ordenes"] == [{"tipo": "escena", "nombre": "CANTO", "seq": 1}]


def test_el_estado_se_guarda_con_tope_y_dice_si_la_pagina_sigue_viva(cliente):
    assert cliente.get("/v1/salud").json() == {"ok": True, "pagina_viva": False, "pagina_lista": False, "edad_ms": None}
    assert cliente.post("/v1/estado", content=b"no json").status_code == 400
    assert cliente.post("/v1/estado", json=[1]).status_code == 400
    assert cliente.post("/v1/estado", content=b'{"x":"' + b"a" * 300_000 + b'"}').status_code == 413
    cliente.post("/v1/estado", json={"listo": True})
    assert cliente.get("/v1/salud").json()["pagina_lista"] is True
    cliente.reloj.avanzar(3100)
    # la salud también dice hace cuánto reportó la página: es lo que el medidor del pod guarda por muestra (#65)
    assert cliente.get("/v1/salud").json() == {"ok": True, "pagina_viva": False, "pagina_lista": False, "edad_ms": 3100}


# ── el adaptador del Conductor ────────────────────────────────────

class AvatarDoble:
    def __init__(self):
        self.llamadas = []

    def __getattr__(self, nombre):
        return lambda *a: self.llamadas.append((nombre, *a)) or nombre


def _web(cliente, **kw):
    return EscenaWeb(cliente=cliente, avatar=AvatarDoble(), **kw)


def _ordenes(cliente):
    return [{k: v for k, v in o.items() if k != "seq"} for o in cliente.get("/v1/ordenes?desde=0").json()["ordenes"]]


def test_el_adaptador_manda_cada_cosa_con_su_forma(cliente):
    w = _web(cliente)
    w.cambiar("CANTO")
    w.reproducir_medio("v1", "clip")
    w.detener_medio()
    w.efecto("e1", "celebracion")
    w.musica_iniciar("m1", "sonidero-fondo.mp3", 0.5)
    w.volumen(0.2, 800)
    w.musica_detener()
    assert w.evento("sub", "alguien", "alguien se suscribió") is True
    assert w.chat("twitch", "otra", "hola") is True
    assert _ordenes(cliente) == [
        {"tipo": "escena", "nombre": "CANTO"}, {"tipo": "medio", "clave": "v1", "archivo": "clip"}, {"tipo": "detener_medio"},
        {"tipo": "efecto", "clave": "e1", "nombre": "celebracion"},
        {"tipo": "musica", "clave": "m1", "archivo": "sonidero-fondo.mp3", "nivel": 0.5},
        {"tipo": "volumen", "nivel": 0.2, "ms": 800}, {"tipo": "detener_musica"},
        {"tipo": "evento", "datos": {"type": "sub", "user": "alguien", "text": "alguien se suscribió"}},
        {"tipo": "chat", "datos": {"source": "twitch", "user": "otra", "text": "hola"}},
    ]
    assert w.avatar.llamadas == [("detener_canto",)], "cortar el medio también corta la canción"
    assert w.cambiar("NADA") is None and w.chat("x", "y", "z") is True


def test_el_canto_lo_hace_el_avatar(cliente):
    w = _web(cliente)
    w.precargar("c", {"p": 1})
    w.cantar("c", {"p": 1})
    assert w.canto_estado("c") == "canto_estado" and w.canto_limpio() == "canto_limpio"
    w.canto_cerrar("feliz")
    assert [x[0] for x in w.avatar.llamadas] == ["precargar", "cantar", "canto_estado", "canto_limpio", "canto_cerrar"]


def test_el_conductor_solo_sabe_lo_que_la_pagina_reporto(cliente):
    w = _web(cliente, vida_ms=3000)
    assert (w.actual(), w.estado_medio("v"), w.efecto_lanzado("e"), w.musica_estado("m"), w.volumen_actual()) == (
        None, "desconocido", False, "desconocido", None)
    assert w.musica_activa() is True, "sin reporte no se puede decir que la música ya se apagó"
    cliente.post("/v1/estado", json={"escena": "CANTO", "medios": {"v": "reproduciendo"}, "efectos": ["e"],
                                     "musica": {"clave": "m", "sonando": True, "volumen": 0.4}, "musicas_terminadas": ["vieja"]})
    assert (w.actual(), w.estado_medio("v"), w.efecto_lanzado("e"), w.musica_estado("m"), w.volumen_actual()) == (
        "CANTO", "reproduciendo", True, "reproduciendo", 0.4)
    assert w.musica_estado("vieja") == "terminado" and w.musica_estado("otra") == "desconocido"
    assert w.estado_medio("x") == "desconocido" and w.efecto_lanzado("x") is False and w.musica_activa() is True
    cliente.post("/v1/estado", json={"escena": "CANTO", "musica": {"clave": "m", "sonando": False, "volumen": 0.4}})
    assert w.musica_estado("m") == "desconocido", "pedida no es sonando"
    cliente.post("/v1/estado", json={"escena": "CANTO", "musica": None, "musicas_terminadas": ["m"]})
    assert w.musica_activa() is False and w.musica_estado("m") == "terminado"
    cliente.reloj.avanzar(3001)
    assert w.actual() is None and w.musica_activa() is True, "una página que dejó de reportar no cuenta"


def test_sin_servidor_no_se_da_nada_por_hecho():
    w = EscenaWeb("http://127.0.0.1:9", avatar=AvatarDoble())
    w.cambiar("CANTO")
    assert w.actual() is None and w.chat("a", "b", "c") is False


def test_sin_el_arte_no_se_levanta(mundo, tmp_path, capsys):
    datos = tmp_path / "datos"
    shutil.copytree(mundo.datos, datos)
    (datos / mundo.montaje.manifiesto.carpeta / "cuadro.png").unlink()
    with pytest.raises(EscenasIncompletas) as e:
        desde_paquete(mundo.paquete, datos)
    assert "cuadro.png" in str(e.value)
    assert main(["--datos", str(datos), "--personajes", str(mundo.personajes), "escenas", "servir", "--personaje", "pixela",
                 "--sin-avatar"]) == 1
    assert "cuadro.png" in capsys.readouterr().out
