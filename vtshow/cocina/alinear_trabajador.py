"""Alinea las líneas de una letra con la voz (alineación forzada, stable-ts) y dice CUÁNDO suena cada palabra.

Lo corre el adaptador como un programa aparte, con el Python que tenga `stable-ts-whisperless` y `faster-whisper`
(`alineador_python` en la configuración de la PC), así la cocina no carga torch. Entra por stdin un JSON
`{"audio": ruta, "lineas": [texto, …], "modelo": "small", "idioma": "es"}` (o `{"probar": ruta}`) y sale por stdout UNA línea JSON:
`{"lineas": [[[inicio_s, fin_s, largo], …], …]}` (las palabras de cada línea, con su largo en letras y SIN texto) o
`{"error": "Tipo"}`. No importa nada de vtshow ni escribe la letra en ningún lado.
"""
import contextlib
import json
import os
import sys

# Al correr este archivo, su carpeta queda primera en `sys.path` y un módulo nuestro (`token.py`) taparía al de la
# biblioteca estándar que usan las dependencias: se quita antes de importarlas.
if sys.path and os.path.abspath(sys.path[0]) == os.path.dirname(os.path.abspath(__file__)):
    del sys.path[0]


def palabras_por_linea(lineas: list, palabras: list) -> list:
    """Reparte las palabras alineadas [(inicio, fin, palabra)] entre las líneas por las letras que lleva cada una, que
    es como stable-ts las junta: cada línea con un espacio delante."""
    topes, total = [], 0
    for linea in lineas:
        limpia = " ".join(linea.split())
        total += len(limpia) + 1 if limpia else 0
        topes.append(total)
    salida: list = [[] for _ in lineas]
    k, llevadas = 0, 0
    for inicio, fin, palabra in palabras:
        while k < len(topes) - 1 and llevadas >= topes[k]:
            k += 1
        salida[k].append([round(float(inicio), 3), round(float(fin), 3), len(palabra)])
        llevadas += len(palabra)
    if abs(llevadas - total) > 0.05 * total:
        raise ValueError("lo alineado no es el texto que se pidió")
    return salida


def leer_audio(ruta: str):
    """Las muestras a 16 kHz. Con una RUTA, stable-ts llama a `ffmpeg` por su nombre y en la PC no está en el PATH: lo
    lee PyAV (viene con faster-whisper; `av<19`, que la 1.2.1 no sirve con la 19)."""
    from faster_whisper.audio import decode_audio
    return decode_audio(ruta, sampling_rate=16000)


def probar(ruta: str) -> int:
    """Lo que `cocina revisar` comprueba sin bajar el modelo: que las bibliotecas entran y que leen un audio."""
    import stable_whisper  # noqa: F401
    return len(leer_audio(ruta))


def alinear(pedido: dict) -> list:
    import stable_whisper
    modelo = stable_whisper.load_faster_whisper(pedido["modelo"], device="cpu", compute_type="int8")
    audio = leer_audio(pedido["audio"])
    r = modelo.align(audio, "\n".join(pedido["lineas"]), language=pedido["idioma"], original_split=True, verbose=None)
    palabras = [(w.start, w.end, w.word) for s in r.segments for w in s.words]
    return palabras_por_linea(pedido["lineas"], palabras)


def main() -> int:
    try:
        pedido = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        with contextlib.redirect_stdout(sys.stderr):          # lo que impriman las bibliotecas no es el resultado
            salida = {"muestras": probar(pedido["probar"])} if "probar" in pedido else {"lineas": alinear(pedido)}
    except Exception as e:                                     # solo el tipo: el mensaje podría traer letra
        salida = {"error": type(e).__name__}
    print(json.dumps(salida))
    return 1 if "error" in salida else 0


if __name__ == "__main__":
    sys.exit(main())
