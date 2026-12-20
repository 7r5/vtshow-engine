"""La ingesta de YouTube (#34) contra un YouTube de mentira: la Data API falsa.

Nada sale a la red: la API de Google es un `httpx.MockTransport` con páginas
guionadas (`pageToken`, `pollingIntervalMillis`, cuota) y el Núcleo sí es el
de verdad (`ClienteLocal`): lo que el adaptador entrega tiene que registrarse
ahí, una sola vez, y lo que publica tiene que salir de su bandeja.
"""
import json
import os

import httpx
import pytest
import yaml

from vtshow.ingesta import secretos_youtube as secretos
from vtshow.ingesta.base import RegistroEnviados
from vtshow.ingesta.cliente import ClienteLocal, ErrorRed
from vtshow.ingesta.youtube import (AdaptadorYouTube, ApiYouTube, ErrorCuota, PresupuestoCuota,
                                    evento_desde_mensaje)
from vtshow.nucleo import chat as chat_nucleo

from conftest import en_vivo

CLIENT_ID = "cid-yt-de-mentira"
SECRETO = "secreto-yt-de-mentira"
ACCESO = "token-yt-viejo"
REFRESCO = "token-yt-refresco"
CHAT = "chat-en-vivo-123"


# ── el YouTube de mentira ─────────────────────────────────────────

def credenciales(tmp_path, **cambios):
    datos = {"client_id": CLIENT_ID, "client_secret": SECRETO, "access_token": ACCESO,
             "refresh_token": REFRESCO, "canal_id": "UC-mentira", "live_chat_id": CHAT}
    datos.update(cambios)
    ruta = tmp_path / "secretos" / "youtube.yaml"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(yaml.safe_dump(datos), encoding="utf-8")
    ruta.chmod(0o600)
    return secretos.cargar(ruta), ruta


def mensaje(yt_id: str, texto: str = "hola", *, tipo: str = "textMessageEvent",
            nombre: str = "Ana", canal: str = "UC-ana") -> dict:
    return {"id": yt_id,
            "snippet": {"type": tipo, "liveChatId": CHAT, "authorChannelId": canal,
                        "publishedAt": "2026-12-20T14:00:00.000Z", "displayMessage": texto,
                        "textMessageDetails": {"messageText": texto}},
            "authorDetails": {"channelId": canal, "displayName": nombre, "isChatOwner": False,
                              "isChatSponsor": False, "isChatModerator": False, "isVerified": False}}


class YouTubeFalso:
    """La Data API v3 + el servidor de tokens, detrás de un MockTransport. Registra cada petición."""

    def __init__(self, *, token_vencido: bool = False, cuota_agotada: bool = False):
        self.peticiones: list[httpx.Request] = []
        self.insertados: list[dict] = []
        self.listados: list[dict] = []
        self._token_vencido = token_vencido
        self._cuota_agotada = cuota_agotada

        def manejar(request: httpx.Request) -> httpx.Response:
            self.peticiones.append(request)
            if request.url.host == "oauth2.googleapis.com":
                # Google NO rota el refresh_token al refrescar: solo manda un access_token nuevo.
                return httpx.Response(200, json={"access_token": "token-yt-nuevo", "expires_in": 3600})
            if request.url.path.endswith("/liveBroadcasts"):
                return httpx.Response(200, json={"items": [{"snippet": {"liveChatId": CHAT}}]})
            if request.url.path.endswith("/liveChatMessages"):
                if request.method == "GET":
                    if self._cuota_agotada:
                        return httpx.Response(403, json={"error": {"errors": [
                            {"reason": "quotaExceeded", "message": "quota de mentira"}]}})
                    token = request.url.params.get("pageToken")
                    self.listados.append(dict(request.url.params))
                    if token is None:
                        return httpx.Response(200, json={
                            "nextPageToken": "p2", "pollingIntervalMillis": 2000,
                            "items": [mensaje("yt-1", "hola"), mensaje("yt-2", "¿qué cantas?"),
                                      mensaje("sc-1", "", tipo="superChatEvent")]})
                    return httpx.Response(200, json={
                        "nextPageToken": "p3", "pollingIntervalMillis": 5000,
                        "items": [mensaje("yt-2", "¿qué cantas?"),      # solape: la página se repite
                                  mensaje("yt-3", "¡suerte!")]})
                if self._token_vencido:
                    self._token_vencido = False
                    return httpx.Response(401, json={"error": {"errors": [{"reason": "authError"}]}})
                cuerpo = json.loads(request.content or b"{}")
                self.insertados.append(cuerpo)
                return httpx.Response(200, json={"id": "saliente-1", "snippet": cuerpo["snippet"]})
            return httpx.Response(404, json={})

        self.http = httpx.Client(transport=httpx.MockTransport(manejar))

    def api(self, cred, ruta) -> ApiYouTube:
        return ApiYouTube(cred, ruta, cliente=self.http)


def adaptador(p, tmp_path, falso=None, **kw):
    cred, ruta = credenciales(tmp_path)
    falso = falso or YouTubeFalso()
    kw.setdefault("enviados", RegistroEnviados(tmp_path / "enviados-yt.json"))
    kw.setdefault("dormir", lambda s: None)
    return AdaptadorYouTube(ClienteLocal(p), falso.api(cred, ruta), CHAT, **kw), falso


# ── conversión ────────────────────────────────────────────────────

def test_un_mensaje_de_texto_se_convierte_en_evento_del_nucleo():
    ev = evento_desde_mensaje(mensaje("yt-1", "¡hola a todos!"))
    assert ev["red"] == "youtube" and ev["tipo"] == "chat" and ev["mensaje_id"] == "yt-1"
    assert ev["usuario_id"] == "UC-ana" and ev["usuario"] == "Ana" and ev["texto"] == "¡hola a todos!"
    assert ev["ocurrio_en"] == 1797775200000


def test_un_super_chat_no_es_chat_de_texto():
    """Los Super Chat son eventos de dinero (#98), no chat: este adaptador no los convierte."""
    assert evento_desde_mensaje(mensaje("sc-1", "", tipo="superChatEvent")) is None
    assert evento_desde_mensaje(mensaje("mb-1", "", tipo="newSponsorEvent")) is None


# ── entrada: paginación, intervalo y duplicados ───────────────────

def verificar_entrada_sin_duplicados(p, tmp_path):
    """Dos páginas con solape (yt-2 viene en las dos): al Núcleo llega una sola vez cada uno."""
    ad, falso = adaptador(p, tmp_path)
    ad.paso_entrada()
    ad.paso_entrada()
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    assert textos == ["hola", "¿qué cantas?", "¡suerte!"]
    assert falso.listados[1]["pageToken"] == "p2"          # la segunda página pidió su token
    return ad, falso


def test_la_entrada_pagina_y_no_duplica(p, tmp_path):
    verificar_entrada_sin_duplicados(p, tmp_path)


def test_el_intervalo_de_sondeo_lo_manda_la_respuesta(p, tmp_path):
    dormidas = []
    ad, _ = adaptador(p, tmp_path, dormir=dormidas.append)
    ad.bucle_entrada(max_pasos=2)
    assert dormidas == [2.0]                               # pollingIntervalMillis de la primera página


def test_la_entrega_al_nucleo_se_reintenta_sin_perder_la_pagina(tmp_path):
    """La página ya costó cuota: si el Núcleo tropieza, la entrega se reintenta, no se suelta."""
    class ClienteQueFallaDosVeces:
        def __init__(self):
            self.llamadas = 0
            self.eventos = []

        def evento(self, evento):
            self.llamadas += 1
            if self.llamadas < 3:
                raise ErrorRed("la API no responde de mentira")
            self.eventos.append(evento)
            return {}

    cliente = ClienteQueFallaDosVeces()
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso()
    ad = AdaptadorYouTube(cliente, falso.api(cred, ruta), CHAT, dormir=lambda s: None)
    ad.paso_entrada()
    assert [e["mensaje_id"] for e in cliente.eventos][:1] == ["yt-1"]


# ── cuota: libro, aviso al 80 %, tope y modo lento ────────────────

def test_el_libro_de_cuota_avisa_al_80_y_al_tope_y_sobrevive_al_proceso(tmp_path):
    ruta = tmp_path / "cuota.json"
    libro = PresupuestoCuota(ruta, tope=100, hoy=lambda: "2026-12-20")
    assert libro.registrar(79) == []
    assert libro.registrar(1) == ["aviso"]
    assert libro.registrar(1) == []                        # el aviso no se repite
    assert libro.registrar(19) == ["tope"]
    nuevo = PresupuestoCuota(ruta, tope=100, hoy=lambda: "2026-12-20")   # «reinicio»
    assert nuevo.gastado == 100 and nuevo.agotado() is True
    assert nuevo.registrar(0) == []                        # ni el aviso ni el tope se repiten
    manana = PresupuestoCuota(ruta, tope=100, hoy=lambda: "2026-12-21")  # día nuevo del Pacífico
    assert manana.gastado == 0 and manana.permite(5) is True


def verificar_aviso_de_cuota_al_nucleo(p, tmp_path):
    """Al cruzar el 80 % y el tope, el Núcleo recibe las dos alarmas de la ingesta, una vez cada una."""
    ad, falso = adaptador(p, tmp_path,
                          presupuesto=PresupuestoCuota(tmp_path / "cuota.json", tope=5,
                                                       hoy=lambda: "2026-12-20"))
    ad.paso_entrada()                                      # un list = 5 unidades: cruza el 80 % y el tope
    alarmas = p.salud.alarmas_abiertas()
    assert sorted(a["severidad"] for a in alarmas) == ["aviso", "critica"]
    assert all(a["fuente"] == "ingesta" for a in alarmas)
    ad.paso_entrada()                                      # sin cuota ya no se llama a Google…
    assert len(falso.listados) == 1
    assert len(p.salud.alarmas_abiertas()) == 2            # …ni se repiten las alarmas


def test_la_cuota_avisa_al_nucleo_y_al_agotarse_se_lee_mas_lento(p, tmp_path):
    verificar_aviso_de_cuota_al_nucleo(p, tmp_path)


def test_si_google_dice_quota_exceeded_el_libro_se_agota_aunque_no_hubiera_llegado(p, tmp_path):
    ad, _ = adaptador(p, tmp_path, falso=YouTubeFalso(cuota_agotada=True),
                      presupuesto=PresupuestoCuota(tmp_path / "cuota.json", tope=10_000,
                                                   hoy=lambda: "2026-12-20"))
    assert ad.paso_entrada() == 0
    assert ad.presupuesto.agotado() is True
    assert any(a["severidad"] == "critica" for a in p.salud.alarmas_abiertas())


def test_el_chat_en_vivo_sale_de_la_transmision_activa(tmp_path):
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso()
    assert falso.api(cred, ruta).chat_en_vivo() == CHAT


# ── salida: a lo más una vez ──────────────────────────────────────

def _encolar(p, reloj, texto="¡Ya estamos en vivo!"):
    en_vivo(p, reloj)
    p.paquete.chat.redes = ["youtube"]
    return chat_nucleo.encolar(p, texto=texto, origen="manager", clave="aviso-1")[0]


def verificar_salida_a_lo_mas_una_vez(p, reloj, tmp_path):
    """Si el adaptador cae tras publicar y el Núcleo vuelve a entregar el mensaje, no se republica."""
    mid = _encolar(p, reloj)
    ad, falso = adaptador(p, tmp_path)
    assert ad.paso_salida() is True
    assert len(falso.insertados) == 1
    assert falso.insertados[0]["snippet"]["liveChatId"] == CHAT
    p.db.ejecutar("UPDATE mensajes_chat SET estado = 'pendiente', lease_dueno = NULL, lease_hasta = NULL "
                  "WHERE id = ?", (mid,))
    reloj.avanzar(2000)                                    # la pausa mínima entre mensajes del Núcleo
    assert ad.paso_salida() is True
    assert len(falso.insertados) == 1                      # no se republicó…
    fila = p.db.uno("SELECT estado FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "enviado"                     # …pero sí se avisó


def test_la_salida_es_a_lo_mas_una_vez(p, reloj, tmp_path):
    verificar_salida_a_lo_mas_una_vez(p, reloj, tmp_path)


def test_un_envio_sin_respuesta_no_se_republica(p, reloj, tmp_path):
    """Google acepta el mensaje pero la respuesta se pierde (timeout): no sale un segundo insert."""
    mid = _encolar(p, reloj)
    intentos = []

    def manejar(request):
        if request.url.path.endswith("/liveChatMessages") and request.method == "POST":
            intentos.append(1)
            raise httpx.ConnectTimeout("se perdió la respuesta", request=request)
        return httpx.Response(404, json={})

    cred, ruta = credenciales(tmp_path)
    api = ApiYouTube(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))
    ad = AdaptadorYouTube(ClienteLocal(p), api, CHAT,
                          enviados=RegistroEnviados(tmp_path / "enviados-yt.json"), dormir=lambda s: None)
    assert ad.paso_salida() is True
    reloj.avanzar(2000)
    assert ad.paso_salida() is True
    assert len(intentos) == 1
    fila = p.db.uno("SELECT estado FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "enviado"


def test_sin_cuota_la_salida_se_avisa_fallida_sin_llamar_a_google(p, reloj, tmp_path):
    mid = _encolar(p, reloj)
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=20, hoy=lambda: "2026-12-20")
    libro.registrar(20)                                    # el día ya se acabó antes de mandar
    ad, falso = adaptador(p, tmp_path, presupuesto=libro)
    assert ad.paso_salida() is True
    assert falso.insertados == []
    fila = p.db.uno("SELECT estado, intentos FROM mensajes_chat WHERE id = ?", (mid,))
    assert fila["estado"] == "pendiente" and fila["intentos"] == 1


# ── secretos: refresco sin fugas ──────────────────────────────────

def verificar_refresco_sin_fugas(tmp_path):
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso(token_vencido=True)
    api = falso.api(cred, ruta)
    api.insertar(CHAT, "probando")
    assert len(falso.insertados) == 1                      # reintentó con el token nuevo y salió
    guardado = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    assert guardado["access_token"] == "token-yt-nuevo"
    assert guardado["refresh_token"] == REFRESCO           # Google no lo rota: se conserva el mismo
    assert (os.stat(ruta).st_mode & 0o777) == 0o600
    assert falso.peticiones[-1].headers["Authorization"] == "Bearer token-yt-nuevo"


def test_el_refresco_guarda_el_token_nuevo_y_no_filtra(tmp_path):
    verificar_refresco_sin_fugas(tmp_path)


def test_los_secretos_no_salen_en_errores_ni_en_repr(tmp_path):
    cred, _ = credenciales(tmp_path)
    for valor in (SECRETO, ACCESO, REFRESCO):
        assert valor not in repr(cred)
    texto = secretos.ocultar(f"falló con Bearer {ACCESO} y secreto {SECRETO}", cred)
    assert ACCESO not in texto and SECRETO not in texto
    with pytest.raises(secretos.SinCredenciales):
        secretos.cargar(tmp_path / "secretos" / "no-existe.yaml")


# ── la API del Núcleo: las alarmas de la ingesta ──────────────────

def test_las_alarmas_de_ingesta_por_api_son_solo_de_la_ingesta(nucleo):
    from fastapi.testclient import TestClient

    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens

    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["ingesta", "cerebro", "muse"]}
    cliente = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    h = lambda tok: {"Authorization": f"Bearer {tok}"}
    r = cliente.post("/v1/personajes/pixela/ingesta/alarmas",
                     json={"severidad": "aviso", "mensaje": "cuota al 80 %", "clave": "youtube-cuota-aviso-x"},
                     headers=h(t["ingesta"]))
    assert r.status_code == 200 and r.json()["alarma_id"]
    # Ni Muse ni el Cerebro pueden levantar alarmas con la identidad de la ingesta.
    for tok in (t["muse"], t["cerebro"]):
        r = cliente.post("/v1/personajes/pixela/ingesta/alarmas",
                         json={"severidad": "aviso", "mensaje": "x", "clave": "k"}, headers=h(tok))
        assert r.status_code == 403
    abiertas = nucleo.personaje("pixela").salud.alarmas_abiertas()
    assert len(abiertas) == 1 and abiertas[0]["fuente"] == "ingesta"
    r = cliente.post("/v1/personajes/pixela/ingesta/alarmas/resolver",
                     json={"clave": "youtube-cuota-aviso-x"}, headers=h(t["ingesta"]))
    assert r.status_code == 200
    assert nucleo.personaje("pixela").salud.alarmas_abiertas() == []
