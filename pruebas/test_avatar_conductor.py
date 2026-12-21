"""De punta a punta, todo real menos OBS: el Núcleo arma el plan de la canción, el Conductor la manda, el avatar web
en Chromium la toca con audio de verdad, y el Conductor verifica lo que la página reporta (letra, caras, guía, cierre).

La receta es solo escena → cantar → escena (la completa espera redacciones del Cerebro, que no es lo que se prueba aquí)."""
import json
import re
import shutil
import tempfile
import time
from pathlib import Path

import pytest
import yaml

from avatar_mundo import envolvente_de, escribir_wav, lanzar, playwright_iniciado, preparar_arte, servidor_vivo
from test_avatar_navegador import esperar
from vtshow.adaptadores.falsos import EscenaFalsa, VozFalsa
from vtshow.avatar.cliente import AvatarWeb
from vtshow.avatar.servidor import desde_paquete
from vtshow.conductor import ClienteLocal, Conductor
from vtshow.nucleo import pedidos
from vtshow.nucleo.app import Nucleo
from vtshow.recetas import parsear
from vtshow.reloj import HORA, RelojReal

DURACION_MS = 9000
CARAS_CADA_S = 3


class EscenaConAvatarWeb(EscenaFalsa):
    """OBS falso para todo menos el canto: eso lo hace la página del avatar, y se lee lo que ella reporta."""

    def __init__(self, web: AvatarWeb, *a, **kw):
        super().__init__(*a, **kw)
        self.web = web

    def precargar(self, clave, plan):
        self.web.precargar(clave, plan)

    def cantar(self, clave, plan):
        self.web.cantar(clave, plan)

    def canto_estado(self, clave):
        return self.web.canto_estado(clave)

    def canto_cerrar(self, expresion_final):
        self.web.canto_cerrar(expresion_final)

    def canto_limpio(self):
        return self.web.canto_limpio()

    def detener_medio(self):
        super().detener_medio()
        self.web.detener_canto()


@pytest.fixture(scope="module")
def mundo(tmp_path_factory):
    base = tmp_path_factory.mktemp("conductor")
    arte = preparar_arte(base)
    audio = base / "datos" / "personajes" / "pixela"
    mezcla = escribir_wav(audio / "canciones" / "mezcla.wav", DURACION_MS / 1000, [(0, DURACION_MS / 1000, 0.3)], canales=2)
    guia = escribir_wav(audio / "canciones" / "guia.wav", DURACION_MS / 1000, [(1.0, 2.0, 0.5), (3.0, 4.5, 0.5), (6.0, 7.0, 0.5)])
    app = desde_paquete(arte.paquete, arte.datos, audio=audio)
    with servidor_vivo(app) as url, playwright_iniciado() as pw:
        nav = lanzar(pw)
        pagina = nav.new_page(viewport={"width": 800, "height": 1000})
        mensajes = []
        pagina.on("console", lambda m: mensajes.append(m.text))
        pagina.on("pageerror", lambda e: mensajes.append(f"error de la página: {e}"))
        pagina.goto(url + "/?pruebas=1")
        web = AvatarWeb(url)
        esperar(lambda: web.estado_completo() and web.estado_completo()["listo"], 15, "la página no quedó lista")
        try:
            yield {"base": base, "url": url, "web": web, "pagina": pagina, "mensajes": mensajes, "hashes": {"mezcla": mezcla, "guia": guia}}
        finally:
            nav.close()


def nucleo_real(base, mundo):
    propia = Path(tempfile.mkdtemp(dir=base))
    personajes = propia / "personajes"
    shutil.copytree(base / "personajes", personajes)
    ruta = personajes / "pixela" / "canto.yaml"
    c = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    c["cada_expresion_s"] = CARAS_CADA_S
    # El aviso de producción es de 80 ms de balanceo fuera del ritmo; en el CI (2 núcleos compartidos, Chromium sin GPU)
    # la medición de la página llegó a 81 ms con la canción cantándose bien (corrida de main en e1a0392). Esta prueba
    # verifica el camino entero, no la precisión del balanceo (esa tiene sus pruebas): 250 ms sigue cazando una deriva de verdad.
    c["deriva_maxima_ms"] = 250
    ruta.write_text(yaml.safe_dump(c, allow_unicode=True), encoding="utf-8")
    n = Nucleo(datos=propia / "datos", personajes_dir=personajes, reloj=RelojReal())
    n.alta_personaje("pixela")
    return n.personaje("pixela")


def pagina_limpia(mundo):
    """Recarga la página: las claves de canción se repiten entre Núcleos de prueba, y la página recuerda las que ya cantó."""
    desde = time.time() * 1000
    mundo["pagina"].reload()
    esperar(lambda: (mundo["web"].estado_completo() or {}).get("t_ms", 0) >= desde and mundo["web"].estado_completo()["listo"], 15)


def cantar_con_conductor(mundo, *, espera_escena_ms=5000, con_envolvente=False):
    pagina_limpia(mundo)
    p = nucleo_real(mundo["base"], mundo)
    p.paquete.recetas["cancion"] = parsear("# Canción\n\n1. escena: CANTO\n2. cantar\n3. escena: EN_VIVO\n", "cancion")
    sid = p.abrir_sesion(turno_ref=None, inicio=p.reloj.ahora(), fin=p.reloj.ahora() + 2 * HORA)
    p.poner_estado_sesion(sid, "en_vivo")
    pid = pedidos.desde_manager(p, titulo="Prueba", artista="Alguien", url=None, cuando="ya", comando_id=None)
    cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
    letra = [{"inicio_ms": 1000, "fin_ms": 3000, "texto": "primera línea"}, {"inicio_ms": 4000, "fin_ms": 6500, "texto": "segunda línea"},
             {"inicio_ms": 7000, "fin_ms": 8800, "texto": "tercera línea"}]
    pedidos.cancion_lista(p, cid, archivo_ref="canciones/mezcla.wav", sha256=mundo["hashes"]["mezcla"], duracion_ms=DURACION_MS,
                          bpm=120.0, desfase_ms=100, guia_ref="canciones/guia.wav", guia_sha256=mundo["hashes"]["guia"],
                          genero="ranchera", letra=letra,
                          # la cocina entrega la envolvente de la boca (y la guía, que solo es de respaldo)
                          boca=envolvente_de([(1.0, 2.0, 200), (3.0, 4.5, 200), (6.0, 7.0, 200)], DURACION_MS / 1000) if con_envolvente else None)
    tid = p.db.valor("SELECT id FROM tareas WHERE cancion_id = ?", (cid,))
    reloj = p.reloj
    escena = EscenaConAvatarWeb(mundo["web"], reloj, inicial=p.paquete.escenas["EN_VIVO"], avatar=mundo["web"])
    c = Conductor(ClienteLocal(p), VozFalsa(reloj), escena, mundo["web"], reloj, escena_en_vivo=p.paquete.escenas["EN_VIVO"],
                  espera_escena_ms=espera_escena_ms)
    for _ in range(10):
        if c.ejecutar_una() is None:
            break
    return p, tid, escena


@pytest.mark.parametrize("con_envolvente", [True, False], ids=["boca por la envolvente de la cocina", "boca por la guía de respaldo"])
def test_el_conductor_canta_una_cancion_entera_en_el_avatar_web_y_la_verifica(mundo, con_envolvente):
    p, tid, escena = cantar_con_conductor(mundo, con_envolvente=con_envolvente)
    assert p.fila.detalle(tid)["estado"] == "hecha"
    paso = p.db.uno("SELECT * FROM pasos WHERE tarea_id = ? AND tipo = 'cantar'", (tid,))
    ev = json.loads(paso["verificacion"])
    plan = json.loads(paso["parametros"])["plan"]
    assert ev["canto"] == "terminado" and ev["guia_al_aire"] is False and ev["expresion_final"] == "feliz"
    assert ev["lineas_mostradas"] == ev["lineas_de_letra"] == 3, "cada línea de la letra salió en pantalla (leído de la página)"
    assert plan["boca_por"] == ("envolvente" if con_envolvente else "guia") and bool(plan["boca"]) is con_envolvente
    assert len(plan["expresiones"]) == 3 and [e["desde_ms"] for e in plan["expresiones"]] == [0, 3000, 6000], "caras cada 3 s (el 14 s del show, acortado)"
    assert all(e["expresion"] in {"charro sentida", "charro alegre", "texana ranchera", "charro grito"} for e in plan["expresiones"])

    web = mundo["web"]
    f = web.estado_completo()
    visto = f["ultimo_canto"]["evidencia"]     # lo que la página guardó de la canción al cerrarla
    assert f["canto"] is None and f["ultimo_canto"]["estado"] == "terminado"
    assert [x["cara"] for x in visto["caras"]] == [e["expresion"] for e in plan["expresiones"]]
    assert visto["retraso_cara_max_ms"] < 150
    assert visto["lineas"] == [1, 2, 3]
    assert [x["abierta"] for x in visto["boca"]] == [True, False] * 3, "la boca siguió a la voz"
    assert web.actual() == "feliz" and web.canto_limpio() and escena.actual() == "EN VIVO"
    assert f["pagina"]["errores"] == []
    avisos = [a["mensaje"] for a in map(dict, p.db.todos("SELECT mensaje FROM alarmas"))]
    assert not [a for a in avisos if re.search(r"dejó de sonar|salió al aire|no terminó|balanceo va", a)], avisos


def test_si_la_mezcla_no_es_la_entregada_el_conductor_no_canta_ni_repite(mundo):
    base = mundo["base"]
    original = (base / "datos" / "personajes" / "pixela" / "canciones" / "mezcla.wav")
    bueno = original.read_bytes()
    original.write_bytes(bueno[:-2] + b"\x01\x01")       # otro archivo con el mismo nombre
    try:
        p, tid, escena = cantar_con_conductor(mundo, espera_escena_ms=3000)
    finally:
        original.write_bytes(bueno)
    d = p.fila.detalle(tid)
    assert d["estado"] != "hecha", "una canción que no es la entregada no se da por cantada"
    paso = p.db.uno("SELECT * FROM pasos WHERE tarea_id = ? AND tipo = 'cantar'", (tid,))
    assert paso["estado"] == "fallido" and "canto" not in json.loads(paso["verificacion"]), "ninguna verificación de que cantó"
    f = mundo["web"].estado_completo()
    assert f["canto"] is None or f["canto"]["estado"] != "reproduciendo", "no quedó sonando nada"
    assert any("SHA-256" in e for e in f["pagina"]["errores"]), f["pagina"]["errores"]
    assert escena.actual() == p.paquete.escenas["EN_VIVO"], "y el stream regresó a EN VIVO"
    esperar(mundo["web"].canto_limpio, 3, "tras el fallo la página tenía que quedar limpia (la limpieza llega por orden, no es instantánea)")
