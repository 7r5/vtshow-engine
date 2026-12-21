"""Las lecturas del medidor, cada una contra archivos y servidores de muestra, y su bucle contra un pod falso."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pod_comun import FuentesFalsas, posix, requiere
from vtshow.pod import medir
from vtshow.pod.config import Config
from vtshow.reloj import HORA, MINUTO, SEGUNDO, RelojFalso

MB = 1024 * 1024


# ── cgroup ──────────────────────────────────────────────────────────

def cgroup_v2(raiz: Path, *, uso=800 * MB, inactivo=300 * MB, cpu=12_345_678):
    raiz.mkdir(parents=True, exist_ok=True)
    (raiz / "memory.current").write_text(f"{uso}\n")
    (raiz / "memory.stat").write_text(f"anon 1000\nanon_thp 4096\nfile 2000\nkernel 70\nshmem 300\ninactive_file {inactivo}\nactive_file 5\n")
    (raiz / "cpu.stat").write_text(f"usage_usec {cpu}\nuser_usec 1\nsystem_usec 2\nnr_periods 0\n")
    return raiz


def cgroup_v1(raiz: Path, *, uso=800 * MB, inactivo=300 * MB, cpu_ns=12_345_678_000):
    (raiz / "memory").mkdir(parents=True, exist_ok=True)
    (raiz / "cpuacct").mkdir(parents=True, exist_ok=True)
    (raiz / "memory" / "memory.usage_in_bytes").write_text(f"{uso}\n")
    (raiz / "memory" / "memory.stat").write_text(f"cache 1\ntotal_rss 1000\ntotal_cache 2000\ntotal_shmem 300\n"
                                                 f"total_inactive_file {inactivo}\ntotal_active_file 5\ntotal_rss_huge 8192\n")
    (raiz / "cpuacct" / "cpuacct.usage").write_text(f"{cpu_ns}\n")
    return raiz


def verificar_la_memoria_no_cuenta_la_cache_inactiva(tmp_path):
    """Lo que muestra `docker stats`: uso − caché inactiva de archivos. Sin restarla, los logs y el stream inflan la gráfica."""
    v2 = medir.leer_cgroup(str(cgroup_v2(tmp_path / "v2", uso=800 * MB, inactivo=300 * MB)))
    assert v2["mem_bytes"] == 500 * MB
    v1 = medir.leer_cgroup(str(cgroup_v1(tmp_path / "v1", uso=800 * MB, inactivo=300 * MB)))
    assert v1["mem_bytes"] == 500 * MB


def test_cgroup_v2(tmp_path):
    r = medir.leer_cgroup(str(cgroup_v2(tmp_path)))
    assert r == {"version": 2, "cpu_us": 12_345_678, "mem_bytes": 500 * MB,
                 "detalle": {"anon": 1000, "archivo": 2000, "compartida": 300, "archivo_activo": 5, "archivo_inactivo": 300 * MB,
                             "nucleo": 70, "anon_thp": 4096}}


def test_cgroup_v1(tmp_path):
    r = medir.leer_cgroup(str(cgroup_v1(tmp_path)))
    assert r == {"version": 1, "cpu_us": 12_345_678, "mem_bytes": 500 * MB,
                 "detalle": {"anon": 1000, "archivo": 2000, "compartida": 300, "archivo_activo": 5, "archivo_inactivo": 300 * MB,
                             "anon_thp": 8192}}


def test_el_desglose_omite_lo_que_el_cgroup_no_trae(tmp_path):
    raiz = cgroup_v2(tmp_path)
    (raiz / "memory.stat").write_text(f"anon 7\ninactive_file {300 * MB}\n")
    r = medir.leer_cgroup(str(raiz))
    assert r["detalle"] == {"anon": 7, "archivo_inactivo": 300 * MB} and r["mem_bytes"] == 500 * MB
    (raiz / "memory.stat").write_text(f"anon 7\ninactive_file {300 * MB}\nbasura sin número\n")   # roto: sin desglose, y la memoria igual
    r = medir.leer_cgroup(str(raiz))
    assert r["detalle"] == {} and r["mem_bytes"] == 500 * MB


def test_la_memoria_de_trabajo_no_cuenta_la_cache_inactiva(tmp_path):
    verificar_la_memoria_no_cuenta_la_cache_inactiva(tmp_path)


def test_el_inactivo_mayor_que_el_uso_no_da_memoria_negativa(tmp_path):
    assert medir.leer_cgroup(str(cgroup_v2(tmp_path, uso=10 * MB, inactivo=50 * MB)))["mem_bytes"] == 0


def test_sin_cgroup_o_con_archivos_rotos_regresa_none(tmp_path):
    assert medir.leer_cgroup(str(tmp_path / "nada")) is None
    raiz = cgroup_v2(tmp_path / "roto")
    (raiz / "cpu.stat").write_text("nada util\n")
    assert medir.leer_cgroup(str(raiz)) is None
    (raiz / "cpu.stat").write_text("usage_usec abc\n")
    assert medir.leer_cgroup(str(raiz)) is None


def test_el_cgroup_real_del_sandbox_se_lee_o_no_hay():
    r = medir.leer_cgroup()
    assert r is None or (r["version"] in (1, 2) and r["cpu_us"] >= 0 and r["mem_bytes"] >= 0)


# ── /proc ───────────────────────────────────────────────────────────

def proceso(proc: Path, pid: int, comm: str, ppid: int, ticks=(0, 0), rss_paginas=100):
    d = proc / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    # campos después de «)»: 0 estado, 1 ppid, … 11 utime, 12 stime, … 21 rss (páginas)
    campos = ["S", str(ppid)] + ["0"] * 9 + [str(ticks[0]), str(ticks[1])] + ["0"] * 8 + [str(rss_paginas)] + ["0"] * 5
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(campos) + "\n")


@posix
def test_los_procesos_se_agrupan_por_programa(tmp_path):
    pagina = os.sysconf("SC_PAGE_SIZE")
    proceso(tmp_path, 1, "tini", 0, (1, 1))
    proceso(tmp_path, 10, "chromium", 1, (100, 50), 1000)
    proceso(tmp_path, 11, "chrome", 10, (30, 20), 500)
    proceso(tmp_path, 12, "ffmpeg", 1, (400, 100), 200)
    proceso(tmp_path, 13, "Xvfb", 1, (10, 5), 50)
    proceso(tmp_path, 14, "pulseaudio", 1, (3, 2), 60)
    (tmp_path / "self").mkdir()                                           # no es un pid
    (tmp_path / "99").mkdir()                                             # murió a la mitad de la lectura: sin stat
    g = medir.leer_procesos(str(tmp_path))
    assert g["chromium"] == {"n": 2, "cpu_ticks": 200, "rss_bytes": 1500 * pagina}
    assert g["ffmpeg"] == {"n": 1, "cpu_ticks": 500, "rss_bytes": 200 * pagina}
    assert g["xvfb"]["n"] == 1 and g["pulseaudio"]["n"] == 1 and g["otros"]["n"] == 1


@posix
def test_un_programa_con_parentesis_en_el_nombre_se_lee_bien(tmp_path):
    proceso(tmp_path, 5, "Web Content) (x", 1, (7, 3), 10)
    assert medir.leer_procesos(str(tmp_path))["otros"]["cpu_ticks"] == 10


def smaps(proc: Path, pid: int, kb: int):
    (proc / str(pid) / "smaps_rollup").write_text(f"55e0-7ffd [rollup]\nRss:              9999 kB\nAnonymous:         9999 kB\n"
                                                  f"AnonHugePages:  {kb:8d} kB\nShmemPmdMapped:       0 kB\n")


def verificar_los_procesos_traen_la_memoria_que_esta_en_paginas_enormes(tmp_path):
    """FFmpeg con 135 MB en páginas enormes (el archivo da kB); Chromium suma los de todos sus procesos; sin archivo, sin dato."""
    proceso(tmp_path, 10, "chromium", 1, (1, 1), 1000)
    proceso(tmp_path, 11, "chrome", 10, (1, 1), 500)
    proceso(tmp_path, 12, "ffmpeg", 1, (4, 1), 200)
    proceso(tmp_path, 13, "Xvfb", 1, (1, 1), 50)                              # sin smaps_rollup (otro usuario, kernel sin él)
    smaps(tmp_path, 10, 0)
    smaps(tmp_path, 11, 2048)
    smaps(tmp_path, 12, 135 * 1024)
    g = medir.leer_procesos(str(tmp_path))
    assert g["ffmpeg"].get("thp_bytes") == 135 * MB, g
    assert g["chromium"].get("thp_bytes") == 2 * MB, g
    assert "thp_bytes" not in g["xvfb"], g
    (tmp_path / "13" / "smaps_rollup").write_text("AnonHugePages: mucho kB\n")           # roto: sin dato, y lo demás igual
    assert "thp_bytes" not in medir.leer_procesos(str(tmp_path))["xvfb"]


@posix
def test_los_procesos_traen_la_memoria_que_esta_en_paginas_enormes(tmp_path):
    verificar_los_procesos_traen_la_memoria_que_esta_en_paginas_enormes(tmp_path)


def verificar_el_vmstat_da_lo_que_hace_khugepaged(tmp_path):
    (tmp_path / "vmstat").write_text("nr_free_pages 5\nnr_anon_transparent_hugepages 48\nthp_fault_alloc 137\n"
                                     "thp_collapse_alloc 10\nthp_collapse_alloc_failed 3\nthp_split_page 1\n")
    assert medir.leer_vmstat_thp(str(tmp_path / "vmstat")) == {"colapsos": 10, "fallos": 137, "paginas": 48}
    (tmp_path / "otro").write_text("nr_free_pages 5\nthp_collapse_alloc 7\n")          # lo que falte se omite
    assert medir.leer_vmstat_thp(str(tmp_path / "otro")) == {"colapsos": 7}
    (tmp_path / "roto").write_text("thp_collapse_alloc muchos\n")
    assert medir.leer_vmstat_thp(str(tmp_path / "roto")) == {}
    assert medir.leer_vmstat_thp(str(tmp_path / "no_existe")) == {}


def test_el_vmstat_da_lo_que_hace_khugepaged(tmp_path):
    verificar_el_vmstat_da_lo_que_hace_khugepaged(tmp_path)


def verificar_la_configuracion_de_paginas_enormes_dice_el_modo_elegido(tmp_path):
    r = tmp_path / "thp"
    (r / "khugepaged").mkdir(parents=True)
    (r / "enabled").write_text("always [madvise] never\n")
    (r / "defrag").write_text("always defer defer+madvise madvise [never]\n")
    (r / "khugepaged" / "scan_sleep_millisecs").write_text("10000\n")
    (r / "khugepaged" / "pages_to_scan").write_text("4096\n")
    assert medir.leer_thp(str(r)) == {"modo": "madvise", "defrag": "never", "khugepaged_pausa_ms": 10000, "khugepaged_paginas": 4096}
    (r / "defrag").unlink()
    (r / "khugepaged" / "pages_to_scan").write_text("nada\n")
    assert medir.leer_thp(str(r)) == {"modo": "madvise", "khugepaged_pausa_ms": 10000}      # lo que falte o esté roto se omite
    assert medir.leer_thp(str(tmp_path / "no_existe")) == {}


def test_la_configuracion_de_paginas_enormes_dice_el_modo_elegido(tmp_path):
    verificar_la_configuracion_de_paginas_enormes_dice_el_modo_elegido(tmp_path)


def test_la_fuente_real_lee_el_vmstat_del_sistema(monkeypatch):
    monkeypatch.setattr(medir, "leer_vmstat_thp", lambda: {"colapsos": 123})
    assert medir.FuentesReales(Config(), "rtmp://x/y", None, "y").thp() == {"colapsos": 123}


@posix
def test_la_medicion_y_lo_que_lanza_no_cuentan_como_pod(tmp_path):
    verificar_la_medicion_no_cuenta_como_pod(tmp_path)


def verificar_la_medicion_no_cuenta_como_pod(tmp_path):
    proceso(tmp_path, 1, "tini", 0)
    proceso(tmp_path, 20, "python3", 1, (50, 50))                         # el medidor
    proceso(tmp_path, 21, "ffprobe", 20, (500, 500))                      # lo que lanzó…
    proceso(tmp_path, 22, "ffmpeg", 21, (500, 500))                       # …y lo que lanzó eso
    proceso(tmp_path, 30, "ffmpeg", 1, (400, 100))                        # el FFmpeg del pod sí cuenta
    g = medir.leer_procesos(str(tmp_path), excluir_desde=20)
    assert g["ffmpeg"] == {"n": 1, "cpu_ticks": 500, "rss_bytes": 100 * os.sysconf("SC_PAGE_SIZE")}
    assert "python" not in g and g["otros"]["n"] == 1


def proceso_renderer(proc: Path, pid: int, comm: str, ppid: int, destinos: list[str], *, renderer=True, cmdline: bytes | None = None):
    proceso(proc, pid, comm, ppid)
    d = proc / str(pid)
    (d / "cmdline").write_bytes(cmdline if cmdline is not None else
                                (b"chromium\0--type=renderer\0" if renderer else b"chromium\0--type=browser\0"))
    fd = d / "fd"
    fd.mkdir()
    for i, destino in enumerate(destinos):
        os.symlink(destino, fd / str(i))


@posix
def test_los_descriptores_solo_cuentan_los_del_renderer_y_por_tipo(tmp_path):
    """La fuga del #19: el medidor cuenta los fd del renderer (`--type=renderer`), clasificados, y no los del navegador."""
    proceso_renderer(tmp_path, 10, "chromium", 1, ["/memfd:xyz (deleted)", "socket:[123]", "socket:[124]", "/dev/shm/chromium.1"])
    proceso_renderer(tmp_path, 11, "chrome", 10, ["pipe:[9]", "/datos/arte/capa.png"])
    proceso_renderer(tmp_path, 12, "chromium", 1, ["socket:[999]"], renderer=False)          # el navegador: no cuenta
    proceso(tmp_path, 13, "ffmpeg", 1)                                                        # sin cmdline: no cuenta ni rompe
    g = medir.leer_procesos(str(tmp_path))
    assert g["chromium"]["descriptores_renderer"] == 6, g
    assert g["chromium"]["descriptores_renderer_por_tipo"] == {"memfd_shm": 2, "sockets": 2, "pipes": 1, "archivos": 1}, g
    assert "descriptores_renderer" not in g["ffmpeg"], g


@posix
def test_el_renderer_del_zygote_con_cmdline_separada_por_espacios_si_cuenta(tmp_path):
    """Los renderer reales salen del zygote y reescriben su título con setproctitle: su cmdline es una
    sola cadena separada por espacios (sin \\0 entre los argumentos), y aun así sus fd cuentan."""
    proceso_renderer(tmp_path, 10, "chromium", 1, ["socket:[123]", "/dev/shm/chromium.1"],
                     cmdline=b"/usr/lib/chromium/chromium --type=renderer --crashpad-handler-pid=7\0")
    g = medir.leer_procesos(str(tmp_path))
    assert g["chromium"]["descriptores_renderer"] == 2, g
    assert g["chromium"]["descriptores_renderer_por_tipo"] == {"sockets": 1, "memfd_shm": 1}, g


@posix
def test_un_fd_que_no_se_puede_leer_no_se_suma_como_cero(tmp_path):
    """Si `/proc/<pid>/fd` no se puede leer, ese renderer no se suma: ni contamina el total de los
    demás ni, si es el único, deja un 0 que el informe mostraría como «0 → 0» escondiendo la fuga."""
    proceso_renderer(tmp_path, 10, "chromium", 1, ["socket:[123]", "socket:[124]"])
    proceso_renderer(tmp_path, 11, "chrome", 10, [])          # renderer sin carpeta fd legible…
    (tmp_path / "11" / "fd").rmdir()                          # …(murió o sin permiso): no se suma
    g = medir.leer_procesos(str(tmp_path))
    assert g["chromium"]["descriptores_renderer"] == 2, g
    assert medir.descriptores_de_un_proceso(tmp_path / "11" / "fd") is None
    solo = tmp_path / "solo"
    proceso_renderer(solo, 20, "chromium", 1, [])
    (solo / "20" / "fd").rmdir()
    g2 = medir.leer_procesos(str(solo))
    assert "descriptores_renderer" not in g2["chromium"], g2     # sin dato, no un 0 inventado


@posix
def test_sin_renderer_no_hay_dato_de_descriptores(tmp_path):
    proceso(tmp_path, 10, "chromium", 1)
    g = medir.leer_procesos(str(tmp_path))
    assert "descriptores_renderer" not in g["chromium"], g


def test_el_grupo_sale_del_nombre_del_programa():
    assert [medir.grupo_de(n) for n in ("chromium", "chrome", "ffmpeg", "Xvfb", "pulseaudio", "mediamtx", "python3.12", "vtshow", "sleep")] == \
           ["chromium", "chromium", "ffmpeg", "xvfb", "pulseaudio", "mediamtx", "python", "python", "otros"]


@posix
def test_la_cpu_propia_cuenta_hijos_terminados():
    antes = medir.cpu_propia_us()
    subprocess.run([sys.executable, "-c", "sum(i*i for i in range(3_000_000))"], check=True)
    assert medir.cpu_propia_us() - antes > 50_000


# ── estado del pod y MediaMTX ───────────────────────────────────────

def test_el_estado_del_pod_se_lee_o_es_none(tmp_path):
    ruta = tmp_path / "pod.json"
    assert medir.leer_estado_pod(ruta) is None
    ruta.write_text("{ cortado")
    assert medir.leer_estado_pod(ruta) is None
    ruta.write_text('{"estado": "transmitiendo"}')
    assert medir.leer_estado_pod(ruta) == {"estado": "transmitiendo"}


class ApiFalsa:
    """Un MediaMTX de mentira: responde lo que se le ponga en `respuestas[ruta]`."""

    def __init__(self, respuestas):
        resp = respuestas

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                cuerpo = resp.get(self.path)
                if cuerpo is None:
                    self.send_response(404); self.end_headers(); return
                datos = json.dumps(cuerpo).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(datos)

            def log_message(self, *a):
                pass
        self.servidor = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.servidor.server_port}"
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def cerrar(self):
        self.servidor.shutdown(); self.servidor.server_close()


@pytest.fixture
def api():
    creadas = []

    def hacer(respuestas):
        a = ApiFalsa(respuestas); creadas.append(a); return a
    yield hacer
    for a in creadas:
        a.cerrar()


def test_mediamtx_nuevo_y_viejo(api):
    nuevo = api({"/v3/paths/get/escena": {"ready": True, "readyTime": "2026-12-17T01:00:00Z", "inboundBytes": 5000,
                                           "readers": [{}, {}], "inboundFramesInError": 3}})
    assert medir.leer_mediamtx(nuevo.url, "escena") == {"listo": True, "listo_desde": "2026-12-17T01:00:00Z", "bytes": 5000,
                                                         "lectores": 2, "fotogramas_con_error": 3}
    v122 = api({"/v3/paths/get/escena": {"online": True, "onlineTime": "2026-12-17T01:00:00Z", "ready": False, "readyTime": None,
                                          "inboundBytes": 5, "readerCount": 0}})
    assert medir.leer_mediamtx(v122.url, "escena")["listo"] is True              # manda el nombre nuevo
    assert medir.leer_mediamtx(v122.url, "escena")["listo_desde"] == "2026-12-17T01:00:00Z"
    viejo = api({"/v3/paths/get/escena": {"ready": False, "bytesReceived": 77, "readerCount": 1}})
    r = medir.leer_mediamtx(viejo.url, "escena")
    assert r["listo"] is False and r["bytes"] == 77 and r["lectores"] == 1


def test_mediamtx_sin_la_ruta_o_caido_da_error_no_excepcion(api):
    vacio = api({})
    assert "404" in medir.leer_mediamtx(vacio.url, "escena")["error"]
    assert "error" in medir.leer_mediamtx("http://127.0.0.1:1", "escena", timeout=1)
    basura = api({"/v3/paths/get/escena": "no soy un objeto"})
    assert "error" in medir.leer_mediamtx(basura.url, "escena")


def test_la_salud_de_la_escena_trae_si_la_pagina_vive_y_hace_cuanto_reporto(api):
    viva = api({"/v1/salud": {"ok": True, "pagina_viva": True, "pagina_lista": True, "edad_ms": 250}})
    assert medir.leer_salud_escena(viva.url) == {"pagina_viva": True, "pagina_lista": True, "edad_ms": 250}
    muerta = api({"/v1/salud": {"ok": True, "pagina_viva": False, "pagina_lista": False, "edad_ms": 7_742_228}})
    r = medir.leer_salud_escena(muerta.url)
    assert r["pagina_viva"] is False and r["edad_ms"] == 7_742_228      # lo del 17 dic, tal cual (#65)


def test_la_salud_de_la_escena_caida_da_error_no_excepcion(api):
    vacio = api({})
    assert "404" in medir.leer_salud_escena(vacio.url)["error"]
    assert "error" in medir.leer_salud_escena("http://127.0.0.1:1", timeout=1)


# ── ffprobe ─────────────────────────────────────────────────────────

def hacer_flv(ruta, *, audio=True, video=True, ancho=1280, alto=720, fps=30, clave_s=2, segundos=12):
    entradas, mapa = [], []
    if video:
        entradas += ["-f", "lavfi", "-i", f"testsrc=s={ancho}x{alto}:r={fps}:d={segundos}"]
    if audio:
        entradas += ["-f", "lavfi", "-i", f"sine=f=440:r=48000:d={segundos}"]
    codecs = (["-c:v", "libx264", "-preset", "ultrafast", "-g", str(clave_s * fps), "-keyint_min", str(clave_s * fps),
               "-sc_threshold", "0", "-pix_fmt", "yuv420p"] if video else ["-vn"]) + (["-c:a", "aac", "-ar", "48000"] if audio else ["-an"])
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *entradas, *codecs, "-f", "flv", str(ruta)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()
    return str(ruta)


@requiere("ffprobe")
@requiere("ffmpeg")
def test_la_sonda_describe_el_stream_y_sus_fotogramas_clave(tmp_path):
    r = medir.sonda_ffprobe(hacer_flv(tmp_path / "s.flv"), ventana_s=12)
    assert r["ok"], r
    assert r["video"]["codec"] == "h264" and (r["video"]["ancho"], r["video"]["alto"]) == (1280, 720) and r["video"]["fps"] == 30.0
    assert r["audio"] == {"codec": "aac", "frecuencia": 48000, "canales": 1} or r["audio"]["codec"] == "aac"
    assert r["claves_s"] and all(abs(c - 2.0) < 0.05 for c in r["claves_s"]), r["claves_s"]


@requiere("ffprobe")
@requiere("ffmpeg")
def test_la_sonda_nota_un_stream_sin_audio_o_sin_video(tmp_path):
    sin_audio = medir.sonda_ffprobe(hacer_flv(tmp_path / "v.flv", audio=False))
    assert not sin_audio["ok"] and "audio" in sin_audio["error"]
    sin_video = medir.sonda_ffprobe(hacer_flv(tmp_path / "a.flv", video=False))
    assert not sin_video["ok"] and "video" in sin_video["error"]


@requiere("ffprobe")
def test_la_sonda_de_un_stream_que_no_existe_falla_con_motivo(tmp_path):
    r = medir.sonda_ffprobe(str(tmp_path / "nada.flv"))
    assert r["ok"] is False and r["error"]


def test_la_sonda_sin_ffprobe_falla_con_motivo():
    r = medir.sonda_ffprobe("rtmp://x/y", ffprobe="/no/existe/ffprobe")
    assert r["ok"] is False and "ffprobe" in r["error"]


@requiere("ffmpeg")
def test_la_captura_de_pantalla_falla_limpio_sin_pantalla(tmp_path):
    assert medir.capturar(Config(pantalla=":987"), tmp_path / "c" / "0001.jpg") is False


# ── el bucle del medidor, con un pod falso y reloj falso ─────────────

def leer(carpeta, nombre):
    return [json.loads(l) for l in (carpeta / nombre).read_text().splitlines() if l]


def test_el_bucle_deja_lo_pedido_con_la_cadencia_pedida(tmp_path):
    reloj = RelojFalso()
    fuentes = FuentesFalsas(reloj)
    op = medir.Opciones(carpeta=tmp_path, duracion_ms=60 * MINUTO)
    n = medir.correr(op, fuentes, reloj, Config())
    muestras = leer(tmp_path, "muestras.jsonl")
    assert n == len(muestras)
    assert 360 <= len(muestras) <= 363                                    # cada 10 s durante 1 h, más la última
    assert len(leer(tmp_path, "sondas.jsonl")) == 60 // 5 + 1             # al inicio y cada 5 min, más la final
    assert len(leer(tmp_path, "desfases.jsonl")) == 3                     # inicio, 30 min y el de al final
    assert 60 <= len(list((tmp_path / "capturas").glob("*.jpg"))) <= 63
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["perfil"]["ancho"] == 1280 and meta["plan"]["duracion_s"] == 3600 and "clk_tck" in meta


def verificar_cada_muestra_guarda_lo_de_las_paginas_enormes_y_meta_la_configuracion(tmp_path):
    reloj = RelojFalso()
    fuentes = FuentesFalsas(reloj, thp_sistema=lambda t: {"colapsos": int(t // 60), "fallos": 40, "paginas": 48},
                            thp_mb=lambda g, t: 135.0 if g == "ffmpeg" else 0.0)
    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=5 * MINUTO), fuentes, reloj, Config())
    muestras = leer(tmp_path, "muestras.jsonl")
    assert all((m.get("thp") or {}).get("fallos") == 40 for m in muestras), muestras[0]
    assert (muestras[-1].get("thp") or {}).get("colapsos", 0) >= 4 and muestras[-1]["procesos"]["ffmpeg"].get("thp_bytes") == 135 * MB
    assert isinstance(json.loads((tmp_path / "meta.json").read_text()).get("thp"), dict)    # la configuración del kernel, la que haya


def test_cada_muestra_guarda_lo_de_las_paginas_enormes_y_meta_la_configuracion(tmp_path):
    verificar_cada_muestra_guarda_lo_de_las_paginas_enormes_y_meta_la_configuracion(tmp_path)


def test_lo_ultimo_que_se_mide_es_el_desfase_al_final(tmp_path):
    reloj = RelojFalso()
    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=5 * MINUTO), FuentesFalsas(reloj, desfase=lambda t: 0.0 if t < 200 else 77.0),
                 reloj, Config())
    assert leer(tmp_path, "desfases.jsonl")[-1]["desfase_ms"] == 77.0


def verificar_solo_la_lectura_final_va_marcada_y_con_mas_pares(tmp_path):
    reloj = RelojFalso()
    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=60 * MINUTO), FuentesFalsas(reloj), reloj, Config())
    filas = leer(tmp_path, "desfases.jsonl")
    assert [f.get("final", False) for f in filas] == [False, False, True], filas
    assert [f.get("pares") for f in filas] == [6, 6, 12], filas


def test_solo_la_lectura_final_va_marcada_y_con_mas_pares(tmp_path):
    verificar_solo_la_lectura_final_va_marcada_y_con_mas_pares(tmp_path)


def verificar_la_fuente_real_lee_mas_tiempo_para_la_lectura_final():
    vistos = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(medir.modulo_desfase, "medir",
                   lambda url, *, segundos, pulso_s, ffmpeg: vistos.append(segundos) or {"desfase_ms": 0.0, "pares": 1, "motivo": ""})
        fuentes = medir.FuentesReales(Config(), "rtmp://x/escena", None, "escena")
        fuentes.desfase()
        fuentes.desfase(final=True)
    assert vistos == [14.0, 26.0], vistos
    assert 26.0 / 2.0 >= 12                                   # con un pitido cada 2 s: unos 12 pares en la ventana final


def test_la_fuente_real_lee_mas_tiempo_para_la_lectura_final():
    verificar_la_fuente_real_lee_mas_tiempo_para_la_lectura_final()


def test_detener_corta_pero_deja_lo_medido(tmp_path):
    reloj = RelojFalso()
    cuenta = {"n": 0}

    def detener():
        cuenta["n"] += 1
        return cuenta["n"] > 20

    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=2 * HORA), FuentesFalsas(reloj), reloj, Config(), detener=detener)
    assert 5 < len(leer(tmp_path, "muestras.jsonl")) < 40


def test_una_captura_que_falla_se_avisa_y_no_para_la_medicion(tmp_path):
    reloj = RelojFalso()

    class SinCaptura(FuentesFalsas):
        def captura(self, destino):
            return False
    avisos = []
    medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=3 * MINUTO), SinCaptura(reloj), reloj, Config(), avisar=avisos.append)
    assert any("captura" in a and "falló" in a for a in avisos)
    assert len(leer(tmp_path, "muestras.jsonl")) >= 18


def test_el_archivo_queda_aunque_la_medicion_se_corte_por_un_error(tmp_path):
    reloj = RelojFalso()

    class Revienta(FuentesFalsas):
        def sonda(self):
            if self._t() > 400:
                raise RuntimeError("se cayó ffprobe")
            return super().sonda()
    with pytest.raises(RuntimeError):
        medir.correr(medir.Opciones(carpeta=tmp_path, duracion_ms=HORA), Revienta(reloj), reloj, Config())
    assert len(leer(tmp_path, "muestras.jsonl")) > 30                      # lo medido antes del error está en disco


# ── las esquinas de una captura ──────────────────────────────────────

def hacer_captura(ruta, *, caja=None):
    """Una captura oscura de 1280×720; `caja` = (x, y, w, h) de un rectángulo blanco, como una burbuja del navegador."""
    filtro = "format=yuv420p" if caja is None else f"drawbox=x={caja[0]}:y={caja[1]}:w={caja[2]}:h={caja[3]}:color=white:t=fill,format=yuv420p"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=0x101018:s=1280x720:d=1", "-vf", filtro,
                        "-frames:v", "1", str(ruta)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()
    return ruta


@requiere("ffmpeg")
def test_una_captura_limpia_no_tiene_nada_en_las_esquinas(tmp_path):
    assert medir.esquinas_con_navegador(hacer_captura(tmp_path / "a.jpg")) == []


@requiere("ffmpeg")
@pytest.mark.parametrize("caja, esquina", [((1100, 20, 150, 90), "arriba a la derecha"), ((20, 600, 200, 80), "abajo a la izquierda"),
                                           ((1100, 600, 100, 100), "abajo a la derecha")])
def test_una_burbuja_del_navegador_se_ve_en_su_esquina(tmp_path, caja, esquina):
    assert medir.esquinas_con_navegador(hacer_captura(tmp_path / "a.jpg", caja=caja)) == [esquina]


@requiere("ffmpeg")
def test_una_imagen_ilegible_no_se_da_por_limpia(tmp_path):
    (tmp_path / "rota.jpg").write_bytes(b"no soy un jpg")
    with pytest.raises(OSError):
        medir.esquinas_con_navegador(tmp_path / "rota.jpg")


@posix
def test_el_diagnostico_de_paginas_enormes_solo_lee_y_dice_lo_que_hay(tmp_path):
    ruta = Path(__file__).resolve().parent.parent / "despliegue" / "pod" / "diagnostico-thp.sh"
    texto = ruta.read_text()
    assert not any(x in texto for x in ("rm ", "kill", "echo > ", "tee ", ">>", "madvise >", "> /sys", "> /proc")), "solo lectura"
    r = subprocess.run(["sh", str(ruta)], capture_output=True, text=True, timeout=30, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    for seccion in ("== configuración de THP ==", "== contadores del kernel", "== procesos (kB) ==", "== cgroup =="):
        assert seccion in r.stdout, r.stdout
    assert list(tmp_path.iterdir()) == []                                      # no dejó nada


@posix
def test_el_diagnostico_sale_bien_aunque_no_exista_el_cgroup_v1(tmp_path):
    """En un cgroup v2 no hay `memory/memory.stat`: el último `[ -r … ]` falso no puede volverse el código de salida."""
    ruta = Path(__file__).resolve().parent.parent / "despliegue" / "pod" / "diagnostico-thp.sh"
    sin_v1 = ruta.read_text().replace("/sys/fs/cgroup/memory/memory.stat", str(tmp_path / "no-existe"))
    (tmp_path / "d.sh").write_text(sin_v1)
    r = subprocess.run(["sh", str(tmp_path / "d.sh")], capture_output=True, text=True, timeout=30, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
