"""Tokens con alcance por cliente y por personaje.

El archivo datos/secretos/tokens.yaml guarda solo el SHA-256 de cada token:
si alguien lee el archivo, no obtiene tokens usables. El token en claro se
muestra una sola vez, al crearlo con `vtshow token nuevo`.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

# `voz_precalentar` es solo la ruta de precalentar (sin pedir audio ni ver el estado de la voz), con tope duro: es lo
# que el Cerebro necesita para dejar listo el audio de sus líneas. Un token del Cerebro anterior a este alcance guarda
# sus alcances tal cual se crearon: no lo gana solo, hay que crear uno nuevo (`vtshow token nuevo --cliente cerebro`).
# `autonomia` es de SOLO lectura y solo sirve para una cosa: preguntar si hay una autorización de
# autonomía vigente (la ruta que consulta el relé de Twitch del pod). Lo trae el Conductor —cuyo
# token es el que el pod usa por defecto para esa consulta— y el cliente `pod`, pensado para darle
# al relé un token propio que no puede hacer NADA más: ni con `autonomia` ni con el token del
# Conductor el pod puede autorizarse a sí mismo (eso sigue siendo `comandos`, del manager).
# `pod_alarmas` (issue #100) solo sirve para levantar y resolver las alarmas DEL POD con clave
# (`POST …/pod/alarmas`, prefijo `pod-`): es lo que el relé de YouTube usa para avisar de su caída
# sin poder tocar las alarmas de nadie más. Como `voz_precalentar`, un token anterior a este
# alcance no lo gana solo: hay que reponerlo.
ALCANCES_POR_CLIENTE: dict[str, set[str]] = {
    "conductor": {"fila", "voz", "autonomia", "pod_alarmas"},
    "pod": {"autonomia", "pod_alarmas"},
    "ingesta": {"eventos", "chat"},
    "cerebro": {"cerebro", "voz_precalentar"},
    "cocina": {"cocina"},
    "muse": {"comandos", "comunidad", "observar"},
    "panel": {"comandos", "comunidad", "observar", "anfitrion"},
}


@dataclass(frozen=True)
class Credencial:
    cliente: str
    personajes: frozenset[str]
    alcances: frozenset[str]

    def puede(self, alcance: str, slug: str | None = None) -> bool:
        if alcance not in self.alcances:
            return False
        return slug is None or "*" in self.personajes or slug in self.personajes


def _huella(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Tokens:
    def __init__(self, entradas: list[dict] | None = None):
        self.entradas = list(entradas or [])

    @classmethod
    def desde_archivo(cls, ruta: Path) -> "Tokens":
        if not ruta.is_file():
            return cls()
        with ruta.open(encoding="utf-8") as f:
            return cls((yaml.safe_load(f) or {}).get("tokens", []))

    def guardar(self, ruta: Path) -> None:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with ruta.open("w", encoding="utf-8") as f:
            yaml.safe_dump({"tokens": self.entradas}, f, allow_unicode=True, sort_keys=False)
        try:
            ruta.chmod(0o600)
        except OSError:
            pass

    def nuevo(self, cliente: str, personajes: list[str], nota: str | None = None) -> str:
        if cliente not in ALCANCES_POR_CLIENTE:
            raise ValueError(f"cliente desconocido: {cliente}; usa uno de {sorted(ALCANCES_POR_CLIENTE)}")
        token = f"vts_{secrets.token_urlsafe(32)}"
        self.entradas.append({"sha256": _huella(token), "cliente": cliente, "personajes": list(personajes),
                              "alcances": sorted(ALCANCES_POR_CLIENTE[cliente]), "nota": nota,
                              "creado": date.today().isoformat()})
        return token

    def revocar(self, cliente: str, personaje: str) -> int:
        """Quita las entradas de `cliente` que cubren a `personaje` y dice cuántas quitó.

        Una entrada es un solo token: si cubre a más personajes, revocarla lo apaga para
        todos (es lo que se quiere al rotar: el token viejo deja de existir, no se recorta).
        """
        antes = len(self.entradas)
        self.entradas = [e for e in self.entradas
                         if not (e.get("cliente") == cliente
                                 and (personaje in e.get("personajes", []) or "*" in e.get("personajes", [])))]
        return antes - len(self.entradas)

    def listar(self) -> list[dict]:
        """Vista segura para imprimir: nunca el hash completo, solo su prefijo de 8."""
        return [{"cliente": e.get("cliente"), "personajes": list(e.get("personajes", [])),
                 "alcances": list(e.get("alcances", [])), "creado": e.get("creado"),
                 "nota": e.get("nota"), "huella": str(e.get("sha256", ""))[:8]}
                for e in self.entradas]

    def verificar(self, token: str | None) -> Credencial | None:
        if not token:
            return None
        huella = _huella(token)
        for e in self.entradas:
            if hmac.compare_digest(e["sha256"], huella):
                alcances = e.get("alcances") or sorted(ALCANCES_POR_CLIENTE.get(e["cliente"], set()))
                return Credencial(e["cliente"], frozenset(e.get("personajes", [])), frozenset(alcances))
        return None
