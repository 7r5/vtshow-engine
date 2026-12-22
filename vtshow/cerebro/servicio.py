"""El Cerebro como servicio (un contenedor aparte) y su prueba con la key real.

    vtshow cerebro --api http://nucleo:8770 --personaje <slug>  # el servicio; token en VTSHOW_TOKEN_CEREBRO
    vtshow cerebro llave [--proveedor meta]                      # guarda la key en los secretos, sin pasar por el chat
    vtshow cerebro probar --personaje <slug> [--completo] [--perfil ember | --todos]   # llamadas reales de centavos

El servicio solo habla con la API del Núcleo (token del cliente «cerebro») y con el proveedor que le toca según
el perfil de cerebro.yaml (la key de datos/secretos/openai.yaml o meta.yaml; nunca la de uno con el otro). No abre
ninguna base.
"""
from __future__ import annotations

import getpass
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Callable, Mapping, Sequence

import httpx

from ..errores import ErrorVtshow
from ..nucleo import cerebro as nucleo_cerebro, consumo, memoria
from ..personajes.paquete import cargar_cerebro
from ..reloj import Reloj, RelojReal
from .backend import BackendHttp, BackendLocal
from .cliente_meta import ClienteMeta
from .cliente_openai import ClienteOpenAI
from .esquema import NOMBRE_TURNO, esquema_turno
from .guardia import Llamador
from .prompt import Trabajo, parte_fija, parte_variable_turno
from .secretos import PROVEEDORES, FiltroDeLog, Llave, SinLlave, cargar_llave, guardar_llave, ocultar
from .trabajador import Cerebro

CLIENTES = {"openai": ClienteOpenAI, "meta": ClienteMeta}


def _token(entorno: Mapping[str, str], archivo: str | None) -> str:
    if archivo:
        return Path(archivo).read_text(encoding="utf-8").strip()
    token = entorno.get("VTSHOW_TOKEN_CEREBRO", "").strip()
    if not token:
        raise SinLlave("falta el token del Cerebro: VTSHOW_TOKEN_CEREBRO o --token-archivo "
                       "(se crea con `vtshow token nuevo --cliente cerebro --personaje <slug>`)")
    return token


def _logs(llave: Llave | None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(FiltroDeLog(llave))
    logging.getLogger("httpx").setLevel(logging.WARNING)      # no cuenta cada petición; el libro del gasto sí


def servir(*, datos: Path, api: str, slug: str, token_archivo: str | None = None,
           entorno: Mapping[str, str] | None = None, backend: BackendHttp | None = None) -> int:
    entorno = os.environ if entorno is None else entorno
    # Sin ninguna key no hace falta ni preguntarle al Núcleo: se dice dónde ponerlas y se sale (nunca llama a nadie).
    sin_key = []
    for proveedor in PROVEEDORES:
        try:
            cargar_llave(datos, entorno, proveedor)
            break
        except SinLlave as e:
            sin_key.append(f"✗ {e}")
    else:
        print("\n".join(sin_key), file=sys.stderr)
        return 2
    try:
        token = _token(entorno, token_archivo)
    except SinLlave as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    backend = backend or BackendHttp(api, slug, token)
    try:
        config = backend.config()                  # de ahí sale a quién se le llama: el perfil de cerebro.yaml
    except (httpx.HTTPError, ErrorVtshow) as e:
        print(f"✗ no pude pedirle al Núcleo la configuración del Cerebro en {api} ({type(e).__name__})", file=sys.stderr)
        return 2
    proveedor = config["proveedor"]
    try:
        llave = cargar_llave(datos, entorno, proveedor)
    except SinLlave as e:
        print(f"✗ {e} (el perfil «{config.get('perfil')}» de cerebro.yaml usa {PROVEEDORES[proveedor]['nombre']})",
              file=sys.stderr)
        return 2
    _logs(llave)
    cliente = CLIENTES[proveedor](llave, espera_max_s=config["espera_max_s"])
    latido = Path(entorno.get("VTSHOW_CEREBRO_LATIDO", "/tmp/vtshow-cerebro-latido"))
    cerebro = Cerebro(backend, cliente, RelojReal(), llave=llave, slug=slug, latido=latido)
    parar = threading.Event()
    for senal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(senal, lambda *_: parar.set())
    logging.getLogger("vtshow.cerebro").info("Cerebro de %s con %s (%s, perfil %s); presupuesto %s; precalienta la voz: %s",
                                              slug, cerebro.config["modelo"], proveedor, cerebro.config.get("perfil"),
                                              cerebro.config["presupuesto"],
                                              "sí" if cerebro.precalentador.cfg["activo"] else "no")
    cerebro.correr(parar)
    return 0


def guardar(datos: Path, entrada=None, salida: Callable[[str], None] = print, proveedor: str = "openai") -> int:
    """La key entra por la terminal del NAS (sin eco) o por stdin: nunca como argumento ni por el chat."""
    nombre = PROVEEDORES[proveedor]["nombre"]
    valor = entrada() if entrada else (getpass.getpass(f"API key de {nombre} (no se ve al escribir): ")
                                       if sys.stdin.isatty() else sys.stdin.readline())
    try:
        ruta = guardar_llave(datos, valor, proveedor)
    except SinLlave as e:
        salida(f"✗ {e}")
        return 2
    prueba = "vtshow cerebro probar" if proveedor == "openai" else "vtshow cerebro probar --personaje <slug> --todos"
    salida(f"✓ guardada en {ruta} (solo lectura para su dueño). Pruébala con `{prueba}`.")
    return 0


def _variable_de_pregunta(p, ctx: dict, texto: str, n: int, de: int, salida: Callable[[str], None]) -> str:
    """El mensaje `user` de una pregunta de prueba, con los recuerdos que el Núcleo le daría en un turno de verdad."""
    # El nombre no es «Prueba»: la memoria también busca por quien escribe, y «prueba» sale en cualquier fragmento
    # que cuente una prueba técnica. Así solo cuenta lo que la pregunta pide, como pasa con un nombre cualquiera.
    mensajes = [{"id": 1, "persona_id": 1, "nombre": "Pregunta de prueba", "red": "twitch", "texto": texto,
                 "indicaciones": [], "ocurrio_en": 0}]
    recuerdos = memoria.recuerdos_para(p, mensajes)
    salida(f"pregunta {n} de {de} ({len(texto)} caracteres): "
           f"{'huele a recuerdo' if memoria._huele_a_recuerdo(p, texto) else 'NO huele a recuerdo (no consulta la memoria)'}; "
           f"recuerdos que recibe: {len(recuerdos)} de {memoria.total(p)} fragmentos"
           + (f" (fechas {', '.join(sorted({r['fecha'] for r in recuerdos if r['fecha']}))})" if recuerdos else ""))
    ctx = {**ctx, "mensajes": mensajes, "recuerdos": recuerdos}
    return parte_variable_turno(ctx, Trabajo("mensajes", mensaje_ids=(1,)))


def probar(*, datos: Path, personajes_dir: Path, slug: str, completo: bool = False, reloj: Reloj | None = None,
           cliente=None, salida: Callable[[str], None] = print, entorno: Mapping[str, str] | None = None,
           perfil: str | None = None, preguntas: Sequence[str] = ()) -> int:
    """Una llamada de verdad (o dos, con --completo). Pasa por el presupuesto y deja su fila en el libro.

    Con `preguntas`, una llamada por pregunta, como si alguien la escribiera en el chat: el Núcleo busca en la memoria
    de streams lo que le toca y se lo da al Cerebro igual que en un turno de verdad. Del texto de la pregunta y de lo
    recordado solo se dice cuánto (nunca el contenido): quien prueba lee la respuesta del Cerebro y juzga si usó el
    fragmento correcto o inventó. `--completo` no aplica aquí.

    Con `perfil` prueba ese perfil de cerebro.yaml sin cambiar el que está en uso: así se comparan los dos LLM
    sin tocar nada. Códigos: 0 bien, 1 la llamada falló o no se hizo, 2 no hay key o el perfil no existe."""
    from ..nucleo.app import Nucleo
    reloj = reloj or RelojReal()
    try:                                    # el proveedor sale del archivo: sin key no hace falta ni abrir el Núcleo
        base = cargar_cerebro(Path(personajes_dir) / slug)
        cfg = base.con_perfil(perfil) if perfil is not None else base
    except ValueError as e:
        salida(f"✗ {e}")
        return 2
    proveedor = cfg.proveedor
    llave = None
    if cliente is None:
        try:
            llave = cargar_llave(datos, entorno, proveedor)
        except SinLlave as e:
            salida(f"✗ {e}")
            return 2
        cliente = CLIENTES[proveedor](llave, espera_max_s=cfg.espera_max_s)
    elif cliente.proveedor != proveedor:
        salida(f"✗ el perfil «{cfg.perfil}» es de {PROVEEDORES[proveedor]['nombre']} pero el cliente es de "
               f"{cliente.nombre}: no se manda nada")
        return 2
    p = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj).personaje(slug)
    salida(f"{PROVEEDORES[proveedor]['nombre']} · {cfg.modelo} · razonamiento {cfg.razonamiento or 'sin mandar'} · "
           f"tope de salida {cfg.max_salida_tokens} tokens" + (f" · perfil {cfg.perfil}" if cfg.perfil else ""))
    backend = BackendLocal(p, cerebro=cfg)
    llamador = Llamador(backend, cliente, backend.config(), reloj, llave=llave, clave_cache=f"vtshow-{slug}")
    ctx = nucleo_cerebro.contexto(p)
    ctx["sesion"] = {"estado": "en_vivo", "minutos": 1}
    ctx["mensajes"] = [{"id": 1, "persona_id": 1, "nombre": "Prueba", "red": "twitch",
                        "texto": "hola, ¿cómo estás hoy?", "indicaciones": [], "ocurrio_en": 0}]
    fijo = parte_fija(ctx)
    esquema = esquema_turno(ctx["emociones"], [e["clave"] for e in ctx["chat"]["enlaces"]])
    if preguntas:
        variables = [_variable_de_pregunta(p, ctx, texto, n, len(preguntas), salida) for n, texto in enumerate(preguntas, 1)]
    else:
        variables = [parte_variable_turno(ctx, Trabajo("mensajes", mensaje_ids=(1,)))] * (2 if completo else 1)
    codigo = 0
    for n, variable in enumerate(variables, 1):
        r = llamador.llamar(proposito="prueba", fijo=fijo, variable=variable, nombre_esquema=NOMBRE_TURNO, esquema=esquema)
        if r.resultado == "bloqueado":
            salida(f"✗ llamada {n}: no se hizo ({r.motivo}); mira `vtshow cerebro` y el presupuesto")
            return 1
        costo = consumo.costo_microusd(cfg.precio, entrada=r.entrada, cacheados=r.cacheados, escritos=r.escritos,
                                       salida=r.salida)
        resumen = (f"llamada {n}: {r.resultado}"
                   f"{' http ' + str(r.http_estado) if r.http_estado else ''}; entrada {r.entrada} tokens "
                   f"({r.cacheados} leídos de la caché"
                   f"{f', {r.escritos} escritos en ella' if r.escritos else ''}), salida {r.salida}; "
                   f"costo ${consumo.micro_a_usd(costo):.6f}")
        if r.ok:
            salida(f"✓ {resumen}")
            salida(f"  acción: {r.datos.get('accion')}; texto: {ocultar(str(r.datos.get('texto')), llave)}")
            if n == 1:      # lo que no se pudo verificar sin la key real: que estos nombres sean los que se esperan
                salida(f"  campos de uso que devolvió la API: {', '.join(r.extra.get('campos_de_uso') or ['(ninguno)'])}")
                conteos = r.extra.get("conteos_de_uso") or {}
                if conteos:
                    salida("  conteos de la API: " + ", ".join(f"{k} {v}" for k, v in conteos.items()))
                if "reasoning_tokens" in conteos and "total_tokens" in conteos:
                    aparte = (conteos["total_tokens"] - conteos.get("prompt_tokens", conteos.get("input_tokens", 0))
                              - conteos.get("completion_tokens", conteos.get("output_tokens", 0)))
                    salida("  razonamiento: " + ("viene aparte de completion_tokens y se suma a la salida"
                                                 if aparte >= conteos["reasoning_tokens"] > 0
                                                 else "ya viene dentro de completion_tokens (no se cuenta doble)"))
        else:
            salida(f"✗ {resumen}; {ocultar(r.detalle or '', llave)}")
            codigo = 1
            break
    if completo and not preguntas and codigo == 0:
        salida("  (la segunda llamada debería traer casi toda la entrada en caché: eso es lo que baja el costo)")
    gasto = consumo.resumen(p)
    salida(f"  gastado hoy ${gasto['gastado_hoy_usd']:.4f} de ${p.paquete.cerebro.presupuesto.diario_usd:.2f}")
    return codigo


def probar_todos(*, datos: Path, personajes_dir: Path, slug: str, completo: bool = False, reloj: Reloj | None = None,
                 salida: Callable[[str], None] = print, entorno: Mapping[str, str] | None = None,
                 clientes: Mapping[str, object] | None = None) -> int:
    """La misma prueba con cada perfil de cerebro.yaml, uno tras otro, para comparar texto, costo y caché. Un perfil
    sin key se salta (se dice cuál falta); el resultado es 1 si algún perfil que sí corrió falló, 2 si ninguno corrió."""
    reloj = reloj or RelojReal()
    base = cargar_cerebro(Path(personajes_dir) / slug)
    corrieron, falla = 0, False
    for nombre in list(base.perfiles) or [None]:
        salida(f"── {nombre or 'cerebro.yaml'} ──")
        cfg = base.con_perfil(nombre) if nombre else base
        codigo = probar(datos=datos, personajes_dir=personajes_dir, slug=slug, completo=completo, reloj=reloj,
                        salida=salida, entorno=entorno, perfil=nombre,
                        cliente=(clientes or {}).get(cfg.proveedor))
        if codigo == 2:
            salida("  (se salta: sin key)")
            continue
        corrieron += 1
        falla = falla or codigo != 0
    if not corrieron:
        salida("✗ ningún perfil tiene su key puesta")
        return 2
    return 1 if falla else 0
