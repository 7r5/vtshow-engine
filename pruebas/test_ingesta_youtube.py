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
from vtshow.ingesta.base import EnvioInseguro, RegistroEnviados
from vtshow.ingesta.cliente import ClienteLocal, ErrorRed
from vtshow.ingesta.youtube import (AdaptadorYouTube, ApiYouTube, ErrorCuota, PresupuestoCuota,
                                    RegistroPropios, evento_desde_mensaje)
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
            nombre: str = "Ana", canal: str = "UC-ana", detalles: dict | None = None) -> dict:
    snippet = {"type": tipo, "liveChatId": CHAT, "authorChannelId": canal,
               "publishedAt": "2026-12-20T14:00:00.000Z", "displayMessage": texto,
               "textMessageDetails": {"messageText": texto}}
    if detalles:
        snippet.update(detalles)
    return {"id": yt_id, "snippet": snippet,
            "authorDetails": {"channelId": canal, "displayName": nombre, "isChatOwner": False,
                              "isChatSponsor": False, "isChatModerator": False, "isVerified": False}}


SUPER_CHAT = {"superChatDetails": {"amountMicros": "5000000", "currency": "MXN",
                                   "amountDisplayString": "$50.00",
                                   "userComment": "¡toma, para el stream!", "tier": 3}}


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
                                      mensaje("sc-1", "", tipo="superChatEvent", detalles=SUPER_CHAT)]})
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
    # `usuario` es el channelId (único), no el nombre visible: el nombre va en `nombre`.
    assert ev["usuario_id"] == "UC-ana" and ev["usuario"] == "UC-ana" and ev["nombre"] == "Ana"
    assert ev["texto"] == "¡hola a todos!"
    assert ev["ocurrio_en"] == 1797775200000


_CORRIDAS_MANAGER = [0]


def verificar_el_manager_se_reconoce_por_id_de_canal(p):
    """El manager se reconoce por su channelId; un impostor con su nombre visible, no.

    Canales únicos por corrida: la verificación se corre dos veces sobre el
    mismo Núcleo en la prueba de mutación y los ids no deben reciclarse.
    """
    from vtshow.ingesta.cliente import ClienteLocal
    _CORRIDAS_MANAGER[0] += 1
    n = _CORRIDAS_MANAGER[0]
    jefe, impostor = f"UC-jefe-{n}", f"UC-impostor-{n}"
    p.paquete.manager.usuarios["youtube"] = jefe
    cliente = ClienteLocal(p)
    cliente.evento(evento_desde_mensaje(mensaje(f"yt-jefe-{n}", "hola", nombre="Nombre Cualquiera",
                                                canal=jefe)))
    cliente.evento(evento_desde_mensaje(mensaje(f"yt-impostor-{n}", "hola",
                                                nombre="Nombre Cualquiera", canal=impostor)))
    filas = p.db.todos("SELECT i.id_plataforma AS canal, pe.rol AS rol FROM identidades i "
                       "JOIN personas pe ON pe.id = i.persona_id WHERE i.red = 'youtube'")
    por_canal = {f["canal"]: f["rol"] for f in filas}
    assert por_canal[jefe] == "manager"
    assert por_canal[impostor] != "manager"


def test_el_manager_se_reconoce_por_id_de_canal_no_por_nombre(p):
    verificar_el_manager_se_reconoce_por_id_de_canal(p)


def test_un_super_chat_no_es_chat_es_donacion():
    """Los Super Chat son eventos de dinero (#98), no chat: se convierten en `donacion`."""
    ev = evento_desde_mensaje(mensaje("sc-1", "", tipo="superChatEvent", detalles=SUPER_CHAT))
    assert ev["tipo"] == "donacion" and ev["mensaje_id"] == "sc-1"
    assert evento_desde_mensaje(mensaje("mb-1", "", tipo="newSponsorEvent"))["tipo"] == "sub"


# ── entrada: paginación, intervalo y duplicados ───────────────────

def verificar_entrada_sin_duplicados(p, tmp_path):
    """Dos páginas con solape (yt-2 viene en las dos): al Núcleo llega una sola vez cada uno."""
    ad, falso = adaptador(p, tmp_path)
    ad.paso_entrada()
    ad.paso_entrada()
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    # El Super Chat de la primera página también llega, como donación con su comentario (#98).
    assert textos == ["hola", "¿qué cantas?", "¡toma, para el stream!", "¡suerte!"]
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


# ── lo propio no se oye ───────────────────────────────────────────

def _api_con_paginas(cred, ruta, paginas):
    """Una ApiYouTube cuyo `list` devuelve las páginas dadas (y cuyo insert sale bien)."""
    def manejar(request):
        if request.url.path.endswith("/liveChatMessages"):
            if request.method == "GET":
                token = request.url.params.get("pageToken")
                return httpx.Response(200, json=paginas[token or ""])
            return httpx.Response(200, json={"id": "saliente-1"})
        return httpx.Response(404, json={})
    return ApiYouTube(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))


def verificar_los_mensajes_propios_se_descartan(p, tmp_path):
    """Lo que el adaptador insertó vuelve por `list` como del canal dueño: no se entrega.

    El descarte es por `mensaje_id`, con el registro EN DISCO: aquí el
    adaptador que lee es OTRO (un «reinicio») sobre el mismo archivo, y el
    id propio sigue descartándose. Un mensaje del dueño con otro id sí
    pasa, aunque repita el texto de uno enviado: no es el eco.
    """
    from vtshow.ingesta.youtube import RegistroPropios
    cred, ruta = credenciales(tmp_path)                    # canal_id = "UC-mentira"
    ruta_propios = tmp_path / "propios-yt.json"
    RegistroPropios(ruta_propios).registrar("yt-propio")   # el id que regresó `insertar`
    paginas = {"": {"nextPageToken": "p2", "pollingIntervalMillis": 1000,
                    "items": [mensaje("yt-propio", "¡Ya estamos en vivo!", canal="UC-mentira",
                                      nombre="Pixela"),
                              mensaje("yt-manual", "¡Ya estamos en vivo!", canal="UC-mentira",
                                      nombre="Pixela"),
                              mensaje("yt-ana", "hola", canal="UC-ana")]},
               "p2": {"pollingIntervalMillis": 1000, "items": []}}
    ad = AdaptadorYouTube(ClienteLocal(p), _api_con_paginas(cred, ruta, paginas), CHAT,
                          propios=RegistroPropios(ruta_propios),    # «reinicio»: se relee de disco
                          dormir=lambda s: None)
    assert ad.paso_entrada() == 2
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    assert textos.count("¡Ya estamos en vivo!") == 1       # solo el manual (otro id)…
    assert "hola" in textos                                # …y el de Ana; el eco propio, no


def test_la_salida_guarda_en_disco_el_id_que_regresa_insertar(p, reloj, tmp_path):
    """Al publicar, el `id` de la respuesta de `insert` queda en el registro en disco de propios."""
    from vtshow.ingesta.youtube import RegistroPropios
    _encolar(p, reloj)
    ruta_propios = tmp_path / "propios-yt.json"
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso()                                 # su insert regresa {"id": "saliente-1"}
    ad = AdaptadorYouTube(ClienteLocal(p), falso.api(cred, ruta), CHAT,
                          enviados=RegistroEnviados(tmp_path / "enviados-yt.json"),
                          propios=RegistroPropios(ruta_propios), dormir=lambda s: None)
    assert ad.paso_salida() is True
    assert "saliente-1" in RegistroPropios(ruta_propios)   # releído de disco: sobrevive al proceso


def test_los_mensajes_propios_no_se_contestan_a_si_mismos(p, tmp_path):
    verificar_los_mensajes_propios_se_descartan(p, tmp_path)


_CORRIDAS_REINICIO = [0]


def verificar_el_propio_no_vuelve_tras_reinicio(p, tmp_path):
    """Leer el eco, reiniciar y volver a leer: el mensaje propio no reaparece como chat.

    El primer `list` ve el eco y lo descarta; tras el reinicio, `list` sin
    `pageToken` trae otra vez el historial completo. Si `descartar` borrara
    el id al primer eco, el segundo adaptador (vistos nuevos, en memoria)
    entregaría el mensaje propio como chat nuevo.
    """
    _CORRIDAS_REINICIO[0] += 1
    n = _CORRIDAS_REINICIO[0]
    yt_id, texto = f"yt-propio-reinicio-{n}", f"texto propio del reinicio {n}"
    cred, ruta = credenciales(tmp_path)
    ruta_propios = tmp_path / f"propios-reinicio-{n}.json"
    RegistroPropios(ruta_propios).registrar(yt_id)         # el id que regresó `insertar`
    paginas = {"": {"nextPageToken": "p2", "pollingIntervalMillis": 1000,
                    "items": [mensaje(yt_id, texto, canal="UC-mentira", nombre="Pixela")]},
               "p2": {"pollingIntervalMillis": 1000, "items": []}}
    ad = AdaptadorYouTube(ClienteLocal(p), _api_con_paginas(cred, ruta, paginas), CHAT,
                          propios=RegistroPropios(ruta_propios), dormir=lambda s: None)
    assert ad.paso_entrada() == 0                          # el primer eco se descarta…
    ad_reinicio = AdaptadorYouTube(ClienteLocal(p), _api_con_paginas(cred, ruta, paginas), CHAT,
                                   propios=RegistroPropios(ruta_propios),   # se relee de disco
                                   dormir=lambda s: None)  # vistos nuevos: viven solo en memoria
    assert ad_reinicio.paso_entrada() == 0                 # …y tras el reinicio sigue descartándose
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones")]
    assert texto not in textos


def test_el_mensaje_propio_no_vuelve_tras_un_reinicio(p, tmp_path):
    verificar_el_propio_no_vuelve_tras_reinicio(p, tmp_path)


_CORRIDAS_EN_VUELO = [0]


def verificar_el_eco_en_vuelo_se_descarta_por_texto(p, reloj, tmp_path):
    """El eco que llega por `list` ANTES de que `insertar` responda se descarta por texto pendiente.

    En esa ventana aún no hay id que anotar en el registro de propios: lo
    único que consta es el texto que la salida guardó en memoria antes de
    llamar, y el autor del eco es el canal dueño (`cred.canal_id`).
    """
    _CORRIDAS_EN_VUELO[0] += 1
    n = _CORRIDAS_EN_VUELO[0]
    yt_id, texto = f"yt-eco-en-vuelo-{n}", f"texto en vuelo {n}"

    class ApiEnVuelo:
        """Su `insertar` primero deja que la entrada lea el eco y solo después responde."""

        def __init__(self, cred_):
            self.cred = cred_
            self.cobrar = None
            self.ad = None
            self.insertados = 0
            self._eco_leido = False

        def listar(self, live_chat_id, page_token=None):
            if self._eco_leido:
                return {"pollingIntervalMillis": 1000, "items": []}
            self._eco_leido = True
            return {"pollingIntervalMillis": 1000,
                    "items": [mensaje(yt_id, texto, canal="UC-mentira", nombre="Pixela")]}

        def insertar(self, live_chat_id, texto_):
            self.insertados += 1
            self.ad.paso_entrada()                         # el eco llega antes que la respuesta
            return {"id": yt_id}

        def chat_en_vivo(self):
            return CHAT

    en_vivo(p, reloj)
    p.paquete.chat.redes = ["youtube"]
    chat_nucleo.encolar(p, texto=texto, origen="manager", clave=f"en-vuelo-{n}")
    cred, ruta = credenciales(tmp_path)
    api = ApiEnVuelo(cred)
    ad = AdaptadorYouTube(ClienteLocal(p), api, CHAT,
                          enviados=RegistroEnviados(tmp_path / f"enviados-vuelo-{n}.json"),
                          propios=RegistroPropios(tmp_path / f"propios-vuelo-{n}.json"),
                          dormir=lambda s: None)
    api.ad = ad
    assert ad.paso_salida() is True
    assert api.insertados == 1
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones")]
    assert texto not in textos                             # el eco en vuelo no se entregó como chat


def test_el_eco_que_llega_antes_de_la_respuesta_del_insert_se_descarta(p, reloj, tmp_path):
    verificar_el_eco_en_vuelo_se_descarta_por_texto(p, reloj, tmp_path)


def test_el_eco_de_un_envio_inseguro_se_descarta_por_texto_pendiente(p, reloj, tmp_path):
    """Si la respuesta del `insert` se pierde (`EnvioInseguro`), el eco se descarta por texto.

    No hay id que anotar (la respuesta nunca volvió), pero el mensaje sí
    pudo salir: su texto quedó pendiente en vuelo y el eco del canal dueño
    se descarta por ahí. La anotación se consume con ese eco: un mensaje
    manual del dueño con el mismo texto, después, sí pasa.
    """
    texto = "mensaje cuya respuesta se perdió"
    paginas = [{"pollingIntervalMillis": 1000,
                "items": [mensaje("yt-eco-perdido", texto, canal="UC-mentira", nombre="Pixela")]},
               {"pollingIntervalMillis": 1000,
                "items": [mensaje("yt-manual-tras-eco", texto, canal="UC-mentira", nombre="Pixela")]},
               {"pollingIntervalMillis": 1000, "items": []}]

    class ApiInsegura:
        def __init__(self, cred_):
            self.cred = cred_
            self.cobrar = None

        def listar(self, live_chat_id, page_token=None):
            return paginas.pop(0) if paginas else {"pollingIntervalMillis": 1000, "items": []}

        def insertar(self, live_chat_id, texto_):
            raise EnvioInseguro("se perdió la respuesta de mentira")

        def chat_en_vivo(self):
            return CHAT

    en_vivo(p, reloj)
    p.paquete.chat.redes = ["youtube"]
    chat_nucleo.encolar(p, texto=texto, origen="manager", clave="envio-inseguro-yt")
    cred, ruta = credenciales(tmp_path)
    ad = AdaptadorYouTube(ClienteLocal(p), ApiInsegura(cred), CHAT,
                          enviados=RegistroEnviados(tmp_path / "enviados-inseguro.json"),
                          propios=RegistroPropios(tmp_path / "propios-inseguro.json"),
                          dormir=lambda s: None)
    assert ad.paso_salida() is True                        # salió (o pudo salir); la respuesta se perdió
    assert ad.paso_entrada() == 0                          # el eco se descarta por texto pendiente…
    assert ad.paso_entrada() == 1                          # …y el manual del dueño, mismo texto, sí pasa
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones")]
    assert textos.count(texto) == 1                        # solo el manual; el eco, no


# ── el chat que termina: borrar el id y rebuscar ──────────────────

def test_al_terminar_el_chat_se_borra_el_id_y_se_rebusca_despacio(p, tmp_path):
    cred, ruta = credenciales(tmp_path)
    reloj_m = [1000.0]
    busquedas = []

    def manejar(request):
        if request.url.path.endswith("/liveChatMessages") and request.method == "GET":
            return httpx.Response(403, json={"error": {"errors": [
                {"reason": "liveChatEnded", "message": "se acabó"}]}})
        return httpx.Response(404, json={})

    api = ApiYouTube(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))

    def buscar():
        busquedas.append(1)
        return "chat-del-siguiente-stream"

    ad = AdaptadorYouTube(ClienteLocal(p), api, CHAT, dormir=lambda s: None,
                          buscar_chat=buscar, reloj_mono=lambda: reloj_m[0])
    assert ad.paso_entrada() == 0                          # Google dijo liveChatEnded…
    assert ad.live_chat_id is None                         # …el id muerto se borró
    assert ad.paso_entrada() == 0 and busquedas == []      # antes de la cadencia no se rebusca
    reloj_m[0] += 301.0                                    # cadencia lenta cumplida (5 min)
    assert ad.paso_entrada() == 0 and len(busquedas) == 1
    assert ad.live_chat_id == "chat-del-siguiente-stream"  # el siguiente stream se toma solo


def test_sin_transmision_al_arrancar_no_se_sale_se_rebusca(p, tmp_path):
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso()
    ad = AdaptadorYouTube(ClienteLocal(p), falso.api(cred, ruta), None, dormir=lambda s: None,
                          espera_sin_chat_s=0)             # la espera sin chat no frena esta prueba
    assert ad.paso_salida() is False                       # sin chat no se toma nada de la bandeja
    assert ad.paso_entrada() == 0
    assert ad.live_chat_id == CHAT                         # apareció la transmisión: se engancha solo


# ── sin chat: la salida duerme, no gira ───────────────────────────

def verificar_sin_chat_el_bucle_de_salida_duerme(p, tmp_path):
    """Sin chat, `bucle_salida` duerme entre vueltas en vez de girar sin dormir.

    Se cuentan las vueltas en un rato fijo: con la espera dormida caben
    poquísimas (antes, sin dormir, eran miles por segundo y ~0.8 s de CPU
    por segundo). Y nunca se llama a `chat_tomar`: sin chat no se toma nada.
    """
    import threading
    import time as tiempo
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso()
    tomadas = []
    cliente = ClienteLocal(p)
    tomar_real = cliente.chat_tomar
    cliente.chat_tomar = lambda *a, **k: (tomadas.append(1), tomar_real(*a, **k))[1]
    ad = AdaptadorYouTube(cliente, falso.api(cred, ruta), None, dormir=lambda s: None,
                          espera_sin_chat_s=0.2)
    vueltas = []
    hilo = threading.Thread(target=lambda: vueltas.append(ad.bucle_salida()), daemon=True)
    hilo.start()
    tiempo.sleep(0.55)
    ad.parar.set()
    hilo.join(timeout=5)
    assert not hilo.is_alive()                             # al pedirle parar, el bucle termina
    assert 1 <= vueltas[0] <= 6, f"el bucle dio {vueltas[0]} vueltas en 0.55 s: gira sin dormir"
    assert tomadas == []                                   # sin chat nunca se llamó a chat_tomar


def test_sin_chat_el_bucle_de_salida_no_gira_cuenta_las_vueltas(p, tmp_path):
    verificar_sin_chat_el_bucle_de_salida_duerme(p, tmp_path)


# ── offlineAt en la respuesta 200 ─────────────────────────────────

def verificar_offline_at_termina_el_chat(p, tmp_path):
    """`offlineAt` viene en la respuesta 200 de `list`: la página no se entrega y el chat se da por terminado."""
    cred, ruta = credenciales(tmp_path)
    paginas = {"": {"offlineAt": "2026-12-20T15:00:00Z", "pollingIntervalMillis": 1000,
                    "items": [mensaje("yt-tarde", "esto ya fue")]}}
    ad = AdaptadorYouTube(ClienteLocal(p), _api_con_paginas(cred, ruta, paginas), CHAT,
                          dormir=lambda s: None)
    assert ad.paso_entrada() == 0
    assert ad.live_chat_id is None                         # el id muerto se borró, como con liveChatEnded
    assert p.db.todos("SELECT texto FROM interacciones") == []


def test_offline_at_en_la_pagina_termina_el_chat_y_no_entrega(p, tmp_path):
    verificar_offline_at_termina_el_chat(p, tmp_path)


# ── ignorar en YouTube: por channelId y por nombre (solo ignorar) ──

def test_ignorar_usuarios_filtra_en_youtube_por_nombre_y_por_id(p):
    """En YouTube `usuario` es el channelId: la lista por nombre filtra por `nombre`, y por id también.

    `nightbot` está en `limites.yaml` de pixela. Ignorar por nombre no da
    privilegios: es solo descarte. Y un canal cuyo channelId esté en la
    lista se ignora aunque se llame de otra manera.
    """
    from vtshow.nucleo.eventos import Evento, procesar
    r = procesar(p, Evento("youtube", "chat", "yt-nb-1", "UC-canal-nightbot", "UC-canal-nightbot",
                           nombre="Nightbot", texto="soy un bot"))
    assert r == {"resultado": "ignorado"}
    p.paquete.limites.ignorar_usuarios = ["UC-canal-spam"]
    r = procesar(p, Evento("youtube", "chat", "yt-spam-1", "UC-canal-spam", "UC-canal-spam",
                           nombre="Nombre Inocente", texto="spam"))
    assert r == {"resultado": "ignorado"}
    r = procesar(p, Evento("youtube", "chat", "yt-ana-1", "UC-ana", "UC-ana",
                           nombre="Ana", texto="hola"))
    assert r["resultado"] == "registrado"                  # Ana no se ignora por ninguna vía
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    assert textos == ["hola"]


# ── cuota: espaciar desde el 80 %, cobrar fallos y resolver ──────

def verificar_el_espaciado_desde_el_80(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    mediodia = datetime(2026, 12, 20, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=1000, hoy=lambda: "2026-12-20",
                             ahora=lambda: mediodia)
    assert libro.intervalo_lectura_ms(2000) == 2000        # antes del 80 % manda la API
    libro.registrar(800)                                   # 80 %: quedan (1000-800-100)/5 = 20 lecturas
    # 12 h hasta el reinicio ÷ 20 lecturas = 2160 s por lectura.
    assert libro.intervalo_lectura_ms(2000) == 2160_000
    assert libro.sin_lecturas() is False                   # aún quedan lecturas: no se deja de leer
    libro.registrar(100)                                   # 90 %: la reserva ya no deja lecturas
    assert libro.sin_lecturas() is True


def test_desde_el_80_las_lecturas_se_espacian_hasta_el_reinicio(tmp_path):
    verificar_el_espaciado_desde_el_80(tmp_path)


def test_al_80_el_adaptador_sigue_leyendo_aunque_espaciado(p, tmp_path):
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=100, hoy=lambda: "2026-12-20")
    libro.registrar(85)
    ad, falso = adaptador(p, tmp_path, presupuesto=libro)
    assert ad.paso_entrada() == 3                          # leyó (yt-1, yt-2 y el Super Chat como donación, #98)
    assert len(falso.listados) == 1
    assert ad.intervalo_ms >= 1000                         # y el siguiente sondeo quedó espaciado


def test_la_cuota_se_cobra_tambien_en_los_fallos(p, tmp_path):
    cred, ruta = credenciales(tmp_path)

    def manejar(request):
        return httpx.Response(500, json={})

    api = ApiYouTube(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=10_000, hoy=lambda: "2026-12-20")
    ad = AdaptadorYouTube(ClienteLocal(p), api, CHAT, presupuesto=libro, dormir=lambda s: None)
    with pytest.raises(secretos.ErrorTwitch):
        ad.paso_entrada()
    assert libro.gastado == 5                              # el list falló, pero Google lo cobró


def test_la_cuota_del_insert_se_cobra_aunque_la_respuesta_se_pierda(p, reloj, tmp_path):
    mid = _encolar(p, reloj)

    def manejar(request):
        if request.url.path.endswith("/liveChatMessages") and request.method == "POST":
            raise httpx.ConnectTimeout("se perdió la respuesta", request=request)
        return httpx.Response(404, json={})

    cred, ruta = credenciales(tmp_path)
    api = ApiYouTube(cred, ruta, cliente=httpx.Client(transport=httpx.MockTransport(manejar)))
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=10_000, hoy=lambda: "2026-12-20")
    ad = AdaptadorYouTube(ClienteLocal(p), api, CHAT, presupuesto=libro,
                          enviados=RegistroEnviados(tmp_path / "enviados-yt.json"),
                          dormir=lambda s: None)
    assert ad.paso_salida() is True
    assert libro.gastado == 20                             # el insert pudo salir: la cuota se gastó


def verificar_la_alarma_se_resuelve_al_rodar_el_dia(p, tmp_path):
    dia = ["2026-12-20"]
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=10, hoy=lambda: dia[0])
    ad, _ = adaptador(p, tmp_path, presupuesto=libro)
    ad.paso_entrada()                                      # 5 unidades
    ad.paso_entrada()                                      # 10: aviso + tope abiertos
    assert len(p.salud.alarmas_abiertas()) == 2
    dia[0] = "2026-12-21"                                  # medianoche del Pacífico
    ad.paso_entrada()                                      # el día nuevo resuelve las del viejo
    assert p.salud.alarmas_abiertas() == []


def test_al_rodar_el_dia_la_alarma_de_cuota_se_resuelve(p, tmp_path):
    verificar_la_alarma_se_resuelve_al_rodar_el_dia(p, tmp_path)


def test_buscar_la_transmision_tambien_cuesta_cuota(p, tmp_path):
    cred, ruta = credenciales(tmp_path)
    falso = YouTubeFalso()
    libro = PresupuestoCuota(tmp_path / "cuota.json", tope=10_000, hoy=lambda: "2026-12-20")
    ad = AdaptadorYouTube(ClienteLocal(p), falso.api(cred, ruta), None, presupuesto=libro,
                          dormir=lambda s: None)
    ad.paso_entrada()                                      # rebusca: liveBroadcasts.list = 1 unidad
    assert libro.gastado == 1


# ── secretos: escritura atómica 0600 ──────────────────────────────

def test_guardar_los_secretos_es_atomico_y_0600(tmp_path):
    cred, ruta = credenciales(tmp_path)
    secretos.guardar(ruta, cred)
    secretos.guardar(ruta, cred)                           # el temporal se reutiliza sin romperse
    assert (os.stat(ruta).st_mode & 0o777) == 0o600
    assert not (ruta.parent / (ruta.name + ".tmp")).exists()
    assert secretos.cargar(ruta).canal_id == "UC-mentira"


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
