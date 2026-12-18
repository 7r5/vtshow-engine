"""La PC de la cocina: candado, procesos vivos, «¿avanza?» y diario."""
import os
import subprocess
import sys
import time

import psutil
import pytest

from vtshow.cocina.pc import (CPU_MINIMO_S, Candado, ConfigPC, Diario, DiarioDanado, Proceso, Pulso, cocinas_vivas, leer_cola,
                              sondear, ultima_actividad, ultimo_json)

from cocina_comun import AQUI, OtroConElCandado, config, esperar


def hijo(codigo: str, *extra):
    p = subprocess.Popen([sys.executable, "-c", codigo, *extra], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p, Proceso(p.pid, psutil.Process(p.pid).create_time(), p)


@pytest.fixture
def hijos():
    vivos = []
    yield vivos
    for p in vivos:
        p.kill()
        p.wait()


def test_el_candado_deja_pasar_a_una_sola_cocina(tmp_path):
    ruta = tmp_path / "estado" / "cocina.lock"
    a = Candado(ruta)
    assert a.tomar() and a.tomar(), "tomarlo dos veces seguidas es lo mismo"
    a.soltar()
    with OtroConElCandado(ruta):
        assert not Candado(ruta).tomar()
    c = Candado(ruta)
    assert c.tomar()
    c.soltar()


def test_el_candado_lo_suelta_el_sistema_si_el_dueno_muere(tmp_path):
    ruta = tmp_path / "cocina.lock"
    otro = OtroConElCandado(ruta)
    otro.__enter__()
    assert not Candado(ruta).tomar()
    otro.p.kill()
    otro.p.wait()
    c = Candado(ruta)
    assert c.tomar(), "muerto el dueño, el candado queda libre: nada se atora por un crash"
    c.soltar()


def test_ve_las_cocinas_vivas_por_el_nombre_de_su_script_y_no_se_confunde_consigo_misma(hijos):
    p, _ = hijo("import time; time.sleep(60)", "cocina_completa.py", "12", "https://x")
    hijos.append(p)
    esperar(lambda: any(pid == p.pid for pid, _ in cocinas_vivas(["cocina_completa.py"])))
    assert [pid for pid, _ in cocinas_vivas(["cocina_completa.py"], excepto={p.pid})] == []
    assert cocinas_vivas(["producir_pc.py"]) == []
    assert all(pid != os.getpid() for pid, _ in cocinas_vivas(["pytest", "python", "python3"]))


def test_un_proceso_se_reconoce_por_su_pid_y_su_hora_de_inicio(hijos):
    p, proc = hijo("import time; time.sleep(60)")
    hijos.append(p)
    adoptado = Proceso(p.pid, proc.inicio)                          # como lo ve un adaptador que se reinició
    assert proc.viva() and adoptado.viva()
    assert not Proceso(p.pid, proc.inicio - 3600).viva(), "un pid reutilizado por otro proceso no cuenta"
    adoptado.matar()
    p.wait(timeout=10)
    assert not adoptado.viva() and not proc.viva()


def test_matar_la_cocina_mata_tambien_a_lo_que_lanzo(hijos):
    p, proc = hijo("import subprocess, sys, time; n = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
                   "print(n.pid, flush=True); time.sleep(60)")
    hijos.append(p)
    esperar(lambda: len(psutil.Process(p.pid).children()) == 1)
    nieto = psutil.Process(p.pid).children()[0].pid
    proc.matar()
    esperar(lambda: not psutil.pid_exists(nieto) or psutil.Process(nieto).status() == psutil.STATUS_ZOMBIE)


def test_avanza_si_gasta_cpu_escribe_o_crea_archivos_y_no_si_se_cuelga(tmp_path, hijos):
    salida = tmp_path / "salida.log"
    salida.write_text("x")
    trabajo = tmp_path / "trabajo"
    trabajo.mkdir()
    p, proc = hijo("import time; time.sleep(60)")
    hijos.append(p)
    ahora = [0.0]
    pulso = Pulso(proc, salida, [trabajo], sin_progreso_s=100, reloj=lambda: ahora[0])
    assert pulso.avanza()                                           # la primera lectura es la base
    ahora[0] = 99
    assert pulso.avanza(), "todavía dentro del plazo"
    ahora[0] = 101
    assert not pulso.avanza(), "sin CPU, sin salida y sin archivos nuevos por más del plazo: no avanza"
    with open(salida, "a") as f:
        f.write("y")
    assert pulso.avanza(), "salida nueva = avanza, y el plazo vuelve a contar desde ahí"
    ahora[0] = 150
    assert pulso.avanza()
    (trabajo / "audio.m4a").write_text("nuevo")
    ahora[0] = 205
    assert pulso.avanza(), "un archivo nuevo en su carpeta también"
    ahora[0] = 400
    assert not pulso.avanza()


def test_gastar_cpu_es_avanzar(tmp_path, hijos):
    p, proc = hijo("while True: pass")
    hijos.append(p)
    ahora = [0.0]
    pulso = Pulso(proc, tmp_path / "no-hay.log", [tmp_path / "no-hay"], sin_progreso_s=5, reloj=lambda: ahora[0])
    assert pulso.avanza()
    for t in (10, 20, 30):
        # Esperar a que el hijo gaste de verdad lo que cuenta como avanzar, no un tiempo fijo: con la máquina cargada (las
        # pruebas corren en paralelo) un hijo que da vueltas recibe menos CPU y 0.7 s no le alcanzaban para CPU_MINIMO_S.
        antes = proc.cpu_s()
        esperar(lambda: proc.cpu_s() - antes >= CPU_MINIMO_S + 0.1, timeout=30)
        ahora[0] = t
        assert pulso.avanza()


def test_el_diario_se_escribe_completo_o_no_se_escribe(tmp_path):
    d = Diario(tmp_path / "estado" / "trabajo.json")
    assert d.leer() is None
    d.guardar({"trabajo_id": 3, "titulo": "Canción ñandú"})
    assert d.leer() == {"trabajo_id": 3, "titulo": "Canción ñandú"} and not list((tmp_path / "estado").glob(".*"))
    d.borrar()
    assert d.leer() is None
    d.ruta.write_text("{truncado")
    with pytest.raises(DiarioDanado):
        d.leer()
    d.ruta.write_text("[1, 2]")
    assert d.leer() is None


def test_el_ultimo_json_es_el_resultado_y_no_una_linea_de_avance():
    texto = '{"etapa": "decode"}\nruido\n{"ok": true, "bpm": 90}\n{"etapa": "extra"}\nTraceback...\n'
    assert ultimo_json(texto, "ok") == {"ok": True, "bpm": 90}
    assert ultimo_json(texto)["etapa"] == "extra"
    assert ultimo_json("nada de json\n{roto", "ok") == {} and ultimo_json("", "ok") == {}


def test_leer_la_cola_de_un_log_enorme_no_lo_carga_entero(tmp_path):
    log = tmp_path / "x.log"
    log.write_bytes(b"a" * 1_000_000 + "\n{\"ok\": true}\n".encode())
    cola = leer_cola(log, 1000)
    assert len(cola) <= 1000 and ultimo_json(cola, "ok") == {"ok": True}
    assert leer_cola(tmp_path / "no-existe.log") == ""


def test_la_configuracion_se_lee_de_un_yaml_y_rechaza_lo_que_no_conoce(tmp_path):
    ruta = tmp_path / "cocina-pc.yaml"
    base = f"api: http://nas:8770/\nscript: {tmp_path}/c.py\ntrabajo: {tmp_path}/t\ncanciones: {tmp_path}/c\n" \
           f"con_nombre: {tmp_path}/n\nestado: {tmp_path}/e\nguia: '{{trabajo}}/cancion-{{kid}}/g.wav'\n"
    ruta.write_text(base, encoding="utf-8")
    cfg = ConfigPC.desde_yaml(ruta)
    assert cfg.api == "http://nas:8770" and cfg.kid(7) == 1007 and cfg.token_env == "VTSHOW_TOKEN_COCINA"
    assert str(cfg.ruta_guia(1007)).endswith("t/cancion-1007/g.wav") or str(cfg.ruta_guia(1007)).endswith("t\\cancion-1007\\g.wav")
    for malo in ("token: vts_secreto\n", "api: nas\n", "latido_cada_s: 45\n"):
        ruta.write_text(base.replace("api: http://nas:8770/\n", "") + (malo if malo.startswith("api") else "api: http://x\n" + malo))
        with pytest.raises(Exception):
            ConfigPC.desde_yaml(ruta)
    config(tmp_path)    # y la de las pruebas es válida


# ── lo que NO se puede mirar (una cocina lanzada por SSH como administrador, en otra sesión) ──────────

class ProcesoCiego:
    """Un proceso de otro nivel de permisos: se ve que existe y cómo se llama, no su línea de comando."""

    def __init__(self, pid, nombre):
        self.pid, self.info = pid, {"pid": pid, "name": nombre}

    def cmdline(self):
        raise psutil.AccessDenied(self.pid)

    def status(self):
        return psutil.STATUS_RUNNING


class ProcesoQueMurio(ProcesoCiego):
    def cmdline(self):
        raise psutil.NoSuchProcess(self.pid)


def solo_estos(monkeypatch, *procesos):
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None, ad_value=None: iter(procesos))


def procesos_ciegos_en(monkeypatch, *nombres):
    """Solo se ven procesos de otro nivel de permisos (como una cocina por SSH como administrador)."""
    solo_estos(monkeypatch, *[ProcesoCiego(900_000 + i, n) for i, n in enumerate(nombres)])


def archivo_de_hace(carpeta, segundos):
    carpeta.mkdir(parents=True, exist_ok=True)
    f = carpeta / "parte.wav"
    f.write_bytes(b"x")
    t = time.time() - segundos
    os.utime(f, (t, t))
    return f


def test_un_python_que_no_se_puede_mirar_con_la_carpeta_de_trabajo_moviendose_cuenta_como_cocina(tmp_path, monkeypatch):
    archivo_de_hace(tmp_path / "trabajo", 30)
    solo_estos(monkeypatch, ProcesoCiego(4242, "python.exe"))
    s = sondear(["cocina_completa.py"], carpetas=[tmp_path / "trabajo"], ventana_s=900)
    assert s.vivas == [] and [pid for pid, _ in s.ciegos] == [4242]
    assert s.sospechosa and s.ocupada
    assert 25 < s.ajena_hace_s < 40
    [(pid, texto)] = cocinas_vivas(["cocina_completa.py"], carpetas=[tmp_path / "trabajo"], ventana_s=900)
    assert pid == 4242 and "no puedo mirar" in texto and "otra sesión" in texto


def test_un_python_ciego_con_la_carpeta_quieta_no_bloquea_pero_se_dice(tmp_path, monkeypatch):
    archivo_de_hace(tmp_path / "trabajo", 1000)
    solo_estos(monkeypatch, ProcesoCiego(4242, "python.exe"))
    s = sondear(["cocina_completa.py"], carpetas=[tmp_path / "trabajo"], ventana_s=900)
    assert not s.ocupada and len(s.ciegos) == 1, "un python administrador cualquiera no frena la cocina para siempre"
    archivo_de_hace(tmp_path / "trabajo", 899)
    assert sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900).ocupada, "dentro del plazo sí"
    archivo_de_hace(tmp_path / "trabajo", 901)
    assert not sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900).ocupada, "pasado el plazo ya no"


def test_lo_que_no_es_un_interprete_o_no_se_ve_no_es_sospechoso(tmp_path, monkeypatch):
    archivo_de_hace(tmp_path / "trabajo", 5)
    for nombre in ("svchost.exe", "explorer.exe", "ffmpeg.exe"):
        solo_estos(monkeypatch, ProcesoCiego(7, nombre))
        assert not sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900).ocupada, nombre
    solo_estos(monkeypatch, ProcesoQueMurio(8, "python.exe"))
    s = sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900)
    assert s.ciegos == [] and not s.ocupada, "un proceso que murió a mitad del recorrido no es «ciego»"
    for nombre in ("python3.13", "Python.exe", "pythonw.exe", "py.exe"):
        solo_estos(monkeypatch, ProcesoCiego(9, nombre))
        assert sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900).ocupada, nombre


def test_lo_que_se_movio_antes_de_que_esta_instancia_terminara_lo_suyo_no_es_ajeno(tmp_path, monkeypatch):
    archivo_de_hace(tmp_path / "trabajo", 30)
    solo_estos(monkeypatch, ProcesoCiego(4242, "python.exe"))
    assert not sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900, desde=time.time() - 10).ocupada
    assert sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900, desde=time.time() - 100).ocupada
    # un margen de 2 s para la diferencia entre el reloj y la hora de los archivos:
    assert not sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900, desde=time.time() - 31).ocupada
    assert sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900, desde=time.time() - 40).ocupada


def test_sin_procesos_ciegos_la_actividad_de_la_carpeta_no_importa(tmp_path, monkeypatch):
    archivo_de_hace(tmp_path / "trabajo", 1)
    solo_estos(monkeypatch)
    s = sondear(["x"], carpetas=[tmp_path / "trabajo"], ventana_s=900)
    assert s.ajena_hace_s is not None and not s.sospechosa and not s.ocupada, "alguien copiando archivos no es una cocina"


def test_ultima_actividad_es_el_archivo_mas_reciente_y_cero_si_no_hay(tmp_path):
    assert ultima_actividad([tmp_path / "no-existe"]) == 0.0
    archivo_de_hace(tmp_path / "a" / "b", 500)
    archivo_de_hace(tmp_path / "c", 50)
    assert 40 < time.time() - ultima_actividad([tmp_path / "a", tmp_path / "c"]) < 60


def test_una_cocina_que_si_se_ve_ocupa_la_pc_aunque_la_carpeta_este_quieta(tmp_path, hijos):
    p, _ = hijo("import time; time.sleep(60)", "cocina_completa.py", "12", "https://x")
    hijos.append(p)
    esperar(lambda: sondear(["cocina_completa.py"]).vivas)
    s = sondear(["cocina_completa.py"], carpetas=[tmp_path], ventana_s=900)
    assert s.ocupada and not s.sospechosa and [pid for pid, _ in s.lista()] == [p.pid]
    assert not sondear(["producir_pc.py"], carpetas=[tmp_path], ventana_s=900).ocupada
