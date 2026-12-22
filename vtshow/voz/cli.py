"""`vtshow voz`: probar la voz del personaje en esta máquina, sin levantar nada más.

    vtshow voz estado                                  # qué voz suena y por qué
    vtshow voz decir "Hola, qué bueno verte" [--emocion sonidera] [--local] [--guardar hola.wav]
    vtshow voz probar [--guardar carpeta] [--sin-sonido]   # una línea normal y una por cada filtro de voz del personaje
    vtshow voz medir a.wav b.mp3 ...                   # cuánto suena cada audio (compara el «RMS de la voz»)

Sin key de ElevenLabs (o con `--local`) suena la voz de pruebas: `espeak-ng` si está instalado y,
si no, un murmullo que no necesita nada. `--local` no gasta créditos aunque haya key.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable

from ..errores import ErrorVtshow
from ..personajes import cargar as cargar_paquete
from ..reloj import RelojReal
from .servicio import ServicioVoz, crear_servicio

LINEAS_DE_PRUEBA = [
    ("normal", "Hola, bienvenidos al stream. Hoy vamos a probar mi voz, a ver cómo suena.", None),
    ("larga", "Esta es una frase más larga para ver que no se corta: primero saludo, luego platico un poquito de "
              "lo que hicimos hoy, y al final me despido con mucho cariño.", None),
]
SALUDO_SONIDERO = "Saludos para toda la familia de la colonia, y un abrazo bien grande para el que nos escucha."


def _slug(args, personajes_de: Callable) -> str:
    if getattr(args, "personaje", None):
        return args.personaje
    candidatos = sorted(d.name for d in personajes_de(args).iterdir() if d.is_dir() and not d.name.startswith("_"))
    if not candidatos:
        raise SystemExit("no hay paquetes de personaje")
    return candidatos[0]


def _servicio(args, datos_de: Callable, personajes_de: Callable, **kw) -> tuple[ServicioVoz, object]:
    from ..nucleo.app import leer_secretos
    slug = _slug(args, personajes_de)
    paquete = cargar_paquete(personajes_de(args) / slug)
    entorno = dict(os.environ)
    if getattr(args, "local", False):
        entorno["VTSHOW_VOZ"] = "local"
    datos = datos_de(args)
    servicio = crear_servicio(paquete.personaje.voz, leer_secretos(datos, slug), datos, paquete.personaje.idioma, slug,
                              entorno=entorno, **kw)
    return servicio, paquete


def _describir(servicio: ServicioVoz) -> str:
    quien = f"voz de PRUEBAS ({servicio.sintetizador.huella.split(':')[1]})" if servicio.de_pruebas \
        else "voz REAL (ElevenLabs)"
    return f"{quien}: {servicio.motivo}"


def _mb(n: int) -> str:
    return f"{n / (1024 * 1024):,.1f} MB"


def _describir_cache(cache: dict) -> str:
    """Cuánto pesa la caché de audio y contra qué tope (#128): el comando del manager para saber si el NAS se va llenando."""
    tope = cache.get("tope_bytes")
    if not tope:
        return f"  {cache['audios']} audios ({cache.get('mp3', 0)} en MP3), {_mb(cache['bytes'])}, sin tope (VTSHOW_VOZ_CACHE_MAX_MB o voz.cache_max_mb lo fija)"
    return (f"  {cache['audios']} audios ({cache.get('mp3', 0)} en MP3), {_mb(cache['bytes'])} de un tope de {_mb(tope)} "
            f"({100 * cache['bytes'] / tope:.0f} %); se poda lo menos usado al pasarlo un 10 %")


def _filtro_de(paquete, emocion: str | None):
    if not emocion:
        return None, None
    if emocion not in paquete.biblia.emociones.validas:
        raise SystemExit(f"«{emocion}» no es una emoción del personaje: {', '.join(paquete.biblia.emociones.validas)}")
    f = paquete.biblia.filtro_de(emocion)
    return (f.filtro, f.parametros) if f else (None, None)


def _sonar(dicho, sonido: bool) -> None:
    from ..adaptadores.voz import crear_reproductor
    reloj = RelojReal()
    reproductor = crear_reproductor(reloj, "auto" if sonido else "mudo")
    reproductor.iniciar("cli", dicho)
    while reproductor.estado("cli") == "sonando":
        reloj.dormir(100)
    if reproductor.estado("cli") != "terminado":
        raise SystemExit("la bocina se detuvo antes de terminar el audio")


def cmd_estado(args, datos_de, personajes_de) -> int:
    servicio, _ = _servicio(args, datos_de, personajes_de, podar_al_iniciar=False)     # mirar no poda
    print(_describir(servicio))
    estado = servicio.estado()
    print("ffmpeg: disponible" if estado["ffmpeg"] else
          "ffmpeg: falta — sin ffmpeg no se puede decodificar el MP3 de ElevenLabs (instálalo)")
    print(f"caché: {servicio.cache.carpeta}")
    print(_describir_cache(estado["cache"]))
    return 0


def cmd_decir(args, datos_de, personajes_de) -> int:
    servicio, paquete = _servicio(args, datos_de, personajes_de)
    filtro, parametros = _filtro_de(paquete, args.emocion)
    print(_describir(servicio))
    try:
        dicho = servicio.audio(args.texto, filtro, parametros)
    except ErrorVtshow as e:
        print(f"✗ {e.codigo}: {e.detalle}", file=sys.stderr)
        return 1
    print(f"{dicho.duracion_ms} ms · {'de la caché' if dicho.desde_cache else 'recién hecha'}"
          f"{' · filtro ' + filtro if filtro else ''}")
    if args.guardar:
        Path(args.guardar).write_bytes(dicho.a_wav())
        print(f"guardada en {args.guardar}")
    if not args.sin_sonido:
        _sonar(dicho, True)
    return 0


def cmd_probar(args, datos_de, personajes_de) -> int:
    servicio, paquete = _servicio(args, datos_de, personajes_de)
    print(_describir(servicio))
    lineas = list(LINEAS_DE_PRUEBA)
    for emocion, f in paquete.biblia.emociones.filtros_de_voz.items():
        lineas.append((f"{emocion} ({f.filtro})", SALUDO_SONIDERO if f.filtro == "grave_eco" else
                       "Esto es una prueba de cómo suena mi voz con este filtro.", (f.filtro, f.parametros)))
    carpeta = Path(args.guardar) if args.guardar else None
    if carpeta:
        carpeta.mkdir(parents=True, exist_ok=True)
    problemas = 0
    for i, (rotulo, texto, filtro) in enumerate(lineas, 1):
        for vuelta in ("primera vez", "segunda vez"):
            try:
                dicho = servicio.audio(texto, *(filtro or (None, None)))
            except ErrorVtshow as e:
                print(f"✗ {rotulo}: {e.codigo}: {e.detalle}", file=sys.stderr)
                problemas += 1
                break
            print(f"{'✓' if vuelta == 'segunda vez' else '·'} {rotulo:<28} {dicho.duracion_ms:>6} ms · "
                  f"{'caché' if dicho.desde_cache else 'nueva'}")
        else:
            if carpeta:
                (carpeta / f"{i:02d}-{rotulo.split()[0]}.wav").write_bytes(dicho.a_wav())
            if not args.sin_sonido:
                _sonar(dicho, True)
    print("✓ todo salió" if not problemas else f"✗ {problemas} líneas fallaron")
    return 1 if problemas else 0


def cmd_medir(args) -> int:
    from .audio import AudioInvalido
    from .medida import leer, medir
    problemas = 0
    for archivo in args.archivos:
        try:
            print(f"{archivo}: {medir(leer(archivo)).texto()}")
        except (OSError, AudioInvalido) as e:
            print(f"✗ {archivo}: {e}", file=sys.stderr)
            problemas += 1
    if len(args.archivos) > 1 and not problemas:
        print("compara el «RMS de la voz»: el total cambia con las pausas de la frase, no con la voz")
    return 1 if problemas else 0


def registrar(sub, datos_de: Callable, personajes_de: Callable) -> None:
    voz = sub.add_parser("voz", help="la voz del personaje: ver cuál suena y probarla").add_subparsers(
        dest="sub", required=True)

    def comun(s):
        s.add_argument("--personaje", help="por defecto, el primero que haya")
        s.add_argument("--local", action="store_true", help="fuerza la voz de pruebas aunque haya key (no gasta créditos)")

    s = voz.add_parser("estado", help="qué voz suena y por qué")
    comun(s)
    s.set_defaults(f=lambda a: cmd_estado(a, datos_de, personajes_de))
    s = voz.add_parser("decir", help="dice una frase aquí mismo")
    s.add_argument("texto")
    s.add_argument("--emocion", help="aplica el filtro de voz de esa emoción (p. ej. sonidera)")
    s.add_argument("--guardar", help="guarda el WAV en este archivo")
    s.add_argument("--sin-sonido", action="store_true")
    comun(s)
    s.set_defaults(f=lambda a: cmd_decir(a, datos_de, personajes_de))
    s = voz.add_parser("medir", help="pico y volumen de uno o más audios (WAV, o mp3 si hay ffmpeg)")
    s.add_argument("archivos", nargs="+")
    s.set_defaults(f=cmd_medir)
    s = voz.add_parser("probar", help="una frase normal, una larga y una por cada filtro de voz del personaje")
    s.add_argument("--guardar", help="carpeta donde dejar los WAV")
    s.add_argument("--sin-sonido", action="store_true")
    comun(s)
    s.set_defaults(f=lambda a: cmd_probar(a, datos_de, personajes_de))
