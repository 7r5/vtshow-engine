"""El Conductor dentro del pod: su comando, su reproductor, su token como secreto montado, la supervisión
que lo repone si cae, y la prueba de punta a punta contra un Núcleo de mentira (fila y voz por HTTP,
escenas y avatar de mentira): una receta con voz y una canción completa."""
import hashlib
import io
import json
import wave
from pathlib import Path

import httpx
import pytest

from vtshow.conductor import Conductor, ReproductorPod, armar, leer_token
from vtshow.conductor.servicio import SinToken
from vtshow.pod import arranque
from vtshow.pod.arranque import ErrorArranque
from vtshow.pod.config import Config, ConfigPodInvalida, es_api_privada
from vtshow.reloj import RelojFalso
from vtshow.voz.servicio import Dicho
from vtshow.voz.audio import Audio


def wav_silencio(duracion_ms: int, frecuencia: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(frecuencia)
        w.writeframes(b"\x00\x00" * (frecuencia * duracion_ms // 1000))
    return buf.getvalue()


# ── el token: archivo o entorno, nunca un argumento ─────────────────

def test_el_token_se_lee_del_archivo_y_el_archivo_manda(tmp_path):
    archivo = tmp_path / "token_conductor"
    archivo.write_text("  token-del-archivo\n")
    assert leer_token({}, str(archivo)) == "token-del-archivo"
    assert leer_token({"VTSHOW_TOKEN_CONDUCTOR": "token-del-entorno"}, str(archivo)) == "token-del-archivo"
    assert leer_token({"VTSHOW_TOKEN_CONDUCTOR": "token-del-entorno"}, None) == "token-del-entorno"


def test_sin_token_se_dice_donde_ponerlo(tmp_path):
    with pytest.raises(SinToken):
        leer_token({}, None)
    with pytest.raises(SinToken):
        leer_token({}, str(tmp_path / "no-existe"))
    vacio = tmp_path / "vacio"
    vacio.write_text("  \n")
    with pytest.raises(SinToken):
        leer_token({}, str(vacio))


# ── el reproductor del pod ──────────────────────────────────────────

class AvatarDeMentira:
    def __init__(self):
        self.ordenes = []
        self.estados = {}

    def hablar(self, clave, ref, sha256):
        self.ordenes.append(("hablar", clave, ref, sha256))
        self.estados[clave] = "sonando"

    def voz_estado(self, clave):
        return self.estados.get(clave, "desconocido")

    def callar(self):
        self.ordenes.append(("callar",))


def test_el_reproductor_deja_el_wav_donde_la_pagina_lo_sirve_y_manda_hablar(tmp_path):
    avatar = AvatarDeMentira()
    r = ReproductorPod(tmp_path / "audio", avatar)
    dicho = Dicho(Audio.desde_wav(wav_silencio(500)), "mentira", True, False, None, "k")
    r.iniciar("t1p1", dicho)
    (tipo, clave, ref, sha) = avatar.ordenes[0]
    assert tipo == "hablar" and clave == "t1p1" and ref.startswith("voz/") and ref.endswith(".wav")
    archivo = tmp_path / "audio" / ref
    assert archivo.is_file() and hashlib.sha256(archivo.read_bytes()).hexdigest() == sha, \
        "la página baja /audio/<ref> y verifica el SHA-256: lo escrito tiene que ser eso"
    assert r.estado("t1p1") == "sonando" and r.estado("otra") == "desconocido"
    r.detener()
    assert avatar.ordenes[-1] == ("callar",)


def test_el_reproductor_borra_el_wav_cuando_la_linea_termina(tmp_path):
    avatar = AvatarDeMentira()
    r = ReproductorPod(tmp_path / "audio", avatar)
    dicho = Dicho(Audio.desde_wav(wav_silencio(500)), "mentira", True, False, None, "k")
    r.iniciar("t1p1", dicho)
    ref = avatar.ordenes[0][2]
    archivo = tmp_path / "audio" / ref
    assert archivo.is_file() and r.estado("t1p1") == "sonando" and archivo.is_file(), \
        "mientras suena, el WAV sigue donde la página lo sirve"
    avatar.estados["t1p1"] = "terminado"
    assert r.estado("t1p1") == "terminado"
    assert not archivo.exists() and "t1p1" not in r.refs, \
        "terminada la línea, su WAV y su referencia se sueltan: ni la carpeta ni el dict crecen con el stream"


def test_el_reproductor_limpia_los_tmp_que_dejo_un_corte(tmp_path):
    carpeta = tmp_path / "audio" / "voz"
    carpeta.mkdir(parents=True)
    resto = carpeta / "0123456789abcdef.tmp"
    resto.write_bytes(b"a medias")
    r = ReproductorPod(tmp_path / "audio", AvatarDeMentira())
    r.iniciar("t1p1", Dicho(Audio.desde_wav(wav_silencio(100)), "mentira", True, False, None, "k"))
    assert not resto.exists(), "un corte a media escritura no deja «*.tmp» sueltos en el bind del host"


# ── la configuración del pod con Conductor ──────────────────────────

def cfg_conductor(tmp_path, **kw):
    kw.setdefault("conductor", True)
    kw.setdefault("conductor_personaje", "pixela")
    kw.setdefault("api_url", "http://nucleo:8770")
    kw.setdefault("conductor_token_archivo", str(tmp_path / "token"))
    return Config(ejecucion=str(tmp_path / "run"), **kw)


def test_la_api_del_nucleo_solo_puede_ser_privada():
    assert es_api_privada("http://nucleo:8770") and es_api_privada("http://127.0.0.1:8770")
    assert es_api_privada("https://10.0.0.5:8770") and es_api_privada("http://192.168.1.20:8770")
    assert not es_api_privada("https://api.ejemplo.com:8770"), "un nombre público no es la red privada"
    assert not es_api_privada("http://8.8.8.8:8770")
    assert not es_api_privada("http://token-secreto@10.0.0.5:8770"), "credenciales en la URL, nunca"
    assert not es_api_privada("rtmp://nucleo:1935")


def test_la_api_en_la_red_cgnat_de_tailscale_es_privada():
    # El despliegue real alcanza el NAS por su dirección de Tailscale (100.64.0.0/10):
    # `ipaddress` no la marca privada ni global, y sin aceptarla el Conductor no arranca (#167).
    assert es_api_privada("http://100.84.97.64:8770")
    assert es_api_privada("http://100.64.0.1:8770") and es_api_privada("http://100.127.255.254:8770")
    assert not es_api_privada("http://100.128.0.1:8770"), "fuera del /10 ya no es la red CGNAT"
    assert not es_api_privada("http://100.63.255.255:8770")
    assert not es_api_privada("http://token-secreto@100.84.97.64:8770"), "ni en la tailnet van credenciales en la URL"


def test_con_el_conductor_encendido_falta_algo_y_se_dice():
    with pytest.raises(ConfigPodInvalida):
        Config(conductor=True)                                            # sin personaje, sin token, sin API
    with pytest.raises(ConfigPodInvalida):
        Config(conductor=True, conductor_personaje="pixela", conductor_token_archivo="/run/secrets/t",
               api_url="https://api.ejemplo.com")
    c = Config(conductor=True, conductor_personaje="pixela", conductor_token_archivo="/run/secrets/t",
               api_url="http://nucleo:8770")
    assert c.conductor and c.conductor_max_reinicios == 3


def test_la_config_del_conductor_sale_del_entorno(tmp_path):
    c = Config.desde_entorno({"VTSHOW_POD_CONDUCTOR": "1", "VTSHOW_PERSONAJE": "pixela",
                              "VTSHOW_API_URL": "http://10.0.0.5:8770",
                              "VTSHOW_POD_CONDUCTOR_TOKEN_ARCHIVO": str(tmp_path / "t")})
    assert c.conductor and c.conductor_personaje == "pixela" and c.api_url == "http://10.0.0.5:8770"
    assert Config.desde_entorno({}).conductor is False


def verificar_el_conductor_del_pod_no_lleva_el_token_en_su_comando(tmp_path):
    secreto = "token-que-no-debe-salir-en-ningun-lado"
    archivo = tmp_path / "token"
    archivo.write_text(secreto)
    c = cfg_conductor(tmp_path, conductor_token_archivo=str(archivo))
    argv = arranque.argv_conductor(c)
    assert secreto not in " ".join(argv), "el token en el comando se ve en `ps` y en los registros"
    assert argv[argv.index("--token-archivo") + 1] == str(archivo), "lo que va es la ruta del secreto montado"
    assert arranque.revisar_token_conductor(c) is None


def test_el_conductor_del_pod_no_lleva_el_token_en_su_comando(tmp_path):
    verificar_el_conductor_del_pod_no_lleva_el_token_en_su_comando(tmp_path)


def test_el_pod_sin_el_secreto_montado_no_arranca_al_conductor(tmp_path):
    c = cfg_conductor(tmp_path)                       # el archivo no existe
    with pytest.raises(ErrorArranque, match="no se pudo leer su token"):
        arranque.revisar_token_conductor(c)
    (tmp_path / "token").write_text("   ")
    with pytest.raises(ErrorArranque, match="vacío"):
        arranque.revisar_token_conductor(c)


def test_construir_servicios_suma_al_conductor_al_final_y_reiniciable(tmp_path):
    (tmp_path / "token").write_text("token-de-mentira")
    c = cfg_conductor(tmp_path)
    servicios = arranque.construir_servicios(c, arranque.EstadoPod())
    assert [s.nombre for s in servicios] == ["xvfb", "pulseaudio", "escena", "chromium", "ffmpeg", "conductor"]
    conductor = servicios[-1]
    assert conductor.reiniciable and conductor.max_reinicios == 3
    assert "token-de-mentira" not in " ".join(conductor.argv)
    assert not any("token-de-mentira" in v for v in conductor.entorno.values())
    sin = arranque.construir_servicios(Config(ejecucion=str(tmp_path / "run")), arranque.EstadoPod())
    assert [s.nombre for s in sin] == ["xvfb", "pulseaudio", "escena", "chromium", "ffmpeg"], "sin encenderlo, el pod es el de siempre"


# ── punta a punta con un Núcleo de mentira ───────────────────────────

DURACION_VOZ_MS = 1000

PLAN = {"duracion_ms": 3000, "titulo": "Prueba",
        "letra": [{"n": 1, "inicio_ms": 0, "fin_ms": 1400, "texto": "línea 1"},
                  {"n": 2, "inicio_ms": 1500, "fin_ms": 2900, "texto": "línea 2"}],
        "expresiones": [{"desde_ms": 0, "expresion": "feliz"}], "expresion_final": "feliz"}

TAREA = {"id": 1, "texto": None, "payload": {}, "pasos": [
    {"n": 1, "tipo": "decir", "texto": "Ahí va la canción", "parametros": {}, "estado": "pendiente",
     "max_intentos": 3, "obligatorio": True},
    {"n": 2, "tipo": "escena", "parametros": {"nombre": "CANTO"}, "estado": "pendiente",
     "max_intentos": 3, "obligatorio": True},
    {"n": 3, "tipo": "cantar", "parametros": {"plan": PLAN}, "estado": "pendiente",
     "max_intentos": 3, "obligatorio": True},
    {"n": 4, "tipo": "escena", "parametros": {"nombre": "EN VIVO"}, "estado": "pendiente",
     "max_intentos": 3, "obligatorio": True},
]}


class NucleoDeMentira:
    """La API del Núcleo en un transporte de httpx: la fila con UNA tarea y el servicio de voz."""

    def __init__(self):
        self.tomada = False
        self.terminadas = []
        self.verificaciones = {}
        self.alarmas = []
        self.wav = wav_silencio(DURACION_VOZ_MS)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        if ruta.endswith("/voz/audio"):
            return httpx.Response(200, content=self.wav, headers={
                "x-vtshow-sha256": hashlib.sha256(self.wav).hexdigest(),
                "x-vtshow-duracion-ms": str(DURACION_VOZ_MS), "x-vtshow-voz": "mentira", "x-vtshow-clave": "k1"})
        if ruta.endswith("/fila/tomar"):
            if self.tomada:
                return httpx.Response(204)
            self.tomada = True
            return httpx.Response(200, json=TAREA)
        if ruta.endswith("/sonando"):
            return httpx.Response(204)
        if ruta.endswith("/latido"):
            return httpx.Response(200, json={"continuar": True, "estado": "sonando"})
        if "/pasos/" in ruta and ruta.endswith("/empezar"):
            n = int(ruta.split("/pasos/")[1].split("/")[0])
            paso = next(p for p in TAREA["pasos"] if p["n"] == n)
            return httpx.Response(200, json={**paso, "estado": "en_curso"})
        if "/pasos/" in ruta and ruta.endswith("/verificar"):
            n = int(ruta.split("/pasos/")[1].split("/")[0])
            self.verificaciones[n] = json.loads(request.content)["evidencia"]
            return httpx.Response(200, json={})
        if ruta.endswith("/terminar"):
            self.terminadas.append(int(ruta.split("/tareas/")[1].split("/")[0]))
            return httpx.Response(200, json={})
        if ruta.endswith("/alarmas"):
            self.alarmas.append(json.loads(request.content))
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"codigo": "no_esta", "detalle": ruta})


class PaginaDeMentira:
    """El avatar y las escenas como los reporta la página del pod, contra el reloj falso."""

    def __init__(self, reloj: RelojFalso):
        self.reloj = reloj
        self.escena = "EN VIVO"
        self.historial_escenas = []
        self.avatar = "neutral"
        self.voz = None                    # {clave, inicio}
        self.canto = None                  # {clave, inicio, plan}
        self.limpio = True
        self.ordenes_avatar = []

    # avatar (:8772)
    def avatar_transporte(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ordenes":
            o = json.loads(request.content)
            self.ordenes_avatar.append(o["tipo"])
            if o["tipo"] == "hablar":
                self.voz = {"clave": o["clave"], "inicio": self.reloj.ahora(), "ref": o["ref"], "sha256": o["sha256"]}
            elif o["tipo"] == "expresion":
                self.avatar = o["nombre"]
            elif o["tipo"] == "cantar":
                self.canto = {"clave": o["clave"], "inicio": self.reloj.ahora(), "plan": o["plan"]}
                self.limpio = False
            elif o["tipo"] == "cerrar_canto":
                self.canto = None
                self.limpio = True
                if o.get("expresion_final"):
                    self.avatar = o["expresion_final"]
            elif o["tipo"] == "callar":
                self.voz = None
            return httpx.Response(200, json={"seq": len(self.ordenes_avatar)})
        estado = {"avatar": {"estado": self.avatar}, "voz": self._voz(), "canto": self._canto(), "limpio": self.limpio}
        return httpx.Response(200, json={"estado": estado, "edad_ms": 0})

    def _voz(self):
        if not self.voz:
            return None
        terminado = self.reloj.ahora() >= self.voz["inicio"] + DURACION_VOZ_MS
        return {"clave": self.voz["clave"], "estado": "terminado" if terminado else "sonando"}

    def _canto(self):
        if not self.canto:
            return None
        plan = self.canto["plan"]
        cursor = min(self.reloj.ahora() - self.canto["inicio"], plan["duracion_ms"])
        linea = next((x["n"] for x in plan["letra"] if x["inicio_ms"] <= cursor < x["fin_ms"]), None)
        cara = None
        for e in plan["expresiones"]:
            if e["desde_ms"] <= cursor:
                cara = e["expresion"]
        if cara:
            self.avatar = cara
        return {"clave": self.canto["clave"], "estado": "terminado" if cursor >= plan["duracion_ms"] else "reproduciendo",
                "cursor_ms": cursor, "linea": linea, "expresion": cara, "boca": None, "boca_por": None,
                "guia_al_aire": False, "deriva_ms": 0, "error": None, "evidencia": None}

    # escenas (:8773)
    def escenas_transporte(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ordenes":
            o = json.loads(request.content)
            if o["tipo"] == "escena":
                self.escena = o["nombre"]
                self.historial_escenas.append(o["nombre"])
            return httpx.Response(200, json={"seq": 1})
        estado = {"escena": self.escena, "medios": {}, "efectos": [], "musica": None, "musicas_terminadas": []}
        return httpx.Response(200, json={"estado": estado, "edad_ms": 0})


def test_punta_a_punta_con_un_nucleo_de_mentira(tmp_path):
    reloj = RelojFalso()
    nucleo = NucleoDeMentira()
    pagina = PaginaDeMentira(reloj)

    def enrutar(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "nucleo.test":
            return nucleo(request)
        if host == "avatar.test":
            return pagina.avatar_transporte(request)
        return pagina.escenas_transporte(request)

    transporte = httpx.MockTransport(enrutar)
    conductor = armar("http://nucleo.test", "pixela", "token-de-mentira", tmp_path / "audio",
                      reloj=reloj, url_avatar="http://avatar.test", url_escenas="http://escena.test",
                      transporte=transporte)
    assert isinstance(conductor, Conductor) and conductor.espera_canto_ms == 5000

    tarea = conductor.ejecutar_una()
    assert tarea["id"] == 1 and nucleo.terminadas == [1], "la receta entera se verificó y la tarea terminó"
    assert not nucleo.alarmas
    assert pagina.historial_escenas == ["CANTO", "EN VIVO"], "cambió a CANTO y regresó a EN VIVO"
    assert pagina.ordenes_avatar.index("precargar") < pagina.ordenes_avatar.index("hablar") \
        < pagina.ordenes_avatar.index("cantar"), \
        "la canción se precarga al tomar la tarea, la presentación suena mientras baja y luego se canta"
    evidencia = nucleo.verificaciones[3]
    assert evidencia["canto"] == "terminado" and evidencia["lineas_mostradas"] == 2 \
        and evidencia["guia_al_aire"] is False and evidencia["expresion_final"] == "feliz"
    assert pagina.limpio and pagina.avatar == "feliz"
    ref = pagina.voz["ref"]
    archivo = tmp_path / "audio" / ref
    assert not archivo.exists(), \
        "el WAV sonó desde la carpeta que sirve la página y, terminada la línea, el reproductor lo " \
        "borró: la carpeta del pod no crece una entrada por línea (que quedó bien escrito y con su " \
        "SHA-256 lo prueba la prueba del reproductor, con la línea aún sonando)"
    assert nucleo.verificaciones[1]["evento"] == "fin_audio", "la línea se esperó hasta que la página dijo que terminó"


# ── los timeouts: cortos a las páginas locales, largo solo al Núcleo ──

def test_las_paginas_locales_tienen_timeout_corto_y_el_nucleo_el_largo(tmp_path):
    conductor = armar("http://nucleo.test", "pixela", "token-de-mentira", tmp_path / "audio",
                      transporte=httpx.MockTransport(lambda request: httpx.Response(204)))
    assert conductor.avatar.http.timeout.read == 2.0, "el avatar responde en milisegundos: 2 s, como su constructor"
    assert conductor.escena.http.timeout.read == 2.0, "las escenas igual: una página colgada no bloquea un paso 30 s"
    assert conductor.nucleo.http.timeout.read == 30.0, "los 30 s son del long-poll de `tomar` (espera 25 s)"


# ── correr: una caída corta del Núcleo no mata al Conductor ────────

def _conductor_con_nucleo_que_falla(tmp_path, fallos: int, llamadas: dict):
    reloj = RelojFalso()
    nucleo = NucleoDeMentira()
    pagina = PaginaDeMentira(reloj)

    def enrutar(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "nucleo.test":
            if request.url.path.endswith("/fila/tomar"):
                llamadas["tomar"] = llamadas.get("tomar", 0) + 1
                if llamadas["tomar"] <= fallos:
                    raise httpx.ConnectError("el Núcleo está reiniciando", request=request)
            return nucleo(request)
        if host == "avatar.test":
            return pagina.avatar_transporte(request)
        return pagina.escenas_transporte(request)

    return armar("http://nucleo.test", "pixela", "token-de-mentira", tmp_path / "audio",
                 reloj=reloj, url_avatar="http://avatar.test", url_escenas="http://escena.test",
                 transporte=httpx.MockTransport(enrutar)), nucleo


def test_correr_aguanta_una_caida_corta_del_nucleo(tmp_path):
    """El Núcleo que reinicia (o la red que parpadea) se espera dentro del proceso, con backoff:
    quemar un reinicio del supervisor por cada parpadeo tumbaba el pod con tres seguidos."""
    llamadas: dict = {}
    conductor, nucleo = _conductor_con_nucleo_que_falla(tmp_path, fallos=2, llamadas=llamadas)
    conductor.correr(seguir=lambda: llamadas.get("tomar", 0) < 3)
    assert llamadas["tomar"] == 3 and nucleo.terminadas == [1], \
        "tras dos caídas de transporte, el Conductor tomó la tarea y la llevó a término"


def test_correr_no_reintenta_un_rechazo_del_nucleo(tmp_path):
    """Un 4xx no se arregla esperando: sale de `correr` y lo decide el supervisor."""
    from vtshow.errores import NoAutenticado
    llamadas = {"tomar": 0}

    def enrutar(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/fila/tomar"):
            llamadas["tomar"] += 1
            return httpx.Response(401, json={"codigo": "token_invalido", "detalle": "no"})
        return httpx.Response(404, json={"codigo": "no_esta", "detalle": request.url.path})

    conductor = armar("http://nucleo.test", "pixela", "token-de-mentira", tmp_path / "audio",
                      reloj=RelojFalso(), url_avatar="http://avatar.test", url_escenas="http://escena.test",
                      transporte=httpx.MockTransport(enrutar))
    with pytest.raises(NoAutenticado):
        conductor.correr()
    assert llamadas["tomar"] == 1, "sin reintentos ciegos ante un rechazo"


# ── servir: corre de verdad, para con la señal y no filtra el token ──

def test_el_filtro_de_registro_tapa_el_token():
    import logging
    from vtshow.conductor.servicio import _FiltroToken
    registro = logging.LogRecord("prueba", logging.INFO, __file__, 1,
                                 "el header decía token-secreto-de-prueba", (), None)
    assert _FiltroToken("token-secreto-de-prueba").filter(registro)
    assert "token-secreto-de-prueba" not in registro.getMessage() and "•••" in registro.getMessage()


def test_servir_corre_y_para_con_sigterm_sin_filtrar_el_token(tmp_path, capsys):
    import os
    import signal
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from vtshow.conductor.servicio import servir

    tomas = {"n": 0}

    class Manejador(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.endswith("/fila/tomar"):
                tomas["n"] += 1
                self.send_response(204)
            else:
                self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    servidor_http = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    threading.Thread(target=servidor_http.serve_forever, daemon=True).start()
    archivo_token = tmp_path / "token"
    archivo_token.write_text("token-secreto-de-prueba")
    previo_term = signal.getsignal(signal.SIGTERM)
    previo_int = signal.getsignal(signal.SIGINT)

    def parar():
        time.sleep(0.5)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=parar, daemon=True).start()
    try:
        codigo = servir(api=f"http://127.0.0.1:{servidor_http.server_address[1]}", slug="pixela",
                        carpeta_audio=tmp_path / "audio", token_archivo=str(archivo_token),
                        url_avatar="http://127.0.0.1:1", url_escenas="http://127.0.0.1:1")
    finally:
        signal.signal(signal.SIGTERM, previo_term)
        signal.signal(signal.SIGINT, previo_int)
        servidor_http.shutdown()
    assert codigo == 0 and tomas["n"] > 0, "sirvió contra un Núcleo real (sin tareas) y la señal lo paró limpio"
    salida = capsys.readouterr()
    assert "token-secreto-de-prueba" not in salida.out + salida.err, "el token no aparece en ningún registro"
