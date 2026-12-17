"""El adaptador contra el Núcleo REAL y una cocina falsa que corre como proceso de verdad (mismo contrato que
cocina_completa.py): entrega verificada, una a la vez, cocina atorada y reinicios."""
import json
import os
import subprocess
import sys
import time

import psutil
import pytest

from vtshow.cocina import entrega, fuente
from vtshow.cocina.adaptador import Tiempos
from vtshow.cocina.cliente import ClienteLocal, ErrorRed
from vtshow.cocina.entrega import sha256_archivo
from vtshow.cocina.fuente import Candidato
from vtshow.cocina.pc import Diario, DiarioDanado, lanzar
from vtshow.errores import InvarianteRota, NoAutenticado
from vtshow.nucleo import canto
from vtshow.reloj import SEGUNDO

from cocina_comun import ID, URL, EnHilo, MetadatosFalsos, OtroConElCandado, adaptador, config, esperar, pedir

OFICIAL = Candidato(ID, "Amor eterno", "Artista - Topic", 180.0)


@pytest.fixture
def raiz(tmp_path, monkeypatch):
    r = tmp_path / "pc"
    r.mkdir()
    monkeypatch.setenv("COCINA_FALSA_RAIZ", str(r))
    monkeypatch.setenv("COCINA_FALSA", "ok")
    return r


@pytest.fixture
def cliente(nucleo):
    return ClienteLocal(nucleo)


class Flaky:
    """Un cliente al que se le cae la red al reportar."""

    def __init__(self, real, fallos, error=ErrorRed("sin red")):
        self.real, self.fallos, self.error, self.intentos = real, fallos, error, 0

    def __getattr__(self, nombre):
        return getattr(self.real, nombre)

    def resultado(self, *a, **kw):
        self.intentos += 1
        if self.intentos <= self.fallos:
            raise self.error
        return self.real.resultado(*a, **kw)




def trabajo_de(nucleo, cid):
    return nucleo.anfitrion.db.uno("SELECT * FROM trabajos_cocina WHERE cancion_ref = ?", (cid,))


def cancion(p, cid):
    return p.db.uno("SELECT * FROM canciones WHERE id = ?", (cid,))


def alarmas(p):
    return [a["mensaje"] for a in p.salud.alarmas_abiertas()]


def alarmas_de_la_cocina(nucleo):
    return [a["mensaje"] for a in nucleo.anfitrion.salud.alarmas_abiertas()]


# ── entrega ─────────────────────────────────────────────────────────

def test_una_cancion_de_punta_a_punta(nucleo, p, raiz, cliente):
    cid = pedir(p)
    assert adaptador(raiz, cliente).servir(una_vez=True) == 1
    t, c = trabajo_de(nucleo, cid), cancion(p, cid)
    kid = 1000 + t["id"]
    assert t["estado"] == "lista" and c["estado"] == "lista"

    # La mezcla: dos copias con el mismo SHA-256, y ese es el que se reporta.
    sistema = raiz / "canciones" / f"cancion-{kid}-completa.mp3"
    con_nombre = raiz / "canciones-con-nombre" / f"{kid} - Amor eterno (completa).mp3"
    assert sha256_archivo(sistema) == sha256_archivo(con_nombre) == c["sha256"] == t["sha256"]
    assert c["archivo_ref"] == f"canciones/cancion-{kid}-completa.mp3" and c["duracion_ms"] == 180_000
    # La voz guía, también verificada.
    guia = raiz / "canciones" / f"cancion-{kid}-guia.wav"
    assert c["guia_ref"] == f"canciones/cancion-{kid}-guia.wav"
    assert c["guia_sha256"] == sha256_archivo(guia) == sha256_archivo(raiz / "trabajo" / f"cancion-{kid}" / "completa" / "guia-seca.wav")
    # BPM, y la letra de segundos a milisegundos, en orden y dentro de la canción.
    assert c["bpm"] == 96.5
    letra = [tuple(f) for f in p.db.todos("SELECT n, inicio_ms, fin_ms, texto FROM letras WHERE cancion_id = ? ORDER BY n", (cid,))]
    assert letra == [(1, 12_340, 15_000, "primer verso"), (2, 20_500, 24_000, "va antes que el anterior"),
                     (3, 30_000, 30_500, "sin duración")]
    # Sin género no se inventa: queda pendiente (lo dice el plan de canto), y lo que se descartó se avisó.
    pl = canto.plan(p, cid)
    assert pl["boca_por"] == "envolvente" and any("género" in a for a in canto.avisos_del_plan(pl))
    assert any("letra" in a and "descartadas" in a for a in alarmas(p))
    # La cocina recibió el link normalizado y el número de cocina propio (no choca con las 1–99 del sistema anterior).
    assert (raiz / "recibido.txt").read_text() == f"{kid} https://www.youtube.com/watch?v={ID}"
    assert not list((raiz / "canciones-con-nombre").glob("*Canción*")), "ningún archivo suelto"
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists()


def test_por_http_con_el_token_de_la_cocina_y_sin_dejar_entrar_a_los_demas(nucleo, p, raiz):
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    from vtshow.cocina.cliente import ClienteHttp
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["cocina", "muse", "conductor"]}
    web = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    cid = pedir(p, titulo="Por la red")

    for otro in ("muse", "conductor"):
        assert web.post("/v1/cocina/tomar", json={"dueno": "x"}, headers={"Authorization": f"Bearer {t[otro]}"}).status_code == 403
    sin = ClienteHttp("http://x", "falso", cliente=TestClient(crear_app(nucleo, tokens, programar_cada_s=None)))
    with pytest.raises(NoAutenticado):
        sin.tomar("pc")

    http = ClienteHttp("http://nucleo.test", t["cocina"], cliente=web)
    assert adaptador(raiz, http).servir(una_vez=True) == 1
    assert cancion(p, cid)["estado"] == "lista"
    tid = trabajo_de(nucleo, cid)["id"]
    assert http.ver(tid)["estado"] == "lista"
    assert web.get(f"/v1/cocina/{tid}", headers={"Authorization": f"Bearer {t['muse']}"}).status_code == 403


def test_la_api_le_da_a_la_cocina_lo_que_necesita_de_la_cancion(nucleo, p):
    pedir(p, titulo="Con datos", artista="Alguien", url=None)
    nucleo.anfitrion.db.ejecutar("UPDATE trabajos_cocina SET prioridad = 5")
    t = nucleo.cocina_tomar("pc")
    assert t["cancion"] == {"titulo": "Con datos", "artista": "Alguien", "fuente_url": None, "genero": None}


# ── la fuente ───────────────────────────────────────────────────────

def test_sin_link_busca_y_cocina_la_version_oficial(nucleo, p, raiz, cliente):
    cid = pedir(p, titulo="Amor eterno", artista="Artista", url=None)
    m = MetadatosFalsos(resultados=[Candidato("aaaaaaaaaa1", "Amor eterno (Karaoke)", "Karaoke Latino", 200.0), OFICIAL])
    adaptador(raiz, cliente, m).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista"
    assert (raiz / "recibido.txt").read_text().endswith(f"https://www.youtube.com/watch?v={ID}")


def test_si_no_hay_version_clara_se_pide_el_link_y_la_cocina_ni_arranca(nucleo, p, raiz, cliente):
    cid = pedir(p, titulo="Rarísima", artista="Nadie", url=None)
    adaptador(raiz, cliente, MetadatosFalsos(resultados=[])).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "espera_link"
    assert trabajo_de(nucleo, cid)["estado"] == "fallida" and trabajo_de(nucleo, cid)["error"] == "no_encontrada"
    assert not (raiz / "recibido.txt").exists(), "no se cocinó nada"


def test_un_link_que_no_es_de_youtube_nunca_llega_a_la_cocina(nucleo, p, raiz, cliente):
    cid = pedir(p, url="https://evil.example/descarga.exe")
    m = MetadatosFalsos()
    adaptador(raiz, cliente, m).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "espera_link" and m.consultas == [] and not (raiz / "recibido.txt").exists()


def test_si_youtube_no_responde_es_una_falla_y_no_un_no_encontrada(nucleo, p, raiz, cliente):
    class Caido(MetadatosFalsos):
        def ver(self, url):
            raise fuente.FuenteNoDisponible("yt-dlp falló: Sign in to confirm you're not a bot")
    cid = pedir(p)
    adaptador(raiz, cliente, Caido()).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "fallida"
    assert any("no pude consultar YouTube" in a for a in alarmas(p))


# ── cuando la cocina falla ──────────────────────────────────────────

@pytest.mark.parametrize("modo, texto", [("falla", "Demucs se quedó sin memoria"), ("muere", "terminó sin resultado")])
def test_una_cocina_que_falla_o_muere_se_reporta_con_su_motivo(nucleo, p, raiz, cliente, monkeypatch, modo, texto):
    monkeypatch.setenv("COCINA_FALSA", modo)
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "fallida" and texto in trabajo_de(nucleo, cid)["error"]
    assert any(texto in a for a in alarmas(p)), "el manager lo ve: nada falla en silencio"
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists()


def test_si_las_copias_no_coinciden_la_cancion_no_se_reporta_como_lista(nucleo, p, raiz, cliente, monkeypatch):
    def copia_mala(origen, destino):
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(origen.read_bytes()[:-1] + b"X")
    monkeypatch.setattr(entrega, "copiar_atomico", copia_mala)
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "fallida" and cancion(p, cid)["sha256"] is None
    assert "entrega no verificada" in trabajo_de(nucleo, cid)["error"]


def test_si_la_cocina_dejo_la_mezcla_en_otro_lado_es_un_error_de_configuracion(nucleo, p, raiz, cliente):
    cid = pedir(p)
    adaptador(raiz, cliente, cfg={"canciones": raiz / "otra-carpeta"}).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "fallida" and "configuración espera" in trabajo_de(nucleo, cid)["error"]


def test_se_entrega_con_avisos_lo_que_falte_pero_nunca_a_medias(nucleo, p, raiz, cliente, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "bpm-raro")
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista" and cancion(p, cid)["bpm"] is None
    assert any("sin BPM utilizable" in a for a in alarmas(p))

    monkeypatch.setenv("COCINA_FALSA", "sin-guia")
    cid2 = pedir(p, titulo="Sin guía")
    adaptador(raiz, cliente).servir(una_vez=True)
    c = cancion(p, cid2)
    assert c["estado"] == "lista" and c["guia_ref"] is None and canto.plan(p, cid2)["boca_por"] == "mezcla"

    monkeypatch.setenv("COCINA_FALSA", "letra-enorme")
    cid3 = pedir(p, titulo="Enorme")
    adaptador(raiz, cliente).servir(una_vez=True)
    assert p.db.valor("SELECT COUNT(*) FROM letras WHERE cancion_id = ?", (cid3,)) == 0
    assert any("no habrá karaoke" in a for a in alarmas(p))

    monkeypatch.setenv("COCINA_FALSA", "sin-letra")
    cid4 = pedir(p, titulo="Sin letra")
    adaptador(raiz, cliente).servir(una_vez=True)
    assert cancion(p, cid4)["estado"] == "lista" and any("sin letra" in a for a in alarmas(p))


def test_la_copia_suelta_de_la_cocina_vieja_se_renombra(nucleo, p, raiz, cliente, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "copia-suelta")
    cid = pedir(p, titulo="Mi canción")
    adaptador(raiz, cliente).servir(una_vez=True)
    kid = 1000 + trabajo_de(nucleo, cid)["id"]
    assert [f.name for f in (raiz / "canciones-con-nombre").iterdir()] == [f"{kid} - Mi canción (completa).mp3"]


def test_el_titulo_de_un_fan_no_puede_escribir_fuera_de_la_carpeta(nucleo, p, raiz, cliente):
    cid = pedir(p, titulo="../../../evil\\..\\CON")
    adaptador(raiz, cliente).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista"
    dentro = {f.resolve() for f in (raiz / "canciones-con-nombre").iterdir()}
    fuera = [f for f in raiz.parent.rglob("*") if f.is_file() and "evil" in f.name.lower() and f.resolve() not in dentro]
    assert len(dentro) == 1 and not fuera


def test_el_genero_que_puso_el_manager_no_se_pisa_al_entregar(nucleo, p, raiz, cliente):
    cid = pedir(p)
    canto.poner_genero(p, cid, "ranchera", [{"desde_ms": 60_000, "genero": "cumbia"}])
    adaptador(raiz, cliente).servir(una_vez=True)
    c = cancion(p, cid)
    assert c["estado"] == "lista" and c["genero"] == "ranchera" and json.loads(c["tramos"]) == [{"desde_ms": 60_000, "genero": "cumbia"}]


def test_los_numeros_de_la_cocina_no_chocan_con_los_del_sistema_anterior(nucleo, p, raiz, cliente):
    (raiz / "trabajo" / "cancion-1").mkdir(parents=True)
    (raiz / "trabajo" / "cancion-1" / "audio.m4a").write_bytes(b"de otra cancion")
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    kid = 1000 + trabajo_de(nucleo, cid)["id"]
    assert kid > 99 and (raiz / "trabajo" / f"cancion-{kid}").is_dir()
    assert (raiz / "trabajo" / "cancion-1" / "audio.m4a").read_bytes() == b"de otra cancion"


def test_una_base_reiniciada_no_hace_cocinar_el_audio_de_otra_cancion(nucleo, p, raiz, cliente):
    """Si la base vuelve a numerar trabajos desde 1, la carpeta `cancion-<n>` puede ser de otro video."""
    pedir(p, titulo="La de ahora")
    kid = 1001
    vieja = raiz / "trabajo" / f"cancion-{kid}"
    vieja.mkdir(parents=True)
    (vieja / "audio.m4a").write_text("audio de https://otra-cancion", encoding="utf-8")
    (vieja / "vtshow-fuente.txt").write_text("OTRO_VIDEO", encoding="utf-8")
    adaptador(raiz, cliente).servir(una_vez=True)
    assert (vieja / "audio.m4a").read_text() == f"audio de https://www.youtube.com/watch?v={ID}"
    apartadas = list((raiz / "trabajo").glob(f"cancion-{kid}.apartada-*"))
    assert len(apartadas) == 1 and (apartadas[0] / "audio.m4a").read_text() == "audio de https://otra-cancion", "no se borra, se aparta"


def test_un_reintento_del_mismo_trabajo_si_reutiliza_lo_que_ya_cocino(nucleo, p, raiz, cliente, reloj):
    pedir(p)
    a = adaptador(raiz, cliente)
    a._preparar_carpeta(1001, ID)
    (raiz / "trabajo" / "cancion-1001" / "pedazo.wav").write_bytes(b"ya hecho")
    a._preparar_carpeta(1001, ID)
    assert (raiz / "trabajo" / "cancion-1001" / "pedazo.wav").read_bytes() == b"ya hecho"
    assert not list((raiz / "trabajo").glob("*.apartada-*"))


def test_la_fase_verificando_se_manda_antes_de_reportar_una_entrega_y_no_una_falla(nucleo, p, raiz, cliente, monkeypatch):
    class Anota(Flaky):
        def __init__(self, real):
            super().__init__(real, 0)
            self.fases = []

        def latido(self, trabajo_id, dueno, fase=None):
            self.fases.append(fase)
            return self.real.latido(trabajo_id, dueno, fase)

    a1 = Anota(cliente)
    pedir(p)
    adaptador(raiz, a1).servir(una_vez=True)
    assert a1.fases[-1] == "verificando"
    monkeypatch.setenv("COCINA_FALSA", "falla")
    a2 = Anota(cliente)
    pedir(p, titulo="Falla")
    adaptador(raiz, a2).servir(una_vez=True)
    assert a2.fases[-1] is None


# ── una a la vez ────────────────────────────────────────────────────

def test_varias_canciones_se_cocinan_una_tras_otra_sin_encimarse(nucleo, p, raiz, cliente):
    ids = [pedir(p, titulo=f"Canción {i}") for i in range(3)]
    a = adaptador(raiz, cliente)
    vivas_max = 0
    orig = a._cocinar

    def vigila(tr):
        nonlocal vivas_max
        vivas_max = max(vivas_max, nucleo.anfitrion.db.valor(
            "SELECT COUNT(*) FROM trabajos_cocina WHERE estado IN ('cocinando','verificando')"))
        return orig(tr)

    a._cocinar = vigila
    assert [a.servir(una_vez=True) for _ in ids] == [1, 1, 1]
    assert vivas_max == 1
    assert [cancion(p, c)["estado"] for c in ids] == ["lista"] * 3
    assert len({cancion(p, c)["sha256"] for c in ids}) == 3


def test_si_otra_cocina_tiene_el_candado_de_la_pc_no_se_toma_nada(nucleo, p, raiz, cliente):
    cid = pedir(p)
    with OtroConElCandado(raiz / "estado" / "cocina.lock"):
        assert adaptador(raiz, cliente).ciclo() is False
    assert trabajo_de(nucleo, cid)["estado"] == "pendiente" and not (raiz / "recibido.txt").exists()
    assert adaptador(raiz, cliente).ciclo() is True


def test_si_hay_un_proceso_de_cocina_vivo_que_no_es_mio_no_se_toma_nada(nucleo, p, raiz, cliente):
    cid = pedir(p)
    ajeno = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "cocina_completa.py", "7", "x"])
    try:
        esperar(lambda: "cocina_completa.py" in " ".join(psutil.Process(ajeno.pid).cmdline()))
        assert adaptador(raiz, cliente).ciclo() is False
        assert trabajo_de(nucleo, cid)["estado"] == "pendiente"
    finally:
        ajeno.kill()
        ajeno.wait()
    assert adaptador(raiz, cliente).ciclo() is True


def test_si_no_se_puede_verificar_que_no_hay_otra_cocina_no_se_toma_nada(nucleo, p, raiz, cliente):
    cid = pedir(p)

    def no_puedo(patrones):
        raise PermissionError("acceso denegado")

    assert adaptador(raiz, cliente, procesos_vivos=no_puedo).ciclo() is False
    assert trabajo_de(nucleo, cid)["estado"] == "pendiente"


from test_cocina_pc import procesos_ciegos_en as procesos_ciegos  # noqa: E402


def test_un_python_que_no_veo_y_una_carpeta_de_trabajo_que_se_mueve_frenan_la_cocina(nucleo, p, raiz, cliente, monkeypatch):
    """Lo que vio la PC real: la cocina lanzada por SSH corría en otra sesión y el adaptador no la veía."""
    from test_cocina_pc import archivo_de_hace
    cid = pedir(p)
    archivo_de_hace(raiz / "trabajo" / "cancion-77", 20)
    procesos_ciegos(monkeypatch, "python.exe")
    assert adaptador(raiz, cliente).ciclo() is False
    assert trabajo_de(nucleo, cid)["estado"] == "pendiente" and not (raiz / "recibido.txt").exists()
    archivo_de_hace(raiz / "trabajo" / "cancion-77", 4000)          # lleva más de sin_progreso_s quieta: ya no
    assert adaptador(raiz, cliente).ciclo() is True


def test_la_cocina_propia_no_se_frena_a_si_misma_aunque_haya_pythons_que_no_veo(nucleo, p, raiz, cliente, monkeypatch):
    procesos_ciegos(monkeypatch, "python.exe")
    c1, c2 = pedir(p, titulo="Primera"), pedir(p, titulo="Segunda")
    a = adaptador(raiz, cliente)
    assert a.ciclo() is True, "sin actividad ajena conocida, se cocina"
    assert a.ciclo() is True, "lo que dejó su propia cocina en la carpeta de trabajo no es una cocina ajena"
    assert [cancion(p, c)["estado"] for c in (c1, c2)] == ["lista", "lista"]


def test_la_letra_cortada_o_en_bloques_se_entrega_y_se_avisa_al_manager(nucleo, p, raiz, cliente):
    """La cocina falsa deja una letra que acaba en 0:30 de una canción de 3:00."""
    cid = pedir(p)
    adaptador(raiz, cliente).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista" and p.db.valor("SELECT COUNT(*) FROM letras WHERE cancion_id = ?", (cid,)) == 3
    assert any("termina en 0:30" in a and "dura 3:00" in a for a in alarmas(p)), alarmas(p)


# ── cocina atorada ──────────────────────────────────────────────────

def atorar(nucleo, reloj):
    reloj.avanzar(61 * SEGUNDO)
    nucleo.anfitrion.cocina_recuperar()


def test_una_cocina_que_no_avanza_deja_de_latir_queda_atorada_y_nadie_la_mata(nucleo, p, raiz, cliente, reloj, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "espera")
    cid, otra = pedir(p, titulo="Se atora"), pedir(p, titulo="Espera su turno")
    a = adaptador(raiz, cliente, cfg={"sin_progreso_s": 0.4})
    with EnHilo(a, una_vez=True):
        esperar(lambda: a.actual and a.actual.sin_avance)
        lease = trabajo_de(nucleo, cid)["lease_hasta"]
        time.sleep(0.3)
        assert trabajo_de(nucleo, cid)["lease_hasta"] == lease, "sin avance no se late: nada «revive» una cocina colgada"
        atorar(nucleo, reloj)
        t = trabajo_de(nucleo, cid)
        assert t["estado"] == "atorada" and nucleo.cocina_tomar("otra-pc") is None
        assert any("dejó de latir" in x for x in alarmas_de_la_cocina(nucleo))
        pid = json.loads((raiz / "estado" / "trabajo-en-curso.json").read_text())["pid"]
        assert psutil.pid_exists(pid), "el adaptador no mata sola una cocina atorada: decide el manager"
        # El manager descarta: la cocina colgada ya no es de nadie y el adaptador la detiene.
        nucleo.anfitrion.cocina_destrabar(t["id"], "descartar")
        esperar(lambda: a.actual.perdido.is_set())
    esperar(lambda: not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE)
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists()
    assert trabajo_de(nucleo, otra)["estado"] == "pendiente"
    monkeypatch.setenv("COCINA_FALSA", "ok")
    assert adaptador(raiz, cliente).ciclo() is True, "libre el candado y sin cocinas vivas, sigue la siguiente"
    assert cancion(p, otra)["estado"] == "lista"


def test_si_la_cocina_atorada_vuelve_a_avanzar_se_retoma_y_entrega(nucleo, p, raiz, cliente, reloj, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "espera")
    cid = pedir(p)
    a = adaptador(raiz, cliente, cfg={"sin_progreso_s": 0.4})
    with EnHilo(a, una_vez=True):
        esperar(lambda: a.actual and a.actual.sin_avance)
        atorar(nucleo, reloj)
        assert trabajo_de(nucleo, cid)["estado"] == "atorada"
        (raiz / "seguir").write_text("ya")
        esperar(lambda: cancion(p, cid)["estado"] == "lista")
    assert trabajo_de(nucleo, cid)["estado"] == "lista"
    assert any("volvió a latir y sigue" in x for x in alarmas_de_la_cocina(nucleo))


def test_si_el_nucleo_dice_que_el_trabajo_ya_no_es_mio_se_detiene_la_cocina(nucleo, p, raiz, cliente, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "espera")
    cid = pedir(p)
    a = adaptador(raiz, cliente)
    with EnHilo(a, una_vez=True):
        esperar(lambda: (raiz / "estado" / "trabajo-en-curso.json").exists())
        pid = json.loads((raiz / "estado" / "trabajo-en-curso.json").read_text())["pid"]
        nucleo.anfitrion.db.ejecutar("UPDATE trabajos_cocina SET lease_dueno = 'otra-pc'")
        esperar(lambda: a.actual.perdido.is_set())
    esperar(lambda: not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE)
    assert cancion(p, cid)["estado"] != "lista"


# ── reinicios del adaptador ─────────────────────────────────────────

def cocina_en_marcha(nucleo, raiz, cfg, cid):
    """Lo que dejó un adaptador que murió con la cocina viva: trabajo tomado, proceso corriendo y su diario."""
    t = nucleo.cocina_tomar(cfg.dueno)
    kid = cfg.kid(t["id"])
    salida = cfg.estado / f"salida-{kid}.log"
    proc = lanzar(cfg, kid, URL, salida)
    Diario(cfg.estado / "trabajo-en-curso.json").guardar({
        "trabajo_id": t["id"], "personaje": "pixela", "cancion_ref": cid, "kid": kid, "titulo": "Retomada", "artista": "X",
        "fuente": URL, "pid": proc.pid, "inicio": proc.inicio, "salida": str(salida)})
    return t, proc, kid


def test_si_el_adaptador_se_reinicia_con_la_cocina_viva_la_retoma_y_entrega(nucleo, p, raiz, cliente, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "espera")
    cid = pedir(p, titulo="Retomada")
    cfg = config(raiz)
    t, proc, kid = cocina_en_marcha(nucleo, raiz, cfg, cid)
    a = adaptador(raiz, cliente)
    # Mientras no termine, el nuevo adaptador no toma nada más: ni siquiera otra canción.
    otra = pedir(p, titulo="Otra")
    with EnHilo(a, una_vez=True):
        esperar(lambda: a.actual is not None)
        assert trabajo_de(nucleo, otra)["estado"] == "pendiente"
        (raiz / "seguir").write_text("ya")
        esperar(lambda: cancion(p, cid)["estado"] == "lista")
    assert (raiz / "canciones-con-nombre" / f"{kid} - Retomada (completa).mp3").is_file()
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists()
    proc.popen.wait()


def test_si_la_cocina_ya_termino_mientras_el_adaptador_estaba_caido_se_entrega_lo_que_dejo(nucleo, p, raiz, cliente):
    cid = pedir(p, titulo="Terminó sola")
    cfg = config(raiz)
    t, proc, kid = cocina_en_marcha(nucleo, raiz, cfg, cid)
    proc.popen.wait()
    assert adaptador(raiz, cliente).ciclo() is True
    assert cancion(p, cid)["estado"] == "lista" and trabajo_de(nucleo, cid)["estado"] == "lista"


def test_si_el_manager_ya_descarto_el_trabajo_el_adaptador_que_vuelve_detiene_la_cocina(nucleo, p, raiz, cliente, reloj, monkeypatch):
    monkeypatch.setenv("COCINA_FALSA", "espera")
    cid = pedir(p)
    cfg = config(raiz)
    t, proc, kid = cocina_en_marcha(nucleo, raiz, cfg, cid)
    atorar(nucleo, reloj)
    nucleo.anfitrion.cocina_destrabar(t["id"], "descartar")
    assert adaptador(raiz, cliente).ciclo() is True
    proc.popen.wait(timeout=10)
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists() and cancion(p, cid)["estado"] != "lista"


def test_un_diario_danado_detiene_todo_hasta_que_alguien_lo_revise(nucleo, p, raiz, cliente):
    cid = pedir(p)
    (raiz / "estado").mkdir()
    (raiz / "estado" / "trabajo-en-curso.json").write_text("{esto no es json", encoding="utf-8")
    with pytest.raises(DiarioDanado):
        adaptador(raiz, cliente).servir(una_vez=True)
    assert trabajo_de(nucleo, cid)["estado"] == "pendiente"


# ── la red ──────────────────────────────────────────────────────────

def test_si_se_cae_la_red_al_reportar_se_reintenta_hasta_entregar(nucleo, p, raiz, cliente):
    flaky = Flaky(cliente, fallos=3)
    cid = pedir(p)
    adaptador(raiz, flaky).servir(una_vez=True)
    assert flaky.intentos == 4 and cancion(p, cid)["estado"] == "lista"


def test_si_el_nucleo_rechaza_la_entrega_se_reporta_como_falla_y_no_se_pierde_en_silencio(nucleo, p, raiz, cliente):
    class Rechaza(Flaky):
        def resultado(self, *a, **kw):
            self.intentos += 1
            if kw.get("ok"):
                raise InvarianteRota("letra_en_orden", "letra: las líneas van en orden")
            return self.real.resultado(*a, **kw)

    cid = pedir(p)
    r = Rechaza(cliente, 0)
    adaptador(raiz, r).servir(una_vez=True)
    assert r.intentos == 2 and cancion(p, cid)["estado"] == "fallida"
    assert "letra_en_orden" in trabajo_de(nucleo, cid)["error"]


def test_un_error_inesperado_al_entregar_falla_con_su_causa_y_no_se_repite_en_bucle(nucleo, p, raiz, cliente, monkeypatch):
    """En la PC real el copiado dio PermissionError al final de una canción cocinada de 11 min: el adaptador lo trató
    como «error del ciclo», reintentó para siempre y la canción nunca se reportó. Ahora falla con la causa a la vista."""
    from vtshow.cocina.adaptador import Adaptador
    llamadas = []

    def se_traba(self, tr, res):
        llamadas.append(tr.id)
        raise PermissionError(13, "El proceso no tiene acceso al archivo")

    monkeypatch.setattr(Adaptador, "_verificar", se_traba)
    cid, otra = pedir(p), pedir(p, titulo="La siguiente")
    a = adaptador(raiz, cliente)
    with EnHilo(a, una_vez=True):
        esperar(lambda: cancion(p, cid)["estado"] == "fallida", timeout=8)
    t = trabajo_de(nucleo, cid)
    assert t["estado"] == "fallida" and "falló la entrega (PermissionError" in t["error"] and "queda en disco" in t["error"]
    assert llamadas == [t["id"]], "una sola vez: nada de bucles"
    assert not (raiz / "estado" / "trabajo-en-curso.json").exists(), "el diario no queda apuntando a un trabajo cerrado"
    assert (raiz / "canciones" / f"cancion-{1000 + t['id']}-completa.mp3").is_file(), "lo cocinado no se borra"
    monkeypatch.undo()
    monkeypatch.setenv("COCINA_FALSA_RAIZ", str(raiz))
    monkeypatch.setenv("COCINA_FALSA", "ok")
    assert adaptador(raiz, cliente).ciclo() is True and cancion(p, otra)["estado"] == "lista", "la siguiente sí sale"


def test_si_ya_no_es_mio_al_reportar_no_se_insiste(nucleo, p, raiz, cliente):
    flaky = Flaky(cliente, fallos=1, error=InvarianteRota("trabajo_no_en_curso", "ya cerró"))
    pedir(p)
    adaptador(raiz, flaky).servir(una_vez=True)
    assert flaky.intentos == 1 and not (raiz / "estado" / "trabajo-en-curso.json").exists()


def test_con_el_token_revocado_el_servicio_se_detiene_y_la_entrega_queda_para_cuando_se_arregle(nucleo, p, raiz, cliente):
    flaky = Flaky(cliente, fallos=1, error=NoAutenticado("token_invalido", "revocado"))
    cid = pedir(p)
    a = adaptador(raiz, flaky)
    with pytest.raises(SystemExit, match="token"):
        a.servir(una_vez=True)
    assert (raiz / "estado" / "trabajo-en-curso.json").exists() and cancion(p, cid)["estado"] != "lista"
    assert adaptador(raiz, cliente).ciclo() is True
    assert cancion(p, cid)["estado"] == "lista", "con el token bueno se entrega lo que ya estaba cocinado y verificado"


def test_el_cliente_http_distingue_la_red_caida_de_una_regla_rota():
    import httpx
    from vtshow.cocina.cliente import ClienteHttp

    def responde(codigo, cuerpo=None, error=None):
        def h(req):
            if error:
                raise error
            return httpx.Response(codigo, json=cuerpo or {})
        return ClienteHttp("http://x", "t", cliente=httpx.Client(base_url="http://x", transport=httpx.MockTransport(h)))

    with pytest.raises(ErrorRed):
        responde(0, error=httpx.ConnectError("sin ruta")).tomar("pc")
    with pytest.raises(ErrorRed):
        responde(503).tomar("pc")
    with pytest.raises(InvarianteRota) as e:
        responde(409, {"codigo": "trabajo_no_en_curso", "detalle": "x"}).latido(1, "pc")
    assert e.value.codigo == "trabajo_no_en_curso"
    assert responde(200, None).tomar("pc") == {}


# ── el contrato de «tomar» por la API real ───────────────────────────

def test_tomar_por_http_trae_la_cancion_en_el_cuerpo(nucleo, p):
    """El adaptador necesita título, artista y link para cocinar. Pasa por la ruta HTTP de verdad, sin simular el bloque."""
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    tokens = Tokens()
    web = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    pedir(p, titulo="Por el cable", artista="Alguien", url=None)
    r = web.post("/v1/cocina/tomar", json={"dueno": "pc"}, headers={"Authorization": f"Bearer {tokens.nuevo('cocina', ['pixela'])}"})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["cancion"] == {"titulo": "Por el cable", "artista": "Alguien", "fuente_url": None, "genero": None}
    assert cuerpo["personaje_slug"] == "pixela" and cuerpo["estado"] == "cocinando"


def test_un_nucleo_de_una_version_anterior_no_quema_los_pedidos(nucleo, p, raiz, monkeypatch):
    """Lo que pasó en el NAS (2026-12-16): un Núcleo anterior a la cocina contestaba `tomar` con la fila cruda, y el adaptador
    cerró los 14 pedidos como fallidos en un segundo. Ahora se detiene sin cerrar nada."""
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    from vtshow.cocina.cliente import ClienteHttp
    monkeypatch.setattr(type(nucleo), "cocina_tomar", lambda self, dueno: self.anfitrion.cocina_tomar(dueno))   # el Núcleo viejo
    tokens = Tokens()
    web = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    http = ClienteHttp("http://nucleo.test", tokens.nuevo("cocina", ["pixela"]), cliente=web)
    cids = [pedir(p, titulo=f"Canción {n}", artista="Alguien") for n in range(3)]

    with pytest.raises(SystemExit, match="versión anterior"):
        adaptador(raiz, http).servir()

    assert [trabajo_de(nucleo, c)["estado"] for c in cids].count("cocinando") == 1, "tomó uno y se detuvo"
    assert [trabajo_de(nucleo, c)["estado"] for c in cids].count("pendiente") == 2, "no siguió con los demás"
    assert not any(trabajo_de(nucleo, c)["estado"] == "fallida" for c in cids)
    assert all(cancion(p, c)["estado"] == "en_cocina" for c in cids), "ningún pedido quedó fallido"
    assert not list((raiz / "canciones").glob("*")) and not (raiz / "estado" / "trabajo-en-curso.json").exists()


def test_el_trabajo_que_quedo_tomado_se_repone_con_destrabar_cuando_el_nucleo_ya_es_el_bueno(nucleo, p, raiz, reloj, monkeypatch):
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    from vtshow.cocina.cliente import ClienteHttp
    bueno = type(nucleo).cocina_tomar
    monkeypatch.setattr(type(nucleo), "cocina_tomar", lambda self, dueno: self.anfitrion.cocina_tomar(dueno))
    tokens = Tokens()
    http = ClienteHttp("http://nucleo.test", tokens.nuevo("cocina", ["pixela"]),
                       cliente=TestClient(crear_app(nucleo, tokens, programar_cada_s=None)))
    cid = pedir(p, titulo="La que quedó tomada", artista="Alguien")
    with pytest.raises(SystemExit):
        adaptador(raiz, http).servir()
    tid = trabajo_de(nucleo, cid)["id"]

    atorar(nucleo, reloj)                                              # el lease vence: queda atorada, con alarma
    assert trabajo_de(nucleo, cid)["estado"] == "atorada"
    nucleo.anfitrion.cocina_destrabar(tid, "reintentar")               # lo que hace Muse con «destrabar_cocina»
    assert trabajo_de(nucleo, cid)["estado"] == "pendiente"

    monkeypatch.setattr(type(nucleo), "cocina_tomar", bueno)                # el Núcleo ya se actualizó
    adaptador(raiz, ClienteLocal(nucleo)).servir(una_vez=True)
    assert cancion(p, cid)["estado"] == "lista" and trabajo_de(nucleo, cid)["estado"] == "lista"


def test_una_cancion_que_el_nucleo_no_encuentra_sigue_siendo_una_falla_del_pedido_no_un_nucleo_viejo(nucleo, raiz):
    """`cancion: null` (el Núcleo sí sabe pedirla pero no la tiene) no es lo mismo que un Núcleo sin ese bloque."""
    a = adaptador(raiz, ClienteLocal(nucleo))
    sin_datos = a._trabajo({"id": 7, "personaje_slug": "pixela", "cancion_ref": 3, "cancion": None})
    assert (sin_datos.id, sin_datos.titulo, sin_datos.artista) == (7, "", None)
    from vtshow.cocina.adaptador import NucleoDesactualizado
    with pytest.raises(NucleoDesactualizado):
        a._trabajo({"id": 7, "personaje_slug": "pixela", "cancion_ref": 3})
