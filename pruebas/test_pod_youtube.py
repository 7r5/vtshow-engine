"""El espejo a YouTube del pod (issue #100): el mismo relé del #96 con su clave, su alarma y su
destino validado contra el ingest oficial.

Todo contra el ingest de mentira de `test_pod_twitch` (RTMP de verdad, en esta máquina): nada
sale a YouTube de verdad. La prueba real va en el ensayo (#50) y el primer stream (#52).
"""
import socket
import time

import pytest
from fastapi.testclient import TestClient

from test_pod_twitch import (CLAVE, MARCADOR, IngestFalso, cliente_del_rele, esperar,
                             handshake_y_comandos, puerto_libre)
from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.pod.arranque import argv_rele_youtube
from vtshow.pod.config import Config, ConfigPodInvalida
from vtshow.pod.youtube import es_destino_youtube, hacer_rele, revisar_destino_youtube
from vtshow.pod.arranque import ErrorArranque

CLAVE_YT = "clave-youtube-de-mentira-6789"


class AlarmasFalsas:
    def __init__(self):
        self.levantadas: list[tuple[str, str, str]] = []
        self.resueltas: list[str] = []

    def levantar(self, clave, severidad, mensaje):
        self.levantadas.append((clave, severidad, mensaje))
        return True

    def resolver(self, clave):
        self.resueltas.append(clave)
        return True


# ── el destino: solo el ingest oficial ──────────────────────────────

@pytest.mark.parametrize("url", ["rtmps://a.rtmps.youtube.com:443/live2",
                                 "rtmps://b.rtmps.youtube.com/live2",
                                 "rtmps://a.rtmps.youtube.com/live2"])
def test_el_ingest_oficial_de_youtube_es_valido(url):
    assert es_destino_youtube(url)
    revisar_destino_youtube(url)


@pytest.mark.parametrize("url", ["rtmp://a.rtmps.youtube.com/live2",          # sin cifrar, no
                                 "rtmps://live.twitch.tv:443/app",            # otro servicio
                                 "rtmps://a.rtmps.youtube.com.evil.com/live2",  # un host que se parece
                                 "rtmps://203.0.113.7/live2",                 # una IP, no el nombre oficial
                                 "https://a.rtmps.youtube.com/live2"])
def test_un_destino_que_no_es_el_ingest_oficial_no_arranca(url):
    assert not es_destino_youtube(url)
    with pytest.raises(ErrorArranque):
        revisar_destino_youtube(url)


# ── la configuración ────────────────────────────────────────────────

def config_youtube(**kw) -> Config:
    datos = dict(twitch=True, twitch_clave_archivo="/run/secrets/clave_twitch",
                 conductor_personaje="pixela", api_url="http://nucleo:8770",
                 conductor_token_archivo="/run/secrets/token_conductor",
                 youtube=True, youtube_clave_archivo="/run/secrets/clave_youtube")
    datos.update(kw)
    return Config(**datos)


def test_sin_twitch_no_hay_espejo():
    with pytest.raises(ConfigPodInvalida):
        Config(youtube=True, youtube_clave_archivo="/run/secrets/clave_youtube",
               conductor_personaje="pixela", api_url="http://nucleo:8770",
               conductor_token_archivo="/run/secrets/token")


def test_el_espejo_exige_su_clave_y_un_destino_oficial():
    with pytest.raises(ConfigPodInvalida):
        config_youtube(youtube_clave_archivo="")
    with pytest.raises(ConfigPodInvalida):
        config_youtube(youtube_destino="rtmps://ejemplo.com/live2")


def test_con_el_espejo_ffmpeg_transmite_al_repartidor():
    c = config_youtube()
    assert c.destino_efectivo == f"rtmp://127.0.0.1:{c.reparto_puerto}/app/{MARCADOR}"
    assert c.personaje_youtube == "pixela"


def test_los_puertos_locales_no_se_pisan():
    with pytest.raises(ConfigPodInvalida):
        config_youtube(youtube_rele_puerto=1936)          # el del relé de Twitch


def test_el_comando_del_rele_de_youtube_no_lleva_la_clave():
    c = config_youtube()
    argv = argv_rele_youtube(c)
    assert "--clave-archivo" in argv and "/run/secrets/clave_youtube" in argv
    assert CLAVE_YT not in " ".join(argv), "la clave jamás va en los argumentos (se ve en `ps`)"


# ── el relé: la clave llega al ingest, el marcador no ───────────────

@pytest.fixture
def ingest():
    i = IngestFalso().iniciar()
    yield i
    i.detener()


def hacer_rele_yt(ingest, alarmas=None, **kw):
    datos = dict(puerto=puerto_libre(), destino=f"rtmp://127.0.0.1:{ingest.puerto}/live2",
                 clave=CLAVE_YT, autorizacion=lambda: True, personaje="pixela",
                 registrar=lambda texto: None, revision_s=0.1, retencion_s=0.05,
                 alarmas=alarmas)
    datos.update(kw)
    # El destino de la prueba es local: la validación del host oficial se prueba aparte y el
    # relé de mentira no puede llamarse a.rtmps.youtube.com. Se salta SOLO esa revisión.
    import vtshow.pod.youtube as yt
    original = yt.revisar_destino_youtube
    yt.revisar_destino_youtube = lambda destino: None
    try:
        return yt.hacer_rele(**datos)
    finally:
        yt.revisar_destino_youtube = original


def test_la_clave_de_youtube_llega_al_ingest_y_el_marcador_no(ingest):
    rele = hacer_rele_yt(ingest)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: CLAVE_YT.encode() in bytes(ingest.recibido))
        assert MARCADOR.encode() not in bytes(ingest.recibido)
    finally:
        rele.detener()


def test_la_caida_de_youtube_levanta_la_alarma_y_la_vuelta_la_resuelve():
    alarmas = AlarmasFalsas()
    puerto_muerto = puerto_libre()                       # nadie escucha: YouTube «caído»
    rele = hacer_rele_yt(IngestFalso(), alarmas=alarmas,
                         destino=f"rtmp://127.0.0.1:{puerto_muerto}/live2")
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        cliente.sendall(b"\x03" + bytes(1536))   # sin remoto, el relé cierra al intentar abrirlo:
        assert esperar(lambda: len(alarmas.levantadas) == 1)   # no hay handshake que completar
        clave, severidad, mensaje = alarmas.levantadas[0]
        assert clave == "salida_youtube" and severidad == "aviso"
        assert CLAVE_YT not in mensaje
        cliente.close()
        # Vuelve: un ingest de verdad en ese puerto y otra conexión de la fuente.
        ingest2 = IngestFalso()
        ingest2.puerto = puerto_muerto
        ingest2._oidor.close()
        ingest2._oidor = socket.socket()
        ingest2._oidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ingest2._oidor.bind(("127.0.0.1", puerto_muerto))
        ingest2._oidor.listen(4)
        ingest2._oidor.settimeout(0.25)
        ingest2.iniciar()
        try:
            cliente2 = cliente_del_rele(rele)
            handshake_y_comandos(cliente2)
            assert esperar(lambda: alarmas.resueltas == ["salida_youtube"])
            assert len(alarmas.levantadas) == 1, "la misma caída no se avisa dos veces"
            cliente2.close()
        finally:
            ingest2.detener()
    finally:
        rele.detener()


# ── la API: las alarmas del pod, con su alcance y su prefijo ────────

@pytest.fixture
def api(nucleo):
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ("pod", "conductor", "cerebro", "muse")}
    return TestClient(crear_app(nucleo, tokens, programar_cada_s=None)), t


def h(token):
    return {"Authorization": f"Bearer {token}"}


P = "/v1/personajes/pixela"


def test_las_alarmas_del_pod_llevan_su_prefijo_y_no_se_duplican(api, p):
    cliente, t = api
    cuerpo = {"severidad": "aviso", "clave": "salida_youtube", "mensaje": "la salida a YouTube se cayó"}
    for token in (t["pod"], t["conductor"]):
        assert cliente.post(P + "/pod/alarmas", headers=h(token), json=cuerpo).status_code == 200
    assert p.db.valor("SELECT COUNT(*) FROM alarmas WHERE resuelta_en IS NULL") == 1
    (fila,) = [dict(x) for x in p.db.todos("SELECT * FROM alarmas WHERE resuelta_en IS NULL")]
    assert fila["clave"] == "pod-salida_youtube" and fila["fuente"] == "pod"
    assert cliente.post(P + "/pod/alarmas/resolver", headers=h(t["pod"]),
                        json={"clave": "salida_youtube"}).status_code == 200
    assert p.db.valor("SELECT COUNT(*) FROM alarmas WHERE resuelta_en IS NULL") == 0


# ── verificaciones para las mutaciones (test_pod_mutaciones) ───────

def verificar_destino_youtube_oficial():
    from vtshow.pod import youtube as _yt
    assert _yt.es_destino_youtube("rtmps://a.rtmps.youtube.com:443/live2")
    assert not _yt.es_destino_youtube("rtmps://a.rtmps.youtube.com.evil.com/live2")
    assert not _yt.es_destino_youtube("rtmp://a.rtmps.youtube.com/live2")


def verificar_la_clave_de_youtube_llega():
    ingest = IngestFalso().iniciar()
    rele = hacer_rele_yt(ingest)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        handshake_y_comandos(cliente)
        assert esperar(lambda: CLAVE_YT.encode() in bytes(ingest.recibido))
        assert MARCADOR.encode() not in bytes(ingest.recibido)
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def verificar_sin_autorizacion_youtube_no_sale():
    ingest = IngestFalso().iniciar()
    rele = hacer_rele_yt(ingest, autorizacion=lambda: False)
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        cliente.sendall(b"\x03" + bytes(1536))
        import time
        time.sleep(0.5)
        assert bytes(ingest.recibido) == b"", "sin autorización, ni el handshake llega al ingest"
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def verificar_alarma_al_caer_youtube():
    alarmas = AlarmasFalsas()
    rele = hacer_rele_yt(IngestFalso(), alarmas=alarmas,
                         destino=f"rtmp://127.0.0.1:{puerto_libre()}/live2")
    rele.iniciar()
    try:
        cliente = cliente_del_rele(rele)
        cliente.sendall(b"\x03" + bytes(1536))
        assert esperar(lambda: len(alarmas.levantadas) == 1)
        assert alarmas.levantadas[0][0] == "salida_youtube"
        cliente.close()
    finally:
        rele.detener()


def _rele_con_fuente_conectada():
    """Un relé de YouTube con su ingest de mentira, y la fuente ya transmitiendo (handshake y comandos)."""
    alarmas = AlarmasFalsas()
    ingest = IngestFalso().iniciar()
    rele = hacer_rele_yt(ingest, alarmas=alarmas)
    rele.iniciar()
    cliente = cliente_del_rele(rele)
    handshake_y_comandos(cliente)
    assert esperar(lambda: CLAVE_YT.encode() in bytes(ingest.recibido))
    return alarmas, ingest, rele, cliente


def verificar_el_fin_de_la_fuente_no_levanta_la_alarma():
    """Que FFmpeg termine (fin del stream, reinicio) no es que YouTube se haya caído: sin falsas alarmas."""
    alarmas, ingest, rele, cliente = _rele_con_fuente_conectada()
    try:
        cliente.close()
        time.sleep(1.5)
        assert alarmas.levantadas == [], alarmas.levantadas
    finally:
        rele.detener()
        ingest.detener()


def verificar_la_caida_de_youtube_a_media_transmision_levanta_la_alarma():
    alarmas, ingest, rele, cliente = _rele_con_fuente_conectada()
    try:
        for conexion in list(ingest.conexiones):          # YouTube cierra la conexión con el stream al aire
            conexion.close()
        assert esperar(lambda: len(alarmas.levantadas) == 1)
        assert alarmas.levantadas[0][0] == "salida_youtube"
        cliente.close()
    finally:
        rele.detener()
        ingest.detener()


def test_el_fin_de_la_fuente_no_levanta_la_alarma_de_youtube():
    verificar_el_fin_de_la_fuente_no_levanta_la_alarma()


def test_la_caida_de_youtube_a_media_transmision_levanta_la_alarma():
    verificar_la_caida_de_youtube_a_media_transmision_levanta_la_alarma()


def test_las_alarmas_del_pod_exigen_su_alcance(api):
    cliente, t = api
    cuerpo = {"severidad": "aviso", "clave": "salida_youtube", "mensaje": "x"}
    assert cliente.post(P + "/pod/alarmas", headers=h(t["cerebro"]), json=cuerpo).status_code == 403
    assert cliente.post(P + "/pod/alarmas", headers=h(t["muse"]), json=cuerpo).status_code == 403
    assert cliente.post(P + "/pod/alarmas", json=cuerpo).status_code == 401
    # Y el pod no resuelve alarmas ajenas: su resolver solo alcanza a las de prefijo «pod-».
    cliente2, t2 = api
    assert cliente2.post(P + "/pod/alarmas/resolver", headers=h(t2["pod"]),
                         json={"clave": "cerebro-x"}).status_code == 200
