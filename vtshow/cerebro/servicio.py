"""El Cerebro como servicio (un contenedor aparte) y su prueba con la key real.

    vtshow cerebro --api http://nucleo:8770 --personaje pixela     # el servicio; token en VTSHOW_TOKEN_CEREBRO
    vtshow cerebro llave                                         # guarda la key en los secretos, sin pasar por el chat
    vtshow cerebro probar --personaje pixela [--completo]          # una llamada real de centavos, con su costo

El servicio solo habla con la API del Núcleo (token del cliente «cerebro») y con OpenAI (la key de
datos/secretos/openai.yaml). No abre ninguna base.
"""
from __future__ import annotations

import getpass
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Callable, Mapping

from ..nucleo import cerebro as nucleo_cerebro, consumo
from ..reloj import Reloj, RelojReal
from .backend import BackendHttp, BackendLocal
from .cliente_openai import ClienteOpenAI
from .esquema import NOMBRE_TURNO, esquema_turno
from .guardia import Llamador
from .prompt import Trabajo, parte_fija, parte_variable_turno
from .secretos import FiltroDeLog, Llave, SinLlave, cargar_llave, guardar_llave, ocultar
from .trabajador import Cerebro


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
           entorno: Mapping[str, str] | None = None) -> int:
    entorno = os.environ if entorno is None else entorno
    try:
        llave = cargar_llave(datos, entorno)
        token = _token(entorno, token_archivo)
    except SinLlave as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    _logs(llave)
    backend = BackendHttp(api, slug, token)
    cerebro = Cerebro(backend, ClienteOpenAI(llave, espera_max_s=backend.config()["espera_max_s"]), RelojReal(),
                      llave=llave, slug=slug)
    parar = threading.Event()
    for senal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(senal, lambda *_: parar.set())
    logging.getLogger("vtshow.cerebro").info("Cerebro de %s con %s; presupuesto %s", slug, cerebro.config["modelo"],
                                              cerebro.config["presupuesto"])
    cerebro.correr(parar)
    return 0


def guardar(datos: Path, entrada=None, salida: Callable[[str], None] = print) -> int:
    """La key entra por la terminal del NAS (sin eco) o por stdin: nunca como argumento ni por el chat."""
    valor = entrada() if entrada else (getpass.getpass("API key de OpenAI (no se ve al escribir): ")
                                       if sys.stdin.isatty() else sys.stdin.readline())
    try:
        ruta = guardar_llave(datos, valor)
    except SinLlave as e:
        salida(f"✗ {e}")
        return 2
    salida(f"✓ guardada en {ruta} (solo lectura para su dueño). Pruébala con `vtshow cerebro probar`.")
    return 0


def probar(*, datos: Path, personajes_dir: Path, slug: str, completo: bool = False, reloj: Reloj | None = None,
           cliente: ClienteOpenAI | None = None, salida: Callable[[str], None] = print,
           entorno: Mapping[str, str] | None = None) -> int:
    """Una llamada de verdad (o dos, con --completo). Pasa por el presupuesto y deja su fila en el libro."""
    from ..nucleo.app import Nucleo
    reloj = reloj or RelojReal()
    llave = None
    if cliente is None:
        try:
            llave = cargar_llave(datos, entorno)
        except SinLlave as e:
            salida(f"✗ {e}")
            return 2
        cliente = ClienteOpenAI(llave)
    nucleo = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p = nucleo.personaje(slug)
    backend = BackendLocal(p)
    llamador = Llamador(backend, cliente, backend.config(), reloj, llave=llave, clave_cache=f"vtshow-{slug}")
    ctx = nucleo_cerebro.contexto(p)
    ctx["sesion"] = {"estado": "en_vivo", "minutos": 1}
    ctx["mensajes"] = [{"id": 1, "persona_id": 1, "nombre": "Prueba", "red": "twitch",
                        "texto": "hola, ¿cómo estás hoy?", "indicaciones": [], "ocurrio_en": 0}]
    fijo = parte_fija(ctx)
    variable = parte_variable_turno(ctx, Trabajo("mensajes", mensaje_ids=(1,)))
    esquema = esquema_turno(ctx["emociones"], [e["clave"] for e in ctx["chat"]["enlaces"]])
    llamadas = 2 if completo else 1
    codigo = 0
    for n in range(1, llamadas + 1):
        r = llamador.llamar(proposito="prueba", fijo=fijo, variable=variable, nombre_esquema=NOMBRE_TURNO, esquema=esquema)
        if r.resultado == "bloqueado":
            salida(f"✗ llamada {n}: no se hizo ({r.motivo}); mira `vtshow cerebro` y el presupuesto")
            return 1
        costo = consumo.costo_microusd(p.paquete.cerebro.precio, entrada=r.entrada, cacheados=r.cacheados, salida=r.salida)
        resumen = (f"llamada {n}: {r.resultado}"
                   f"{' http ' + str(r.http_estado) if r.http_estado else ''}; entrada {r.entrada} tokens "
                   f"({r.cacheados} de caché), salida {r.salida}; costo ${consumo.micro_a_usd(costo):.6f}")
        if r.ok:
            salida(f"✓ {resumen}")
            salida(f"  acción: {r.datos.get('accion')}; texto: {ocultar(str(r.datos.get('texto')), llave)}")
        else:
            salida(f"✗ {resumen}; {ocultar(r.detalle or '', llave)}")
            codigo = 1
            break
    if completo and codigo == 0:
        salida("  (la segunda llamada debería traer casi toda la entrada en caché: eso es lo que baja el costo)")
    gasto = consumo.resumen(p)
    salida(f"  gastado hoy ${gasto['gastado_hoy_usd']:.4f} de ${p.paquete.cerebro.presupuesto.diario_usd:.2f}")
    return codigo
