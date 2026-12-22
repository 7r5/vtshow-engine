"""Alinea las líneas de una letra con la voz (alineación forzada, stable-ts) y dice CUÁNDO suena cada palabra.

Lo corre el adaptador como un programa aparte, con el Python que tenga `stable-ts-whisperless` y `faster-whisper`
(`alineador_python` en la configuración de la PC), así la cocina no carga torch. Entra por stdin un JSON
`{"audio": ruta, "lineas": [texto, …], "modelo": "small", "idioma": "es"}` y sale por stdout UNA línea JSON:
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


def alinear(pedido: dict) -> list:
    import stable_whisper
    from faster_whisper.audio import decode_audio
    modelo = stable_whisper.load_faster_whisper(pedido["modelo"], device="cpu", compute_type="int8")
    # Con una RUTA, stable-ts llama a `ffmpeg` por su nombre y en la PC no está en el PATH: el audio lo lee PyAV (viene
    # con faster-whisper) y se le entregan las muestras a 16 kHz.
    audio = decode_audio(pedido["audio"], sampling_rate=16000)
    r = modelo.align(audio, "\n".join(pedido["lineas"]), language=pedido["idioma"], original_split=True, verbose=None)
    palabras = [(w.start, w.end, w.word) for s in r.segments for w in s.words]
    return palabras_por_linea(pedido["lineas"], palabras)


def main() -> int:
    try:
        pedido = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        with contextlib.redirect_stdout(sys.stderr):          # lo que impriman las bibliotecas no es el resultado
            salida = {"lineas": alinear(pedido)}
    except Exception as e:                                     # solo el tipo: el mensaje podría traer letra
        salida = {"error": type(e).__name__}
    print(json.dumps(salida))
    return 0 if "lineas" in salida else 1


if __name__ == "__main__":
    sys.exit(main())
