"""El supervisor del pod, con programas de mentira (procesos de Python): orden, comprobaciones, caídas y cierre."""
import json
import os
import signal
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

from pod_comun import posix
from vtshow.pod import arranque
from vtshow.pod.arranque import ErrorArranque, EstadoPod, Pod, Servicio
from vtshow.pod.config import Config

pytestmark = posix

DORMIR = "import time; time.sleep(120)"
REGISTRA_SENAL = """
import signal, sys, time
nombre, ruta = sys.argv[1], sys.argv[2]
def h(s, f):
    open(ruta, 'a').write(f'{time.time():.4f} {nombre} {s}\\n'); sys.exit(0)
signal.signal(signal.SIGINT, h); signal.signal(signal.SIGTERM, h)
time.sleep(120)
"""


def py(codigo, *args):
    return [sys.executable, "-c", codigo, *args]


def cfg(tmp_path, **kw):
    return Config(ejecucion=str(tmp_path / "run"), **kw)


def pod_de(tmp_path, servicios, estado=None, **kw):
    kw.setdefault("periodo_s", 0.05)
    kw.setdefault("dormir", lambda s: time.sleep(min(s, 0.02)))
    c = kw.pop("cfg", None) or cfg(tmp_path)
    return Pod(c, servicios, estado, **kw)


def vivo(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def arrancar_en_hilo(pod):
    resultado = {}
    h = threading.Thread(target=lambda: resultado.setdefault("codigo", pod.correr()), daemon=True)
    h.start()
    return h, resultado


def parar_y_esperar(pod, hilo):
    """Que una verificación que falla (con una regla rota a propósito) no deje procesos sueltos ni hilos colgados."""
    pod.pedir_parar()
    hilo.join(15)
    for s in pod.servicios:
        s.detener()


def esperar(condicion, limite=10.0):
    fin = time.time() + limite
    while time.time() < fin:
        if condicion():
            return True
        time.sleep(0.02)
    return False


# ── arranque ────────────────────────────────────────────────────────

def verificar_arranca_en_orden_y_espera_a_cada_pieza(tmp_path):
    orden = tmp_path / "orden.txt"
    visto_antes_de_tiempo = []

    def marca(nombre):
        return py(f"open({str(orden)!r}, 'a').write({nombre!r} + '\\n'); import time; time.sleep(120)")

    sondeos = {"a": 0}

    def a_listo():
        sondeos["a"] += 1
        visto_antes_de_tiempo.append("b" in (orden.read_text() if orden.exists() else ""))     # ¿ya arrancó b?
        return sondeos["a"] >= 4

    servicios = [Servicio("a", marca("a"), listo=a_listo, log=tmp_path / "a.log"),
                 Servicio("b", marca("b"), listo=lambda: "b" in orden.read_text(), log=tmp_path / "b.log")]
    pod = pod_de(tmp_path, servicios)
    try:
        pod.arrancar()
        assert sondeos["a"] >= 4 and not any(visto_antes_de_tiempo), "b arrancó antes de que a estuviera lista"
        assert orden.read_text().split() == ["a", "b"]
    finally:
        pod.detener()


def test_cada_pieza_arranca_solo_cuando_la_anterior_esta_lista(tmp_path):
    verificar_arranca_en_orden_y_espera_a_cada_pieza(tmp_path)


def verificar_una_falla_al_arrancar_apaga_lo_arrancado(tmp_path):
    a = Servicio("a", py(DORMIR), listo=lambda: True, log=tmp_path / "a.log")
    b = Servicio("b", py(DORMIR), listo=lambda: False, espera_s=0.4, log=tmp_path / "b.log")
    c = Servicio("c", py(DORMIR), listo=lambda: True, log=tmp_path / "c.log")
    pod = pod_de(tmp_path, [a, b, c])
    try:
        assert pod.correr() == arranque.SALIDA_NO_ARRANCO
        assert not a.vivo() and not b.vivo() and c.proc is None                   # c ni se intentó
        estado = json.loads(pod.cfg.ruta_estado.read_text())
        assert estado["estado"] == "caido" and "b no quedó listo" in estado["motivo"]
    finally:
        for s in (a, b, c):
            s.detener()


def test_una_pieza_que_no_queda_lista_apaga_lo_ya_arrancado_y_no_sigue(tmp_path):
    verificar_una_falla_al_arrancar_apaga_lo_arrancado(tmp_path)


def test_una_pieza_que_se_cierra_al_arrancar_dice_su_codigo(tmp_path):
    a = Servicio("a", py("import sys; sys.exit(3)"), listo=lambda: False, log=tmp_path / "a.log")
    pod = pod_de(tmp_path, [a])
    assert pod.correr() == arranque.SALIDA_NO_ARRANCO
    assert "a se cerró al arrancar (código 3)" in json.loads(pod.cfg.ruta_estado.read_text())["motivo"]


def verificar_el_motivo_de_una_escena_que_se_cierra_al_arrancar_trae_lo_ultimo_que_dijo(tmp_path):
    """Con las escenas de un personaje, la causa (un archivo de arte que falta) la dice el programa en su registro: el pod
    que Docker reinicia solo no deja tiempo de ir a buscarla, así que va en el motivo."""
    codigo = "import sys; print('✗ no se puede salir al aire:\\n  - falta cuadro.png', file=sys.stderr); sys.exit(1)"
    a = Servicio("escena", py(codigo), listo=lambda: False, log=tmp_path / "escena.log")
    pod = pod_de(tmp_path, [a])
    assert pod.correr() == arranque.SALIDA_NO_ARRANCO
    motivo = json.loads(pod.cfg.ruta_estado.read_text())["motivo"]
    assert motivo.startswith("escena se cerró al arrancar (código 1)") and "falta cuadro.png" in motivo


def test_el_motivo_de_una_escena_que_se_cierra_al_arrancar_trae_lo_ultimo_que_dijo(tmp_path):
    verificar_el_motivo_de_una_escena_que_se_cierra_al_arrancar_trae_lo_ultimo_que_dijo(tmp_path)


def verificar_el_motivo_de_una_pieza_que_no_queda_lista_trae_lo_ultimo_que_dijo(tmp_path):
    a = Servicio("escena", py("import sys, time; print('cargando el arte…', file=sys.stderr, flush=True); time.sleep(120)"),
                 listo=lambda: False, espera_s=1.0, log=tmp_path / "escena.log")
    pod = pod_de(tmp_path, [a])
    try:
        assert pod.correr() == arranque.SALIDA_NO_ARRANCO
        motivo = json.loads(pod.cfg.ruta_estado.read_text())["motivo"]
        assert motivo.startswith("escena no quedó listo en 1 s") and "cargando el arte…" in motivo
    finally:
        a.detener()


def test_el_motivo_de_una_pieza_que_no_queda_lista_trae_lo_ultimo_que_dijo(tmp_path):
    verificar_el_motivo_de_una_pieza_que_no_queda_lista_trae_lo_ultimo_que_dijo(tmp_path)


def test_una_pieza_sin_registro_da_el_motivo_sin_cola(tmp_path):
    a = Servicio("a", py("import sys; sys.exit(3)"), listo=lambda: False)
    pod = pod_de(tmp_path, [a])
    assert pod.correr() == arranque.SALIDA_NO_ARRANCO
    assert json.loads(pod.cfg.ruta_estado.read_text())["motivo"] == "a se cerró al arrancar (código 3)"


def test_un_programa_que_no_existe_es_un_error_de_arranque(tmp_path):
    pod = pod_de(tmp_path, [Servicio("a", ["/no/existe/nada"], log=tmp_path / "a.log")])
    assert pod.correr() == arranque.SALIDA_NO_ARRANCO


def test_una_comprobacion_que_revienta_cuenta_como_no_lista(tmp_path):
    def mal():
        raise RuntimeError("boom")
    a = Servicio("a", py(DORMIR), listo=mal, espera_s=0.3, log=tmp_path / "a.log")
    pod = pod_de(tmp_path, [a])
    assert pod.correr() == arranque.SALIDA_NO_ARRANCO
    assert "boom" in json.loads(pod.cfg.ruta_estado.read_text())["motivo"]


# ── si algo cae, cae todo ───────────────────────────────────────────

def verificar_si_una_pieza_cae_cae_todo(tmp_path):
    a = Servicio("a", py(DORMIR), log=tmp_path / "a.log")
    b = Servicio("b", py(DORMIR), log=tmp_path / "b.log")
    c = Servicio("c", py(DORMIR), log=tmp_path / "c.log")
    pod = pod_de(tmp_path, [a, b, c], vigilado="")
    h, res = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: pod.fase == "transmitiendo")
        os.kill(b.proc.pid, signal.SIGKILL)
        h.join(10)
        assert res.get("codigo") == arranque.SALIDA_CAIDA, "el pod tenía que caer con la pieza"
        assert not a.vivo() and not c.vivo()
        estado = json.loads(pod.cfg.ruta_estado.read_text())
        assert estado["estado"] == "caido" and "b se cerró" in estado["motivo"]
    finally:
        parar_y_esperar(pod, h)


def test_si_una_pieza_cae_el_pod_cae_con_la_causa(tmp_path):
    verificar_si_una_pieza_cae_cae_todo(tmp_path)


def test_la_causa_trae_el_final_del_registro_de_la_pieza(tmp_path):
    a = Servicio("a", py("import sys, time; print('todo bien'); time.sleep(0.4); print('ERROR: se acabó el disco', flush=True); sys.exit(7)"),
                 log=tmp_path / "a.log")
    pod = pod_de(tmp_path, [a], vigilado="")
    assert pod.correr() == arranque.SALIDA_CAIDA
    assert "se acabó el disco" in json.loads(pod.cfg.ruta_estado.read_text())["motivo"]


def verificar_ffmpeg_que_no_avanza_tira_el_pod(tmp_path):
    estado = EstadoPod()
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    pod = pod_de(tmp_path, [ff], estado, cfg=cfg(tmp_path, silencio_ffmpeg_max_s=0.6))
    h, res = arrancar_en_hilo(pod)
    try:
        h.join(10)
        assert res.get("codigo") == arranque.SALIDA_CAIDA, "un FFmpeg congelado tenía que tirar el pod"
        assert "sin avanzar" in json.loads(pod.cfg.ruta_estado.read_text())["motivo"]
    finally:
        parar_y_esperar(pod, h)


def test_un_ffmpeg_congelado_tira_el_pod_aunque_siga_vivo(tmp_path):
    verificar_ffmpeg_que_no_avanza_tira_el_pod(tmp_path)


def test_un_ffmpeg_que_avanza_no_se_tira(tmp_path):
    estado = EstadoPod()
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    pod = pod_de(tmp_path, [ff], estado, cfg=cfg(tmp_path, silencio_ffmpeg_max_s=0.5))
    h, res = arrancar_en_hilo(pod)
    assert esperar(lambda: pod.fase == "transmitiendo")
    for i in range(12):                                                    # 1.2 s: más del doble del silencio permitido
        for linea in (f"frame={i}", "progress=continue"):
            estado.linea_progreso(linea)
        time.sleep(0.1)
    assert h.is_alive() and pod.fase == "transmitiendo"
    pod.pedir_parar()
    h.join(10)
    assert res["codigo"] == arranque.SALIDA_OK


# ── cierre ──────────────────────────────────────────────────────────

def verificar_cierre_ordenado_con_sigint_para_ffmpeg(tmp_path):
    reg = tmp_path / "senales.txt"
    def rec(n):
        return py(REGISTRA_SENAL, n, str(reg))
    xv = Servicio("xvfb", rec("xvfb"), log=tmp_path / "x.log")
    ch = Servicio("chromium", rec("chromium"), log=tmp_path / "c.log")
    ff = Servicio("ffmpeg", rec("ffmpeg"), senal_de_cierre=signal.SIGINT, cierre_normal=(0, 255), log=tmp_path / "f.log")
    estado = EstadoPod()
    for i in range(2):                                                     # que FFmpeg parezca vivo
        estado.linea_progreso("frame=1"); estado.linea_progreso("progress=continue")
    pod = pod_de(tmp_path, [xv, ch, ff], estado)
    h, res = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: pod.fase == "transmitiendo")
        time.sleep(0.3)                                                     # que los programas instalen sus manejadores
        pod.pedir_parar()
        h.join(10)
        assert res.get("codigo") == arranque.SALIDA_OK
        filas = [l.split() for l in reg.read_text().splitlines()]
        assert [(n, int(s)) for _, n, s in filas] == [("ffmpeg", signal.SIGINT), ("chromium", signal.SIGTERM), ("xvfb", signal.SIGTERM)], \
            "al cerrar: FFmpeg primero y con SIGINT, luego el resto en orden inverso"
    finally:
        parar_y_esperar(pod, h)


def test_el_cierre_es_ordenado_y_ffmpeg_recibe_sigint(tmp_path):
    verificar_cierre_ordenado_con_sigint_para_ffmpeg(tmp_path)


def verificar_el_cierre_mata_a_los_nietos(tmp_path):
    pid_nieto = tmp_path / "nieto.pid"
    codigo = f"""
import subprocess, sys, time, signal
n = subprocess.Popen(['sleep', '120'])
open({str(pid_nieto)!r}, 'w').write(str(n.pid))
signal.signal(signal.SIGTERM, signal.SIG_IGN)       # este no obedece
time.sleep(120)
"""
    s = Servicio("terco", py(codigo), gracia_s=0.4, log=tmp_path / "t.log")
    s.iniciar()
    assert esperar(pid_nieto.exists)
    nieto = int(pid_nieto.read_text())
    try:
        assert vivo(nieto)
        inicio = time.time()
        s.detener()
        assert time.time() - inicio < 5
        assert not s.vivo() and esperar(lambda: not vivo(nieto), 3), "el nieto quedó suelto"
    finally:
        s.detener()
        if vivo(nieto):
            os.kill(nieto, signal.SIGKILL)


def test_el_cierre_mata_a_los_nietos_y_a_quien_ignora_la_senal(tmp_path):
    verificar_el_cierre_mata_a_los_nietos(tmp_path)


def test_cerrar_un_pod_que_nunca_arranco_no_falla(tmp_path):
    pod_de(tmp_path, [Servicio("a", py(DORMIR), log=tmp_path / "a.log")]).detener()


# ── el Conductor: la única pieza que se repone si cae ───────────────

MUERE_UNA_VEZ = """
import sys, time
ruta = sys.argv[1]
try:
    n = int(open(ruta).read())
except OSError:
    n = 0
open(ruta, 'w').write(str(n + 1))
time.sleep(0.6)
if n < 1:
    sys.exit(7)
time.sleep(120)
"""

MUERE_SIEMPRE = "import sys, time; time.sleep(0.3); sys.exit(7)"


def verificar_el_conductor_se_reinicia_si_cae(tmp_path):
    """Su estado vive en la fila del Núcleo, no en su proceso: si cae, el supervisor lo repone y el pod sigue."""
    intentos = tmp_path / "intentos.txt"
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    con = Servicio("conductor", py(MUERE_UNA_VEZ, str(intentos)), reiniciable=True, max_reinicios=3,
                   log=tmp_path / "con.log")
    pod = pod_de(tmp_path, [ff, con])
    h, res = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: pod.fase == "transmitiendo")
        assert esperar(lambda: con.reinicios == 1 and con.vivo()), "el Conductor cayó y nadie lo repuso"
        assert pod.fase == "transmitiendo" and h.is_alive(), "el pod tenía que seguir transmitiendo"
        # El archivo de estado se reescribe en la vuelta siguiente del supervisor, no en el mismo instante en que
        # cuenta el reinicio: con la máquina cargada leerlo de golpe veía todavía el 0 anterior.
        def reinicios_en_el_estado():
            try:
                return json.loads(pod.cfg.ruta_estado.read_text())["servicios"]["conductor"]["reinicios"]
            except (OSError, ValueError, KeyError):
                return None
        assert esperar(lambda: reinicios_en_el_estado() == 1), \
            f"el reinicio se cuenta en el estado, no se esconde (estado: {reinicios_en_el_estado()})"
        pod.pedir_parar()
        h.join(10)
        assert res.get("codigo") == arranque.SALIDA_OK
    finally:
        parar_y_esperar(pod, h)


def test_el_conductor_se_reinicia_si_cae(tmp_path):
    verificar_el_conductor_se_reinicia_si_cae(tmp_path)


def verificar_si_el_conductor_agota_sus_reinicios_el_pod_cae(tmp_path):
    """Reponerlo sin fin sería un bucle: agotados los reinicios, el pod cae y la salud lo reporta."""
    con = Servicio("conductor", py(MUERE_SIEMPRE), reiniciable=True, max_reinicios=1, log=tmp_path / "con.log")
    pod = pod_de(tmp_path, [con], vigilado="")
    assert pod.correr() == arranque.SALIDA_CAIDA
    estado = json.loads(pod.cfg.ruta_estado.read_text())
    assert estado["estado"] == "caido" and "conductor se cerró" in estado["motivo"]
    assert estado["servicios"]["conductor"]["reinicios"] == 1
    assert arranque.salud(pod.cfg)[0] is False, "un pod sin Conductor no es un pod sano: `healthy` lo tiene que decir"


def test_si_el_conductor_agota_sus_reinicios_el_pod_cae_y_la_salud_lo_reporta(tmp_path):
    verificar_si_el_conductor_agota_sus_reinicios_el_pod_cae(tmp_path)


MUERE_TRAS_VIVIR = "import sys, time; time.sleep(0.7); sys.exit(7)"


def test_un_conductor_que_vivio_lo_suyo_no_agota_sus_reinicios(tmp_path):
    """La cuenta de reinicios es contra el bucle de caídas, no contra el tiempo: un Conductor que
    vivió más de `reinicio_tras_s` antes de caer recupera su presupuesto y el pod sigue, aunque
    su tope sea de un solo reinicio."""
    con = Servicio("conductor", py(MUERE_TRAS_VIVIR), reiniciable=True, max_reinicios=1,
                   reinicio_tras_s=0.5, reinicio_espera_s=0.1, log=tmp_path / "con.log")
    pod = pod_de(tmp_path, [con], vigilado="")
    h, res = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: pod.fase == "transmitiendo")
        inicios = set()

        def dos_reposiciones():
            inicios.add(con.inicio_epoch)
            return len(inicios) >= 3 and pod.fase == "transmitiendo"

        assert esperar(dos_reposiciones, 20), \
            f"con tope 1 tenía que reponerse dos veces por haber vivido lo suyo: {len(inicios)} arranques, fase {pod.fase}"
        pod.pedir_parar()
        h.join(10)
        assert res.get("codigo") == arranque.SALIDA_OK
    finally:
        parar_y_esperar(pod, h)


def test_una_pieza_que_no_es_el_conductor_no_se_reinicia(tmp_path):
    """La excepción es solo del Conductor: una escena que cae sigue tirando el pod entero."""
    a = Servicio("escena", py(MUERE_SIEMPRE), log=tmp_path / "a.log")
    pod = pod_de(tmp_path, [a], vigilado="")
    assert pod.correr() == arranque.SALIDA_CAIDA
    assert a.reinicios == 0


# ── estado en disco y salud ─────────────────────────────────────────

def test_el_estado_en_disco_y_la_sonda_de_salud(tmp_path):
    estado = EstadoPod()
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    c = cfg(tmp_path)
    pod = pod_de(tmp_path, [ff], estado, cfg=c)
    assert arranque.salud(c)[0] is False and "sin estado" in arranque.salud(c)[1]
    h, res = arrancar_en_hilo(pod)
    assert esperar(lambda: pod.fase == "transmitiendo")
    for linea in ("frame=300", "dup_frames=2", "progress=continue"):
        estado.linea_progreso(linea)
    time.sleep(0.2)
    d = json.loads(c.ruta_estado.read_text())
    assert d["estado"] == "transmitiendo" and d["ffmpeg"]["frame"] == "300" and d["servicios"]["ffmpeg"]["pid"] == ff.proc.pid
    assert d["destino"] == "rtmp://mediamtx/…"                              # sin la clave
    ok, detalle = arranque.salud(c)
    assert ok and "300" in detalle
    assert arranque.salud(c, ahora=lambda: time.time() + 60)[0] is False    # nadie lo actualiza hace un minuto
    pod.pedir_parar()
    h.join(10)
    assert arranque.salud(c)[0] is False and json.loads(c.ruta_estado.read_text())["estado"] == "detenido"


def verificar_la_salud_exige_que_ffmpeg_avance(tmp_path):
    c = cfg(tmp_path)
    c.ruta_estado.parent.mkdir(parents=True)
    ahora = time.time()
    base = {"estado": "transmitiendo", "motivo": "", "actualizado_epoch": ahora, "ffmpeg": {"frame": "9"}}
    c.ruta_estado.write_text(json.dumps({**base, "ffmpeg_actualizado_epoch": ahora - 60}))
    ok, detalle = arranque.salud(c, ahora=lambda: ahora)
    assert not ok and "FFmpeg no avanza" in detalle
    c.ruta_estado.write_text(json.dumps({**base, "ffmpeg_actualizado_epoch": ahora - 1}))
    assert arranque.salud(c, ahora=lambda: ahora)[0]
    c.ruta_estado.write_text(json.dumps({**base, "estado": "caido", "ffmpeg_actualizado_epoch": ahora}))
    assert not arranque.salud(c, ahora=lambda: ahora)[0]                    # caído no es sano aunque el estado sea reciente


def verificar_el_estado_no_guarda_la_clave(tmp_path):
    c = cfg(tmp_path, destino="rtmp://mediamtx:1935/escena/CLAVE_SECRETA_123")
    pod = pod_de(tmp_path, [Servicio("a", py(DORMIR), log=tmp_path / "a.log")], cfg=c, vigilado="")
    try:
        pod.arrancar()
        pod.escribir_estado()
        assert "CLAVE_SECRETA" not in c.ruta_estado.read_text(), "el estado en disco (lo lee cualquiera) trae la clave de transmisión"
    finally:
        pod.detener()


def test_el_estado_en_disco_no_trae_la_clave_de_transmision(tmp_path):
    verificar_el_estado_no_guarda_la_clave(tmp_path)


def test_la_salud_exige_que_ffmpeg_avance(tmp_path):
    verificar_la_salud_exige_que_ffmpeg_avance(tmp_path)


# ── la página de escenas: vigilancia, alarma y sonda (#125) ─────────

def verificar_la_salud_castiga_una_pagina_congelada(tmp_path):
    c = cfg(tmp_path)
    c.ruta_estado.parent.mkdir(parents=True)
    ahora = time.time()
    base = {"estado": "transmitiendo", "motivo": "", "actualizado_epoch": ahora,
            "ffmpeg": {"frame": "9"}, "ffmpeg_actualizado_epoch": ahora}
    c.ruta_estado.write_text(json.dumps({**base, "pagina_muerta_s": 45.0}))
    ok, detalle = arranque.salud(c, ahora=lambda: ahora)
    assert not ok and "página" in detalle and "45" in detalle
    c.ruta_estado.write_text(json.dumps({**base, "pagina_muerta_s": 10.0}))
    assert arranque.salud(c, ahora=lambda: ahora)[0]          # un bache corto no es una página congelada
    c.ruta_estado.write_text(json.dumps(base))                # un estado anterior a #125, sin el dato: no se castiga
    assert arranque.salud(c, ahora=lambda: ahora)[0]


def test_la_salud_castiga_una_pagina_congelada(tmp_path):
    verificar_la_salud_castiga_una_pagina_congelada(tmp_path)


class AlarmasFalsas:
    def __init__(self):
        self.levantadas, self.resueltas = [], []

    def levantar(self, clave, severidad, mensaje):
        self.levantadas.append((clave, severidad, mensaje))
        return True

    def resolver(self, clave):
        self.resueltas.append(clave)
        return True


def verificar_el_supervisor_alarma_con_la_pagina_congelada(tmp_path):
    """Página que no reporta: a los 30 s alarma una sola vez y el estado lo dice; cuando vuelve,
    la alarma se resuelve. FFmpeg ni se toca: vigilar no es reiniciar."""
    reloj = {"t": 1000.0}
    pagina = {"viva": False}
    alarmas = AlarmasFalsas()
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    pod = pod_de(tmp_path, [ff], cfg=cfg(tmp_path),
                 reloj=lambda: reloj["t"], pagina_revision_s=0.0, alarmas=alarmas,
                 leer_pagina=lambda: {"pagina_viva": pagina["viva"], "pagina_lista": pagina["viva"],
                                      "edad_ms": 120 if pagina["viva"] else 999999})
    pod._vigilar_pagina()                                     # primera lectura: empieza la cuenta
    reloj["t"] += 29.0
    pod._vigilar_pagina()
    assert not alarmas.levantadas, "antes de los 30 s no se alarma por un bache"
    reloj["t"] += 2.0
    pod._vigilar_pagina()
    assert len(alarmas.levantadas) == 1 and alarmas.levantadas[0][0] == Pod.CLAVE_ALARMA_PAGINA
    reloj["t"] += 120.0
    pod._vigilar_pagina()
    assert len(alarmas.levantadas) == 1, "la alarma no se duplica mientras la página sigue muerta"
    pod.escribir_estado()
    d = json.loads(pod.cfg.ruta_estado.read_text())
    assert d["pagina_viva"] is False and d["pagina_muerta_s"] >= 30.0, d
    pagina["viva"] = True
    reloj["t"] += 5.0
    pod._vigilar_pagina()
    assert alarmas.resueltas == [Pod.CLAVE_ALARMA_PAGINA]
    pod.escribir_estado()
    d = json.loads(pod.cfg.ruta_estado.read_text())
    assert d["pagina_viva"] is True and d["pagina_muerta_s"] is None


def test_el_supervisor_alarma_con_la_pagina_congelada(tmp_path):
    verificar_el_supervisor_alarma_con_la_pagina_congelada(tmp_path)


def verificar_vigilar_la_pagina_no_retrasa_el_corte(tmp_path):
    """Revisión del #137: leer la página (hasta 3 s de espera) o avisar al Núcleo (hasta 10 s) dentro del bucle
    del supervisor retrasaba el corte directo justo cuando la página o el NAS no responden, que es el caso
    para el que existe ese corte (#47). La vigilancia vive en su propio hilo: el corte sale en segundos aunque
    la página tarde 3 s en contestar."""
    def pagina_lenta():
        time.sleep(3.0)
        return {"pagina_viva": False, "edad_ms": 999999}
    c = cfg(tmp_path)
    ff = Servicio("ffmpeg", py(DORMIR), listo=lambda: True, log=tmp_path / "ffmpeg.log")
    pod = pod_de(tmp_path, [ff], cfg=c, leer_pagina=pagina_lenta, pagina_revision_s=0.2)
    hilo, resultado = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: estado_del_pod(c).get("estado") == "transmitiendo")
        time.sleep(0.3)                                     # la primera lectura lenta ya está en curso
        arranque.pedir_corte(c)
        hilo.join(15)
        assert not hilo.is_alive(), "el pod no se detuvo tras el corte"
        estado = json.loads(c.ruta_estado.read_text())
        assert estado["estado"] == "cortado"
        assert estado["corte_ms"] is not None and estado["corte_ms"] < 1500, \
            f"el corte tardó {estado['corte_ms']} ms con la página lenta: la vigilancia no puede estar en el bucle del supervisor"
    finally:
        parar_y_esperar(pod, hilo)


def test_vigilar_la_pagina_no_retrasa_el_corte(tmp_path):
    verificar_vigilar_la_pagina_no_retrasa_el_corte(tmp_path)


def verificar_no_poder_leer_la_pagina_cuenta_como_pagina_muerta(tmp_path):
    """No saber no es «página viva»: si leer su salud revienta (el servidor de escenas caído), el
    supervisor la cuenta como no viva y a los 30 s alarma, igual que con una página congelada."""
    reloj = {"t": 1000.0}
    alarmas = AlarmasFalsas()

    def revienta():
        raise OSError("el servidor de escenas no contesta")
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    pod = pod_de(tmp_path, [ff], cfg=cfg(tmp_path), reloj=lambda: reloj["t"], pagina_revision_s=0.0,
                 alarmas=alarmas, leer_pagina=revienta)
    pod._vigilar_pagina()
    reloj["t"] += 31.0
    pod._vigilar_pagina()
    assert len(alarmas.levantadas) == 1, "una lectura que falla es una página que no reportó"
    pod.escribir_estado()
    d = json.loads(pod.cfg.ruta_estado.read_text())
    assert d["pagina_viva"] is False and d["pagina_muerta_s"] >= 30.0, d


def test_no_poder_leer_la_pagina_cuenta_como_pagina_muerta(tmp_path):
    verificar_no_poder_leer_la_pagina_cuenta_como_pagina_muerta(tmp_path)


def verificar_el_pod_vigila_la_pagina_mientras_transmite(tmp_path):
    """De punta a punta por `correr()`: el hilo de vigilancia arranca solo con el pod transmitiendo y,
    con la página congelada, la alarma sale sin que nadie llame a `_vigilar_pagina` a mano."""
    alarmas = AlarmasFalsas()
    c = cfg(tmp_path)
    ff = Servicio("ffmpeg", py(DORMIR), listo=lambda: True, log=tmp_path / "ffmpeg.log")
    pod = pod_de(tmp_path, [ff], cfg=c, alarmas=alarmas, pagina_revision_s=0.05, pagina_alarma_s=0.3,
                 leer_pagina=lambda: {"pagina_viva": False, "edad_ms": 999999})
    hilo, _ = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: alarmas.levantadas, limite=10.0), "el pod transmitiendo no vigiló la página"
        assert alarmas.levantadas[0][0] == Pod.CLAVE_ALARMA_PAGINA
    finally:
        parar_y_esperar(pod, hilo)


def test_el_pod_vigila_la_pagina_mientras_transmite(tmp_path):
    verificar_el_pod_vigila_la_pagina_mientras_transmite(tmp_path)


def test_la_pagina_que_vuelve_justo_al_escribir_el_estado_no_rompe_el_estado(tmp_path):
    """El hilo de la vigilancia pone `_pagina_muerta_desde` en None cuando la página vuelve, y el supervisor
    escribe el estado en otro hilo: leer el atributo dos veces dentro de la resta dejaba una ventana en
    la que daba `TypeError` y tumbaba la vuelta del supervisor."""
    pod = pod_de(tmp_path, [Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")], cfg=cfg(tmp_path))

    class VuelveAlLeer:
        """Un valor que, al leerlo por segunda vez, ya es None: la carrera de arriba, hecha determinista."""
        def __init__(self):
            self.lecturas = 0

        def __get__(self, obj, tipo):
            self.lecturas += 1
            return 1000.0 if self.lecturas == 1 else None

        def __set__(self, obj, valor):      # con `__set__` es un descriptor de datos: manda sobre el atributo de la instancia
            pass

    Pod._pagina_muerta_desde = VuelveAlLeer()
    try:
        pod.escribir_estado()
    finally:
        del Pod._pagina_muerta_desde
    assert "pagina_muerta_s" in json.loads(pod.cfg.ruta_estado.read_text())


def verificar_una_pagina_sin_salud_no_se_vigila(tmp_path):
    """La página mínima (`python -m http.server`) no tiene `/v1/salud` y responde 404: ese modo no reporta la salud
    de la página, así que el supervisor no la vigila ni alarma ni deja el pod no sano a los 30 s."""
    reloj = {"t": 1000.0}
    lecturas = []
    alarmas = AlarmasFalsas()

    def sin_salud():
        lecturas.append(1)
        return {"error": "el servidor de escenas respondió 404", "http": 404}
    ff = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "ff.log")
    pod = pod_de(tmp_path, [ff], cfg=cfg(tmp_path), reloj=lambda: reloj["t"], pagina_revision_s=0.0,
                 alarmas=alarmas, leer_pagina=sin_salud)
    for _ in range(10):
        pod._vigilar_pagina()
        reloj["t"] += 60.0
    assert not alarmas.levantadas, "una página sin salud propia no debe alarmar"
    assert len(lecturas) == 1, "tras el primer 404 ya no se vuelve a leer"
    pod.escribir_estado()
    d = json.loads(pod.cfg.ruta_estado.read_text())
    assert d["pagina_viva"] is None and d["pagina_muerta_s"] is None, d
    ahora = time.time()
    d.update({"estado": "transmitiendo", "actualizado_epoch": ahora, "ffmpeg": {"frame": "9"}, "ffmpeg_actualizado_epoch": ahora})
    pod.cfg.ruta_estado.write_text(json.dumps(d))
    assert arranque.salud(pod.cfg, ahora=lambda: ahora)[0]


def test_una_pagina_sin_salud_no_se_vigila(tmp_path):
    verificar_una_pagina_sin_salud_no_se_vigila(tmp_path)


def test_la_lectura_de_salud_deja_el_codigo_http_de_un_servidor_sin_salud(tmp_path):
    import functools
    import http.server
    from vtshow.pod import medir
    servidor = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path)))
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        d = medir.leer_salud_escena(f"http://127.0.0.1:{servidor.server_address[1]}/")
        assert d.get("http") == 404 and "respondió 404" in d["error"], d
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_el_estado_lee_los_bloques_de_progreso_de_ffmpeg():
    e = EstadoPod(ahora=lambda: 42.0)
    for linea in ["frame=10\n", "fps=30.0\n", "dup_frames=1\n", "progress=continue\n", "frame=20\n", "dup_frames=3\n"]:
        e.linea_progreso(linea)
    p, t, _ = e.foto()
    assert p == {"frame": "10", "fps": "30.0", "dup_frames": "1", "progress": "continue"} and t == 42.0    # el bloque a medias no cuenta
    e.linea_progreso("progress=end")
    assert e.foto()[0]["frame"] == "20"
    e.linea_advertencia("algo pasó"); e.linea_advertencia("otra vez")
    assert e.foto()[2] == 2


# ── cómo se arma el pod de verdad ───────────────────────────────────

def test_el_pod_real_son_cinco_piezas_en_este_orden(tmp_path):
    c = cfg(tmp_path)
    s = arranque.construir_servicios(c, EstadoPod())
    assert [x.nombre for x in s] == ["xvfb", "pulseaudio", "escena", "chromium", "ffmpeg"]
    por = {x.nombre: x for x in s}
    assert por["ffmpeg"].senal_de_cierre == signal.SIGINT and 255 in por["ffmpeg"].cierre_normal
    assert por["ffmpeg"].argv == arranque.cmd.argv_ffmpeg_pod(c)          # sin páginas enormes en Linux (issue #15)
    assert por["chromium"].reposo_s == c.reposo_s == 8.0
    assert por["pulseaudio"].entorno["PULSE_SERVER"].startswith("unix:") and por["chromium"].entorno["DISPLAY"] == ":99"
    assert por["escena"].argv[:3] == ["python", "-m", "http.server"]
    assert (tmp_path / "run" / "pulse").is_dir()


def test_la_escena_la_puede_servir_otro_programa(tmp_path):
    c = cfg(tmp_path, escena_cmd=("vtshow", "avatar", "--puerto", "8772"), escena_url="http://127.0.0.1:8772/")
    por = {x.nombre: x for x in arranque.construir_servicios(c, EstadoPod())}
    assert por["escena"].argv == ["vtshow", "avatar", "--puerto", "8772"]
    assert "--app=http://127.0.0.1:8772/" in por["chromium"].argv


def verificar_el_reposo_entre_chromium_y_ffmpeg(tmp_path):
    dormidos = []
    a = Servicio("chromium", py(DORMIR), reposo_s=7.0, log=tmp_path / "a.log")
    b = Servicio("ffmpeg", py(DORMIR), log=tmp_path / "b.log")
    pod = pod_de(tmp_path, [a, b], dormir=lambda s: dormidos.append(s))
    try:
        pod.arrancar()
    finally:
        pod.detener()
    assert 7.0 in dormidos, "FFmpeg arrancó sin esperar a que Chromium se asentara"


def test_el_reposo_se_respeta_entre_chromium_y_ffmpeg(tmp_path):
    verificar_el_reposo_entre_chromium_y_ffmpeg(tmp_path)


# ── las comprobaciones de «lista», con programas falsos en el PATH ──

def programa_falso(tmp_path, monkeypatch, nombre, cuerpo):
    carpeta = tmp_path / "bin"
    carpeta.mkdir(exist_ok=True)
    ruta = carpeta / nombre
    ruta.write_text(f"#!/bin/sh\n{cuerpo}\n")
    ruta.chmod(ruta.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{carpeta}:{os.environ['PATH']}")


def test_xvfb_esta_lista_solo_si_mide_lo_pedido(tmp_path, monkeypatch):
    c = Config()
    programa_falso(tmp_path, monkeypatch, "xdpyinfo", "echo '  dimensions:    1280x720 pixels (338x190 millimeters)'")
    assert arranque.xvfb_listo(c)
    programa_falso(tmp_path, monkeypatch, "xdpyinfo", "echo '  dimensions:    1024x768 pixels (338x190 millimeters)'")
    assert not arranque.xvfb_listo(c)
    programa_falso(tmp_path, monkeypatch, "xdpyinfo", "exit 1")
    assert not arranque.xvfb_listo(c)


def pactl_falso(tmp_path, monkeypatch, *, carga=0, defecto="escena", fuentes="1\tescena.monitor\tmodule-null-sink.c\ts16le 2ch 48000Hz\tIDLE"):
    programa_falso(tmp_path, monkeypatch, "pactl", f"""
case "$1" in
  load-module) exit {carga};;
  set-default-sink) exit 0;;
  get-default-sink) echo {defecto};;
  list) printf '%s\\n' '{fuentes}';;
esac""")


def test_el_sumidero_virtual_se_crea_y_se_comprueba(tmp_path, monkeypatch):
    c = Config()
    pactl_falso(tmp_path, monkeypatch)
    arranque.crear_sumidero(c, {})                                           # no levanta nada
    pactl_falso(tmp_path, monkeypatch, carga=1)
    with pytest.raises(ErrorArranque, match="no se pudo crear"):
        arranque.crear_sumidero(c, {})
    pactl_falso(tmp_path, monkeypatch, defecto="otro")
    with pytest.raises(ErrorArranque, match="salida por defecto"):
        arranque.crear_sumidero(c, {})
    pactl_falso(tmp_path, monkeypatch, fuentes="1\totra.monitor\tm\ts16le\tIDLE")
    with pytest.raises(ErrorArranque, match="no tiene monitor"):
        arranque.crear_sumidero(c, {})


def test_chromium_esta_listo_cuando_la_pantalla_ya_pinta(tmp_path, monkeypatch):
    c = Config(ancho=320, alto=180)
    n = c.ancho * c.alto
    programa_falso(tmp_path, monkeypatch, "ffmpeg", f"head -c {n} /dev/zero")                 # pantalla negra
    assert not arranque.pantalla_pinta(c)
    programa_falso(tmp_path, monkeypatch, "ffmpeg", f"head -c {n} /dev/urandom")              # algo dibujado
    assert arranque.pantalla_pinta(c)
    programa_falso(tmp_path, monkeypatch, "ffmpeg", f"head -c {n // 2} /dev/urandom")         # fotograma cortado
    assert not arranque.pantalla_pinta(c)
    programa_falso(tmp_path, monkeypatch, "ffmpeg", "exit 1")
    assert not arranque.pantalla_pinta(c)


# ── esperar al destino ──────────────────────────────────────────────

def test_el_pod_espera_a_que_el_destino_acepte_conexiones():
    import socket
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen()
    arranque.esperar_destino(Config(destino=f"rtmp://127.0.0.1:{srv.getsockname()[1]}/escena", espera_arranque_s=2))
    srv.close()


def verificar_ffmpeg_no_arranca_si_el_destino_no_responde(tmp_path):
    import socket
    libre = socket.socket(); libre.bind(("127.0.0.1", 0)); puerto = libre.getsockname()[1]; libre.close()     # nadie escucha ahí
    c = cfg(tmp_path, destino=f"rtmp://127.0.0.1:{puerto}/escena", espera_arranque_s=0.6)
    with pytest.raises(ErrorArranque, match="no aceptó conexiones"):
        arranque.esperar_destino(c, dormir=lambda s: time.sleep(0.05))
    lanzado = tmp_path / "lanzado"
    ff = Servicio("ffmpeg", py(f"open({str(lanzado)!r}, 'w').write('si'); import time; time.sleep(60)"), log=tmp_path / "ff.log",
                  antes=lambda: arranque.esperar_destino(c, dormir=lambda s: time.sleep(0.05)))
    pod = pod_de(tmp_path, [ff], cfg=c, vigilado="")
    try:
        assert pod.correr() == arranque.SALIDA_NO_ARRANCO
        assert not lanzado.exists(), "FFmpeg se lanzó sin que el destino respondiera"
    finally:
        ff.detener()


def test_ffmpeg_no_arranca_si_el_destino_no_responde(tmp_path):
    verificar_ffmpeg_no_arranca_si_el_destino_no_responde(tmp_path)


def test_antes_de_lanzar_solo_ffmpeg_espera_al_destino_y_solo_chromium_prepara_su_perfil(tmp_path):
    por = {x.nombre: x for x in arranque.construir_servicios(cfg(tmp_path), EstadoPod())}
    assert [n for n, s in por.items() if s.antes] == ["chromium", "ffmpeg"]


def verificar_chromium_arranca_sin_traduccion(tmp_path):
    """El perfil se escribe ANTES de abrir Chromium, aunque haya uno viejo (de otra vida del pod) que dice otra cosa."""
    c = cfg(tmp_path)
    perfil = Path(c.ejecucion) / "chromium"
    (perfil / "Default").mkdir(parents=True)
    (perfil / "Default" / "Preferences").write_text('{"translate": {"enabled": true}}')
    (perfil / "SingletonLock").write_text("de un Chromium que murió")
    por = {x.nombre: x for x in arranque.construir_servicios(c, EstadoPod())}
    por["chromium"].antes()
    p = json.loads((perfil / "Default" / "Preferences").read_text())
    assert p["translate"]["enabled"] is False, "Chromium ofrecería traducir la página (la burbuja sale en el stream)"
    assert "es" in p["translate_blocked_languages"] and p["profile"]["exit_type"] == "Normal"
    assert not (perfil / "SingletonLock").exists(), "un candado viejo hace que Chromium se pase la ventana a otro proceso y salga"


def test_chromium_arranca_sin_traduccion_y_sin_candados_viejos(tmp_path):
    verificar_chromium_arranca_sin_traduccion(tmp_path)


# ── el corte directo en el pod (issue #47) ──────────────────────────

def estado_del_pod(c):
    try:
        return json.loads(c.ruta_estado.read_text())
    except (OSError, ValueError):
        return {}


def verificar_el_corte_directo_detiene_la_salida_y_lo_mide(tmp_path):
    """Sin Núcleo y sin Conductor: el archivo `corte` aparece y el pod detiene todo,
    con el tiempo de FFmpeg medido en el estado. Es el corte que queda cuando lo demás no responde."""
    c = cfg(tmp_path)
    ff = Servicio("ffmpeg", py(DORMIR), listo=lambda: True, log=tmp_path / "ffmpeg.log")
    otra = Servicio("escena", py(DORMIR), listo=lambda: True, log=tmp_path / "escena.log")
    pod = pod_de(tmp_path, [otra, ff], cfg=c)
    hilo, resultado = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: estado_del_pod(c).get("estado") == "transmitiendo")
        arranque.pedir_corte(c)
        hilo.join(15)
        assert not hilo.is_alive(), "el pod no se detuvo tras el corte"
        assert resultado["codigo"] == arranque.SALIDA_OK
        assert not ff.vivo() and not otra.vivo()
        estado = json.loads(c.ruta_estado.read_text())
        assert estado["estado"] == "cortado"
        assert estado["corte_en_epoch"] is not None
        assert estado["corte_ms"] is not None and 0 < estado["corte_ms"] < 5000, \
            f"el corte tardó {estado['corte_ms']} ms: la salida tiene que caer en segundos (y medir > 0, no un 0 fijo)"
    finally:
        parar_y_esperar(pod, hilo)


def test_el_corte_directo_detiene_la_salida_y_lo_mide(tmp_path):
    verificar_el_corte_directo_detiene_la_salida_y_lo_mide(tmp_path)


def verificar_un_corte_previo_impide_que_el_pod_vuelva_a_transmitir(tmp_path):
    """Review del #112: el corte SOBREVIVE a los reinicios. Con `restart: unless-stopped`,
    Docker revivía el pod tras su propio corte y el arranque descartaba el archivo: volvía
    a transmitir. Ahora un `corte` presente al arrancar impide arrancar la salida y el
    archivo queda hasta que el manager lo quite. Re-review: el pod no sale con 0 (con
    `unless-stopped` eso era un ciclo de arrancar-y-salir): se queda esperando, y al
    quitarse el corte arranca la salida en el mismo proceso, sin reiniciar."""
    c = cfg(tmp_path)
    arranque.pedir_corte(c)
    ff = Servicio("ffmpeg", py(DORMIR), listo=lambda: True, log=tmp_path / "ffmpeg.log")
    pod = pod_de(tmp_path, [ff], cfg=c)
    hilo, resultado = arrancar_en_hilo(pod)
    try:
        assert esperar(lambda: estado_del_pod(c).get("estado") == "cortado")
        assert hilo.is_alive(), "el pod salió pese al corte: con unless-stopped eso es un ciclo de reinicio"
        assert not ff.vivo(), "el pod transmitió pese a haber un corte pedido"
        assert c.ruta_corte.exists(), "el corte se descartó solo: tiene que quitarlo el manager"
        arranque.quitar_corte(c)
        assert not c.ruta_corte.exists()
        assert esperar(lambda: estado_del_pod(c).get("estado") == "transmitiendo"), \
            "al quitar el corte el pod en espera no arrancó la salida"
        assert ff.vivo()
    finally:
        parar_y_esperar(pod, hilo)
    assert resultado["codigo"] == arranque.SALIDA_OK


def test_un_corte_previo_impide_que_el_pod_vuelva_a_transmitir(tmp_path):
    verificar_un_corte_previo_impide_que_el_pod_vuelva_a_transmitir(tmp_path)


def test_el_reinicio_con_corte_conserva_la_medicion_del_corte(tmp_path):
    """Re-review del #112: con `unless-stopped`, el arranque con un corte ya pedido
    reescribía pod.json con `corte_ms` en None y la medición del corte que pide #47 se
    perdía en el primer reinicio. El arranque relee el estado previo: si es del mismo
    corte, su `corte_ms` se conserva en el estado nuevo."""
    c = cfg(tmp_path)
    arranque.pedir_corte(c)
    corte_en = float(c.ruta_corte.read_text())
    c.ruta_estado.parent.mkdir(parents=True, exist_ok=True)
    c.ruta_estado.write_text(json.dumps(
        {"estado": "cortado", "corte_en_epoch": corte_en, "corte_ms": 1234, "de_la_corrida_anterior": True}))
    ff = Servicio("ffmpeg", py(DORMIR), listo=lambda: True, log=tmp_path / "ffmpeg.log")
    pod = pod_de(tmp_path, [ff], cfg=c)
    hilo, resultado = arrancar_en_hilo(pod)
    try:
        # Espera a que el pod REESCRIBA el estado: el archivo que dejó la prueba ya dice «cortado» y, leído
        # antes de tiempo, haría pasar la prueba aunque el arranque pisara la medición.
        assert esperar(lambda: "de_la_corrida_anterior" not in estado_del_pod(c)
                       and estado_del_pod(c).get("estado") == "cortado"), "el pod no reescribió su estado"
        estado = estado_del_pod(c)
        assert estado["corte_en_epoch"] == corte_en
        assert estado["corte_ms"] == 1234, \
            f"el reinicio pisó la medición del corte: corte_ms={estado['corte_ms']}"
        assert not ff.vivo(), "el pod transmitió pese a haber un corte pedido"
    finally:
        parar_y_esperar(pod, hilo)
    assert resultado["codigo"] == arranque.SALIDA_OK


def test_en_un_corte_ffmpeg_se_detiene_primero(tmp_path):
    """Review del #112: detener primero al Conductor (su gracia) dejaba a FFmpeg mandando
    segundos de más; en un corte, FFmpeg es la primera pieza que se detiene."""
    c = cfg(tmp_path)
    orden = []

    class Grabador(Servicio):
        def detener(self, *a, **kw):
            orden.append(self.nombre)
            return super().detener(*a, **kw)

    servicios = [Grabador("ffmpeg", py(DORMIR), listo=lambda: True),
                 Grabador("conductor", py(DORMIR), listo=lambda: True)]   # el orden real: FFmpeg antes que el Conductor
    pod = pod_de(tmp_path, servicios, cfg=c)
    for s in servicios:
        s.iniciar()
    pod._cortado = True
    pod.detener()
    assert orden[0] == "ffmpeg", f"en un corte FFmpeg va primero, no {orden}"


def test_cortar_no_depender_de_que_el_resto_de_la_configuracion_valide(tmp_path, monkeypatch):
    """Review del #112: `vtshow pod cortar` es un botón de emergencia: con un destino
    inválido en el entorno (la configuración completa no validaría) igual deja el archivo."""
    from vtshow.pod import cli
    monkeypatch.setenv("VTSHOW_POD_EJECUCION", str(tmp_path / "run"))
    monkeypatch.setenv("VTSHOW_POD_DESTINO", "rtmps://publico.example/en-vivo")
    assert cli.cmd_cortar(None) == 0
    assert (tmp_path / "run" / "corte").exists()


def test_el_corte_vive_en_su_carpeta_si_hay_una_declarada(tmp_path, monkeypatch):
    """Re-review del #112: el archivo `corte` va a un volumen (`VTSHOW_POD_CORTE_DIR`)
    para poder quitarlo con el contenedor detenido. Pedir y quitar el corte con solo
    las carpetas del entorno tiene que caer en ESE archivo, no en el de ejecución."""
    from vtshow.pod import arranque, cli
    monkeypatch.setenv("VTSHOW_POD_EJECUCION", str(tmp_path / "run"))
    monkeypatch.setenv("VTSHOW_POD_CORTE_DIR", str(tmp_path / "volumen"))
    c = arranque.config_solo_ejecucion()
    assert c.ruta_corte == tmp_path / "volumen" / "corte"
    assert cli.cmd_cortar(None) == 0
    assert (tmp_path / "volumen" / "corte").exists()
    assert not (tmp_path / "run" / "corte").exists()
    assert cli.cmd_reanudar(None) == 0
    assert not (tmp_path / "volumen" / "corte").exists()


def test_el_comando_cortar_deja_el_archivo(tmp_path, monkeypatch):
    """`vtshow pod cortar`: deja el archivo con el epoch y no habla con nadie más."""
    from vtshow.pod import cli
    monkeypatch.setenv("VTSHOW_POD_EJECUCION", str(tmp_path / "run"))
    assert cli.cmd_cortar(None) == 0
    ruta = Path(tmp_path / "run" / "corte")
    assert ruta.exists() and float(ruta.read_text()) > 0
