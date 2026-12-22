"""Una cocina falsa con el MISMO contrato que cocina_completa.py de la PC, para probar el adaptador de verdad.

    python cocina_falsa.py <id> <url>      → una última línea JSON {"ok": …}
    COCINA_FALSA_RAIZ   carpeta con trabajo/, canciones/ y canciones-con-nombre/
    COCINA_FALSA        ok | falla | muere | espera | sin-guia | sin-letra | bpm-raro | letra-enorme | copia-suelta
                        | guia-corta | guia-ilegible | guia-silenciosa | guia-cantada | bpm-mitad
                        «bpm-mitad»: la guía pulsa a 126 BPM pero la cocina reporta 63 (el error de octava de #56)
                        «guia-cantada» (o COCINA_FALSA_GUIA=cantada con cualquier modo): la voz canta
                        cocina_datos.RAFAGAS_CANTADAS_S (una línea cada 5 s)
                        COCINA_FALSA_OIDO=<archivo.json>: las líneas (`[{"inicio","fin","texto"}]`) que «transcribió Whisper»
                        (o un objeto `{id del video: líneas}`, para que cada fuente suene distinta)
                        «espera»: no avanza (ni CPU ni salida) hasta que exista RAIZ/seguir; se cuelga si nunca existe
"""
import json
import os
import random
import sys
import time
from pathlib import Path

cid, url = int(sys.argv[1]), sys.argv[2]
raiz = Path(os.environ["COCINA_FALSA_RAIZ"])
modo = os.environ.get("COCINA_FALSA", "ok")
trabajo = raiz / "trabajo" / f"cancion-{cid}"
(trabajo / "completa").mkdir(parents=True, exist_ok=True)
(raiz / "canciones").mkdir(exist_ok=True)
(raiz / "canciones-con-nombre").mkdir(exist_ok=True)
(raiz / "recibido.txt").write_text(f"{cid} {url}", encoding="utf-8")
audio = trabajo / "audio.m4a"          # como la real: si ya existe, se reutiliza (aunque sea de otra canción)
if not audio.exists():
    audio.write_text(f"audio de {url}", encoding="utf-8")
print(json.dumps({"id": cid, "etapa": "decode", "segundos": 0.1}), flush=True)

if modo == "espera":
    while not (raiz / "seguir").exists():
        time.sleep(0.05)
if modo == "muere":
    print("Traceback (most recent call last): boom", flush=True)
    sys.exit(3)
if modo == "falla":
    print(json.dumps({"ok": False, "error": "fallo producir_pc: Demucs se quedó sin memoria"}), flush=True)
    sys.exit(0)

azar = random.Random(cid)
mezcla = azar.randbytes(60_000)
(trabajo / f"cancion-{cid}-completa.mp3").write_bytes(mezcla)
copia1 = raiz / "canciones" / f"cancion-{cid}-completa.mp3"
copia1.write_bytes(mezcla)
guia = trabajo / "completa" / "guia-seca.wav"
cantada = modo == "guia-cantada" or os.environ.get("COCINA_FALSA_GUIA") == "cantada"
if modo == "guia-ilegible":
    guia.write_bytes(azar.randbytes(90_000))
elif modo != "sin-guia":                    # un WAV de verdad: tonos donde «canta» (cocina_datos.RAFAGAS_S)
    import cocina_datos
    if modo == "bpm-mitad":                 # pulsos cortos a 126 BPM: la envolvente marca ese tempo
        pulsos = [(k * 60 / 126, k * 60 / 126 + 0.09) for k in range(int(cocina_datos.DURACION_S * 126 / 60))]
        cocina_datos.escribir_guia(guia, rafagas=pulsos)
    else:
        cocina_datos.escribir_guia(guia, duracion_s=60.0 if modo == "guia-corta" else cocina_datos.DURACION_S,
                                   silencio=modo == "guia-silenciosa",
                                   rafagas=cocina_datos.RAFAGAS_CANTADAS_S if cantada else cocina_datos.RAFAGAS_S)
if modo == "letra-enorme":
    lineas = [{"inicio": i * 0.3, "fin": i * 0.3 + 0.25, "texto": f"verso número {i} de la prueba"} for i in range(500)]  # de a dos no caben
elif os.environ.get("COCINA_FALSA_OIDO"):
    lineas = json.loads(Path(os.environ["COCINA_FALSA_OIDO"]).read_text(encoding="utf-8"))
    if isinstance(lineas, dict):
        lineas = lineas.get(url.rsplit("=", 1)[-1], [])
else:
    lineas = [{"inicio": 12.34, "fin": 15.0, "texto": "  primer   verso "},
              {"inicio": 30.0, "fin": 30.0, "texto": "sin duración"},
              {"inicio": 20.5, "fin": 24.0, "texto": "va antes que el anterior"},
              {"inicio": 400.0, "fin": 401.0, "texto": "después del final: ruido de Whisper"}]
if modo != "sin-letra":
    (raiz / "canciones" / f"cancion-{cid}-letra.json").write_text(
        json.dumps({"idioma": "es", "lineas": lineas}, ensure_ascii=False), encoding="utf-8")
suelta = None
if modo == "copia-suelta":     # la cocina vieja, con la fila local sin este título: «Canción <id>»
    suelta = raiz / "canciones-con-nombre" / f"{cid:02d} - Canción {cid} (completa).mp3"
    suelta.write_bytes(mezcla)
print(json.dumps({"ok": True, "mp3": str(copia1), "bpm": 300 if modo == "bpm-raro" else 63 if modo == "bpm-mitad" else 96.5, "duracion_s": 180.0,
                  "copia_nombre": str(suelta) if suelta else None,
                  "copia_nombre_error": None if suelta else "[Errno 2] No such file: canciones_fila.json"}), flush=True)
