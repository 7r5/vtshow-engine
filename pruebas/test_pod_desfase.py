"""La medida del desfase de audio y video: con datos sintéticos y con medios de verdad generados con FFmpeg."""
import subprocess

import pytest

from pod_comun import requiere
from vtshow.pod import desfase


def video_txt(destellos, hasta=14.0, fps=30, base=16, alto=235):
    """Lo que escribe `metadata=print` para el marcador: encendido 60 ms desde cada instante de `destellos`."""
    filas = []
    for i in range(int(hasta * fps)):
        t = i / fps
        prendido = any(d <= t < d + 0.06 for d in destellos)
        filas.append(f"frame:{i}    pts:{i * 1000 // fps}   pts_time:{t:.6f}\nlavfi.signalstats.YAVG={alto if prendido else base}")
    return "\n".join(filas)


def audio_txt(pitidos, hasta=14.0, base=-90.0, alto=-6.0, ventana=0.01):
    filas = []
    for i in range(int(hasta / ventana)):
        t = i * ventana
        prendido = any(p <= t < p + 0.06 for p in pitidos)
        filas.append(f"frame:{i}    pts:{i * 480}   pts_time:{t:.6f}\nlavfi.astats.Overall.RMS_level={alto if prendido else base}")
    return "\n".join(filas)


FASE = 1 / 60       # los destellos empiezan a medio fotograma: sin esto el cuantizado de video sesga todas las medidas igual


def medir_sintetico(retardo_s, **kw):
    destellos = [1.0 + FASE + 2 * k for k in range(6)]
    return desfase.analizar(video_txt(destellos), audio_txt([d + retardo_s for d in destellos], **kw))


def verificar_signo_y_tamano(esperado_ms, tolerancia_ms=20):
    r = medir_sintetico(esperado_ms / 1000)
    assert r["desfase_ms"] is not None, r
    assert abs(r["desfase_ms"] - esperado_ms) <= tolerancia_ms, f"esperaba {esperado_ms}, midió {r['desfase_ms']}"
    assert r["pares"] == 6


def test_el_audio_tarde_es_positivo():
    verificar_signo_y_tamano(+150)


def test_el_audio_adelantado_es_negativo():
    verificar_signo_y_tamano(-150)


def test_sin_desfase_da_cero():
    verificar_signo_y_tamano(0)


def test_los_empates_se_hacen_por_cercania_no_por_orden():
    """Un pitido de más al principio (que no tiene destello) no corre los pares."""
    destellos = [1.0 + FASE + 2 * k for k in range(6)]
    pitidos = [0.3] + [d + 0.08 for d in destellos]
    r = desfase.analizar(video_txt(destellos), audio_txt(pitidos))
    assert abs(r["desfase_ms"] - 80) <= 20 and r["pitidos"] == 7 and r["pares"] == 6


def test_el_silencio_digital_no_estorba():
    """FFmpeg reporta `-inf` en los silencios digitales; antes de tratarlos como −120 dB esto no medía nada."""
    destellos = [1.0 + FASE + 2 * k for k in range(6)]
    r = desfase.analizar(video_txt(destellos), audio_txt([d + 0.05 for d in destellos], base="-inf"))
    assert r["desfase_ms"] is not None and abs(r["desfase_ms"] - 50) <= 20


def test_sin_pitidos_no_inventa_un_numero():
    r = desfase.analizar(video_txt([1.0, 3.0, 5.0, 7.0]), audio_txt([]))
    assert r["desfase_ms"] is None and "pitido" in r["motivo"]


def test_sin_destellos_no_inventa_un_numero():
    r = desfase.analizar(video_txt([]), audio_txt([1.0, 3.0, 5.0, 7.0]))
    assert r["desfase_ms"] is None and "destello" in r["motivo"]


def test_con_menos_de_tres_pares_no_se_mide():
    r = desfase.analizar(video_txt([1.0, 3.0]), audio_txt([1.05, 3.05]))
    assert r["desfase_ms"] is None and "suficientes" in r["motivo"]


def test_un_pitido_a_mas_de_medio_pulso_no_es_el_de_ese_destello():
    assert desfase.emparejar([1.0, 3.0, 5.0], [1.9, 3.9, 5.9], pulso_s=2.0) == [pytest.approx(900, abs=1)] * 3
    assert desfase.emparejar([1.0], [2.5], pulso_s=2.0) == []              # 1.5 s: es el pitido del destello siguiente


def test_el_ruido_de_fondo_no_cuenta_como_pitido():
    assert desfase.inicios_de_audio([(i * 0.01, -60.0 + (i % 3)) for i in range(200)]) == []
    assert desfase.inicios_de_video([(i / 30, 16 + (i % 2)) for i in range(120)]) == []


# ── con medios de verdad ────────────────────────────────────────────

def hacer_medio(ruta, retardo_s, segundos=14, pulso=2):
    """Un video negro con un cuadro blanco de 64×64 cada `pulso` s y un pitido de 1 kHz con `retardo_s` de diferencia."""
    video = f"color=c=black:s=320x180:r=30:d={segundos},drawbox=x=0:y=0:w=64:h=64:color=white:t=fill:enable='lt(mod(t\\,{pulso})\\,0.06)'"
    audio = (f"aevalsrc=exprs='if(gte(t\\,{retardo_s})*lt(mod(t-{retardo_s}\\,{pulso})\\,0.06)\\,0.5*sin(2*PI*1000*t)\\,0)'"
             f":s=48000:d={segundos}")
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", audio,
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(ruta)],
                       capture_output=True)
    assert r.returncode == 0, r.stderr.decode()
    return ruta


@requiere("ffmpeg")
@pytest.mark.parametrize("retardo_ms", [0, 120, 400])
def test_mide_el_desfase_conocido_de_un_medio_real(tmp_path, retardo_ms):
    medio = hacer_medio(tmp_path / "m.mkv", retardo_ms / 1000)
    r = desfase.medir(str(medio), segundos=14)
    assert r["desfase_ms"] is not None, r
    assert abs(r["desfase_ms"] - retardo_ms) <= 35, f"retardo real {retardo_ms} ms, medido {r['desfase_ms']}"
    assert r["pares"] >= 5


@requiere("ffmpeg")
def test_un_medio_sin_pitidos_da_motivo(tmp_path):
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=black:s=320x180:r=30:d=6,drawbox=x=0:y=0:w=64:h=64:color=white:t=fill:enable='lt(mod(t\\,2)\\,0.06)'",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "6", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(tmp_path / "s.mkv")], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()
    res = desfase.medir(str(tmp_path / "s.mkv"), segundos=6)
    assert res["desfase_ms"] is None and res["motivo"]


@requiere("ffmpeg")
def test_un_stream_que_no_existe_da_motivo_y_no_revienta(tmp_path):
    r = desfase.medir(str(tmp_path / "nada.flv"), segundos=3)
    assert r["desfase_ms"] is None and "no se pudo leer" in r["motivo"]
