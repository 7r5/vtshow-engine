"""Línea de comandos de vtshow.

    vtshow validar personajes/<slug>
    vtshow personaje nuevo <slug> --nombre "<Nombre>"
    vtshow personaje alta <slug>
    vtshow token nuevo --cliente muse --personaje <slug>
    vtshow migrar
    vtshow servir --puerto 8770
    vtshow mcp --api http://127.0.0.1:8770 --puerto 8771
    vtshow setup [--arreglar] [--cocina-config cocina-pc.yaml]
    vtshow cocina servir --config cocina-pc.yaml       (en la PC de la cocina)
    vtshow cocina revisar --config cocina-pc.yaml
    vtshow cocina probar --config cocina-pc.yaml --titulo "…" --artista "…" [--link …]
    vtshow cocina medir-letra --config cocina-pc.yaml --lista canciones.tsv [--salida informe.json]
    vtshow cocina rehacer-letra --config cocina-pc.yaml [--cancion 62] [--ensayo]
    vtshow respaldar --destino /mnt/respaldos/vtshow --cada-min 60
    vtshow restaurar <respaldo.db> <destino.db>
    vtshow simular --horas 2 [--voz local]
    vtshow arte extraer <modelo.pngRemix> --personaje <slug>
    vtshow arte verificar --personaje <slug>
    vtshow avatar --personaje <slug> [--puerto 8772]
    vtshow escenas servir --personaje <slug> [--puerto 8773] [--puerto-avatar 8772] [--sin-avatar]
    vtshow escenas traer --personaje <slug> --desde <carpeta> [--registrar]
    vtshow escenas verificar --personaje <slug>
    vtshow escenas ir "<ESCENA>" [--url http://127.0.0.1:8773]        (cambia la escena del show que ya está sirviendo)
    vtshow memoria importar <MEMORIA-STREAMS.md> --personaje <slug> [--revisar]
    vtshow comunidad importar <fans.json> --personaje <slug> [--revisar] [--mapeo-roles JSON]
    vtshow conductor --api <URL del Núcleo> --personaje <slug> --token-archivo <archivo>
    vtshow cerebro --api http://nucleo:8770 --personaje <slug>
    vtshow ingesta twitch --api http://nucleo:8770 --personaje <slug>
    vtshow ingesta youtube --api http://nucleo:8770 --personaje <slug>
    vtshow cerebro llave [--proveedor meta]
    vtshow cerebro probar --personaje <slug> [--completo] [--perfil <nombre> | --todos]
    vtshow cerebro probar --personaje <slug> --pregunta "<texto>" [--pregunta "<texto>" …]
    vtshow voz estado | decir "<texto>" | probar
    vtshow boca calibrar --guia <voz-guia.wav> --mezcla <cancion.mp3>
    vtshow pod servir | salud | medir | informe | anfitrion

Las rutas por defecto salen de VTSHOW_DATOS (./datos) y VTSHOW_PERSONAJES (./personajes).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from .errores import ErrorVtshow


def _consola_utf8() -> None:
    """La salida va en UTF-8 siempre. En Windows la consola (y la redirección a un log) suele venir en cp1252, y el
    primer ✓/✗ de cualquier comando reventaba con UnicodeEncodeError si nadie ponía PYTHONUTF8=1 a mano. Si el flujo no
    se puede reconfigurar (una captura de pruebas), se deja como está."""
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def _datos(args) -> Path:
    return Path(args.datos or os.environ.get("VTSHOW_DATOS", "datos"))


def _personajes(args) -> Path:
    return Path(args.personajes or os.environ.get("VTSHOW_PERSONAJES", "personajes"))


def cmd_validar(args) -> int:
    from .personajes import validar
    problemas = validar(Path(args.ruta))
    if problemas:
        print(f"✗ {args.ruta}: {len(problemas)} problema(s)")
        for p in problemas:
            print(f"  - {p}")
        return 1
    from .personajes import cargar
    faltantes = cargar(Path(args.ruta)).biblia.faltantes
    print(f"✓ {args.ruta} es un paquete válido")
    if faltantes:
        print(f"  aviso: capas de la Biblia declaradas que aún no existen: {', '.join(faltantes)}")
    return 0


def cmd_personaje_nuevo(args) -> int:
    from .personajes import validar
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,31}", args.slug):
        print("el slug va en minúsculas, sin espacios: a-z, 0-9 y guion")
        return 2
    base = _personajes(args)
    destino = base / args.slug
    if destino.exists():
        print(f"{destino} ya existe")
        return 1
    shutil.copytree(base / "_plantilla", destino)
    for archivo in destino.rglob("*"):
        if archivo.is_file() and archivo.suffix in {".yaml", ".md"}:
            texto = archivo.read_text(encoding="utf-8")
            archivo.write_text(texto.replace("__SLUG__", args.slug).replace("__NOMBRE__", args.nombre),
                               encoding="utf-8")
    problemas = validar(destino)
    print(f"creado {destino}" + ("" if not problemas else f" con {len(problemas)} problema(s): {problemas}"))
    return 1 if problemas else 0


def _nucleo(args, reloj=None):
    from .nucleo.app import Nucleo
    from .reloj import RelojReal
    return Nucleo(datos=_datos(args), personajes_dir=_personajes(args), reloj=reloj or RelojReal())


def cmd_personaje_alta(args) -> int:
    n = _nucleo(args)
    p = n.alta_personaje(args.slug)
    print(f"✓ {p.slug} registrado; base en {p.db.ruta}")
    return 0


def cmd_migrar(args) -> int:
    n = _nucleo(args)
    print(f"✓ anfitrión y {len(n.personajes)} personaje(s) al día: {sorted(n.personajes)}")
    return 0


def cmd_token_nuevo(args) -> int:
    from .api.auth import Tokens
    ruta = _datos(args) / "secretos" / "tokens.yaml"
    tokens = Tokens.desde_archivo(ruta)
    token = tokens.nuevo(args.cliente, args.personaje or ["*"], args.nota)
    tokens.guardar(ruta)
    print("Token (se muestra una sola vez; guárdalo en el gestor de secretos del cliente):")
    print(token)
    return 0


def cmd_token_revocar(args) -> int:
    from .api.auth import Tokens
    ruta = _datos(args) / "secretos" / "tokens.yaml"
    tokens = Tokens.desde_archivo(ruta)
    quitados = tokens.revocar(args.cliente, args.personaje)
    if not quitados:
        print(f"aviso: no hay tokens de «{args.cliente}» para «{args.personaje}»; no se quitó nada",
              file=sys.stderr)
        return 1
    tokens.guardar(ruta)
    print(f"✓ {quitados} token(s) de «{args.cliente}» para «{args.personaje}» revocado(s); "
          "el Núcleo deja de aceptarlo(s) al reiniciar (lee tokens.yaml al arrancar)")
    return 0


def cmd_token_listar(args) -> int:
    from .api.auth import Tokens
    tokens = Tokens.desde_archivo(_datos(args) / "secretos" / "tokens.yaml")
    if not tokens.entradas:
        print("no hay tokens; crea uno con `vtshow token nuevo`")
        return 0
    for e in tokens.listar():
        linea = (f"{e['cliente']:<10} personajes: {', '.join(e['personajes']) or '—'}"
                 f" · alcances: {', '.join(e['alcances']) or '—'}"
                 f" · creado: {e['creado'] or '—'} · huella: {e['huella']}…")
        if e["nota"]:
            linea += f" · nota: {e['nota']}"
        print(linea)
    return 0


def cmd_servir(args) -> int:
    import uvicorn
    from .api.app import crear_app
    from .api.auth import Tokens
    n = _nucleo(args)
    tokens = Tokens.desde_archivo(_datos(args) / "secretos" / "tokens.yaml")
    if not tokens.entradas:
        print("aviso: no hay tokens; crea uno con `vtshow token nuevo`", file=sys.stderr)
    docs = args.docs or os.environ.get("VTSHOW_API_DOCS", "").strip() == "1"
    app = crear_app(n, tokens, programar_cada_s=None if args.sin_programador else 2.0, docs=docs)
    uvicorn.run(app, host=args.host, port=args.puerto, log_level="info")
    return 0


def cmd_mcp(args) -> int:
    import uvicorn
    from .mcp.servidor import crear_app_mcp
    uvicorn.run(crear_app_mcp(args.api), host=args.host, port=args.puerto, log_level="info")
    return 0


def cmd_avatar(args) -> int:
    import uvicorn
    from .avatar.servidor import ArteIncompleto, desde_paquete
    from .personajes import cargar
    paquete = cargar(_personajes(args) / args.personaje)
    try:
        app = desde_paquete(paquete, _datos(args), audio=Path(args.audio) if args.audio else None)
    except ArteIncompleto as e:
        print("✗ el avatar no se puede dibujar completo:\n  - " + "\n  - ".join(e.problemas))
        return 1
    print(f"avatar de «{paquete.slug}» en http://{args.host}:{args.puerto}/  ({len(paquete.avatar.estados)} estados)")
    uvicorn.run(app, host=args.host, port=args.puerto, log_level="info")
    return 0


def _en_un_hilo(app, host: str, puerto: int):
    """Un segundo servidor en el mismo proceso: el pod solo lanza y vigila un programa."""
    import threading
    import uvicorn
    servidor = uvicorn.Server(uvicorn.Config(app, host=host, port=puerto, log_level="warning"))
    hilo = threading.Thread(target=servidor.run, daemon=True)
    hilo.start()
    for _ in range(100):
        if servidor.started:
            return servidor
        if not hilo.is_alive():
            break
        time.sleep(0.05)
    raise RuntimeError(f"no se pudo abrir el puerto {puerto}")


def cmd_escenas_servir(args) -> int:
    import uvicorn
    from .avatar.servidor import ArteIncompleto, desde_paquete as avatar_desde_paquete
    from .escenas.config import EscenasIncompletas
    from .escenas.servidor import desde_paquete
    from .personajes import cargar
    paquete = cargar(_personajes(args) / args.personaje)
    datos = _datos(args)
    url_avatar = None if args.sin_avatar else f"http://{args.host}:{args.puerto_avatar}/"
    try:
        app = desde_paquete(paquete, datos, avatar_url=url_avatar)
        avatar = None if args.sin_avatar else avatar_desde_paquete(paquete, datos,
                                                                    audio=Path(args.audio) if args.audio else None)
    except (EscenasIncompletas, ArteIncompleto) as e:
        print("✗ no se puede salir al aire con escenas o avatar a medias:\n  - " + "\n  - ".join(e.problemas))
        return 1
    if avatar is not None:
        _en_un_hilo(avatar, args.host, args.puerto_avatar)
        print(f"avatar en {url_avatar}")
    print(f"escenas de «{paquete.slug}» en http://{args.host}:{args.puerto}/")
    # Sin registro de accesos: la página del show reporta su estado cada 250 ms, y en un pod que lleva horas al aire
    # eso llenaría el registro (y el disco del contenedor) de líneas que nadie lee.
    uvicorn.run(app, host=args.host, port=args.puerto, log_level="info", access_log=False)
    return 0


def cmd_escenas_ir(args) -> int:
    """Pide una escena al servidor que ya está sirviendo el show y espera a que la PÁGINA diga que la muestra:
    una orden mandada no es una orden cumplida (igual que `EscenaWeb`). 0 = la página la muestra, 1 = el servidor
    la rechazó o la página no lo confirmó a tiempo, 2 = no se pudo hablar con el servidor."""
    import httpx
    base = args.url.rstrip("/")
    try:
        r = httpx.post(f"{base}/v1/ordenes", json={"tipo": "escena", "nombre": args.escena}, timeout=5.0)
    except httpx.HTTPError as e:
        print(f"✗ no llegó la orden a {base}: {type(e).__name__}: {e}")
        return 2
    if r.status_code != 200:
        print(f"✗ {base} no aceptó la escena «{args.escena}» (HTTP {r.status_code}): {r.text[:300]}")
        return 1
    fin = time.monotonic() + args.espera
    while True:
        try:
            foto = httpx.get(f"{base}/v1/estado", timeout=3.0).json()
        except (httpx.HTTPError, ValueError):
            foto = {}
        estado, edad = foto.get("estado") or {}, foto.get("edad_ms")
        if estado.get("escena") == args.escena and edad is not None and edad <= 3000:
            print(f"✓ la página muestra «{args.escena}»")
            return 0
        if time.monotonic() >= fin:
            break
        time.sleep(0.4)
    visto = "no reporta" if edad is None or edad > 3000 else f"muestra «{estado.get('escena')}»"
    print(f"✗ la orden llegó, pero en {args.espera:g} s la página {visto} (¿hay una página abierta en {base}/?)")
    return 1


def _montaje(args):
    from .escenas import config
    paquete = _personajes(args) / args.personaje
    try:
        return config, paquete, config.cargar(paquete)
    except config.EscenasIncompletas as e:
        print("✗ " + "\n✗ ".join(e.problemas))
        raise SystemExit(2)


def cmd_escenas_traer(args) -> int:
    config, paquete, montaje = _montaje(args)
    desde = Path(args.desde)
    if not desde.is_dir():
        print(f"no existe la carpeta {desde}")
        return 2
    if args.registrar:
        try:
            cambiados = config.registrar(paquete, desde)
        except config.EscenasIncompletas as e:
            print("✗ " + "\n✗ ".join(e.problemas))
            return 1
        print(f"manifiesto actualizado: {len(cambiados)} archivo(s) cambiaron" + "".join(f"\n  - {a}" for a in cambiados))
        montaje = config.cargar(paquete)
    problemas = config.traer(montaje, desde, _datos(args))
    if problemas:
        print("✗ " + "\n✗ ".join(problemas))
        return 1
    print(f"✓ {len(montaje.manifiesto.archivos)} archivos en {montaje.carpeta_arte(_datos(args))}")
    return 0


def cmd_escenas_verificar(args) -> int:
    config, _, montaje = _montaje(args)
    problemas = config.revisar_arte(montaje, _datos(args))
    if problemas:
        print("✗ " + "\n✗ ".join(problemas))
        return 1
    print(f"✓ {len(montaje.manifiesto.archivos)} archivos coinciden con el manifiesto")
    return 0


_AYUDA_TOKEN_COCINA = ("archivo con el token del cliente «cocina» (si no, `token_archivo` de cocina-pc.yaml; "
                       "como último recurso la variable token_env)")


def _cocina_pc(args):
    from .cocina.cliente import ClienteHttp
    from .cocina.fuente import MetadatosYtDlp
    from .cocina.pc import ConfigPC
    from .cocina.token import del_config
    cfg = ConfigPC.desde_yaml(Path(args.config))
    token = del_config(cfg, archivo_cli=getattr(args, "token_archivo", None))
    cliente = ClienteHttp(cfg.api, token.valor) if token.valor else None
    return cfg, cliente, MetadatosYtDlp(cfg.yt_dlp) if cfg.yt_dlp else None


def _generos(cfg):
    from .cocina.genero import GenerosMusicBrainz
    return GenerosMusicBrainz(contacto=cfg.contacto) if cfg.genero_por_internet else None


def _log_a_archivo(cfg, nombre: str):
    """Además de la consola, un archivo en `estado` (1 MB × 3 copias): lo que pasó mientras nadie miraba la ventana.
    Regresa el manejador (para quitarlo en las pruebas), o None si no se pudo abrir: el log nunca tumba a la cocina."""
    import logging
    from logging.handlers import RotatingFileHandler

    tope = 1_000_000

    class _Rotativo(RotatingFileHandler):
        def doRollover(self):
            try:
                super().doRollover()
                self.maxBytes = tope
            except OSError:     # Windows no renombra un archivo que otro tiene abierto (el adaptador anterior terminando,
                self.maxBytes += tope       # alguien siguiéndolo): se sigue en el mismo y se reintenta más adelante;
                self.stream = self.stream or self._open()   # sin esto el registro se queda mudo desde ahí

    try:
        cfg.estado.mkdir(parents=True, exist_ok=True)
        h = _Rotativo(cfg.estado / nombre, maxBytes=tope, backupCount=3, encoding="utf-8")
    except OSError as e:
        logging.getLogger("vtshow.cocina").warning("no puedo escribir el log en %s: %s", cfg.estado, e)
        return None
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(h)
    return h


def _letras(cfg, siempre: bool = False):
    """El buscador de letras, o None si está apagado en la configuración. `siempre`: aunque esté apagado (el servidor
    lo vuelve a leer antes de cada canción y puede encenderse sin reiniciar)."""
    from .cocina.letra_internet import LetrasLRCLIB
    return LetrasLRCLIB(contacto=cfg.contacto) if (cfg.letra_por_internet or siempre) else None


def _vigilar_cocina(args) -> int:
    """El proceso de la tarea: lanza el adaptador y lo vuelve a levantar si se cae (ver `cocina/vigilante.py`)."""
    from .cocina import vigilante
    from .cocina.pc import ConfigPC
    _log_a_archivo(ConfigPC.desde_yaml(Path(args.config)), "vigilante.log")
    try:
        return vigilante.vigilar(vigilante.orden(args.config, args.token_archivo))
    except KeyboardInterrupt:
        print("detenido; si había una cocina en marcha sigue viva y la retomo al volver a arrancar")
        return 0


def cmd_cocina_servir(args) -> int:
    import logging
    from .cocina import vigilante
    from .cocina.adaptador import Adaptador
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.vigilado_por is None and not args.una_vez:
        return _vigilar_cocina(args)
    log = logging.getLogger("vtshow.cocina")
    cfg, cliente, metadatos = _cocina_pc(args)
    _log_a_archivo(cfg, "adaptador.log")
    if cliente is None or metadatos is None:
        from .cocina.token import del_config
        problema = del_config(cfg, archivo_cli=args.token_archivo).problema         # nunca el valor del token
        log.error("no arranco: %s", problema or "falta yt_dlp en la configuración")
        print(f"✗ {problema or 'falta yt_dlp en la configuración'}; corre `vtshow cocina revisar`")
        return 2
    from .cocina.pc import Interruptor
    adaptador = Adaptador(cfg, cliente, metadatos, generos=_generos(cfg), letras=_letras(cfg, siempre=True),
                          letras_activas=Interruptor(Path(args.config), "letra_por_internet", True, cfg.letra_por_internet))
    if args.vigilado_por is not None:
        vigilante.caja_negra(cfg.estado)            # queda abierta mientras viva el proceso
        adaptador.sigue = vigilante.sigue_vivo(args.vigilado_por)
    log.info("adaptador en marcha (pid %s)", os.getpid())
    try:                                            # salga por donde salga, el motivo queda escrito (#191)
        adaptador.servir(una_vez=args.una_vez)
    except KeyboardInterrupt:
        adaptador.parar.set()
        log.info("interrumpido")
        print("detenido; si había una cocina en marcha sigue viva y la retomo al volver a arrancar")
    except SystemExit as e:                         # a propósito (token rechazado, Núcleo viejo): insistir no sirve
        log.error("el adaptador se detiene: %s", e)
        return vigilante.NO_LEVANTAR
    except BaseException:
        log.critical("el adaptador se cae", exc_info=True)
        raise
    else:
        log.info("el adaptador terminó")
    return 0


def cmd_cocina_probar(args) -> int:
    import logging
    from .cocina.prueba import probar
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg, _, metadatos = _cocina_pc(args)
    _log_a_archivo(cfg, "probar.log")
    if metadatos is None:
        print("✗ falta yt_dlp en la configuración; corre `vtshow cocina revisar`")
        return 2
    r = probar(cfg, metadatos, titulo=args.titulo, artista=args.artista, link=args.link, personajes=_personajes(args),
               slug=args.personaje, generos=_generos(cfg), letras=_letras(cfg))
    print(json.dumps(r, indent=2, ensure_ascii=False))
    if r["estado"] == "lista":
        print("✓ canción lista: mezcla con dos copias iguales, guía, BPM y letra verificados")
        return 0
    print(f"✗ la canción quedó «{r['estado']}» (trabajo: {r['trabajo']}, {r['error']})")
    return 1


def cmd_cocina_rehacer_letra(args) -> int:
    """Rehace solo la letra de las canciones ya cocinadas, sin tocar su audio (#60)."""
    from .cocina import rehacer
    cfg, cliente, _ = _cocina_pc(args)
    if cliente is None or not cfg.letra_por_internet:
        print("✗ " + ("no tengo el token de la cocina (ver `vtshow cocina revisar`)" if cliente is None
                      else "la letra de internet está apagada en la configuración (`letra_por_internet`)"))
        return 2
    informe = rehacer.rehacer(cfg, cliente, _letras(cfg, siempre=True), solo=set(args.cancion or []), ensayo=args.ensayo)
    print(json.dumps(informe, indent=2, ensure_ascii=False))
    return 1 if informe["estados"].get("fallo") else 0


def cmd_cocina_medir_letra(args) -> int:
    """Con canciones ya cocinadas: qué haría la letra de internet con cada una. Solo imprime números (#60)."""
    from .cocina import medir_letra
    from .cocina.pc import ConfigPC
    cfg = ConfigPC.desde_yaml(Path(args.config))
    if not args.lista:
        print(json.dumps({"kid_con_guia_y_transcripcion": medir_letra.disponibles(cfg)}))
        return 0
    try:
        canciones = medir_letra.leer_lista(Path(args.lista))
    except (OSError, ValueError) as e:
        print(f"✗ la lista no sirve: {e}")
        return 2
    informe = medir_letra.medir(cfg, canciones, _letras(cfg, siempre=True))
    texto = json.dumps(informe, indent=2, ensure_ascii=False)
    if args.salida:
        Path(args.salida).write_text(texto + "\n", encoding="utf-8")
    print(texto)
    return 0


def cmd_cocina_revisar(args) -> int:
    from .cocina.revision import DesafiosJS, revisar
    cfg, cliente, metadatos = _cocina_pc(args)
    lineas = revisar(cfg, cliente, metadatos, (args.buscar, args.artista) if args.buscar else None, generos=_generos(cfg),
                     letras=_letras(cfg), desafios=DesafiosJS(), token_archivo=args.token_archivo)
    for ok, texto in lineas:
        print(("✓ " if ok else "✗ ") + texto)
    return 0 if all(ok for ok, _ in lineas) else 1


def cmd_setup(args) -> int:
    from .instalacion import arreglar, bloquea, entorno_efectivo, revisar
    # La instalación del NAS se define en despliegue/.env (VTSHOW_DATOS_HOST,
    # VTSHOW_PERSONAJES_HOST, los puertos): sin leerlo, setup revisaba ./datos y no veía la
    # instalación real. El entorno de la terminal manda sobre el archivo, como en Compose.
    entorno = entorno_efectivo(Path(args.env_file) if args.env_file else None)
    datos = Path(args.datos) if args.datos else Path(entorno.get("VTSHOW_DATOS_HOST") or _datos(args))
    cocina_config = Path(args.cocina_config) if args.cocina_config else None
    lineas = revisar(datos, _personajes(args), entorno=entorno, cocina_config=cocina_config)
    if args.arreglar:
        if args.si:
            confirmado = True
        else:
            try:
                respuesta = input("¿Arreglo lo seguro (crear carpetas de datos y poner 0600 en los secretos)? [s/N] ")
            except EOFError:
                respuesta = ""   # sin terminal (un cron, un pipe): nadie confirmó, no se toca nada
            confirmado = respuesta.strip().lower() in ("s", "sí", "si", "y")
        if confirmado:
            hechos = arreglar(datos)
            for h in hechos:
                print(f"✓ {h}")
            if not hechos:
                print("nada seguro que arreglar")
            lineas = revisar(datos, _personajes(args), entorno=entorno, cocina_config=cocina_config)
        else:
            print("sin arreglos (no confirmado)")
    marcas = {"bien": "✓ ", "mal": "✗ ", "aviso": "· "}
    for estado, texto in lineas:
        print(marcas[estado] + texto)
    return 1 if bloquea(lineas) else 0


def cmd_respaldar(args) -> int:
    from .reloj import RelojReal
    from .respaldo import respaldar_todo
    reloj = RelojReal()
    while True:
        hechos = respaldar_todo(_datos(args), Path(args.destino), reloj, conservar=args.conservar)
        print(f"✓ {len(hechos)} respaldo(s): " + ", ".join(h.name for h in hechos), flush=True)
        if not args.cada_min:
            return 0
        time.sleep(args.cada_min * 60)


def cmd_copiar_respaldos(args) -> int:
    """Copia los respaldos más recientes fuera del pool (#127), o con --revisar dice si la última copia está al día."""
    from .reloj import RelojReal
    from . import respaldo_fuera
    reloj = RelojReal()
    destino = Path(args.destino)
    if args.revisar:
        al_dia, texto = respaldo_fuera.revisar(destino, reloj, maximo_h=args.maximo_h)
        print(("✓ " if al_dia else "✗ ") + texto)
        return 0 if al_dia else 1
    if not args.origen:
        print("✗ falta --origen (la carpeta de los respaldos: <respaldos>/<base>/*.db)", file=sys.stderr)
        return 2
    while True:
        estado = respaldo_fuera.copiar_fuera(Path(args.origen), destino, reloj, conservar_dias=args.conservar_dias)
        for e in estado["errores"]:
            print(f"✗ {e}", flush=True)
        print(f"{'✓' if not estado['errores'] else '✗'} {len(estado['bases'])} base(s) copiadas a {destino}: "
              + ", ".join(f"{b['base']} ({b['bytes']} B, {b['sha256'][:12]})" for b in estado["bases"]), flush=True)
        if not args.cada_h:
            return 1 if estado["errores"] else 0
        time.sleep(args.cada_h * 3600)


def cmd_subir_copias(args) -> int:
    """Sube la copia de paso a la nube cifrada (#127), o con --revisar dice si la última subida verificada está al día."""
    from .reloj import RelojReal
    from . import respaldo_nube
    reloj = RelojReal()
    copia = Path(args.copia)
    if args.revisar:
        al_dia, texto = respaldo_nube.revisar(Path(args.estado or args.copia), reloj, maximo_h=args.maximo_h)
        print(("✓ " if al_dia else "✗ ") + texto)
        return 0 if al_dia else 1
    ejecutar = respaldo_nube.ejecutor(args.rclone)
    while True:
        try:
            estado = respaldo_nube.subir(copia, args.remoto, reloj, ejecutar=ejecutar, conservar_dias=args.conservar_dias,
                                         estado_en=args.estado)
        except respaldo_nube.NubeError as e:                     # rclone no existe o se colgó: se dice y se reintenta
            estado = {"errores": [str(e)]}
        for e in estado["errores"]:
            print(f"✗ {e}", flush=True)
        if estado.get("sin_cambios"):
            print("· la última copia de paso ya está verificada en la nube", flush=True)
        elif not estado["errores"]:
            print(f"✓ {len(estado['subidas'])} archivo(s) cifrados en {args.remoto} y verificados; "
                  f"{estado['borradas']} vieja(s) borradas de la nube", flush=True)
        if not args.cada_min:
            return 1 if estado["errores"] else 0
        time.sleep(args.cada_min * 60)


def cmd_nube_configurar(args) -> int:
    from . import nube_config
    return nube_config.main_interactivo(args.config, args.forzar, args.rclone)


def cmd_restaurar(args) -> int:
    from .respaldo import restaurar
    destino = restaurar(Path(args.respaldo), Path(args.destino), forzar=args.forzar)
    print(f"✓ restaurado en {destino}")
    return 0


def cmd_simular(args) -> int:
    from .nucleo.app import Nucleo
    from .reloj import RelojFalso
    with tempfile.TemporaryDirectory() as tmp:
        reloj = RelojFalso()
        n = Nucleo(datos=Path(tmp), personajes_dir=_personajes(args), reloj=reloj)
        try:
            return _simular(args, n, tmp, reloj)
        finally:
            n.cerrar()          # en Windows una base abierta no se puede borrar (WinError 32)


def _voz_local(tmp: str, reloj, subcarpeta: str = "voz"):
    """La capa de voz de verdad con un proveedor de pruebas, sin bocina (para `simular --voz local`)."""
    from .adaptadores.voz import ReproductorFalso, VozReal
    from .voz.proveedores import Murmullo
    from .voz.servicio import ServicioVoz
    return VozReal(ServicioVoz(Murmullo(), Path(tmp) / subcarpeta, reloj=reloj, motivo="simulación"),
                   ReproductorFalso(reloj), reloj)


def _simular(args, n, tmp: str, reloj) -> int:
    from .reloj import HORA
    from .simulacion import Escenario, Simulacion, correr_varias
    slugs = list(dict.fromkeys(args.slug))
    for slug in slugs:
        n.alta_personaje(slug)
    inicio = time.time()
    if len(slugs) == 1:
        voz = _voz_local(tmp, reloj) if args.voz == "local" else None
        reporte = Simulacion(n, slugs[0], Escenario(semilla=args.semilla, duracion_ms=int(args.horas * HORA),
                                                    cerebro=args.cerebro,
                                                    saludos_sonidero=2 if voz else 0),
                             voz=voz).correr()
        print(json.dumps(reporte.metricas, indent=2, ensure_ascii=False, default=str))
        print(f"\n{args.horas} h simuladas en {time.time() - inicio:.1f} s")
        if reporte.problemas:
            print("✗ problemas:\n  - " + "\n  - ".join(reporte.problemas))
            return 1
        print("✓ sin problemas")
        return 0
    sims = []
    for i, slug in enumerate(slugs):
        voz = _voz_local(tmp, reloj, f"voz-{slug}") if args.voz == "local" else None
        sims.append(Simulacion(n, slug, Escenario(semilla=args.semilla + i, duracion_ms=int(args.horas * HORA),
                                                  cerebro=args.cerebro,
                                                  saludos_sonidero=2 if voz else 0), voz=voz))
    reportes = correr_varias(sims)
    malo = False
    for slug, reporte in zip(slugs, reportes):
        print(f"── {slug} ──")
        print(json.dumps(reporte.metricas, indent=2, ensure_ascii=False, default=str))
        if reporte.problemas:
            malo = True
            print("✗ problemas:\n  - " + "\n  - ".join(reporte.problemas))
    print(f"\n{args.horas} h simuladas por personaje, {len(slugs)} personajes en el mismo Núcleo, en {time.time() - inicio:.1f} s")
    print("✗ hubo problemas" if malo else "✓ sin problemas")
    return 1 if malo else 0


_ENCABEZADO_MANIFIESTO = """\
# Los binarios (.pngRemix, PNG de expresiones) no van en el repo: viven en
# $VTSHOW_DATOS/<carpeta>. Cada archivo se registra aquí con su SHA-256 para
# verificar que el pod usa el correcto. Generado con `vtshow arte extraer`.
"""


def cmd_arte_extraer(args) -> int:
    import yaml
    from .arte import remix
    from .personajes.paquete import AvatarYaml, _yaml

    paquete = _personajes(args) / args.personaje
    if not paquete.is_dir():
        print(f"no existe el paquete {paquete}")
        return 2
    modelo = Path(args.modelo)
    carpeta = Path("arte") / args.personaje / re.sub(r"[^a-z0-9]+", "-", modelo.stem.lower()).strip("-")
    destino = _datos(args) / carpeta
    try:
        r = remix.extraer(modelo, destino)
    except remix.ModeloInvalido as e:
        print(f"✗ {modelo.name}: {e}")
        return 1
    print(f"{len(r['estados'])} expresiones, {r['capas']} capas → {destino}")
    for aviso in r["avisos"]:
        print(f"  aviso: {aviso}")
    if r["imagenes_sin_uso"]:
        print(f"  imágenes que ningún estado usa (no se copiaron): {', '.join(r['imagenes_sin_uso'])}")
    manifiesto = paquete / "arte" / "manifiesto.yaml"
    manifiesto.parent.mkdir(exist_ok=True)
    cuerpo = {"modelo": modelo.name, "carpeta": carpeta.as_posix(), "archivos": r["manifiesto"]}
    manifiesto.write_text(_ENCABEZADO_MANIFIESTO + yaml.safe_dump(cuerpo, allow_unicode=True, sort_keys=False,
                                                                   default_flow_style=None, width=200),
                          encoding="utf-8")
    print(f"manifiesto → {manifiesto}")
    avatar = paquete / "avatar.yaml"
    if avatar.is_file():
        estados = set(AvatarYaml(**_yaml(avatar)).estados)
        nuevos, sobran = sorted(set(r["estados"]) - estados), sorted(estados - set(r["estados"]))
        if nuevos:
            print(f"  en el modelo pero no en avatar.yaml: {', '.join(nuevos)}")
        if sobran:
            print(f"✗ avatar.yaml pide estados que el modelo no tiene: {', '.join(sobran)}")
            return 1
    return 0


def cmd_arte_verificar(args) -> int:
    from .arte import remix
    from .personajes.paquete import _yaml

    manifiesto = _personajes(args) / args.personaje / "arte" / "manifiesto.yaml"
    m = _yaml(manifiesto) if manifiesto.is_file() else {}
    if not m.get("carpeta"):
        print(f"{manifiesto}: sin carpeta de arte registrada")
        return 2
    problemas = remix.verificar(_datos(args) / m["carpeta"], m.get("archivos") or [])
    if problemas:
        print("✗ " + "\n✗ ".join(problemas))
        return 1
    print(f"✓ {len(m['archivos']) - 1} archivos coinciden con el manifiesto")
    return 0


def cmd_memoria_importar(args) -> int:
    import hashlib
    from .nucleo import memoria
    archivo = Path(args.archivo)
    if not archivo.is_file():
        print(f"no existe {archivo}")
        return 2
    try:
        p = _nucleo(args).personaje(args.personaje)
        texto = archivo.read_text(encoding="utf-8")
        r = memoria.importar(p, texto, fuente=archivo.name, guardar=not args.revisar)
    except (ErrorVtshow, UnicodeDecodeError) as e:
        print(f"✗ {e}")
        return 2
    print(("Revisión (no se guardó nada)" if args.revisar else "Importado") + f": {archivo.name} "
          f"({hashlib.sha256(texto.encode()).hexdigest()[:12]})")
    print(json.dumps(r, indent=2, ensure_ascii=False))
    if r["con_termino_protegido_cambiado"]:
        print(f"  {r['con_termino_protegido_cambiado']} fragmento(s) traían un término protegido y quedó como «el manager».")
    print(f"  en la base: {memoria.total(p)} fragmentos. Los datos viven en {p.db.ruta}, fuera del repo.")
    return 0


def cmd_comunidad_importar(args) -> int:
    import hashlib
    from .nucleo import importar_fans
    archivo = Path(args.archivo)
    if not archivo.is_file():
        print(f"no existe {archivo}")
        return 2
    mapeo_roles = None
    if getattr(args, "mapeo_roles", None):
        try:
            mapeo_roles = json.loads(args.mapeo_roles)
            if not isinstance(mapeo_roles, dict) or any(
                    not isinstance(k, str) or not isinstance(v, str) for k, v in mapeo_roles.items()):
                raise ValueError("mapeo_roles no es un objeto texto->texto")
        except Exception as e:  # solo el tipo: jamás el contenido
            print(f"✗ no se pudo importar ({type(e).__name__})")
            return 2
    try:
        crudo = archivo.read_bytes()
        datos = json.loads(crudo.decode("utf-8-sig"))   # utf-8-sig: acepta el BOM de Windows
        p = _nucleo(args).personaje(args.personaje)
        r = importar_fans.importar(p, datos, fuente=archivo.name, guardar=not args.revisar,
                                   mapeo_roles=mapeo_roles)
    except importar_fans.ErrorImportar as e:
        # Su detalle es seguro por construcción: solo tipo de problema y posición.
        print(f"✗ {e.codigo}: {e.detalle}")
        return 2
    except (ErrorVtshow, UnicodeDecodeError, json.JSONDecodeError, OSError) as e:
        # Solo el tipo (y el código de dominio si lo hay): jamás contenido del archivo.
        codigo = getattr(e, "codigo", None)
        print(f"✗ no se pudo importar ({type(e).__name__}" + (f": {codigo})" if codigo else ")"))
        return 2
    except Exception as e:
        # #97: CUALQUIER otro error (NaN/Infinity, RecursionError, OverflowError…)
        # se imprime sin traceback y solo con su tipo, nunca con contenido.
        print(f"✗ no se pudo importar ({type(e).__name__})")
        return 2
    print(("Revisión (no se guardó nada)" if args.revisar else "Importado") + f": {archivo.name} "
          f"({hashlib.sha256(crudo).hexdigest()[:12]})")
    print(json.dumps(r, indent=2, ensure_ascii=False))
    print(f"  los datos viven en {p.db.ruta}, fuera del repo.")
    return 0
def cmd_conductor(args) -> int:
    from .conductor import servicio
    carpeta = Path(args.audio) if args.audio else _datos(args) / "personajes" / args.personaje
    return servicio.servir(api=args.api, slug=args.personaje, carpeta_audio=carpeta,
                           token_archivo=args.token_archivo, url_avatar=args.avatar_url,
                           url_escenas=args.escenas_url, espera_canto_ms=args.espera_canto_ms,
                           registro_esperas=args.registro_esperas or os.environ.get("VTSHOW_CONDUCTOR_ESPERAS") or None)


def cmd_conductor_esperas(args) -> int:
    """Resume lo que el Conductor anotó de cuánto tarda en arrancar cada canción (#133)."""
    from .conductor import esperas
    ruta = Path(args.archivo)
    if not ruta.is_file():
        print(f"✗ no existe {ruta}: arranca el Conductor con --registro-esperas (o VTSHOW_POD_CONDUCTOR_ESPERAS en el pod) y deja cantar canciones", file=sys.stderr)
        return 2
    registros = esperas.leer(ruta)
    print(esperas.texto(esperas.resumir(registros, args.limite_ms)))
    return 0 if registros else 1


def cmd_cerebro(args) -> int:
    from .cerebro import servicio
    if args.sub == "llave":
        return servicio.guardar(_datos(args), proveedor=args.proveedor)
    if args.sub == "probar":
        if args.todos:
            return servicio.probar_todos(datos=_datos(args), personajes_dir=_personajes(args), slug=args.personaje,
                                         completo=args.completo)
        return servicio.probar(datos=_datos(args), personajes_dir=_personajes(args), slug=args.personaje,
                               completo=args.completo, perfil=args.perfil, preguntas=args.pregunta or ())
    return servicio.servir(datos=_datos(args), api=args.api, slug=args.personaje, token_archivo=args.token_archivo)


def cmd_ingesta_twitch(args) -> int:
    from .ingesta import servicio
    return servicio.servir(datos=_datos(args), api=args.api, slug=args.personaje,
                           token_archivo=args.token_archivo)


def cmd_ingesta_youtube(args) -> int:
    from .ingesta import servicio
    return servicio.servir_youtube(datos=_datos(args), api=args.api, slug=args.personaje,
                                   token_archivo=args.token_archivo)


def crear_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vtshow", description="Motor de shows en vivo para VTubers de IA")
    ap.add_argument("--datos", help="carpeta de datos (por defecto $VTSHOW_DATOS o ./datos)")
    ap.add_argument("--personajes", help="carpeta de paquetes (por defecto $VTSHOW_PERSONAJES o ./personajes)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("validar", help="revisa un paquete de personaje")
    s.add_argument("ruta")
    s.set_defaults(f=cmd_validar)

    per = sub.add_parser("personaje", help="crear o registrar personajes").add_subparsers(dest="sub", required=True)
    s = per.add_parser("nuevo", help="crea un paquete desde la plantilla")
    s.add_argument("slug")
    s.add_argument("--nombre", required=True)
    s.set_defaults(f=cmd_personaje_nuevo)
    s = per.add_parser("alta", help="crea su base y lo registra en el anfitrión")
    s.add_argument("slug")
    s.set_defaults(f=cmd_personaje_alta)

    s = sub.add_parser("migrar", help="aplica migraciones pendientes")
    s.set_defaults(f=cmd_migrar)

    tok = sub.add_parser("token", help="tokens de la API").add_subparsers(dest="sub", required=True)
    s = tok.add_parser("nuevo")
    s.add_argument("--cliente", required=True, choices=["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"])
    s.add_argument("--personaje", action="append", help="repetible; sin él, todos")
    s.add_argument("--nota")
    s.set_defaults(f=cmd_token_nuevo)
    s = tok.add_parser("revocar", help="quita los tokens de un cliente para un personaje (rotación)")
    s.add_argument("--cliente", required=True, choices=["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"])
    s.add_argument("--personaje", required=True)
    s.set_defaults(f=cmd_token_revocar)
    s = tok.add_parser("listar", help="lista los tokens sin mostrar hashes completos")
    s.set_defaults(f=cmd_token_listar)

    s = sub.add_parser("servir", help="levanta la API y el Programador")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--puerto", type=int, default=8770)
    s.add_argument("--sin-programador", action="store_true")
    s.add_argument("--docs", action="store_true",
                   help="publica /docs, /redoc y /openapi.json (solo desarrollo; también VTSHOW_API_DOCS=1)")
    s.set_defaults(f=cmd_servir)

    s = sub.add_parser("mcp", help="servidor MCP para el puente del manager, sobre la API")
    s.add_argument("--api", default=os.environ.get("VTSHOW_API", "http://127.0.0.1:8770"),
                   help="URL de la API del Núcleo (privada)")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--puerto", type=int, default=8771)
    s.set_defaults(f=cmd_mcp)

    s = sub.add_parser("avatar", help="sirve la página del avatar (para el navegador del stream)")
    s.add_argument("--personaje", required=True)
    s.add_argument("--host", default="127.0.0.1", help="solo esta máquina: la página no tiene tokens")
    s.add_argument("--puerto", type=int, default=8772)
    s.add_argument("--audio", help="carpeta de las canciones (por defecto datos/personajes/<slug>)")
    s.set_defaults(f=cmd_avatar)

    esc = sub.add_parser("escenas", help="las escenas web (lo que antes eran las de OBS)").add_subparsers(
        dest="sub", required=True)
    s = esc.add_parser("servir", help="sirve las escenas y el avatar para el navegador del stream")
    s.add_argument("--personaje", required=True)
    s.add_argument("--host", default="127.0.0.1", help="solo esta máquina: las páginas no tienen tokens")
    s.add_argument("--puerto", type=int, default=8773)
    s.add_argument("--puerto-avatar", type=int, default=8772)
    s.add_argument("--sin-avatar", action="store_true", help="solo las escenas")
    s.add_argument("--audio", help="carpeta de las canciones (por defecto datos/personajes/<slug>)")
    s.set_defaults(f=cmd_escenas_servir)
    s = esc.add_parser("traer", help="copia a datos/ los archivos del manifiesto desde una carpeta (solo la lee)")
    s.add_argument("--personaje", required=True)
    s.add_argument("--desde", required=True, help="la carpeta de origen, p. ej. la de los archivos de OBS")
    s.add_argument("--registrar", action="store_true", help="un archivo cambió a propósito: vuelve a calcular su SHA-256")
    s.set_defaults(f=cmd_escenas_traer)
    s = esc.add_parser("verificar", help="revisa que datos/ coincida con el manifiesto de las escenas")
    s.add_argument("--personaje", required=True)
    s.set_defaults(f=cmd_escenas_verificar)
    s = esc.add_parser("ir", help="cambia a una escena el show que ya está sirviendo y confirma que la página la muestra")
    s.add_argument("escena", help="el nombre de la escena (EN VIVO, CANTO…), no su id")
    s.add_argument("--url", default="http://127.0.0.1:8773", help="el servidor de las escenas (dentro del pod: el de por defecto)")
    s.add_argument("--espera", type=float, default=15.0, help="segundos para que la página lo confirme")
    s.set_defaults(f=cmd_escenas_ir)
    coc = sub.add_parser("cocina", help="la cocina de canciones en la PC").add_subparsers(dest="sub", required=True)
    s = coc.add_parser("servir", help="toma trabajos de la API y los cocina, uno a la vez")
    s.add_argument("--config", required=True, help="cocina-pc.yaml (ver despliegue/cocina-pc.ejemplo.yaml)")
    s.add_argument("--token-archivo", help=_AYUDA_TOKEN_COCINA)
    s.add_argument("--una-vez", action="store_true", help="cocina un trabajo y sale (la primera prueba)")
    s.add_argument("--vigilado-por", type=int, help=argparse.SUPPRESS)   # lo pone el vigilante al lanzar el adaptador
    s.set_defaults(f=cmd_cocina_servir)
    s = coc.add_parser("probar", help="cocina UNA canción de verdad con un Núcleo efímero en esta PC (sin el NAS)")
    s.add_argument("--config", required=True)
    s.add_argument("--token-archivo", help=_AYUDA_TOKEN_COCINA)
    s.add_argument("--titulo", required=True)
    s.add_argument("--artista")
    s.add_argument("--link", help="un link de YouTube; sin él se busca la versión oficial")
    s.add_argument("--personaje", help="el paquete de personaje a cargar (por defecto el primero)")
    s.set_defaults(f=cmd_cocina_probar)
    s = coc.add_parser("rehacer-letra", help="rehace solo la letra de las canciones ya cocinadas (no toca el audio)")
    s.add_argument("--config", required=True)
    s.add_argument("--token-archivo", help=_AYUDA_TOKEN_COCINA)
    s.add_argument("--cancion", type=int, action="append", help="solo esta canción (número del catálogo); se puede repetir")
    s.add_argument("--ensayo", action="store_true", help="dice qué haría, sin cambiar nada")
    s.set_defaults(f=cmd_cocina_rehacer_letra)

    s = coc.add_parser("medir-letra", help="mide la letra de internet con canciones ya cocinadas (solo imprime números)")
    s.add_argument("--config", required=True)
    s.add_argument("--lista", help="archivo con «kid<TAB>título<TAB>artista» por línea; sin él, dice qué kid hay")
    s.add_argument("--salida", help="además, guarda el informe (solo números) en este archivo")
    s.set_defaults(f=cmd_cocina_medir_letra)
    s = coc.add_parser("revisar", help="revisa la PC, el token y la búsqueda antes de cocinar de verdad")
    s.add_argument("--config", required=True)
    s.add_argument("--token-archivo", help=_AYUDA_TOKEN_COCINA)
    s.add_argument("--buscar", help="título de una canción para probar la búsqueda de la versión oficial")
    s.add_argument("--artista")
    s.set_defaults(f=cmd_cocina_revisar)

    s = sub.add_parser("setup", help="revisa la instalación entera y dice qué falta (sin imprimir secretos)")
    s.add_argument("--arreglar", action="store_true",
                   help="arregla solo lo seguro (crear carpetas de datos, permisos 0600), con confirmación")
    s.add_argument("--si", action="store_true", help="con --arreglar: no pedir confirmación")
    s.add_argument("--cocina-config", help="también revisa que exista esta configuración de la cocina (cocina-pc.yaml)")
    s.add_argument("--env-file", default="despliegue/.env",
                   help="el .env de Compose (por defecto despliegue/.env): de ahí salen VTSHOW_DATOS_HOST, "
                        "VTSHOW_PERSONAJES_HOST y los puertos; el entorno de la terminal manda sobre él")
    s.set_defaults(f=cmd_setup)

    s = sub.add_parser("respaldar", help="respalda todas las bases")
    s.add_argument("--destino", required=True)
    s.add_argument("--conservar", type=int, default=72)
    s.add_argument("--cada-min", type=int, default=0, help="repetir cada N minutos (0 = una vez)")
    s.set_defaults(f=cmd_respaldar)

    s = sub.add_parser("copiar-respaldos", help="copia el respaldo más reciente de cada base a OTRO destino (fuera del pool), "
                                                "verificada con SHA-256, y deja su estado; con --revisar dice si la última copia está al día")
    s.add_argument("--origen", help="la carpeta de los respaldos (<respaldos>/<base>/*.db), la que llena `respaldar`")
    s.add_argument("--destino", required=True, help="la carpeta de afuera del pool (un disco externo o un equipo montado)")
    s.add_argument("--conservar-dias", type=int, default=14, help="cuántos días de copias se guardan (siempre quedan las 3 más nuevas)")
    s.add_argument("--cada-h", type=float, default=0, help="repite cada tantas horas (0: una sola vez)")
    s.add_argument("--revisar", action="store_true", help="no copia: sale con 1 si la última copia completa tiene más de --maximo-h")
    s.add_argument("--maximo-h", type=float, default=26, help="la edad máxima de la última copia completa para --revisar")
    s.set_defaults(f=cmd_copiar_respaldos)
    s = sub.add_parser("subir-copias", help="sube la carpeta de paso de `copiar-respaldos` a la nube CIFRADA (rclone crypt), la "
                                            "comprueba con cryptcheck y deja su estado; con --revisar dice si la última subida está al día")
    s.add_argument("--copia", required=True, help="la carpeta de paso que llena `copiar-respaldos` (<copia>/<base>/*.db)")
    s.add_argument("--estado", help="la carpeta donde se guarda copia-nube.json (por defecto, la misma carpeta de paso)")
    s.add_argument("--remoto", default="nube:", help="el remoto CIFRADO de rclone (lo escribe `nube-configurar`; por defecto «nube:»)")
    s.add_argument("--rclone", default="rclone", help="el ejecutable de rclone")
    s.add_argument("--conservar-dias", type=int, default=14, help="cuántos días de copias quedan en la nube (siempre las 3 más nuevas)")
    s.add_argument("--cada-min", type=float, default=0, help="revisa y sube lo nuevo cada tantos minutos (0: una sola vez)")
    s.add_argument("--revisar", action="store_true", help="no sube: sale con 1 si la última copia verificada en la nube tiene más de --maximo-h")
    s.add_argument("--maximo-h", type=float, default=26, help="la edad máxima de la copia verificada para --revisar")
    s.set_defaults(f=cmd_subir_copias)
    s = sub.add_parser("nube-configurar", help="la configuración guiada de la copia en la nube (Google Drive cifrado): la corre el manager, "
                                               "en una terminal; pide el código de Google y las claves con la escritura oculta")
    s.add_argument("--config", default="/config/rclone.conf", help="dónde se escribe rclone.conf (0600, fuera del repo)")
    s.add_argument("--rclone", default="rclone", help="el ejecutable de rclone")
    s.add_argument("--forzar", action="store_true", help="reemplazar una configuración que ya existe")
    s.set_defaults(f=cmd_nube_configurar)
    s = sub.add_parser("restaurar", help="restaura una base desde un respaldo (el origen debe ser un archivo "
                                         "de respaldo, sin un -wal al lado; no una base viva)")
    s.add_argument("respaldo", help="archivo de respaldo de origen (sin -wal al lado)")
    s.add_argument("destino")
    s.add_argument("--forzar", action="store_true")
    s.set_defaults(f=cmd_restaurar)

    s = sub.add_parser("simular", help="simula un show completo con adaptadores falsos")
    s.add_argument("--slug", action="append", default=None,
                   help="personaje a simular; repetible: con dos o más, conviven en el mismo Núcleo, un show tras otro")
    s.add_argument("--horas", type=float, default=2.0)
    s.add_argument("--semilla", type=int, default=7)
    s.add_argument("--cerebro", choices=["falso", "openai-falso", "meta-falso"], default="falso",
                   help="«openai-falso» / «meta-falso» corren el Cerebro real (prompt, presupuesto, guardias) "
                        "contra un OpenAI o un Meta de mentiras")
    s.add_argument("--voz", choices=["falsa", "local"], default="falsa",
                   help="«local»: cada línea pasa por la capa de voz real (voz de pruebas, filtros y caché)")
    s.set_defaults(f=cmd_simular)

    arte = sub.add_parser("arte", help="arte del personaje (modelos de PNGTuber Remix)").add_subparsers(
        dest="sub", required=True)
    s = arte.add_parser("extraer", help="saca las expresiones de un .pngRemix como capas y registra el manifiesto")
    s.add_argument("modelo")
    s.add_argument("--personaje", required=True)
    s.set_defaults(f=cmd_arte_extraer)
    s = arte.add_parser("verificar", help="revisa que las capas en datos/ coincidan con el manifiesto")
    s.add_argument("--personaje", required=True)
    s.set_defaults(f=cmd_arte_verificar)

    mem = sub.add_parser("memoria", help="memoria de streams y de fans").add_subparsers(dest="sub", required=True)
    s = mem.add_parser("importar", help="importa MEMORIA-STREAMS.md (que vive fuera del repo) a la base del personaje")
    s.add_argument("archivo")
    s.add_argument("--personaje", required=True)
    s.add_argument("--revisar", action="store_true", help="solo cuenta y revisa; no guarda nada")
    s.set_defaults(f=cmd_memoria_importar)

    com = sub.add_parser("comunidad", help="comunidad del personaje (fans)").add_subparsers(dest="sub", required=True)
    s = com.add_parser("importar", help="importa el archivo de comunidad del sistema actual (vive fuera del repo)")
    s.add_argument("archivo")
    s.add_argument("--personaje", required=True)
    s.add_argument("--revisar", action="store_true", help="solo cuenta y valida; no guarda nada")
    s.add_argument("--mapeo-roles", metavar="JSON",
                   help='mapeo de roles propios a genéricos, como JSON: {"staff_interno": "equipo"}')
    s.set_defaults(f=cmd_comunidad_importar)
    s = sub.add_parser("conductor", help="el Conductor contra la API del Núcleo: toma la fila, dice las líneas, "
                                         "cambia de escena y canta (el proceso que supervisa el pod)")
    s.add_argument("--api", default=os.environ.get("VTSHOW_API_URL") or os.environ.get("VTSHOW_API", "http://127.0.0.1:8770"),
                   help="URL de la API del Núcleo, por la red privada (por defecto $VTSHOW_API_URL o $VTSHOW_API)")
    s.add_argument("--personaje", required=True)
    s.add_argument("--token-archivo", help="archivo con el token del cliente «conductor» (el secreto montado del pod; "
                                           "si no, $VTSHOW_TOKEN_CONDUCTOR). Nunca un argumento con el token mismo")
    s.add_argument("--audio", help="carpeta de audio que sirve la página del avatar (por defecto datos/personajes/<slug>)")
    s.add_argument("--escenas-url", default="http://127.0.0.1:8773", help="el servidor de las escenas del pod")
    s.add_argument("--avatar-url", default="http://127.0.0.1:8772", help="el servidor del avatar del pod")
    s.add_argument("--espera-canto-ms", type=int, default=3000,
                   help="cuánto se espera a que una canción arranque tras precargarla (la página baja la mezcla y verifica su SHA-256)")
    s.add_argument("--registro-esperas", metavar="ARCHIVO",
                   help="anota en este archivo (una línea JSON por canción) cuánto tarda en arrancar cada una, para medir "
                        "--espera-canto-ms con la red real (por defecto $VTSHOW_CONDUCTOR_ESPERAS); se resume con `vtshow conductor-esperas`")
    s.set_defaults(f=cmd_conductor)
    s = sub.add_parser("conductor-esperas", help="resume el archivo de esperas del Conductor: mín., mediana, p95 y máx. del "
                                                 "arranque de las canciones y si `--espera-canto-ms` está corta o sobra")
    s.add_argument("archivo")
    s.add_argument("--limite-ms", type=int, help="la espera contra la que se compara (por defecto, la anotada en el archivo)")
    s.set_defaults(f=cmd_conductor_esperas)

    cer = sub.add_parser("cerebro", help="el Cerebro (OpenAI o Meta): servicio, key y prueba")
    cer.add_argument("sub", nargs="?", choices=["servir", "llave", "probar"], default="servir")
    cer.add_argument("--api", default=os.environ.get("VTSHOW_API", "http://127.0.0.1:8770"),
                     help="URL de la API del Núcleo (privada)")
    cer.add_argument("--personaje", help="el personaje del Cerebro")
    cer.add_argument("--token-archivo", help="archivo con el token del cliente «cerebro» (si no, VTSHOW_TOKEN_CEREBRO)")
    cer.add_argument("--completo", action="store_true", help="con `probar`: dos llamadas con la Biblia, para ver la caché")
    cer.add_argument("--perfil", help="con `probar`: prueba ese perfil de cerebro.yaml (p. ej. ember) sin cambiar el que está en uso")
    cer.add_argument("--todos", action="store_true", help="con `probar`: cada perfil de cerebro.yaml, uno tras otro; el que no tenga key se salta")
    cer.add_argument("--pregunta", action="append", metavar="TEXTO",
                     help="con `probar`: una llamada por cada pregunta (se repite), con la memoria de streams como en un turno "
                          "de verdad; dice cuántos recuerdos recibió, nunca cuáles. No va con --completo ni --todos")
    cer.add_argument("--proveedor", choices=["openai", "meta"], default="openai", help="con `llave`: de cuál proveedor es la key")
    cer.set_defaults(f=cmd_cerebro)

    ing = sub.add_parser("ingesta", help="la ingesta de las redes (Twitch, YouTube)").add_subparsers(
        dest="sub", required=True)
    s = ing.add_parser("twitch", help="lee el chat de Twitch y publica los mensajes del personaje")
    s.add_argument("--api", default=os.environ.get("VTSHOW_API", "http://127.0.0.1:8770"),
                   help="URL de la API del Núcleo (privada)")
    s.add_argument("--personaje", required=True)
    s.add_argument("--token-archivo", help="archivo con el token del cliente «ingesta» (si no, VTSHOW_TOKEN_INGESTA)")
    s.set_defaults(f=cmd_ingesta_twitch)
    s = ing.add_parser("youtube", help="lee el chat de YouTube y publica los mensajes del personaje")
    s.add_argument("--api", default=os.environ.get("VTSHOW_API", "http://127.0.0.1:8770"),
                   help="URL de la API del Núcleo (privada)")
    s.add_argument("--personaje", required=True)
    s.add_argument("--token-archivo", help="archivo con el token del cliente «ingesta» (si no, VTSHOW_TOKEN_INGESTA)")
    s.set_defaults(f=cmd_ingesta_youtube)

    from .voz.cli import registrar as registrar_voz
    registrar_voz(sub, _datos, _personajes)
    from .avatar.cli import registrar as registrar_boca
    registrar_boca(sub)
    from .pod.cli import registrar as registrar_pod
    registrar_pod(sub)
    return ap


def main(argv: list[str] | None = None) -> int:
    _consola_utf8()
    args = crear_parser().parse_args(argv)
    if args.cmd == "cerebro" and args.sub != "llave" and not args.personaje:
        print("falta --personaje")
        return 2
    if args.cmd == "cerebro" and args.perfil and args.todos:
        print("--perfil y --todos no van juntos")
        return 2
    if args.cmd == "cerebro" and args.pregunta:
        if args.sub != "probar" or args.todos or args.completo:
            print("--pregunta es de `cerebro probar` y no va con --todos ni --completo")
            return 2
        if any(not q.strip() for q in args.pregunta):
            print("una --pregunta está vacía")
            return 2
    if args.cmd == "simular" and not args.slug:
        candidatos = sorted(d.name for d in _personajes(args).iterdir() if d.is_dir() and not d.name.startswith("_"))
        if not candidatos:
            print("no hay paquetes de personaje")
            return 2
        args.slug = [candidatos[0]]
    return args.f(args)


if __name__ == "__main__":
    raise SystemExit(main())
