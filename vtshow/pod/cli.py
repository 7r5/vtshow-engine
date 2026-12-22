"""`vtshow pod`: el pod de stream y su medición.

    vtshow pod servir                 el pod (lo que corre el contenedor): Xvfb + PulseAudio + escena + Chromium + FFmpeg
    vtshow pod salud                  ¿transmite y avanza? (el HEALTHCHECK del contenedor)
    vtshow pod cortar                 corta la salida del pod en marcha, ahí mismo: sin Núcleo, sin Conductor, sin red
    vtshow pod medir --horas 2        mide el pod en marcha: CPU, memoria, fotogramas, sondas, capturas, desfase
    vtshow pod informe <carpeta>      evalúa lo medido contra los umbrales y escribe el informe
    vtshow pod estado <carpeta>       el estado vivo de una medición: fase, minuto, fin estimado, vivo o congelado
    vtshow pod anfitrion              (en la PC, fuera de Docker) registra la CPU para probar que la cocina corría
"""
from __future__ import annotations

import sys


def cmd_servir(args) -> int:
    from .arranque import servir
    from .config import Config, ConfigPodInvalida
    try:
        c = Config.desde_entorno()
    except ConfigPodInvalida as e:
        print(f"[pod] configuración inválida: {e.detalle or e}", file=sys.stderr)
        return 3
    return servir(c)


def cmd_salud(args) -> int:
    from .arranque import salud
    ok, detalle = salud()
    print(("sano: " if ok else "NO sano: ") + detalle)
    return 0 if ok else 1


def cmd_cortar(args) -> int:
    """El corte directo en el propio pod: deja el archivo `corte` y el supervisor detiene la salida.

    No habla con el Núcleo ni con el Conductor: es el corte que queda cuando ellos no responden.
    El tiempo que FFmpeg tarda en detenerse queda medido en el estado (`corte_ms` de pod.json).
    Solo necesita la carpeta de ejecución: un botón de emergencia no depende de que el resto
    de la configuración del pod valide."""
    from .arranque import config_solo_ejecucion, pedir_corte
    c = config_solo_ejecucion()
    ruta = pedir_corte(c)
    print(f"corte pedido en {ruta}: el pod detendrá la salida en su siguiente vuelta (1 s); "
          f"el estado y el tiempo del corte quedan en {c.ruta_estado}")
    return 0


def cmd_reanudar(args) -> int:
    """Quita el corte pedido: el pod vuelve a poder transmitir en su siguiente arranque.

    Funciona con el contenedor DETENIDO: en el despliegue el archivo `corte` vive en un
    volumen, así que desde el host se corre en un contenedor de un solo uso que lo comparte
    (`docker compose run --rm --no-deps pod vtshow pod reanudar`) y luego `docker compose
    up -d` levanta el pod ya sin corte. `docker exec` no servía: no corre en un contenedor
    detenido."""
    from .arranque import config_solo_ejecucion, quitar_corte
    c = config_solo_ejecucion()
    ruta = quitar_corte(c)
    print(f"corte quitado ({ruta}): el pod podrá transmitir en su siguiente arranque")
    return 0


def _hilos_maquina() -> float:
    import os
    return float(os.environ.get("VTSHOW_POD_HILOS_MAQUINA") or 16)


def _umbrales(args):
    from dataclasses import replace
    from .criterio import Umbrales
    cambios = {}
    for flag, campo in (("cpu_max", "cpu_max_pct"), ("perdidos_max", "perdidos_max_pct"), ("desfase_max", "desfase_max_ms"),
                        ("memoria_max_pct_h", "memoria_crecimiento_max_pct_h"), ("duracion_min_s", "duracion_min_s"),
                        ("calentamiento_s", "cpu_calentamiento_s"), ("memoria_calentamiento_s", "memoria_calentamiento_s")):
        v = getattr(args, flag, None)
        if v is not None:
            cambios[campo] = v
    if getattr(args, "evaluar_desde_min", None) is not None:
        cambios["evaluar_desde_s"] = args.evaluar_desde_min * 60
    return replace(Umbrales(), **cambios)


def _mostrar(r, v, carpeta) -> int:
    from .criterio import APROBADO, NO_APROBADO
    print(f"\nVEREDICTO: {v.resultado.upper().replace('_', ' ')}")
    for x in v.razones:
        print(f"  · {x}")
    for p in v.pruebas:
        print(f"  {({'ok': '✓', 'falla': '✗', 'sin_datos': '?'})[p.estado]} {p.nombre}: {p.detalle}")
    print(f"\nInforme: {carpeta}/informe.md")
    return 0 if v.resultado == APROBADO else 1 if v.resultado == NO_APROBADO else 2


def cmd_medir(args) -> int:
    import signal
    from datetime import datetime
    from pathlib import Path
    from urllib.parse import urlsplit
    from ..reloj import MINUTO, SEGUNDO
    from . import informe, medir
    from .config import Config
    cfg = Config.desde_entorno()
    duracion = (args.horas * 60 * MINUTO if args.horas is not None else args.minutos * MINUTO if args.minutos is not None
                else args.segundos * SEGUNDO if args.segundos is not None else 120 * MINUTO)
    destino = urlsplit(cfg.destino)
    url = args.url or cfg.destino
    api = args.api_mediamtx or f"http://{destino.hostname}:9997"
    ruta = args.ruta or destino.path.strip("/").split("/")[0]
    base = Path(args.carpeta) if args.carpeta else Path("/medicion" if Path("/medicion").is_dir() else "medicion") / datetime.now().strftime("%Y-%m-%d_%H%M")
    op = medir.Opciones(carpeta=base, duracion_ms=int(duracion), muestra_ms=int(args.muestra_s * SEGUNDO),
                        sonda_ms=int(args.sonda_min * MINUTO), captura_ms=int(args.captura_s * SEGUNDO),
                        desfase_ms=int(args.desfase_min * MINUTO), calentamiento_ms=int(args.calentamiento_min * MINUTO))
    parar = {"si": False}
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: parar.__setitem__("si", True))
    medir.medir(op, cfg, url=url, api_mediamtx=api, ruta_mediamtx=ruta, detener=lambda: parar["si"])
    r, v = informe.generar(base, hilos_maquina=args.hilos_maquina or _hilos_maquina(), umbrales=_umbrales(args),
                           cocina_csv=Path(args.cocina) if args.cocina else None)
    return _mostrar(r, v, base)


def cmd_informe(args) -> int:
    from pathlib import Path
    from . import informe
    r, v = informe.generar(Path(args.carpeta), hilos_maquina=args.hilos_maquina or _hilos_maquina(), umbrales=_umbrales(args),
                           cocina_csv=Path(args.cocina) if args.cocina else None)
    return _mostrar(r, v, args.carpeta)


def cmd_estado(args) -> int:
    """El estado vivo de una medición (#160): una sola lectura del `estado.json` que el propio
    runner mantiene. Responde fase, minuto, fin estimado y si el runner sigue vivo o se quedó
    congelado, sin entrar a la máquina ni leer los datos crudos."""
    from datetime import datetime
    from pathlib import Path
    from ..reloj import RelojReal
    from . import estado as modulo_estado
    datos = modulo_estado.leer(Path(args.carpeta))
    if datos is None:
        print(f"sin estado: {args.carpeta} no trae estado.json (medición vieja o carpeta equivocada)")
        return 2
    r = modulo_estado.resumen(datos, RelojReal().ahora())
    print(f"fase: {r['fase']} · minuto {r['minuto']} de {(r['duracion_s'] or 0) // 60}")
    if r["fin_estimado_epoch_ms"]:
        print(f"fin estimado: {datetime.fromtimestamp(r['fin_estimado_epoch_ms'] / 1000).strftime('%H:%M:%S')}")
    if r["antiguedad_s"] is not None:
        print(f"última actualización del runner: hace {r['antiguedad_s']} s")
    u = r["ultimo_dato"] or {}
    partes = []
    if "muestras" in u:
        partes.append(f"{u['muestras']} muestras")
    if u.get("pagina_edad_ms") is not None:
        partes.append(f"página con edad {u['pagina_edad_ms']} ms")
    if u.get("pod_estado"):
        partes.append(f"pod {u['pod_estado']}")
    if partes:
        print("último dato: " + " · ".join(partes))
    if r["veredicto"]:
        print(f"veredicto: {r['veredicto'].replace('_', ' ').upper()}")
    if r["error"]:
        print(f"error: {r['error']}")
    if r["congelado"]:
        print("CONGELADO: el runner no actualiza su estado; la medición no está avanzando")
        return 1
    if r["fase"] in modulo_estado.EN_CURSO:
        print("vivo: el runner sigue actualizando su estado")
    return 0


def cmd_anfitrion(args) -> int:
    import signal
    from pathlib import Path
    from . import anfitrion
    parar = {"si": False}
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: parar.__setitem__("si", True))
    print(f"[anfitrion] registrando en {args.salida} cada {args.cada_s:g} s (Ctrl+C para terminar)", flush=True)
    n = anfitrion.registrar(Path(args.salida), args.cocina_patron, args.wsl_patron, args.cada_s, detener=lambda: parar["si"])
    print(f"[anfitrion] {n} filas")
    return 0


def _umbral_args(s) -> None:
    s.add_argument("--hilos-maquina", type=float, help="hilos de la PC (por defecto $VTSHOW_POD_HILOS_MAQUINA o 16)")
    s.add_argument("--cocina", help="registro de la PC (vtshow pod anfitrion) para probar que la cocina corría")
    for flag, tipo in (("cpu-max", float), ("perdidos-max", float), ("desfase-max", float), ("memoria-max-pct-h", float),
                       ("duracion-min-s", float), ("calentamiento-s", float), ("memoria-calentamiento-s", float)):
        s.add_argument(f"--{flag}", type=tipo, help="umbral (ver criterio.py)")
    s.add_argument("--evaluar-desde-min", type=float,
                   help="desde qué minuto cuenta lo medido (por defecto, el calentamiento declarado al medir con --calentamiento-min)")


def registrar(sub) -> None:
    pod = sub.add_parser("pod", help="el pod de stream (hito 2) y su medición").add_subparsers(dest="sub", required=True)
    s = pod.add_parser("servir", help="levanta el pod: Xvfb, PulseAudio, escena, Chromium y FFmpeg")
    s.set_defaults(f=cmd_servir)
    s = pod.add_parser("salud", help="sano = transmitiendo y con FFmpeg avanzando")
    s.set_defaults(f=cmd_salud)
    s = pod.add_parser("cortar", help="corta la salida del pod en marcha, ahí mismo, sin pasar por el Núcleo ni el Conductor")
    s.set_defaults(f=cmd_cortar)
    s = pod.add_parser("reanudar", help="quita el corte pedido: el pod vuelve a poder transmitir en su siguiente arranque")
    s.set_defaults(f=cmd_reanudar)

    s = pod.add_parser("medir", help="mide el pod en marcha (dentro del contenedor) y escribe el informe")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--horas", type=float)
    g.add_argument("--minutos", type=float)
    g.add_argument("--segundos", type=float)
    s.add_argument("--carpeta", help="dónde dejar los datos (por defecto /medicion/<fecha>)")
    s.add_argument("--url", help="el stream que se lee (por defecto, el destino del pod)")
    s.add_argument("--api-mediamtx", help="API de MediaMTX (por defecto http://<host del destino>:9997)")
    s.add_argument("--ruta", help="nombre de la transmisión en MediaMTX (por defecto, el del destino)")
    s.add_argument("--muestra-s", type=float, default=10)
    s.add_argument("--sonda-min", type=float, default=5)
    s.add_argument("--captura-s", type=float, default=60)
    s.add_argument("--desfase-min", type=float, default=30)
    s.add_argument("--calentamiento-min", type=float, default=0,
                   help="minutos del principio que no cuentan para el veredicto (p. ej. 60 en una medición de 3 h); se fija antes de medir")
    _umbral_args(s)
    s.set_defaults(f=cmd_medir)

    s = pod.add_parser("informe", help="evalúa una carpeta de mediciones contra los umbrales")
    s.add_argument("carpeta")
    _umbral_args(s)
    s.set_defaults(f=cmd_informe)

    s = pod.add_parser("estado", help="el estado vivo de una medición: fase, minuto, fin estimado y si el runner vive o se congeló")
    s.add_argument("carpeta")
    s.set_defaults(f=cmd_estado)

    s = pod.add_parser("anfitrion", help="(en la PC, fuera de Docker) registra la CPU para probar que la cocina corría")
    s.add_argument("--salida", default="anfitrion.csv")
    s.add_argument("--cada-s", type=float, default=10)
    s.add_argument("--cocina-patron", default="cocina_completa", help="texto del nombre o la línea de comando de la cocina")
    s.add_argument("--wsl-patron", default="vmmem")
    s.set_defaults(f=cmd_anfitrion)
