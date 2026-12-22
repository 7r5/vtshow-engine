"""Quién decide si se puede llamar al LLM (OpenAI o Meta), y quién lo anota: el presupuesto y el corta-circuito.

Toda llamada pasa por `Llamador.llamar`:

1. Corta-circuito: si OpenAI viene fallando (o la key no sirve), no se llama hasta que pase la pausa.
2. Presupuesto: se le pregunta al Núcleo, ANTES de llamar, si cabe lo máximo que podría costar esta llamada
   dentro de los topes (diario, mensual, por minuto y por hora). Los topes viven en la base, no aquí.
3. Un solo intento HTTP. Nunca se reintenta dentro de la llamada: el siguiente intento es el siguiente ciclo, ya
   con su propia revisión de presupuesto y de corta-circuito.
4. Se anota en el libro del gasto, salga bien o mal (un intento fallido también cuenta contra el ritmo).

Lección del 2026-12-14: el Cerebro llamó a OpenAI en vacío 8,515 veces. Aquí cada llamada pasa por los cuatro
pasos y no hay forma de llegar al HTTP sin ellos, con cualquier proveedor: los topes son del personaje, no del
proveedor, así que al cambiar de uno a otro el gasto del día sigue contando junto.
"""
from __future__ import annotations

import threading
from typing import Protocol

from ..nucleo import consumo
from ..personajes.paquete import Precio
from ..reloj import SEGUNDO, Reloj
from . import secretos
from .backend import Backend
from .prompt import tokens_estimados
from .respuesta import Respuesta
from .secretos import Llave, ocultar

CLAVE_ALARMA = "openai-corta-circuito"      # la de OpenAI; las demás: «<proveedor>-corta-circuito»


class Cliente(Protocol):
    """Lo que `Llamador` necesita de un proveedor: armar su petición y hacer UN intento."""
    proveedor: str
    nombre: str

    def armar(self, **datos) -> dict: ...
    def intentar(self, peticion: dict) -> Respuesta: ...


class CortaCircuito:
    """Cerrado = se llama. Abierto = se deja de insistir un rato, cada vez más largo, hasta que una llamada salga bien."""

    def __init__(self, reloj: Reloj, *, fallas_seguidas: int, pausa_s: int, pausa_maxima_s: int):
        self.reloj = reloj
        self.umbral = fallas_seguidas
        self.pausa_inicial_s = pausa_s
        self.pausa_maxima_s = pausa_maxima_s
        self.fallas = 0
        self.abierto_hasta = 0
        self.pausa_s = pausa_s
        self.abierto = False

    def permite(self) -> bool:
        return self.reloj.ahora() >= self.abierto_hasta

    def segundos_restantes(self) -> int:
        return max(-(-(self.abierto_hasta - self.reloj.ahora()) // SEGUNDO), 0)

    def anotar(self, r: Respuesta) -> str | None:
        """Regresa «abre» o «cierra» cuando cambia de estado, para avisar al manager."""
        if r.ok:
            self.fallas, self.pausa_s = 0, self.pausa_inicial_s
            if self.abierto:
                self.abierto = False
                return "cierra"
            return None
        self.fallas += 1
        if r.fatal or self.fallas >= self.umbral:
            pausa = self.pausa_maxima_s if r.fatal else self.pausa_s
            self.abierto_hasta = self.reloj.ahora() + pausa * SEGUNDO
            self.pausa_s = min(self.pausa_s * 2, self.pausa_maxima_s)
            primera = not self.abierto
            self.abierto = True
            return "abre" if primera else None
        return None


class Llamador:
    def __init__(self, backend: Backend, cliente: Cliente, config: dict, reloj: Reloj, *, llave: Llave | None = None,
                 clave_cache: str = "vtshow"):
        self.backend = backend
        self.cliente = cliente
        self.cfg = config
        self.reloj = reloj
        self.llave = llave
        self.clave_cache = clave_cache
        cc = config["corta_circuito"]
        self.circuito = CortaCircuito(reloj, fallas_seguidas=cc["fallas_seguidas"], pausa_s=cc["pausa_s"],
                                      pausa_maxima_s=cc["pausa_maxima_s"])
        precio = config["precios"][config["modelo"]]
        self._precio = precio
        self._clave_alarma = f"{cliente.proveedor}-corta-circuito"
        self._candado = threading.Lock()           # el circuito se comparte entre el hilo de turnos y el de redacciones
        self.llamadas = 0                          # solo para métricas
        self.bloqueadas: dict[str, int] = {}

    # ── tamaño y costo ────────────────────────────────────────────

    def estimar(self, fijo: str, variable: str) -> tuple[int, int]:
        """(tokens de entrada estimados, costo máximo en micro-USD): sin caché y con toda la salida permitida."""
        entrada = tokens_estimados(fijo, variable)
        costo = consumo.cota_de_costo(Precio(**self._precio), entrada_estimada=entrada,
                                      salida_maxima=self.cfg["max_salida_tokens"])
        return entrada, costo

    # ── la llamada ────────────────────────────────────────────────

    def llamar(self, *, proposito: str, fijo: str, variable: str, nombre_esquema: str, esquema: dict) -> Respuesta:
        entrada_est, costo_max = self.estimar(fijo, variable)
        tope = self.cfg["presupuesto"]["tokens_entrada_max"]
        if entrada_est > tope:
            return self._bloqueada("prompt_demasiado_grande")
        with self._candado:
            if not self.circuito.permite():
                return self._bloqueada("corta_circuito")
            estado = self.backend.presupuesto(costo_max)
            if not estado["permitido"]:
                return self._bloqueada(estado["motivo"] or "presupuesto")
            self.llamadas += 1
        peticion = self.cliente.armar(
            modelo=self.cfg["modelo"], fijo=fijo, variable=variable, nombre_esquema=nombre_esquema,
            esquema=esquema, max_salida=self.cfg["max_salida_tokens"], razonamiento=self.cfg["razonamiento"],
            temperatura=self.cfg["temperatura"], clave_cache=self.clave_cache)
        r = self.cliente.intentar(peticion)        # fuera del candado: una redacción no espera a un turno
        with self._candado:
            self._anotar(proposito, r)
        return r

    def _anotar(self, proposito: str, r: Respuesta) -> None:
        detalle = ocultar(r.detalle or "", self.llave) or None
        self.backend.consumo(proposito=proposito, modelo=self.cfg["modelo"], resultado=r.resultado,
                             http_estado=r.http_estado, entrada=r.entrada, cacheados=r.cacheados, escritos=r.escritos, salida=r.salida,
                             detalle=detalle)
        cambio = self.circuito.anotar(r)
        if cambio == "abre":
            nombre, archivo = self.cliente.nombre, secretos.PROVEEDORES[self.cliente.proveedor]["archivo"]
            if r.fatal:
                texto = (f"{nombre} rechazó al Cerebro ({detalle}): la key o el modelo no sirven. No se vuelve a "
                         f"llamar en {self.circuito.segundos_restantes()} s; revisa datos/secretos/{archivo} y el saldo.")
            else:
                texto = (f"{nombre} viene fallando ({self.circuito.fallas} seguidas, la última: {detalle}). El Cerebro "
                         f"deja de llamar {self.circuito.segundos_restantes()} s; las frases de respaldo cubren la voz.")
            self.backend.alarma("critica", ocultar(texto, self.llave), clave=self._clave_alarma)
        elif cambio == "cierra":
            self.backend.resolver_alarma(self._clave_alarma)

    def _bloqueada(self, motivo: str) -> Respuesta:
        self.bloqueadas[motivo] = self.bloqueadas.get(motivo, 0) + 1
        return Respuesta("bloqueado", motivo=motivo)
