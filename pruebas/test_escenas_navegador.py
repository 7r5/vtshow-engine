"""Las escenas web en un Chromium de verdad: cada capa donde dice, el cambio con su transición, la música que
sigue o se corta, las páginas que viven entre escenas, el avatar incrustado con su letra, y lo que se reporta.
Al final, las 16 escenas de Pixela con un arte de mentiras: cargan, sin errores y sin pedir nada fuera.

Sin Chromium estas pruebas se saltan; en CI (VTSHOW_EXIGIR_NAVEGADOR=1) fallarían si no lo hay."""
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from avatar_mundo import escribir_wav, lanzar, playwright_iniciado, preparar_arte, servidor_vivo
from escenas_mundo import RAIZ, arte_de_mentiras, grabar_webm, mundo_escenas
from test_avatar_navegador import esperar, plan
from vtshow.avatar.cliente import AvatarWeb
from vtshow.avatar.servidor import desde_paquete as avatar_desde_paquete
from vtshow.escenas import config as cfg
from vtshow.escenas.servidor import crear_app, desde_paquete

# Solo para pruebas/test_escenas_mutaciones.py: copias de las páginas rotas a propósito.
WEB_ROTA = Path(os.environ["VTSHOW_WEB_ESCENAS"]) if os.environ.get("VTSHOW_WEB_ESCENAS") else None
AVATAR_ROTA = Path(os.environ["VTSHOW_WEB"]) if os.environ.get("VTSHOW_WEB") else None
PAGINAS_ROTAS = Path(os.environ["VTSHOW_PAGINAS_ESCENAS"]) if os.environ.get("VTSHOW_PAGINAS_ESCENAS") else None
K = 2 / 3   # 1920×1080 en 1280×720

ESPIA = """
window.__errores = [];
window.addEventListener("error", (e) => window.__errores.push(String(e.message)));
window.__audios = [];
const _Audio = window.Audio;
window.Audio = function (...a) { const x = new _Audio(...a); window.__audios.push(x); return x; };
window.Audio.prototype = _Audio.prototype;
document.addEventListener("playing", (e) => { if (e.target.id === "transicion") window.__transicion = performance.now(); }, true);
"""


@pytest.fixture(scope="module")
def chromium():
    with playwright_iniciado() as pw:
        nav = lanzar(pw)
        try:
            pagina = nav.new_page()
            webm = grabar_webm(pagina)
            pagina.close()
            yield nav, webm
        finally:
            nav.close()


@pytest.fixture(scope="module")
def avatar(tmp_path_factory, chromium):
    base = tmp_path_factory.mktemp("avatar-escenas")
    arte = preparar_arte(base)
    audio = base / "datos" / "personajes" / "pixela"
    hashes = {"mezcla_sha256": escribir_wav(audio / "canciones" / "mezcla.wav", 9, [(0, 9, 0.3)], canales=2),
              "guia_sha256": escribir_wav(audio / "canciones" / "guia.wav", 9, [(1.0, 2.0, 0.5)])}
    with servidor_vivo(avatar_desde_paquete(arte.paquete, arte.datos, audio=audio, web=AVATAR_ROTA)) as url:
        yield url, hashes


class Show:
    def __init__(self, url, nav):
        self.url, self.nav = url, nav
        self.paginas = []
        self.errores, self.pedidos = [], []

    def abrir(self, ruta="/?pruebas=1", ancho=1280, alto=720, esperar_listo=True):
        contexto = self.nav.new_context(viewport={"width": ancho, "height": alto})
        contexto.add_init_script(ESPIA)
        pagina = contexto.new_page()
        self.paginas.append(contexto)
        pagina.on("pageerror", lambda e: self.errores.append(str(e)))
        pagina.on("console", lambda m: m.type == "error" and self.errores.append(m.text))
        pagina.on("request", lambda r: self.pedidos.append(r.url))
        desde = time.time() * 1000
        pagina.goto(self.url + ruta)
        if esperar_listo:
            esperar(lambda: (self.foto() or {}).get("t_ms", 0) >= desde and self.foto()["escena"], 15, "la página no quedó lista")
        return pagina

    def orden(self, **cuerpo):
        r = httpx.post(self.url + "/v1/ordenes", json=cuerpo)
        assert r.status_code == 200, r.text

    def foto(self):
        return httpx.get(self.url + "/v1/estado").json()["estado"]

    def ir(self, escena):
        self.orden(tipo="escena", nombre=escena)
        esperar(lambda: self.foto()["escena"] == escena and not self.foto()["transicion"], 8, f"no cambió a {escena}")

    def cerrar(self):
        for c in self.paginas:
            c.close()


@pytest.fixture(scope="module")
def mundo(tmp_path_factory, chromium):
    return mundo_escenas(tmp_path_factory.mktemp("navegador"), webm=chromium[1])


@pytest.fixture
def show(mundo, chromium, avatar):
    app = desde_paquete(mundo.paquete, mundo.datos, avatar_url=avatar[0], web=WEB_ROTA)
    with servidor_vivo(app) as url:
        s = Show(url, chromium[0])
        try:
            yield s
        finally:
            s.cerrar()


def caja(pagina, nombre):
    return pagina.evaluate("""(n) => { const r = document.querySelector(`[data-nombre="${n}"]`).getBoundingClientRect();
        return [r.x, r.y, r.width, r.height]; }""", nombre)


def cerca(medido, esperado, tol=1.5):
    assert all(abs(a - b) <= tol for a, b in zip(medido, esperado)), f"{medido} ≠ {esperado}"


def marco(pagina, archivo):
    # `pagina.evaluate` hace un viaje de ida y vuelta a Chromium: sin él, esperar con time.sleep no deja que Playwright
    # procese los eventos de los iframes nuevos y `pagina.frames` no los ve nunca.
    esperar(lambda: pagina.evaluate("1") == 1 and any(archivo in f.url for f in pagina.frames), 5, f"no está {archivo}")
    return next(f for f in pagina.frames if archivo in f.url)


def llegados(pagina, archivo, tipo):
    return [m for m in marco(pagina, archivo).evaluate("window.llegados") if m["tipo"] == tipo]


def test_la_escena_inicial_pone_cada_capa_en_su_sitio_y_no_pide_nada_fuera(show, avatar):
    pagina = show.abrir()
    assert show.foto()["escena"] == "YA COMENZAMOS"
    cerca(caja(pagina, "fondo"), [0, 0, 1280, 720])
    cerca(caja(pagina, "espia"), [300 * K, 150 * K, 960 * K, 540 * K])
    cerca(caja(pagina, "chat"), [1200 * K, 60 * K, 400 * K, 600 * K])
    esperar(lambda: pagina.evaluate("[...document.querySelectorAll('img.capa')].every((i) => i.complete && i.naturalWidth > 0)"), 5)
    assert "tz=America%2FMexico_City" in marco(pagina, "espia.html").url
    time.sleep(0.5)
    assert show.foto()["pagina"]["errores"] == [] and show.errores == [], show.errores
    fuera = [u for u in show.pedidos if not u.startswith((show.url, avatar[0], "data:", "blob:"))]
    assert not fuera, fuera
    assert pagina.evaluate("document.querySelector('#avatar').classList.contains('oculta')"), "esta escena no lleva avatar"


def test_cambiar_de_escena_espera_el_punto_de_la_transicion(show):
    pagina = show.abrir()
    pagina.evaluate("""() => { window.__corte = null; const mira = () => {
        if (window.vtshow.escena === "EN VIVO") window.__corte = performance.now(); else requestAnimationFrame(mira); };
        mira(); }""")
    show.orden(tipo="escena", nombre="EN VIVO")
    esperar(lambda: show.foto()["transicion"], 3, "no reportó la transición")
    assert show.foto()["escena"] == "YA COMENZAMOS", "todavía no se ve la nueva"
    esperar(lambda: pagina.evaluate("window.__corte"), 8, "no cambió")
    entre = pagina.evaluate("window.__corte - window.__transicion")
    assert 450 <= entre <= 1500, f"cortó a los {entre} ms (el punto es 500)"
    esperar(lambda: not pagina.evaluate("!!document.querySelector('#transicion')"), 5, "el video de la transición no se quitó")
    assert show.foto()["pagina"]["errores"] == []
    assert not pagina.evaluate("!!document.querySelector('[data-nombre=\"espia\"]')"), "lo de la escena anterior se quitó"


def test_en_vivo_capas_en_espejo_giro_video_y_avatar_encuadrado(show, avatar):
    desde = time.time() * 1000
    pagina = show.abrir()
    show.ir("EN VIVO")
    cerca(caja(pagina, "cuadro"), [900 * K - 200 * K, 300 * K, 200 * K, 150 * K])
    giro = pagina.evaluate("document.querySelector('[data-nombre=\"sticker\"]').style.transform")
    assert giro.startswith("rotate(10deg)"), giro
    esperar(lambda: not pagina.evaluate("document.querySelector('[data-nombre=\"sticker\"]').paused"), 5, "el video no corre")
    assert not pagina.evaluate("document.querySelector('#avatar').classList.contains('oculta')")
    z = pagina.evaluate("""[...document.querySelectorAll('#avatar, [data-nombre="sticker"], [data-nombre="chat"]')]
        .map((e) => [e.dataset.nombre || e.id, +e.style.zIndex])""")
    z = dict((n, v) for n, v in z)
    assert z["sticker"] < z["avatar"] < z["chat"], z

    def encuadre_de_la_escena():
        # El servidor del avatar dura todo el módulo y el avatar arranca con su propio encuadre, que ya cae en el
        # centro (la misma `ox`): solo vale un reporte de esta página y con la altura que pide la escena.
        f = httpx.get(avatar[0] + "/v1/estado").json()["estado"]
        e = f and f["t_ms"] >= desde and f["pagina"].get("encuadre")
        return e if e and abs(e["oy"] - 700 * K) < 1 else None
    e = esperar(encuadre_de_la_escena, 8, "el avatar no tomó el encuadre")
    cerca([e["ox"], e["oy"]], [960 * K, 700 * K])
    assert abs(e["escala"] - 0.5 * K) < 1e-6
    avatar_frame = marco(pagina, "incrustado=1")
    assert avatar_frame.evaluate("getComputedStyle(document.querySelector('#letra')).visibility") == "hidden"
    assert show.foto()["pagina"]["avatar_listo"] is True


def test_la_musica_sigue_entre_escenas_con_la_misma_lista_y_cambia_o_se_corta_en_las_demas(show):
    pagina = show.abrir()
    esperar(lambda: (show.foto()["fondo"] or {}).get("sonando"), 5, "no suena la música de la escena")
    assert show.foto()["fondo"]["lista"] == "fondo" and show.foto()["fondo"]["volumen"] == 0.2
    esperar(lambda: show.foto()["fondo"]["pista"] == 1, 5, "no pasó a la siguiente pista")
    cuantos = pagina.evaluate("window.__audios.length")
    show.ir("EN VIVO")
    assert pagina.evaluate("window.__audios.length") == cuantos, "la misma lista no se vuelve a empezar"
    show.ir("CANTO")
    assert show.foto()["fondo"] is None
    assert pagina.evaluate("window.__audios.every((a) => a.paused)")
    show.ir("GRACIAS")
    esperar(lambda: (show.foto()["fondo"] or {}).get("sonando"), 5)
    assert show.foto()["fondo"]["lista"] == "otra"


def test_la_musica_de_una_receta_sube_baja_y_se_apaga_y_los_efectos_no_se_repiten(show):
    pagina = show.abrir()
    show.ir("SONIDERA")
    show.orden(tipo="musica", clave="m1", archivo="sonidero-fondo.mp3", nivel=0.5)
    esperar(lambda: (show.foto()["musica"] or {}).get("sonando"), 5, "no suena")
    assert show.foto()["musica"] == {"clave": "m1", "archivo": "sonidero-fondo.mp3", "sonando": True, "volumen": 0.5}
    assert abs(pagina.evaluate("window.__audios.at(-1).volume") - 0.4) < 1e-6, "el volumen del medio también cuenta"
    cuantos = pagina.evaluate("window.__audios.length")
    show.orden(tipo="musica", clave="m1", archivo="sonidero-fondo.mp3", nivel=0.5)
    show.orden(tipo="volumen", nivel=0.1, ms=1200)
    vistos = []
    esperar(lambda: vistos.append(show.foto()["musica"]["volumen"]) or vistos[-1] == 0.1, 5, "no llegó al volumen pedido")
    assert any(0.15 < v < 0.45 for v in vistos), f"el volumen saltó en vez de bajar: {vistos}"
    time.sleep(0.8)
    esperar(lambda: show.foto()["musica"]["sonando"], 2, "la cama no se repite (dura 0.5 s)")
    assert pagina.evaluate("window.__audios.length") == cuantos, "la misma clave no empieza otra"
    show.orden(tipo="efecto", clave="e1", nombre="celebracion")
    esperar(lambda: "e1" in show.foto()["efectos"], 5, "no sonó el efecto")
    cuantos = pagina.evaluate("window.__audios.length")
    show.orden(tipo="efecto", clave="e1", nombre="celebracion")
    time.sleep(0.5)
    assert pagina.evaluate("window.__audios.length") == cuantos and show.foto()["efectos"].count("e1") == 1
    show.orden(tipo="detener_musica")
    esperar(lambda: show.foto()["musica"] is None, 3)
    assert show.foto()["musicas_terminadas"] == ["m1"]
    assert pagina.evaluate("window.__audios.every((a) => a.paused || a.ended)")


def test_un_medio_se_reporta_de_principio_a_fin_y_se_puede_cortar(show):
    pagina = show.abrir()
    show.orden(tipo="medio", clave="v1", archivo="clip")
    vistos = []
    esperar(lambda: vistos.append(show.foto()["medios"].get("v1")) or vistos[-1] == "terminado", 8, f"no terminó: {vistos[-3:]}")
    assert "reproduciendo" in vistos
    assert pagina.evaluate("!document.querySelector('.medio')")
    show.orden(tipo="medio", clave="v2", archivo="largo")
    esperar(lambda: show.foto()["medios"].get("v2") == "reproduciendo", 5)
    show.orden(tipo="detener_medio")
    esperar(lambda: "v2" not in show.foto()["medios"], 5, "no se cortó")
    assert show.foto()["medios"] == {"v1": "terminado"}


def test_el_chat_y_las_paginas_persistentes_viven_entre_escenas(show):
    pagina = show.abrir()
    show.orden(tipo="chat", datos={"source": "twitch", "user": "a", "text": "hola"})
    show.orden(tipo="evento", datos={"type": "sub", "user": "a", "text": "a se suscribió"})
    esperar(lambda: llegados(pagina, "chat.html", "chat"), 5, "el chat no llegó a la ventana")
    esperar(lambda: llegados(pagina, "viva.html", "evento") and llegados(pagina, "espia.html", "evento"), 5,
            "el evento no llegó a las páginas")
    assert llegados(pagina, "chat.html", "chat")[0]["mensaje"] == {"source": "twitch", "user": "a", "text": "hola"}
    assert llegados(pagina, "chat.html", "evento") == []
    nacieron = {a: marco(pagina, a).evaluate("window.nacio") for a in ("chat.html", "viva.html", "espia.html")}
    for escena in ("EN VIVO", "GRACIAS", "YA COMENZAMOS"):
        show.ir(escena)
    assert marco(pagina, "chat.html").evaluate("window.nacio") == nacieron["chat.html"], "el chat se recargó"
    assert marco(pagina, "viva.html").evaluate("window.nacio") == nacieron["viva.html"], "la página persistente se recargó"
    assert llegados(pagina, "chat.html", "chat") and llegados(pagina, "viva.html", "evento")
    esperar(lambda: marco(pagina, "espia.html").evaluate("window.nacio") != nacieron["espia.html"], 5,
            "una página que no persiste se vuelve a crear al entrar")


def test_fondo_de_color_fuera_y_la_letra_del_canto_la_pinta_la_escena(show, avatar):
    url_avatar, hashes = avatar
    pagina = show.abrir()
    show.ir("CANTO")
    esperar(lambda: pagina.evaluate("document.querySelector('[data-nombre=\"consola\"]').dataset.lista"), 5)
    assert pagina.evaluate("document.querySelector('[data-nombre=\"consola\"]').getContext('2d').getImageData(10, 10, 1, 1).data[3]") == 0
    esperar(lambda: show.foto()["pagina"]["avatar_listo"], 10)
    assert pagina.evaluate("document.querySelector('#letra').hidden")
    web = AvatarWeb(url_avatar)
    web.cantar("escena-1", plan(**hashes))
    try:
        actual = "document.querySelector('#letra .actual').textContent"
        esperar(lambda: pagina.evaluate(actual) == "primera línea", 12, "la letra no llegó a la escena")
        cerca(pagina.evaluate("(() => { const r = document.querySelector('#letra').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()"),
              [100 * K, 50 * K, 1000 * K, 170 * K])
        # la línea entera y de un solo color mientras se canta: nada encima que se vaya rellenando
        assert pagina.evaluate("document.querySelector('#letra .actual').childElementCount") == 0
        assert pagina.evaluate("getComputedStyle(document.querySelector('#letra .actual')).color") == "rgb(255, 216, 74)"
    finally:
        web.detener_canto()
        web.canto_cerrar("feliz")
    esperar(lambda: pagina.evaluate("document.querySelector('#letra .actual').textContent") == "", 5, "la letra se quedó")


# Dónde cae cada cosa dentro de la caja de la letra, en px del lienzo (la escena de pruebas la pone de 1000×170).
MEDIR_LETRA = """() => {
  const caja = document.querySelector('#letra'), r = caja.getBoundingClientRect(), k = r.height / caja.offsetHeight;
  const de = (sel) => {
    const el = caja.querySelector(sel), x = el.getBoundingClientRect();
    return { arriba: (x.top - r.top) / k, abajo: (x.bottom - r.top) / k, izq: (x.left - r.left) / k, der: (x.right - r.left) / k,
      renglones: Math.round(el.offsetHeight / parseFloat(getComputedStyle(el).lineHeight)),
      tam: parseFloat(getComputedStyle(el).fontSize), cortada: el.scrollWidth > el.clientWidth };
  };
  return { actual: de('.actual'), siguiente: de('.siguiente') };
}"""


def test_una_linea_larga_se_encoge_hasta_caber_y_la_que_sigue_no_pasa_de_un_renglon(show):
    pagina = show.abrir()
    show.ir("CANTO")
    esperar(lambda: show.foto()["pagina"]["avatar_listo"], 10)
    marco_avatar = marco(pagina, "incrustado=1")
    larga = "una línea que no termina nunca " * 6

    def poner(actual, siguiente):
        marco_avatar.evaluate("([actual, siguiente]) => window.parent.postMessage({ vtshow: 'avatar', tipo: 'letra', actual, siguiente }, '*')",
                              [actual, siguiente])
        esperar(lambda: pagina.evaluate("[...document.querySelectorAll('#letra > div')].map((d) => d.textContent)") == [actual, siguiente], 5,
                "la letra no llegó")
        return pagina.evaluate(MEDIR_LETRA)

    corta = poner("corta", "la que sigue")
    assert corta["actual"]["tam"] == 52, "lo que cabe va al tamaño de la capa"
    for texto in (larga.strip(), "o" * 200):
        m = poner(texto, larga)
        for parte in (m["actual"], m["siguiente"]):
            assert parte["arriba"] >= -0.5 and parte["abajo"] <= 170.5 and parte["izq"] >= -0.5 and parte["der"] <= 1000.5, m
        assert m["actual"]["tam"] < 52 and not m["actual"]["cortada"], m
        assert m["siguiente"]["renglones"] == 1 and m["siguiente"]["cortada"] and m["siguiente"]["tam"] == corta["siguiente"]["tam"], m
    assert poner("corta otra vez", "")["actual"]["tam"] == 52, "el tamaño se recupera en la línea siguiente"


def test_la_letra_del_karaoke_se_dibuja_con_la_fuente_del_personaje(show):
    pagina = show.abrir()
    esperar(lambda: (show.foto()["pagina"].get("fuente_letra") or {}).get("estado") == "lista", 8,
            "la fuente de la letra no cargó")
    assert show.foto()["pagina"]["fuente_letra"]["archivo"] == "fuentes/letra-prueba.ttf"
    assert pagina.evaluate("[...document.fonts].some((f) => f.family === 'vtshow-letra' && f.status === 'loaded')")
    anchos = pagina.evaluate("""() => { const g = document.createElement('canvas').getContext('2d');
        g.font = '700 52px "vtshow-letra"'; const suya = g.measureText('primera línea').width;
        g.font = '700 52px sans-serif'; const sistema = g.measureText('primera línea').width;
        return [suya, sistema]; }""")
    assert anchos[0] > anchos[1] * 1.4, f"la letra no se mide con la fuente del personaje: {anchos}"
    assert pagina.evaluate("getComputedStyle(document.querySelector('#letra')).fontFamily").split(",")[0].strip(' "') == "vtshow-letra"
    pagina.evaluate("""() => { const c = document.querySelector('#letra'); c.hidden = false;
        c.querySelector('.actual').textContent = 'primera línea'; }""")
    esperar(lambda: pagina.evaluate("document.querySelector('#letra .actual').getBoundingClientRect().width") > 0, 5)
    con_la_suya = pagina.locator("#letra").screenshot()
    pagina.evaluate("document.querySelector('#letra').style.fontFamily = 'sans-serif'")
    con_la_del_sistema = pagina.locator("#letra").screenshot()
    assert con_la_suya != con_la_del_sistema, "la captura de la letra no cambia con la fuente del personaje"


def test_una_escena_fija_se_ve_sola_sin_sonar_ni_reportar(show, avatar):
    pagina = show.abrir("/escena/en-vivo", esperar_listo=False)
    esperar(lambda: pagina.evaluate("window.vtshow && window.vtshow.escena") == "EN VIVO", 10)
    time.sleep(0.8)
    assert show.foto() is None and not pagina.evaluate("window.__audios.length")
    assert not pagina.evaluate("!!document.querySelector('#avatar')")
    assert not [u for u in show.pedidos if "/v1/" in u]


def test_recargar_la_pagina_vuelve_a_la_ultima_escena_pedida_sin_transicion(show):
    pagina = show.abrir()
    show.ir("CANTO")
    desde = time.time() * 1000
    pagina.reload()
    esperar(lambda: show.foto()["t_ms"] >= desde and show.foto()["escena"] == "CANTO", 10, "no volvió a CANTO")
    assert not pagina.evaluate("window.__transicion")


# ── las escenas de Pixela, con arte de mentiras ─────────────────────

@pytest.fixture(scope="module")
def de_pixela(tmp_path_factory, chromium):
    montaje = cfg.cargar(RAIZ / "personajes" / "pixela")
    if PAGINAS_ROTAS:
        montaje.ruta = PAGINAS_ROTAS
    carpeta = tmp_path_factory.mktemp("pixela-escenas")
    arte_de_mentiras(montaje, carpeta, chromium[1])
    with servidor_vivo(crear_app(montaje, arte=carpeta, zona="America/Mexico_City", web=WEB_ROTA)) as url:
        yield montaje, url


@pytest.fixture
def pixela(de_pixela, chromium):
    s = Show(de_pixela[1], chromium[0])
    s.montaje = de_pixela[0]
    try:
        yield s
    finally:
        s.cerrar()


def errores_de_los_marcos(pagina):
    return [(f.url, e) for f in pagina.frames for e in f.evaluate("window.__errores || []")]


def test_las_16_escenas_de_pixela_cargan_sin_errores_y_sin_pedir_nada_fuera(pixela):
    for escena in pixela.montaje.escenario.escenas:
        pagina = pixela.abrir(f"/escena/{escena.id}", esperar_listo=False)
        esperar(lambda: pagina.evaluate("window.vtshow && window.vtshow.escena") == escena.nombre, 10, escena.nombre)
        pagina.wait_for_load_state("networkidle")
        time.sleep(0.4)
        assert pagina.evaluate("[...document.querySelectorAll('img.capa')].every((i) => i.complete && i.naturalWidth > 0)"), escena.nombre
        assert errores_de_los_marcos(pagina) == [], escena.nombre
        assert pixela.errores == [], (escena.nombre, pixela.errores)
        pagina.context.close()
        pixela.paginas.clear()
    fuera = [u for u in pixela.pedidos if not u.startswith((pixela.url, "data:", "blob:"))]
    assert not fuera, fuera


def _pasar_por_las_escenas_con_play_rechazado(pixela, nombre_del_error):
    pagina = pixela.abrir()
    pagina.evaluate("""(nombre) => { HTMLAudioElement.prototype.play = function () {
        return Promise.reject(new DOMException(nombre === "AbortError" ? "The play() request was interrupted by a call to pause()." : "play() failed", nombre)); }; }""",
                    nombre_del_error)
    for escena in [e.nombre for e in pixela.montaje.escenario.escenas]:
        pixela.ir(escena)
    return pagina


def test_una_musica_interrumpida_por_el_cambio_de_escena_no_es_un_error(pixela):
    """play() se rechaza con AbortError cuando la página pausa la pista que aún cargaba: pasa al cambiar de escena rápido
    (más seguido con la máquina cargada) y no es un fallo del show."""
    _pasar_por_las_escenas_con_play_rechazado(pixela, "AbortError")
    assert pixela.foto()["pagina"]["errores"] == [] and pixela.errores == [], pixela.errores


def test_una_musica_que_el_navegador_no_deja_sonar_si_se_reporta(pixela):
    """El filtro de arriba es solo para las interrupciones propias: cualquier otro rechazo de play() sigue reportándose."""
    _pasar_por_las_escenas_con_play_rechazado(pixela, "NotAllowedError")
    assert any(e.startswith("música ") for e in pixela.foto()["pagina"]["errores"]), pixela.foto()["pagina"]["errores"]


def test_el_show_de_pixela_pasa_por_todas_sus_escenas(pixela):
    pagina = pixela.abrir()
    for escena in [e.nombre for e in pixela.montaje.escenario.escenas]:
        pixela.ir(escena)
    assert pixela.foto()["pagina"]["errores"] == [] and pixela.errores == [], pixela.errores
    assert errores_de_los_marcos(pagina) == []


def _pasar_por_las_escenas_con_la_transicion_rechazada(pixela, nombre_del_error):
    pagina = pixela.abrir()
    pagina.evaluate("""(nombre) => { HTMLVideoElement.prototype.play = function () {
        return Promise.reject(new DOMException(nombre === "AbortError" ? "The play() request was interrupted because the media was removed from the document." : "play() failed", nombre)); }; }""",
                    nombre_del_error)
    for escena in [e.nombre for e in pixela.montaje.escenario.escenas]:
        pixela.ir(escena)
    return pagina


def test_una_transicion_quitada_de_la_pagina_a_media_reproduccion_no_es_un_error(pixela):
    """Con la máquina cargada el cambio de escena quita el video de la transición antes de que arranque: su play() se
    rechaza con AbortError («the media was removed from the document») y no es un fallo del show."""
    _pasar_por_las_escenas_con_la_transicion_rechazada(pixela, "AbortError")
    assert pixela.foto()["pagina"]["errores"] == [] and pixela.errores == [], pixela.errores


def test_una_transicion_que_el_navegador_no_deja_sonar_si_se_reporta_y_la_escena_cambia(pixela):
    """El filtro de arriba es solo para las interrupciones: cualquier otro rechazo de play() se reporta y el show sigue."""
    _pasar_por_las_escenas_con_la_transicion_rechazada(pixela, "NotAllowedError")
    errores = pixela.foto()["pagina"]["errores"]
    assert any(e.startswith("transición: ") for e in errores), errores


def test_las_paginas_de_pixela_muestran_el_chat_y_los_eventos(pixela):
    pagina = pixela.abrir()
    pixela.ir("EN VIVO")
    pixela.orden(tipo="chat", datos={"source": "twitch", "user": "alguien", "text": "x", "segments": [
        {"type": "text", "text": "holaaa "}, {"type": "emote", "url": "https://example.com/e.png", "name": "Kappa"}]})
    pixela.orden(tipo="evento", datos={"type": "sub", "user": "otra", "text": "otra se suscribió"})
    chat = marco(pagina, "chat.html")
    esperar(lambda: "alguien›holaaa Kappa" in chat.evaluate("document.querySelector('#list').textContent"), 5, "no salió el mensaje")
    overlay = marco(pagina, "en-vivo.html")
    esperar(lambda: overlay.evaluate("document.querySelector('#eventos').classList.contains('on')"), 5, "no salió el evento")
    assert "otra se suscribió" in overlay.evaluate("document.querySelector('#lista').textContent")
    assert not [u for u in pixela.pedidos if "example.com" in u]


def test_la_cuenta_regresiva_usa_la_hora_del_personaje_no_la_de_la_maquina(de_pixela, chromium):
    contexto = chromium[0].new_context(timezone_id="UTC", viewport={"width": 1920, "height": 1080})
    try:
        pagina = contexto.new_page()
        pagina.clock.set_fixed_time(datetime(2026, 12, 17, 0, 30, tzinfo=timezone.utc))   # 18:30 en Ciudad de México
        pagina.goto(de_pixela[1] + "/paginas/empieza-en.html?tz=America%2FMexico_City")
        esperar(lambda: pagina.evaluate("document.querySelector('#reloj').textContent") == "35:00", 5,
                "no faltan 35 minutos para las 19:05 de allá")
        assert pagina.evaluate("document.querySelector('.statusbar .hora').textContent") == "18:30"
        assert pagina.evaluate("document.querySelector('#pct').textContent") == "41%"
    finally:
        contexto.close()


COLGADO = """
const _fetch65 = window.fetch.bind(window);
const _colgados65 = {};
window.fetch = (url, opciones) => {
  const u = String(url);
  const clave = u.includes("/v1/estado") ? "estado" : (u === "/v1/ordenes" ? "ordenes" : null);
  if (clave && !_colgados65[clave]) {   // nunca se resuelve por sí solo; solo lo corta el aborto del llamador
    _colgados65[clave] = true;
    return new Promise((_, rechazar) => opciones?.signal?.addEventListener("abort", () => rechazar(new DOMException("abortado", "AbortError"))));
  }
  return _fetch65(url, opciones);
};
"""


def test_un_fetch_colgado_no_deja_de_reportar_ni_de_recibir_ordenes(show):
    """#65: un `fetch` que nunca responde no puede congelar los reportes ni el bucle de órdenes.

    Sin el tiempo máximo de `fetchConTope`, el primer reporte colgado deja `enVuelo` en `true` para
    siempre (la página nunca reporta) y el bucle se queda esperando el `seq` inicial (nunca recibe
    órdenes): esta prueba falla en los dos `esperar`.
    """
    contexto = show.nav.new_context(viewport={"width": 1280, "height": 720})
    show.paginas.append(contexto)
    contexto.add_init_script(ESPIA)
    contexto.add_init_script(COLGADO)
    pagina = contexto.new_page()
    pagina.on("pageerror", lambda e: show.errores.append(str(e)))
    pagina.goto(show.url + "/?pruebas=1")
    esperar(lambda: (show.foto() or {}).get("escena"), 15, "la página no reportó tras el fetch colgado")
    t1 = show.foto()["t_ms"]
    esperar(lambda: show.foto()["t_ms"] > t1, 10, "los reportes no siguieron tras el fetch colgado")
    show.ir("CANTO")   # el bucle de órdenes también se recuperó del cuelgue inicial
