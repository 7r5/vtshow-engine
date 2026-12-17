"""Las escenas web vistas desde el Conductor: el adaptador real del puerto `Escena`.

Lo mismo que con el avatar: las órdenes se mandan y NO se dan por hechas. Todo lo que se lee de vuelta
(`actual`, `estado_medio`, `volumen_actual`…) es lo que la página reportó. Si no reporta, no se sabe.
El canto es del avatar (su página toca la mezcla): aquí solo se le pasa la orden.
"""
from __future__ import annotations

import logging

import httpx

from ..avatar.cliente import AvatarWeb

log = logging.getLogger("vtshow.escenas")


class EscenaWeb:
    def __init__(self, url: str = "http://127.0.0.1:8773", *, avatar: AvatarWeb, vida_ms: int = 3000,
                 cliente: httpx.Client | None = None):
        self.avatar = avatar
        self.vida_ms = vida_ms
        self.http = cliente or httpx.Client(base_url=url, timeout=2.0)

    def _ordenar(self, tipo: str, **datos) -> bool:
        try:
            r = self.http.post("/v1/ordenes", json={"tipo": tipo, **{k: v for k, v in datos.items() if v is not None}})
        except httpx.HTTPError as e:
            log.warning("escenas: no llegó la orden «%s»: %s", tipo, e)
            return False
        if r.status_code != 200:
            log.warning("escenas: el servidor rechazó «%s»: %s", tipo, r.text)
            return False
        return True

    def _foto(self) -> dict | None:
        try:
            r = self.http.get("/v1/estado")
            r.raise_for_status()
            d = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        if d.get("estado") is None or d.get("edad_ms") is None or d["edad_ms"] > self.vida_ms:
            return None
        return d["estado"]

    # ── escena ──
    def cambiar(self, nombre: str) -> None:
        self._ordenar("escena", nombre=nombre)

    def actual(self) -> str | None:
        f = self._foto()
        return f.get("escena") if f else None

    # ── medios y efectos ──
    def reproducir_medio(self, clave: str, archivo: str) -> None:
        self._ordenar("medio", clave=clave, archivo=archivo)

    def estado_medio(self, clave: str) -> str:
        f = self._foto()
        return (f.get("medios") or {}).get(clave, "desconocido") if f else "desconocido"

    def detener_medio(self) -> None:
        self._ordenar("detener_medio")
        self.avatar.detener_canto()

    def efecto(self, clave: str, nombre: str) -> None:
        self._ordenar("efecto", clave=clave, nombre=nombre)

    def efecto_lanzado(self, clave: str) -> bool:
        f = self._foto()
        return bool(f and clave in (f.get("efectos") or []))

    # ── música y volumen ──
    def musica_iniciar(self, clave: str, archivo: str, nivel: float) -> None:
        self._ordenar("musica", clave=clave, archivo=archivo, nivel=nivel)

    def musica_estado(self, clave: str) -> str:
        f = self._foto()
        if not f:
            return "desconocido"
        m = f.get("musica") or {}
        if m.get("clave") == clave and m.get("sonando"):
            return "reproduciendo"
        return "terminado" if clave in (f.get("musicas_terminadas") or []) else "desconocido"

    def musica_activa(self) -> bool:
        f = self._foto()
        return f is None or f.get("musica") is not None     # sin reporte no se puede decir que ya se apagó

    def volumen(self, nivel: float, ms: int) -> None:
        self._ordenar("volumen", nivel=nivel, ms=ms)

    def volumen_actual(self) -> float | None:
        f = self._foto()
        m = f.get("musica") if f else None
        return m.get("volumen") if m else None

    def musica_detener(self) -> None:
        self._ordenar("detener_musica")

    # ── lo que llega de fuera (la ingesta) ──
    def evento(self, tipo: str, usuario: str, texto: str) -> bool:
        """Un sub, raid, bits o follow, para las ventanas de eventos."""
        return self._ordenar("evento", datos={"type": tipo, "user": usuario, "text": texto})

    def chat(self, red: str, usuario: str, texto: str) -> bool:
        """Un mensaje público del chat, para la ventana de chat."""
        return self._ordenar("chat", datos={"source": red, "user": usuario, "text": texto})

    # ── canto: lo hace la página del avatar ──
    def precargar(self, clave: str, plan: dict) -> None:
        self.avatar.precargar(clave, plan)

    def cantar(self, clave: str, plan: dict) -> None:
        self.avatar.cantar(clave, plan)

    def canto_estado(self, clave: str) -> dict:
        return self.avatar.canto_estado(clave)

    def canto_cerrar(self, expresion_final: str | None) -> None:
        self.avatar.canto_cerrar(expresion_final)

    def canto_limpio(self) -> bool:
        return self.avatar.canto_limpio()
