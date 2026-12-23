"""Servidor del avatar: el arte se revisa antes de salir, solo se sirve lo que debe, y el canal de órdenes y
estado dice la verdad (una página que dejó de reportar no se hace pasar por una que sigue cantando)."""
import asyncio
import json
import shutil

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from avatar_mundo import preparar_arte
from vtshow.avatar import config as cfg
from vtshow.avatar.cliente import AvatarWeb
from vtshow.avatar.servidor import ArteIncompleto, crear_app, desde_paquete
from vtshow.cli import main
from vtshow.reloj import RelojFalso


@pytest.fixture(scope="module")
def arte(tmp_path_factory):
    return preparar_arte(tmp_path_factory.mktemp("avatar"))


@pytest.fixture
def copia(arte, tmp_path):
    """Una copia del arte para dañarla sin afectar a las demás pruebas."""
    shutil.copytree(arte.personajes, tmp_path / "personajes")
    shutil.copytree(arte.datos, tmp_path / "datos")
    return tmp_path


def paquete_de(copia):
    from vtshow.personajes import cargar
    return cargar(copia / "personajes" / "pixela")


@pytest.fixture
def reloj():
    return RelojFalso()


@pytest.fixture
def app(arte, reloj, tmp_path):
    (tmp_path / "audio").mkdir()
    (tmp_path / "audio" / "c.mp3").write_bytes(b"ID3")
    (tmp_path / "audio" / "nota.yaml").write_text("secreto: 1")
    return desde_paquete(arte.paquete, arte.datos, audio=tmp_path / "audio", reloj=reloj)


@pytest.fixture
def http(app):
    return TestClient(app)


# ── el arte se revisa antes de salir ──────────────────────────────

def test_el_avatar_de_pixela_completo_se_levanta_y_la_pagina_recibe_sus_40_estados(http, arte):
    c = http.get("/config.json").json()
    assert c["base"] == "feliz" and len(c["estados"]) == 40 == len(arte.estados)
    assert c["boca"] == {"umbral": 0.08, "histeresis": 0.02, "suavizado_ms": 60, "umbral_envolvente": 0.06, "histeresis_envolvente": 0.02}
    assert c["flotar"] == {"amplitud_px": 16.0, "periodo_ms": 4000}, "el vaivén de «Float» llega a la página (#21)"
    assert c["balanceo_maximo"]["amplitud_px"] == 18 and c["balanceo_maximo"]["rebote_px"] == 8, "lo más que se mueve en una canción"
    capas = http.get("/arte/avatar_capas.json").json()
    assert {e["nombre"] for e in capas["estados"]} == set(arte.estados)
    assert http.get("/").status_code == 200 and "avatar.js" in http.get("/").text
    for archivo in ("motor.js", "avatar.js", "estilo.css"):
        assert http.get(f"/web/{archivo}").status_code == 200
    assert "javascript" in http.get("/web/motor.js").headers["content-type"], "los módulos de ES necesitan el tipo de JavaScript"
    assert http.get("/web/motor.js").headers["cache-control"] == "no-cache"


def _problemas(copia):
    with pytest.raises(ArteIncompleto) as e:
        desde_paquete(paquete_de(copia), copia / "datos")
    return " | ".join(e.value.problemas)


def _carpeta(copia):
    m = yaml.safe_load((copia / "personajes" / "pixela" / "arte" / "manifiesto.yaml").read_text(encoding="utf-8"))
    return copia / "datos" / m["carpeta"]


def test_una_capa_que_falta_o_cambio_no_deja_salir_al_avatar(copia):
    capa = next((_carpeta(copia) / "capas").glob("charro-grito-*.png"))
    original = capa.read_bytes()
    capa.write_bytes(original + b"x")
    assert "no coincide con su SHA-256" in _problemas(copia)
    capa.unlink()
    assert "falta" in _problemas(copia)


def test_una_capa_que_no_mide_lo_que_dice_el_modelo_se_rechaza_aunque_el_manifiesto_no_se_revise(copia):
    from modelo_falso import png
    carpeta = _carpeta(copia)
    capa = next((carpeta / "capas").glob("feliz-cuerpo.png"))
    capa.write_bytes(png(10, 10))
    capas, problemas = cfg.revisar_arte(paquete_de(copia).avatar, carpeta, manifiesto=None)
    assert any("feliz-cuerpo.png" in p and "mide" in p for p in problemas)


def test_un_estado_de_avatar_yaml_que_el_modelo_no_tiene_se_rechaza(copia):
    ruta = copia / "personajes" / "pixela" / "avatar.yaml"
    y = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    y["estados"].append("estado-fantasma")
    ruta.write_text(yaml.safe_dump(y, allow_unicode=True), encoding="utf-8")
    assert "estado-fantasma" in _problemas(copia)


def test_sin_capas_extraidas_o_con_otro_formato_no_se_levanta(copia):
    carpeta = _carpeta(copia)
    j = carpeta / "avatar_capas.json"
    d = json.loads(j.read_text(encoding="utf-8"))
    d["formato"] = 99
    j.write_text(json.dumps(d), encoding="utf-8")
    assert "formato" in _problemas(copia)
    j.unlink()
    assert "falta" in _problemas(copia)
    (copia / "personajes" / "pixela" / "arte" / "manifiesto.yaml").unlink()
    assert "manifiesto" in _problemas(copia)


def test_la_linea_de_comandos_no_levanta_un_avatar_incompleto(copia, capsys):
    (_carpeta(copia) / "avatar_capas.json").unlink()
    assert main(["--datos", str(copia / "datos"), "--personajes", str(copia / "personajes"), "avatar", "--personaje", "pixela"]) == 1
    assert "no se puede dibujar completo" in capsys.readouterr().out


def test_una_clave_de_dedo_en_avatar_yaml_no_se_ignora(arte, tmp_path):
    from pydantic import ValidationError
    from vtshow.personajes.paquete import AvatarYaml
    base = {"base": "feliz", "estados": ["feliz"]}
    AvatarYaml(**base, boca={"umbral": 0.1, "histeresis": 0.02, "suavizado_ms": 60})
    for malo in ({"boca": {"umbrall": 0.1}}, {"boca": {"umbral": 0.05, "histeresis": 0.05}}, {"boca": {"umbral": 1.5}},
                 {"boca": {"umbral_envolvente": 0.1, "histeresis_envolvente": 0.1}}, {"boca": {"umbral_envolvente": 0}},
                 {"respiracion": {"amplitud_px": 400}},
                 {"flotar": {"periodo_ms": 100}}, {"flotar": {"amplitud": 8}}, {"balanceo": {"amplitud_px": -1}}, {"encuadre": {"escala": 0}},
                 {"memoria": {"presupuesto_mb": 1}}):
        with pytest.raises(ValidationError):
            AvatarYaml(**base, **malo)


# ── lo que se sirve y lo que no ───────────────────────────────────

@pytest.mark.parametrize("ruta", [
    "/audio/../nota.yaml", "/audio/%2e%2e/nota.yaml", "/audio/..%2fnota.yaml", "/audio//etc/passwd", "/audio/nota.yaml",
    "/audio/no-existe.mp3", "/arte/capas/..%2favatar_capas.json", "/arte/capas/no-existe.png", "/arte/capas/feliz-cuerpo.jpg",
    "/web/servidor.py", "/web/index.html", "/web/..%2f..%2fcli.py", "/arte/otra.json",
])
def test_solo_se_sirve_lo_que_debe(http, ruta):
    assert http.get(ruta).status_code in (404, 422), ruta


def test_nada_de_lo_que_la_pagina_pide_se_sirve_con_no_store(http, tmp_path):
    """#116: con `Cache-Control: no-store` el Chromium del pod deja abierta una memoria compartida de 2 MiB por CADA
    petición de la página (reporta cada 250 ms: ~240 descriptores por minuto sin meseta). `no-cache` pide lo mismo
    (revalidar siempre) y no la deja. El conteo real de descriptores del renderer lo vigila `pod.yml` con el Chromium
    de la imagen; aquí solo la cabecera."""
    respuestas = [http.get(r) for r in ("/", "/web/avatar.js", "/arte/capas/feliz-cuerpo.png", "/audio/c.mp3", "/v1/ordenes",
                                        "/v1/estado", "/v1/salud")]
    respuestas.append(http.post("/v1/estado", json={"listo": True}))
    respuestas.append(http.post("/v1/ordenes", json={"tipo": "callar"}))
    for r in respuestas:
        assert r.status_code == 200, (r.request.url, r.status_code)
        assert r.headers["cache-control"] == "no-cache", r.request.url


def test_el_audio_y_las_capas_se_sirven(http, tmp_path):
    assert http.get("/audio/c.mp3").content == b"ID3"
    assert http.get("/arte/capas/feliz-cuerpo.png").headers["content-type"] == "image/png"


# ── órdenes ───────────────────────────────────────────────────────

def test_las_ordenes_llegan_en_orden_con_su_numero(http):
    assert http.get("/v1/ordenes").json() == {"seq": 0, "ordenes": []}
    assert http.post("/v1/ordenes", json={"tipo": "expresion", "nombre": "sorpresa"}).json() == {"seq": 1}
    assert http.post("/v1/ordenes", json={"tipo": "callar"}).json() == {"seq": 2}
    r = http.get("/v1/ordenes", params={"desde": 1}).json()
    assert [o["seq"] for o in r["ordenes"]] == [2] and r["ordenes"][0]["tipo"] == "callar" and r["seq"] == 2
    assert [o["tipo"] for o in http.get("/v1/ordenes", params={"desde": 0}).json()["ordenes"]] == ["expresion", "callar"]


@pytest.mark.parametrize("cuerpo, codigo", [
    ({"tipo": "bailar"}, 422), ({"tipo": "expresion"}, 422), ({"tipo": "cantar", "clave": "c1"}, 422),
    ({"tipo": "hablar", "clave": "v1", "ref": "a.wav", "sha256": "xyz"}, 422), ({"tipo": "callar", "extra": 1}, 422),
    ({"tipo": "expresion", "nombre": "normal"}, 409), ({"tipo": "cerrar_canto", "expresion_final": "normal"}, 409),
    ({"tipo": "cantar", "clave": "c1", "plan": {"expresiones": [{"desde_ms": 0, "expresion": "no-existe"}]}}, 409),
])
def test_una_orden_mal_hecha_o_con_un_estado_que_no_existe_se_rechaza(http, cuerpo, codigo):
    r = http.post("/v1/ordenes", json=cuerpo)
    assert r.status_code == codigo, r.text
    assert http.get("/v1/ordenes").json()["seq"] == 0, "no se guardó nada"


def test_la_pagina_espera_hasta_que_llega_una_orden(app):
    async def escenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://avatar") as c:
            espera = asyncio.create_task(c.get("/v1/ordenes", params={"desde": 0, "espera": 5}))
            await asyncio.sleep(0.1)
            assert not espera.done(), "sin órdenes se queda esperando"
            await c.post("/v1/ordenes", json={"tipo": "expresion", "nombre": "feliz"})
            r = (await asyncio.wait_for(espera, 2)).json()
            sin = await c.get("/v1/ordenes", params={"desde": 1, "espera": 0.2})
            return r, sin.json()
    r, sin = asyncio.run(escenario())
    assert r["ordenes"][0]["nombre"] == "feliz" and sin["ordenes"] == []


def test_solo_se_guardan_las_ultimas_200_ordenes(http):
    for _ in range(230):
        http.post("/v1/ordenes", json={"tipo": "callar"})
    r = http.get("/v1/ordenes", params={"desde": 0}).json()
    assert r["seq"] == 230 and len(r["ordenes"]) == 200 and r["ordenes"][0]["seq"] == 31


# ── estado ────────────────────────────────────────────────────────

def test_el_estado_dice_hace_cuanto_se_reporto(http, reloj):
    assert http.get("/v1/estado").json()["estado"] is None
    http.post("/v1/estado", json={"listo": True})
    reloj.avanzar(1500)
    f = http.get("/v1/estado").json()
    assert f["estado"] == {"listo": True} and f["edad_ms"] == 1500
    assert http.get("/v1/salud").json() == {"ok": True, "pagina_viva": True, "pagina_lista": True}
    reloj.avanzar(2000)
    assert http.get("/v1/salud").json()["pagina_viva"] is False, "una página que no reporta no está viva"


def test_el_estado_malo_o_enorme_se_rechaza(http):
    assert http.post("/v1/estado", content=b"no es json").status_code == 400
    assert http.post("/v1/estado", json=[1, 2]).status_code == 400
    assert http.post("/v1/estado", json={"x": "a" * 70_000}).status_code == 413


# ── el adaptador que usa el Conductor ─────────────────────────────

def foto(**kw):
    base = {"listo": True, "avatar": {"estado": "feliz"}, "canto": None, "voz": None, "limpio": True}
    base.update(kw)
    return base


def test_el_adaptador_lee_lo_que_la_pagina_reporta_y_nada_mas(app, http, reloj):
    av = AvatarWeb(cliente=http)
    assert av.actual() is None and av.canto_estado("c1") == {"estado": "desconocido"} and not av.canto_limpio(), "sin reporte no se sabe"
    cancion = {"clave": "c1", "estado": "reproduciendo", "cursor_ms": 4000, "linea": 2, "expresion": "charro grito",
               "guia_al_aire": False, "deriva_ms": 20, "error": None, "evidencia": {"lineas": [1, 2]}}
    http.post("/v1/estado", json=foto(avatar={"estado": "charro grito"}, canto=cancion, limpio=False))
    assert av.actual() == "charro grito"
    e = av.canto_estado("c1")
    assert e["estado"] == "reproduciendo" and e["linea"] == 2 and e["cursor_ms"] == 4000 and e["deriva_ms"] == 20
    assert av.canto_estado("otra") == {"estado": "desconocido"}, "de otra canción no se sabe nada"
    assert not av.canto_limpio()
    reloj.avanzar(3500)
    assert av.actual() is None and av.canto_estado("c1") == {"estado": "desconocido"}, "la página dejó de reportar"
    http.post("/v1/estado", json=foto())
    assert av.actual() == "feliz" and av.canto_limpio()


def test_el_adaptador_manda_ordenes_y_no_las_da_por_hechas(app, http):
    av = AvatarWeb(cliente=http)
    av.expresion("sorpresa")
    av.cantar("c1", {"expresiones": [{"desde_ms": 0, "expresion": "feliz"}]})
    av.canto_cerrar("feliz")
    av.hablar("v1", "voz/a.wav", "a" * 64)
    av.callar()
    av.expresion("normal")   # rechazada por el servidor: no revienta, y el Conductor lo vería al leer
    ordenes = http.get("/v1/ordenes", params={"desde": 0}).json()["ordenes"]
    assert [o["tipo"] for o in ordenes] == ["expresion", "cantar", "cerrar_canto", "hablar", "callar"]
    assert av.actual() is None, "mandar la orden no cambia lo que se lee"
    http.post("/v1/estado", json=foto(voz={"clave": "v1", "estado": "sonando"}))
    assert av.voz_estado("v1") == "sonando" and av.voz_estado("v2") == "desconocido"


def test_si_el_servidor_no_responde_se_lee_desconocido_y_no_se_revienta():
    av = AvatarWeb("http://127.0.0.1:9")   # nadie escucha
    av.expresion("feliz"); av.cantar("c", {}); av.canto_cerrar(None)
    assert av.actual() is None and av.canto_estado("c") == {"estado": "desconocido"} and not av.canto_limpio()
