"""El avatar web visto desde el Conductor: el adaptador real del puerto `Avatar` y del canto de la `Escena`.

Las órdenes se mandan y NO se dan por hechas: todo lo que se lee de vuelta (`actual`, `canto_estado`,
`canto_limpio`) es lo que la página reportó que de verdad se ve y suena. Si la página no reporta (caída,
recargándose), no se sabe: `actual()` regresa None y `canto_estado` «desconocido»; el Conductor ya sabe
qué hacer con eso (espera, avisa, o la canción falla sin volver a empezar).
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger("vtshow.avatar")

DESCONOCIDO = {"estado": "desconocido"}


class AvatarWeb:
    def __init__(self, url: str = "http://127.0.0.1:8772", *, vida_ms: int = 3000, cliente: httpx.Client | None = None):
        self.vida_ms = vida_ms
        self.http = cliente or httpx.Client(base_url=url, timeout=2.0)

    # ── lo que se manda ─────────────────────────────────────────────

    def _ordenar(self, tipo: str, **datos) -> bool:
        try:
            r = self.http.post("/v1/ordenes", json={"tipo": tipo, **{k: v for k, v in datos.items() if v is not None}})
        except httpx.HTTPError as e:
            log.warning("avatar: no llegó la orden «%s»: %s", tipo, e)
            return False
        if r.status_code != 200:
            log.warning("avatar: el servidor rechazó «%s»: %s", tipo, r.text)
            return False
        return True

    # ── Avatar ──────────────────────────────────────────────────────

    def expresion(self, nombre: str) -> None:
        self._ordenar("expresion", nombre=nombre)

    def actual(self) -> str | None:
        f = self._foto()
        return f["avatar"]["estado"] if f else None

    # ── canto (la parte de la Escena que le toca al avatar) ─────────

    def precargar(self, clave: str, plan: dict) -> None:
        """Baja y verifica la canción antes de que toque cantarla (el Conductor espera poco a que arranque)."""
        self._ordenar("precargar", clave=clave, plan=plan)

    def cantar(self, clave: str, plan: dict) -> None:
        self._ordenar("cantar", clave=clave, plan=plan)

    def canto_estado(self, clave: str) -> dict:
        f = self._foto()
        c = f.get("canto") if f else None
        if not c or c.get("clave") != clave:
            return dict(DESCONOCIDO)
        # `boca`: el nivel (0–255) de la envolvente que la página lee ahora, o None si la boca no sigue una envolvente
        return {k: c.get(k) for k in ("estado", "cursor_ms", "linea", "expresion", "boca", "boca_por", "guia_al_aire", "deriva_ms", "error", "evidencia")}

    def canto_cerrar(self, expresion_final: str | None) -> None:
        self._ordenar("cerrar_canto", expresion_final=expresion_final)

    def canto_limpio(self) -> bool:
        f = self._foto()
        return bool(f and f.get("limpio"))

    def detener_canto(self) -> None:
        """Corta la mezcla al instante (el `detener_medio` de la Escena cuando hay una canción)."""
        self._ordenar("detener")

    # ── voz: lo que dice, con la boca moviéndose ────────────────────

    def hablar(self, clave: str, ref: str, sha256: str) -> None:
        self._ordenar("hablar", clave=clave, ref=ref, sha256=sha256)

    def voz_estado(self, clave: str) -> str:
        f = self._foto()
        v = f.get("voz") if f else None
        return v["estado"] if v and v.get("clave") == clave and v["estado"] in ("sonando", "terminado") else "desconocido"

    def callar(self) -> None:
        self._ordenar("callar")

    # ── lo que se lee ───────────────────────────────────────────────

    def estado_completo(self) -> dict | None:
        """Lo último que reportó la página (None si no reporta: no se sabe qué se ve)."""
        return self._foto()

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
