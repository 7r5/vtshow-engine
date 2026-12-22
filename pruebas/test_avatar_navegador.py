"""El avatar web en un Chromium de verdad: dibuja los 40 estados, toca la canción con su letra, caras y boca,
y lo que reporta es lo que de verdad pasa. Todo contra el servidor real y audio con señal conocida.

Sin Chromium estas pruebas se saltan; en CI (VTSHOW_EXIGIR_NAVEGADOR=1) fallarían si no lo hay."""
import math
import os
import shutil
import time
from pathlib import Path

import httpx
import pytest

import modelo_falso as mf
from avatar_mundo import envolvente_de, escribir_wav, lanzar, playwright_iniciado, preparar_arte, servidor_vivo
from vtshow.avatar.servidor import desde_paquete

# Solo para pruebas/test_avatar_mutaciones.py: una copia de la página rota a propósito, para ver que estas pruebas se enteran.
WEB_ROTA = Path(os.environ["VTSHOW_WEB"]) if os.environ.get("VTSHOW_WEB") else None
DURACION_MS = 9000
GUIA_RAFAGAS = [(1.0, 2.0, 0.5), (3.0, 4.5, 0.5), (6.0, 7.0, 0.5)]   # cuándo habla la guía (s)
ADELANTO_MS = 630
ESPIA = """
window.__arranques = []; window.__conexiones = []; window.__terminadas = [];
const _start = AudioBufferSourceNode.prototype.start;
AudioBufferSourceNode.prototype.start = function (...a) {
  window.__arranques.push({ canales: this.buffer.numberOfChannels, duracion: this.buffer.duration });
  this.addEventListener("ended", () => window.__terminadas.push(performance.now()));
  return _start.apply(this, a);
};
const _connect = AudioNode.prototype.connect;
AudioNode.prototype.connect = function (destino, ...r) {
  window.__conexiones.push([this.constructor.name, destino?.constructor?.name, this.buffer?.numberOfChannels ?? null]);
  return _connect.call(this, destino, ...r);
};
"""


def plan(**extra):
    p = {
        "cancion_id": 1, "titulo": "Prueba", "mezcla": "canciones/mezcla.wav", "guia": "canciones/guia.wav",
        "guia_adelanto_ms": ADELANTO_MS, "boca_por": "guia", "duracion_ms": DURACION_MS,
        "letra": [{"n": 1, "inicio_ms": 1000, "fin_ms": 3000, "texto": "primera línea"},
                  {"n": 2, "inicio_ms": 4000, "fin_ms": 6500, "texto": "segunda línea"},
                  {"n": 3, "inicio_ms": 7000, "fin_ms": 8800, "texto": "tercera"}],
        "expresiones": [{"desde_ms": 0, "expresion": "charro sentida", "genero": "ranchera"},
                        {"desde_ms": 3000, "expresion": "charro alegre", "genero": "ranchera"},
                        {"desde_ms": 6000, "expresion": "texana ranchera", "genero": "ranchera"}],
        "balanceo": {"bpm": 120, "desfase_ms": 100, "perfiles": {
            "charro sentida": {"amplitud_px": 10, "rebote_px": 3, "golpes_por_tiempo": 0.5},
            "charro alegre": {"amplitud_px": 16, "rebote_px": 6, "golpes_por_tiempo": 1},
            "texana ranchera": {"amplitud_px": 12, "rebote_px": 4, "golpes_por_tiempo": 2}}},
        "genero": "ranchera", "fin_sostenido_ms": 2000, "deriva_maxima_ms": 80, "expresion_final": "feliz",
    }
    p.update(extra)
    return p


class Mundo:
    def __init__(self, base, arte, audio, url, nav, hashes):
        self.base, self.arte, self.audio, self.url, self.nav, self.hashes = base, arte, audio, url, nav, hashes

    def plan(self, **extra):
        return plan(**{"mezcla_sha256": self.hashes["mezcla"], "guia_sha256": self.hashes["guia"], **extra})

    def abrir(self, espiar=False, ancho=800, alto=1000, url=None):
        pagina = self.nav.new_page(viewport={"width": ancho, "height": alto})
        self._paginas.append(pagina)
        self.mensajes = []
        pagina.on("pageerror", lambda e: self.mensajes.append(f"error de la página: {e}"))
        if espiar:
            pagina.add_init_script(ESPIA)
        desde = time.time() * 1000
        pagina.goto((url or self.url) + "/?pruebas=1")
        esperar(lambda: self.foto() and self.foto().get("listo") and self.foto()["t_ms"] >= desde, 15, "la página no quedó lista")
        return pagina

    def orden(self, **cuerpo):
        r = httpx.post(self.url + "/v1/ordenes", json=cuerpo)
        assert r.status_code == 200, r.text
        return r.json()["seq"]

    def foto(self):
        return httpx.get(self.url + "/v1/estado").json()["estado"]


def esperar(condicion, tope=10.0, motivo="no pasó a tiempo", paso=0.03):
    fin = time.time() + tope
    while time.time() < fin:
        v = condicion()
        if v:
            return v
        time.sleep(paso)
    raise AssertionError(motivo)


@pytest.fixture(scope="module")
def mundo(tmp_path_factory):
    base = tmp_path_factory.mktemp("navegador")
    arte = preparar_arte(base)
    audio = base / "datos" / "personajes" / "pixela"
    hashes = {
        "mezcla": escribir_wav(audio / "canciones" / "mezcla.wav", DURACION_MS / 1000, [(0, DURACION_MS / 1000, 0.3)], canales=2),
        "guia": escribir_wav(audio / "canciones" / "guia.wav", DURACION_MS / 1000, GUIA_RAFAGAS, canales=1),
        "corta": escribir_wav(audio / "canciones" / "corta.wav", 3.0, [(0, 3.0, 0.3)], canales=2),
        "mezcla_voz": escribir_wav(audio / "canciones" / "mezcla-voz.wav", DURACION_MS / 1000, GUIA_RAFAGAS, canales=2),
        "voz": escribir_wav(audio / "voz" / "frase.wav", 3.0, [(0.5, 1.5, 0.5)], canales=1),
    }
    app = desde_paquete(arte.paquete, arte.datos, audio=audio, web=WEB_ROTA)
    with servidor_vivo(app) as url, playwright_iniciado() as pw:
        nav = lanzar(pw)
        m = Mundo(base, arte, audio, url, nav, hashes)
        m._paginas = []
        m.pw = pw
        try:
            yield m
        finally:
            nav.close()


@pytest.fixture
def pagina(mundo):
    mundo._paginas = []
    yield mundo
    for p in mundo._paginas:
        p.close()
    mundo.orden(tipo="callar")


def ev(p, js, *args):
    return p.evaluate(js, *args)


# ── dibujo ────────────────────────────────────────────────────────

def test_arranca_en_la_base_con_todo_cargado_y_sin_errores(pagina):
    p = pagina.abrir()
    f = pagina.foto()
    assert f["avatar"]["estado"] == "feliz" and f["pagina"]["errores"] == [] and f["pagina"]["avisos"] == []
    assert f["pagina"]["audio"] == "running" and f["limpio"] is True and f["canto"] is None
    esperar(lambda: pagina.foto()["pagina"]["memoria"]["imagenes"] >= 133, 10, "no precargó todas las capas")
    assert pagina.mensajes == []


def test_los_40_estados_se_dibujan_con_las_capas_que_les_tocan(pagina):
    p = pagina.abrir()
    ev(p, "window.avatarPrueba.detenerBucle()")
    for i, nombre in enumerate(pagina.arte.estados):
        ev(p, "async (n) => { await window.avatarPrueba.pagina.cambiarEstado(n); window.avatarPrueba.pagina.bocaForzada = false; window.avatarPrueba.dibujarEn(0); }", nombre)
        pixel = lambda x, y: ev(p, "([x, y]) => window.avatarPrueba.pixelDelModelo(x, y)", [x, y])  # noqa: E731
        assert pixel(0, -100) == list(mf.color_de(i)), f"{nombre}: el cuerpo"
        assert pixel(0, 80) == list(mf.COLOR_BOCA_CERRADA), f"{nombre}: la boca cerrada"
        sombrero = nombre.split()[0] in mf.CON_SOMBRERO
        assert pixel(0, -140) == (list(mf.COLOR_SOMBRERO) if sombrero else list(mf.color_de(i))), f"{nombre}: sombrero {sombrero}"
        ev(p, "window.avatarPrueba.pagina.bocaForzada = true; window.avatarPrueba.dibujarEn(0)")
        assert pixel(0, 80) == list(mf.COLOR_BOCA_ABIERTA), f"{nombre}: la boca abierta"
    assert pagina.foto()["pagina"]["errores"] == []


def test_la_capa_animada_avanza_por_cuadros(pagina):
    p = pagina.abrir()
    ev(p, "window.avatarPrueba.detenerBucle()")
    ev(p, "async () => { await window.avatarPrueba.pagina.cambiarEstado('bailando'); window.avatarPrueba.pagina.bocaForzada = false; }")
    entro = ev(p, "window.avatarPrueba.pagina.entroEn")
    x, y = mf.CENTROS["hoja"]
    colores = []
    for ms in (0, 500, 1000, 1500, 2000):
        ev(p, "(t) => window.avatarPrueba.dibujarEn(t)", entro + ms)
        colores.append(tuple(ev(p, "([x, y]) => window.avatarPrueba.pixelDelModelo(x, y)", [x, y])))
    assert colores == [mf.CUADROS_HOJA[0], mf.CUADROS_HOJA[1], mf.CUADROS_HOJA[2], mf.CUADROS_HOJA[3], mf.CUADROS_HOJA[0]]


def test_el_movimiento_propio_del_modelo_desplaza_las_capas(pagina):
    p = pagina.abrir()
    ev(p, "window.avatarPrueba.detenerBucle()")
    ev(p, "async () => { await window.avatarPrueba.pagina.cambiarEstado('idle'); window.avatarPrueba.pagina.bocaForzada = false; }")
    entro = ev(p, "window.avatarPrueba.pagina.entroEn")
    ev(p, "(t) => window.avatarPrueba.dibujarEn(t)", entro + 500)    # 0.5 Hz → máximo en x a 500 ms
    pose = ev(p, "window.avatarPrueba.pose()")
    assert pose["componentes"]["modelo"]["x"] == pytest.approx(10, abs=1e-6)
    assert pose["componentes"]["modelo"]["y"] == pytest.approx(6 * math.sin(2 * math.pi * 0.25 * 0.5), abs=1e-6)
    # el cuerpo (200 px de ancho, de −100 a 100) se corrió 10 px a la derecha: ahora va de −90 a 110
    pix = lambda x: ev(p, "([x, y]) => window.avatarPrueba.pixelDelModelo(x, y)", [x, 0])[3]  # noqa: E731
    assert (pix(-95), pix(-85), pix(105), pix(115)) == (0, 255, 255, 0)


def test_el_avatar_cabe_entero_centrado_y_con_lugar_para_moverse(pagina):
    p = pagina.abrir(ancho=600, alto=1000)
    ev(p, "async () => { await window.avatarPrueba.pagina.cambiarEstado('charro grito'); window.avatarPrueba.pagina.bocaForzada = false; window.avatarPrueba.detenerBucle(); window.avatarPrueba.dibujarEn(0); }")
    pix = lambda x, y: ev(p, "([x, y]) => window.avatarPrueba.pixelDelModelo(x, y)", [x, y])  # noqa: E731
    assert pix(0, -179) == list(mf.COLOR_SOMBRERO), "la punta del sombrero está a la vista"
    assert pix(0, 149)[3] == 255 and pix(99, 0)[3] == 255, "el cuerpo no se corta"
    dim = ev(p, "[window.innerWidth, window.innerHeight]")
    lim = ev(p, "window.avatarPrueba.pagina.limites")
    enc = ev(p, "window.avatarPrueba.pagina.encuadre")
    arriba, abajo = enc["oy"] + lim["y0"] * enc["escala"], enc["oy"] + lim["y1"] * enc["escala"]
    assert arriba >= 0 and abajo <= dim[1] and enc["ox"] + lim["x0"] * enc["escala"] >= 0
    assert arriba == pytest.approx(dim[1] - abajo, abs=1.0), "centrado en vertical"


def test_la_pagina_recibe_ordenes_y_un_estado_que_no_existe_no_llega_al_avatar(pagina):
    p = pagina.abrir()
    pagina.orden(tipo="expresion", nombre="sorpresa")
    esperar(lambda: pagina.foto()["avatar"]["estado"] == "sorpresa", 5, "no cambió a sorpresa")
    with pytest.raises(Exception, match="no es un estado"):
        ev(p, "window.avatarPrueba.pagina.cambiarEstado('normal')")
    assert ev(p, "window.avatarPrueba.pagina.estado.nombre") == "sorpresa"
    r = httpx.post(pagina.url + "/v1/ordenes", json={"tipo": "expresion", "nombre": "normal"})
    assert r.status_code == 409


def test_una_pagina_recargada_no_repite_las_ordenes_viejas(pagina):
    p = pagina.abrir()
    pagina.orden(tipo="expresion", nombre="triste")
    esperar(lambda: pagina.foto()["avatar"]["estado"] == "triste", 5)
    p.reload()
    esperar(lambda: (pagina.foto() or {}).get("avatar", {}).get("estado") == "feliz", 8, "la página recargada tiene que empezar en la base")
    time.sleep(0.6)
    assert pagina.foto()["avatar"]["estado"] == "feliz"


def test_una_capa_danada_se_reporta_y_el_avatar_se_queda_como_estaba(mundo, tmp_path):
    shutil.copytree(mundo.arte.personajes, tmp_path / "personajes")
    shutil.copytree(mundo.arte.datos, tmp_path / "datos")
    from vtshow.personajes import cargar
    app = desde_paquete(cargar(tmp_path / "personajes" / "pixela"), tmp_path / "datos", web=WEB_ROTA)
    carpeta = next((tmp_path / "datos" / "arte" / "pixela").iterdir())
    (carpeta / "capas" / "triste-cuerpo.png").unlink()      # se pierde DESPUÉS de revisar el arte al arrancar
    with servidor_vivo(app) as url:
        m = Mundo(mundo.base, mundo.arte, mundo.audio, url, mundo.nav, mundo.hashes)
        m._paginas = []
        try:
            m.abrir()
            esperar(lambda: m.foto()["pagina"]["errores"], 8, "no dijo que le faltaba una capa")
            assert "triste-cuerpo.png" in " ".join(m.foto()["pagina"]["errores"])
            m.orden(tipo="expresion", nombre="triste")
            esperar(lambda: any("orden expresion" in e for e in m.foto()["pagina"]["errores"]), 5)
            assert m.foto()["avatar"]["estado"] == "feliz", "sin capas no se cambia: se queda la cara anterior"
        finally:
            for pg in m._paginas:
                pg.close()


# ── canto ─────────────────────────────────────────────────────────

MUESTREAR = """
() => {
  window.__muestras = [];
  const P = window.avatarPrueba.pagina, d = P.dom;
  // Se toma la muestra DENTRO de cada cuadro, en el mismo turno de JavaScript que lo dibujó (#126). Con un temporizador
  // aparte, el cursor se leía del reloj del audio y el resto (línea, cara, boca, pose) del último cuadro: con la máquina
  // cargada ese cuadro llegaba a ir 100 ms o más atrás del cursor y las pruebas fallaban por milisegundos, no por la
  // regla que verifican.
  const dibujar = P.dibujar.bind(P);
  P.dibujar = (ahora, cursorForzado = null) => {
    const r = dibujar(ahora, cursorForzado);
    const c = P.canto; if (!c || c.fase !== 'reproduciendo') return r;
    const pose = P.ultimaPose;
    window.__muestras.push({ cursor: P.cursorMs(), actual: d.actual.textContent,
      siguiente: d.siguiente.textContent, cara: P.estado.nombre, boca: P.boca.abierta, nivel: c.nivelBoca, rep: P.foto().canto?.boca ?? null, bx: pose.componentes.balanceo.x, by: pose.componentes.balanceo.y,
      rampa: pose.componentes.balanceo.rampa, dx: pose.dx, dy: pose.dy, resp: pose.componentes.respiracion });
    return r;
  };
}
"""


def cuadro_mas_largo_ms(muestras):
    """Lo más que se tardó entre dos cuadros dibujados (por el cursor de la canción): la página solo puede cambiar la cara o
    la boca en un cuadro, así que si un cuadro tarda 130 ms con la máquina cargada el cambio llega 130 ms después de su
    momento sin que falle ninguna regla. Las cotas de «llegó a tiempo» suman este atraso; con la máquina libre es ~17 ms (#126)."""
    cursores = [m["cursor"] for m in muestras]
    return max((b - a for a, b in zip(cursores, cursores[1:])), default=0)


def cubre_la_cancion(muestras):
    """Se vio la canción de punta a punta (por el cursor, no por cuántas muestras salieron: eso depende de la máquina)."""
    cursores = [m["cursor"] for m in muestras]
    return len(cursores) > 20 and min(cursores) < 500 and max(cursores) > DURACION_MS - 500


def cantar_completa(mundo, p, clave="cancion-1", **plan_extra):
    ev(p, MUESTREAR)
    mundo.orden(tipo="cantar", clave=clave, plan=mundo.plan(**plan_extra))
    esperar(lambda: (mundo.foto().get("canto") or {}).get("estado") == "reproduciendo", 8, "no empezó a sonar")
    esperar(lambda: (mundo.foto().get("canto") or {}).get("estado") == "terminado", DURACION_MS / 1000 + 8, "no terminó")
    return ev(p, "window.__muestras")


def test_canta_con_letra_caras_boca_y_balanceo_y_cierra_con_la_cara_feliz(pagina):
    p = pagina.abrir(espiar=True)
    muestras = cantar_completa(pagina, p)
    f = pagina.foto()
    c = f["canto"]
    assert c["estado"] == "terminado" and c["cursor_ms"] == DURACION_MS and c["guia_al_aire"] is False and c["error"] is None
    assert cubre_la_cancion(muestras), "se muestreó toda la canción"

    # la letra: cada línea en su momento y la siguiente a la vista
    assert c["evidencia"]["lineas"] == [1, 2, 3]
    for m in muestras:
        t = m["cursor"]
        esperada = next((x["texto"] for x in plan()["letra"] if x["inicio_ms"] + 80 <= t < x["fin_ms"] - 80), None)
        if esperada:
            assert m["actual"] == esperada, f"a {t:.0f} ms"
        elif all(not (x["inicio_ms"] - 80 <= t < x["fin_ms"] + 80) for x in plan()["letra"]):
            assert m["actual"] == "", f"entre líneas no hay línea actual (a {t:.0f} ms)"
    entre = [m for m in muestras if 3200 < m["cursor"] < 3800]
    assert entre and all(m["siguiente"] == "segunda línea" for m in entre), "en el hueco ya se ve la que sigue"

    # las caras: cambian en sus tiempos del plan (aquí cada 3 s) y no antes
    assert [x["cara"] for x in c["evidencia"]["caras"]] == ["charro sentida", "charro alegre", "texana ranchera"]
    assert [x["planeada_ms"] for x in c["evidencia"]["caras"]] == [0, 3000, 6000]
    assert c["evidencia"]["retraso_cara_max_ms"] < 150 + cuadro_mas_largo_ms(muestras), "la cara cambió en su momento"
    for m in muestras:
        if 150 < m["cursor"] < 2950:
            assert m["cara"] == "charro sentida"
        if 3150 < m["cursor"] < 5950:
            assert m["cara"] == "charro alegre"
        if 6150 < m["cursor"]:
            assert m["cara"] == "texana ranchera"

    # la boca sigue a la voz guía (adelantada 630 ms), NO a la mezcla (que suena siempre)
    abierta = [(ini * 1000 - ADELANTO_MS, fin * 1000 - ADELANTO_MS) for ini, fin, _ in GUIA_RAFAGAS]
    for m in muestras:
        t = m["cursor"]
        if any(a + 110 <= t < b - 110 for a, b in abierta):
            assert m["boca"] is True, f"debía estar abierta a {t:.0f} ms"
        elif all(not (a - 110 <= t < b + 110) for a, b in abierta):
            assert m["boca"] is False, f"debía estar cerrada a {t:.0f} ms"
    cambios = c["evidencia"]["boca"]
    assert [x["abierta"] for x in cambios] == [True, False] * 3, "abrió y cerró una vez por cada tramo de la guía"
    for cambio, esperado in zip(cambios, [t for a, b in abierta for t in (a, b)]):
        assert abs(cambio["cursor_ms"] - esperado) < 110 + cuadro_mas_largo_ms(muestras), (cambio, esperado)

    # el balanceo: la fórmula del plan, con el perfil de la cara que está en pantalla
    perfiles = plan()["balanceo"]["perfiles"]
    for m in muestras:
        t = m["cursor"]
        if not 2000 < t < 8000 or abs(t - 3000) < 100 or abs(t - 6000) < 100:
            continue
        per = perfiles[m["cara"]]
        periodo = 500 / per["golpes_por_tiempo"]
        fase = (t - 100) / periodo
        # el cursor se lee justo después de dibujar el cuadro, pero el reloj del audio sigue corriendo: holgura de 40 ms
        tol = per["amplitud_px"] * 2 * math.pi * 40 / periodo + 0.5
        assert m["bx"] == pytest.approx(per["amplitud_px"] * math.sin(2 * math.pi * fase), abs=tol), f"x a {t:.0f} ms"
        assert m["by"] == pytest.approx(-per["rebote_px"] * abs(math.sin(math.pi * fase)), abs=per["rebote_px"] * math.pi * 40 / periodo + 0.5)
    assert max(abs(m["bx"]) for m in muestras) > 9, "el avatar de verdad se balancea"
    assert c["deriva_ms"] < 250

    # la mezcla sonó una sola vez y la guía nunca se tocó: solo la mezcla (2 canales) se arrancó y se conectó a la salida
    assert ev(p, "window.__arranques") == [{"canales": 2, "duracion": pytest.approx(DURACION_MS / 1000, abs=0.05)}]
    fuentes = [c_ for c_ in ev(p, "window.__conexiones") if c_[0] == "AudioBufferSourceNode"]
    assert fuentes and all(c_[2] == 2 for c_ in fuentes), "ninguna fuente de la guía (1 canal) llegó a conectarse"

    # el cierre: letra fuera, cara feliz, avatar en su lugar
    pagina.orden(tipo="cerrar_canto", expresion_final="feliz")
    esperar(lambda: pagina.foto()["limpio"] and pagina.foto()["canto"] is None, 5, "no quedó limpio")
    f = pagina.foto()
    assert f["avatar"]["estado"] == "feliz" and f["limpio"] is True
    assert ev(p, "document.querySelector('#letra .actual').textContent + document.querySelector('#letra .siguiente').textContent") == ""
    assert ev(p, "window.avatarPrueba.pose().componentes.balanceo") == {"x": 0, "y": 0, "fase": 0, "rampa": 0}
    assert f["pagina"]["errores"] == []


@pytest.mark.parametrize("ajuste_ms", [0, 200, -150])
def test_la_boca_sigue_la_envolvente_de_la_cocina_con_el_reloj_de_la_mezcla_sin_tocar_la_guia(pagina, ajuste_ms):
    """La cocina mide la voz una sola vez y la página la lee con el cursor de la propia mezcla: no hay segunda
    reproducción, así que no hay offset fijo que compensar (el «−0.63 s» queda de respaldo, solo sin envolvente)."""
    p = pagina.abrir(espiar=True)
    pedidas = []
    p.on("request", lambda r: pedidas.append(r.url))
    envolvente = envolvente_de([(a, b, 200) for a, b, _ in GUIA_RAFAGAS], DURACION_MS / 1000)
    muestras = cantar_completa(pagina, p, f"c-envolvente{ajuste_ms}", boca_por="envolvente", boca=envolvente, boca_adelanto_ms=ajuste_ms,
                               guia=None, guia_sha256=None, guia_adelanto_ms=630)
    c = pagina.foto()["canto"]
    assert c["estado"] == "terminado" and c["error"] is None and c["boca_por"] == "envolvente" and c["guia_al_aire"] is False

    # la boca abre y cierra con la envolvente (desplazada solo por el ajuste fino), sin el adelanto de la guía
    abierta = [(ini * 1000 - ajuste_ms, fin * 1000 - ajuste_ms) for ini, fin, _ in GUIA_RAFAGAS]
    for m in muestras:
        t = m["cursor"]
        if any(a + 110 <= t < b - 110 for a, b in abierta):
            assert m["boca"] is True and m["nivel"] == 200 == m["rep"], f"debía estar abierta a {t:.0f} ms (ajuste {ajuste_ms})"
        elif all(not (a - 110 <= t < b + 110) for a, b in abierta):
            assert m["boca"] is False and m["nivel"] == 0 == m["rep"], f"debía estar cerrada a {t:.0f} ms (ajuste {ajuste_ms})"
    cambios = c["evidencia"]["boca"]
    assert [x["abierta"] for x in cambios] == [True, False] * 3
    for cambio, esperado in zip(cambios, [t for a, b in abierta for t in (a, b)]):
        assert abs(cambio["cursor_ms"] - esperado) < 110 + cuadro_mas_largo_ms(muestras), (cambio, esperado)

    # la guía ni se pidió: no se bajó, no se decodificó, no se conectó. Solo se tocó la mezcla.
    audios = [u for u in pedidas if "/audio/" in u]
    assert len(audios) == 1 and audios[0].endswith("/audio/canciones/mezcla.wav"), f"solo se baja la mezcla, una vez: {audios}"
    assert ev(p, "window.__arranques") == [{"canales": 2, "duracion": pytest.approx(DURACION_MS / 1000, abs=0.05)}]
    assert all(c_[2] == 2 for c_ in ev(p, "window.__conexiones") if c_[0] == "AudioBufferSourceNode")
    assert pagina.foto()["pagina"]["errores"] == []


def test_sin_envolvente_ni_guia_la_boca_sigue_la_mezcla_sin_adelanto(pagina):
    """Sin guía aparte no hay segunda reproducción que desfasar: el adelanto de la guía (630 ms) no se aplica a la mezcla."""
    p = pagina.abrir(espiar=True)
    ev(p, MUESTREAR)
    pagina.orden(tipo="cantar", clave="c-mezcla-voz", plan=pagina.plan(mezcla="canciones/mezcla-voz.wav", mezcla_sha256=pagina.hashes["mezcla_voz"],
                                                                       boca_por="mezcla", guia=None, guia_sha256=None, guia_adelanto_ms=630))
    esperar(lambda: (pagina.foto().get("canto") or {}).get("estado") == "terminado", DURACION_MS / 1000 + 8, "no terminó")
    muestras = ev(p, "window.__muestras")
    cambios = pagina.foto()["canto"]["evidencia"]["boca"]
    assert [x["abierta"] for x in cambios] == [True, False] * 3
    for cambio, esperado in zip(cambios, [t * 1000 for ini, fin, _ in GUIA_RAFAGAS for t in (ini, fin)]):
        assert abs(cambio["cursor_ms"] - esperado) < 150 + cuadro_mas_largo_ms(muestras), (cambio, esperado)


def test_una_voz_debil_no_abre_la_boca_y_una_normal_si(pagina):
    """El umbral de la envolvente es relativo a la voz más fuerte de la canción (`umbral_envolvente`, 0.06 desde el
    veredicto a oído del manager, #20): un murmullo de 12/255 (0.047) no abre la boca; 18/255 (0.071) sí — y ese
    nivel separa los dos umbrales: con el de la voz que habla (0.08) seguiría cerrada, así que si la boca de la
    canción usara ese umbral, esta prueba lo caza. Con el 0.12 anterior, 25/255 (0.098) se perdía entero."""
    p = pagina.abrir(espiar=True)
    envolvente = envolvente_de([(1.0, 2.0, 12), (3.0, 4.5, 18), (6.0, 7.0, 200)], DURACION_MS / 1000)
    muestras = cantar_completa(pagina, p, "c-debil", boca_por="envolvente", boca=envolvente, guia=None, guia_sha256=None)
    debil = [m for m in muestras if 1100 < m["cursor"] < 1900]
    medio = [m for m in muestras if 3100 < m["cursor"] < 4400]
    assert debil and all(m["nivel"] == 12 and m["boca"] is False for m in debil), "12/255 es un murmullo: la boca sigue cerrada"
    assert medio and all(m["nivel"] == 18 and m["boca"] is True for m in medio), "18/255 solo abre con el umbral de la envolvente (0.06), no con el de la voz (0.08)"
    assert [x["abierta"] for x in pagina.foto()["canto"]["evidencia"]["boca"]] == [True, False, True, False]


def aperturas_de_la_boca_con_la_voz(muestras):
    """`muestras` = [ms, boca abierta, estado de la voz]. Cuenta las veces que la boca pasa de cerrada a abierta mientras la
    voz suena, y dice si estaba abierta al final. Es el orden de los eventos, no cuántos segundos duró cada cosa: los segundos
    dependían de cuántas muestras alcanzaba a tomar la máquina (#126)."""
    sonando = [m for m in muestras if m[2] == "sonando"]
    return sum(1 for a, b in zip(sonando, sonando[1:]) if b[1] and not a[1]) + (1 if sonando and sonando[0][1] else 0)


def test_la_boca_por_envolvente_vuelve_a_la_boca_de_la_voz_al_terminar(pagina):
    """Dos bocas con umbrales distintos (relativo a la voz fuerte / volumen absoluto): al terminar la canción
    la voz que habla usa la suya y la boca se mueve con ella."""
    p = pagina.abrir(espiar=True)
    cantar_completa(pagina, p, "c-dos-bocas", boca_por="envolvente", boca=envolvente_de([(a, b, 200) for a, b, _ in GUIA_RAFAGAS], DURACION_MS / 1000), guia=None, guia_sha256=None)
    pagina.orden(tipo="cerrar_canto", expresion_final="feliz")
    esperar(lambda: pagina.foto()["limpio"], 5)
    ev(p, "() => { window.__boca = []; setInterval(() => window.__boca.push([performance.now(), window.avatarPrueba.pagina.boca.abierta, window.avatarPrueba.pagina.voz?.estado ?? null]), 20); }")
    pagina.orden(tipo="hablar", clave="v-despues", ref="voz/frase.wav", sha256=pagina.hashes["voz"])
    esperar(lambda: (pagina.foto().get("voz") or {}).get("estado") == "sonando", 5)
    esperar(lambda: (pagina.foto().get("voz") or {}).get("estado") == "terminado", 6)
    # la frase tiene UNA ráfaga de voz (la canción de antes tenía tres): la boca se abre una sola vez y termina cerrada
    muestras = ev(p, "window.__boca")
    sonando = [m for m in muestras if m[2] == "sonando"]
    assert aperturas_de_la_boca_con_la_voz(muestras) == 1, "la boca se movió con la voz, no con la canción de antes"
    assert sonando and sonando[-1][1] is False, "al terminar la voz la boca queda cerrada"
    assert ev(p, "window.avatarPrueba.pagina.boca === window.avatarPrueba.pagina.bocaVoz")
    assert pagina.foto()["pagina"]["errores"] == []


def test_una_cancion_terminada_reporta_su_cursor_en_el_final(pagina):
    """El audio avisa que terminó unos milisegundos antes de que el reloj llegue a la duración (en GitHub salió 8997 de 9000):
    una canción «terminada» reporta el cursor en su final, sin depender de ese margen."""
    p = pagina.abrir(espiar=True)
    pagina.orden(tipo="cantar", clave="c-final", plan=pagina.plan())
    esperar(lambda: (pagina.foto().get("canto") or {}).get("cursor_ms", 0) > 1500, 8)
    ev(p, "window.avatarPrueba.pagina.canto.fase = 'terminado'")           # el aviso del audio llega antes que el reloj
    assert ev(p, "window.avatarPrueba.pagina.foto().canto.cursor_ms") == DURACION_MS
    assert ev(p, "window.avatarPrueba.pagina.foto().canto.estado") == "terminado"


def test_una_cancion_nunca_vuelve_a_empezar(pagina):
    p = pagina.abrir(espiar=True)
    corta = pagina.plan(mezcla="canciones/corta.wav", mezcla_sha256=pagina.hashes["corta"], boca_por="mezcla", guia=None, guia_sha256=None,
                        duracion_ms=3000, letra=[], balanceo=None, expresiones=[{"desde_ms": 0, "expresion": "cantando dulce"}])
    corta.pop("guia"); corta.pop("guia_sha256")
    pagina.orden(tipo="cantar", clave="c-unica", plan=corta)
    pagina.orden(tipo="cantar", clave="c-unica", plan=corta)       # el Conductor que reintenta mientras carga
    esperar(lambda: (pagina.foto().get("canto") or {}).get("estado") == "reproduciendo", 8)
    pagina.orden(tipo="cantar", clave="c-unica", plan=corta)       # ya suena
    esperar(lambda: (pagina.foto().get("canto") or {}).get("estado") == "terminado", 8)
    pagina.orden(tipo="cantar", clave="c-unica", plan=corta)       # ya terminó
    pagina.orden(tipo="cerrar_canto", expresion_final="feliz")      # el Conductor cierra la escena...
    esperar(lambda: pagina.foto()["canto"] is None, 3)
    pagina.orden(tipo="cantar", clave="c-unica", plan=corta)       # ...y un reintento tardío no la vuelve a cantar
    time.sleep(0.8)
    assert len(ev(p, "window.__arranques")) == 1, "la mezcla se arrancó una sola vez"
    assert pagina.foto()["canto"] is None


def test_solo_se_guardan_en_memoria_la_que_suena_y_la_que_sigue(pagina):
    """#183: cada mezcla decodificada pesa decenas de MB; guardar todas las cantadas hacía crecer a Chromium sin parar."""
    p = pagina.abrir(espiar=True)
    guardadas = lambda: ev(p, "[...window.avatarPrueba.pagina.cargas.keys()]")  # noqa: E731
    for clave in ("c-a", "c-b"):
        pagina.orden(tipo="precargar", clave=clave, plan=pagina.plan())
        esperar(lambda: guardadas() == [clave], 8, f"al precargar {clave} tenía que soltar las anteriores")

    pagina.orden(tipo="cantar", clave="c-b", plan=pagina.plan())
    esperar(lambda: (pagina.foto().get("canto") or {}).get("estado") == "reproduciendo", 8)
    pagina.orden(tipo="precargar", clave="c-c", plan=pagina.plan())
    esperar(lambda: guardadas() == ["c-b", "c-c"], 8, "la que está sonando no se suelta")

    pagina.orden(tipo="cerrar_canto", expresion_final="feliz")
    esperar(lambda: pagina.foto()["canto"] is None, 3)
    pagina.orden(tipo="precargar", clave="c-d", plan=pagina.plan())
    esperar(lambda: guardadas() == ["c-d"], 8, "la que ya se cantó se suelta al cargar la siguiente")
    assert pagina.foto()["pagina"]["errores"] == [] and len(ev(p, "window.__arranques")) == 1


def test_cortar_la_cancion_deja_todo_limpio_y_no_se_retoma(pagina):
    p = pagina.abrir(espiar=True)
    pagina.orden(tipo="cantar", clave="c-corte", plan=pagina.plan())
    esperar(lambda: (pagina.foto().get("canto") or {}).get("cursor_ms", 0) > 1500, 8)
    esperar(lambda: pagina.foto()["canto"]["linea"] == 1, 3, "la letra tenía que estar en pantalla")
    pagina.orden(tipo="detener")
    esperar(lambda: len(ev(p, "window.__terminadas")) == 1, 3, "al cortar, el audio tiene que dejar de sonar de verdad")
    esperar(lambda: pagina.foto()["canto"]["estado"] == "desconocido", 3, "al cortar, la canción deja de reportarse como sonando")
    assert pagina.foto()["canto"]["linea"] is None
    pagina.orden(tipo="cerrar_canto", expresion_final="feliz")
    esperar(lambda: pagina.foto()["limpio"], 3, "no quedó limpio tras cortar")
    assert pagina.foto()["avatar"]["estado"] == "feliz"
    pagina.orden(tipo="cantar", clave="c-corte", plan=pagina.plan())     # una canción que ya sonó no vuelve a empezar
    time.sleep(0.8)
    assert len(ev(p, "window.__arranques")) == 1 and pagina.foto()["canto"] is None


def test_cerrar_el_canto_a_media_cancion_corta_el_audio(pagina):
    p = pagina.abrir(espiar=True)
    pagina.orden(tipo="cantar", clave="c-cierre", plan=pagina.plan())
    esperar(lambda: (pagina.foto().get("canto") or {}).get("cursor_ms", 0) > 1500, 8)
    pagina.orden(tipo="cerrar_canto", expresion_final="feliz")
    esperar(lambda: len(ev(p, "window.__terminadas")) == 1, 3, "cerrar la escena tiene que cortar la mezcla que sigue sonando")
    esperar(lambda: pagina.foto()["limpio"], 3)
    assert pagina.foto()["avatar"]["estado"] == "feliz" and pagina.foto()["canto"] is None


@pytest.mark.parametrize("daño, texto", [
    ({"mezcla_sha256": "f" * 64}, "SHA-256"),
    ({"guia_sha256": "f" * 64}, "SHA-256"),
    ({"mezcla": "../datos/mezcla.wav"}, "plan inválido"),
    ({"mezcla": "canciones/no-existe.wav"}, "HTTP 404"),
    ({"duracion_ms": 40000}, "plan"),
    ({"expresion_final": "normal"}, "plan"),
    ({"boca_por": "envolvente", "boca": {"paso_ms": 20, "niveles": "AAAA"}, "guia": None}, "la envolvente dura"),
    ({"boca_por": "envolvente", "boca": None, "guia": None}, "boca: no es un objeto"),
    ({"boca_por": "envolvente", "boca": {"paso_ms": 20, "niveles": "no es base64"}, "guia": None}, "base64"),
])
def test_una_cancion_que_no_es_la_entregada_no_suena(pagina, daño, texto):
    p = pagina.abrir(espiar=True)
    clave = f"c-{abs(hash(str(daño)))}"
    try:
        pagina.orden(tipo="cantar", clave=clave, plan=pagina.plan(**daño))
    except AssertionError:
        # el servidor ya rechazó el plan (estado que no existe): tampoco llega a la página
        assert "expresion_final" in daño
        return
    esperar(lambda: (pagina.foto().get("canto") or {}).get("error"), 8, "la página tenía que decir por qué no canta")
    c = pagina.foto()["canto"]
    assert c["estado"] == "desconocido" and texto in c["error"], c["error"]
    assert ev(p, "window.__arranques") == [], "no sonó nada"
    pagina.orden(tipo="cerrar_canto")
    esperar(lambda: pagina.foto()["limpio"], 3)


def test_si_chromium_no_deja_sonar_no_se_finge_que_canta(mundo):
    nav = lanzar(mundo.pw, autoplay=False)
    try:
        pg = nav.new_page(viewport={"width": 800, "height": 1000})
        try:
            desde = time.time() * 1000
            pg.goto(mundo.url + "/?pruebas=1")
            esperar(lambda: (mundo.foto() or {}).get("listo") and mundo.foto()["t_ms"] >= desde, 15)
            assert mundo.foto()["pagina"]["audio"] == "suspended"
            mundo.orden(tipo="cantar", clave="c-sin-permiso", plan=mundo.plan())
            esperar(lambda: (mundo.foto().get("canto") or {}).get("error"), 8)
            c = mundo.foto()["canto"]
            assert c["estado"] == "desconocido" and "autoplay" in c["error"], c
            mundo.orden(tipo="cerrar_canto")
        finally:
            pg.close()
    finally:
        nav.close()


# ── la voz que habla ──────────────────────────────────────────────

def test_al_hablar_la_boca_sigue_a_la_voz_y_al_terminar_se_cierra(pagina):
    p = pagina.abrir(espiar=True)
    ev(p, "() => { window.__boca = []; setInterval(() => window.__boca.push([performance.now(), window.avatarPrueba.pagina.boca.abierta, window.avatarPrueba.pagina.voz?.estado ?? null]), 20); }")
    pagina.orden(tipo="hablar", clave="v1", ref="voz/frase.wav", sha256=pagina.hashes["voz"])
    esperar(lambda: (pagina.foto().get("voz") or {}).get("estado") == "sonando", 5)
    esperar(lambda: (pagina.foto().get("voz") or {}).get("estado") == "terminado", 6, "la voz no terminó")
    muestras = ev(p, "window.__boca")
    sonando = [m for m in muestras if m[2] == "sonando"]
    abiertas = [m for m in sonando if m[1]]
    assert abiertas, "la boca nunca se abrió mientras hablaba"
    # la frase tiene UNA ráfaga de voz (de 3 s de audio, 1 s de voz): la boca se abre una vez y no se queda abierta todo el audio
    assert aperturas_de_la_boca_con_la_voz(muestras) == 1, "la boca se abrió con la ráfaga, una sola vez"
    assert sonando[-1][1] is False, "la voz sigue sonando después de su ráfaga y la boca ya está cerrada"
    esperar(lambda: ev(p, "window.avatarPrueba.pagina.boca.abierta") is False, 3, "la boca no se cerró al terminar la voz")
    assert ev(p, "window.__arranques")[0]["canales"] == 1


def test_una_voz_con_otro_sha_no_suena(pagina):
    p = pagina.abrir(espiar=True)
    pagina.orden(tipo="hablar", clave="v-mala", ref="voz/frase.wav", sha256="e" * 64)
    esperar(lambda: (pagina.foto().get("voz") or {}).get("error"), 5)
    assert pagina.foto()["voz"]["estado"] == "desconocido" and "SHA-256" in pagina.foto()["voz"]["error"]
    assert ev(p, "window.__arranques") == []
