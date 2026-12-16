"""Chat: lo que el personaje escribe en el chat del stream, como la cuenta del canal.

La voz sigue siendo lo principal; el chat es para lo que se lee mejor escrito:

- **links de sus redes**: si en lo que dijo menciona una de `chat.yaml`
  («síganme en Instagram»), el link se pega solo en el chat en cuanto termina
  la frase. El Cerebro también puede pedirlo (`enlace` en su propuesta);
- **avisos de las recetas**: el paso `chat:` («🎵 Sonando: …») o `enlace:`;
- **lo que pida el manager** (comando `mandar_al_chat`).

Candados (los del Director): un link cada 3 minutos como máximo y el mismo
link no antes de 15; un mensaje a la vez por red, con pausa entre envíos; lo
que no salió en 2 minutos ya no se manda. Todo pasa por el filtro de salida, y
nada que no sea del manager lleva links fuera de `chat.yaml`. Solo se escribe
con el stream al aire (lo hace cumplir la base).

Mandar es trabajo de la ingesta, que tiene la conexión al chat: toma un
mensaje con lease (`POST chat/tomar`), lo manda y avisa `enviado` o `fallido`.
"""
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from ..errores import InvarianteRota, NoEncontrado, Rechazado
from ..personajes.biblia import normalizar
from ..reloj import MINUTO, SEGUNDO

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

LEASE_CHAT_MS = 15 * SEGUNDO
MAX_INTENTOS = 3
URL = re.compile(r"https?://\S+|\bwww\.\S+", re.IGNORECASE)


# ── links ─────────────────────────────────────────────────────────

def _menciona(texto: str, palabra: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(normalizar(palabra))}(?![a-z0-9])", normalizar(texto)) is not None


def enlaces_mencionados(p: "NucleoPersonaje", texto: str) -> list[str]:
    return [clave for clave, e in p.paquete.chat.enlaces.items() if any(_menciona(texto, w) for w in e.palabras)]


def enlace_disponible(p: "NucleoPersonaje", clave: str, sesion_id: int) -> tuple[bool, str | None]:
    """¿Se puede pegar este link ahora? (candado general de links y el del mismo link)."""
    cfg = p.paquete.chat
    ahora = p.reloj.ahora()
    vivos = "('pendiente','enviando','enviado')"
    ultimo = p.db.valor(f"SELECT MAX(creado_en) FROM mensajes_chat WHERE sesion_id = ? AND origen = 'enlace' "
                        f"AND estado IN {vivos}", (sesion_id,))
    if ultimo is not None and ahora - ultimo < cfg.min_entre_enlaces_s * SEGUNDO:
        return False, f"ya se pegó un link hace {(ahora - ultimo) // SEGUNDO} s"
    mismo = p.db.valor(f"SELECT MAX(creado_en) FROM mensajes_chat WHERE sesion_id = ? AND enlace = ? "
                       f"AND estado IN {vivos}", (sesion_id, clave))
    if mismo is not None and ahora - mismo < cfg.mismo_enlace_cada_min * MINUTO:
        return False, f"ese link se pegó hace {(ahora - mismo) // MINUTO} min"
    return True, None


def resumen_para_cerebro(p: "NucleoPersonaje", sesion_id: int | None) -> dict:
    enlaces = []
    for clave, e in p.paquete.chat.enlaces.items():
        libre = enlace_disponible(p, clave, sesion_id)[0] if sesion_id else False
        enlaces.append({"clave": clave, "etiqueta": e.etiqueta, "disponible": libre})
    return {"enlaces": enlaces,
            "nota": ("Si mencionas una de estas redes, su link se pega solo en el chat (si está disponible). "
                     "Nunca dictes un link en voz. Di «se los dejo en el chat» solo si está disponible.")}


# ── encolar ───────────────────────────────────────────────────────

def _revisar(p: "NucleoPersonaje", texto: str, *, origen: str) -> str:
    texto = " ".join((texto or "").split())
    if not texto:
        raise Rechazado("sin_texto", "el mensaje de chat está vacío")
    largo = p.paquete.chat.largo_maximo
    if len(texto) > largo:
        raise Rechazado("larga", f"{len(texto)} caracteres; en el chat caben {largo}")
    veredicto = p.filtro.revisar(texto)
    if not veredicto.permitido:
        p.salud.alarma("filtro", "info", f"el filtro de salida bloqueó un mensaje al chat ({veredicto.motivo})")
        raise Rechazado("filtro_salida", veredicto.motivo or "bloqueado")
    if origen != "manager":
        permitidos = {e.url for e in p.paquete.chat.enlaces.values()}
        raros = [u for u in URL.findall(texto) if u.rstrip(".,;)»!?") not in permitidos]
        if raros:
            raise Rechazado("link_no_permitido", "solo se pegan los links de chat.yaml")
    return texto


def encolar(p: "NucleoPersonaje", *, texto: str, origen: str, clave: str, enlace: str | None = None,
            tarea_id: int | None = None, sesion_id: int | None = None) -> list[int]:
    """Deja el mensaje en la bandeja, uno por cada red de chat.yaml. Idempotente por clave."""
    s = p.fila.sesion_activa() if sesion_id is None else p.sesion(sesion_id)
    if s is None:
        raise InvarianteRota("sin_sesion_activa", "no hay un stream activo")
    texto = _revisar(p, texto, origen=origen)
    ahora = p.reloj.ahora()
    ids = []
    with p.db.tx():
        for red in p.paquete.chat.redes:
            p.db.ejecutar(
                "INSERT INTO mensajes_chat (sesion_id, red, texto, origen, enlace, tarea_id, clave_idempotencia, "
                " creado_en, caduca_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (clave_idempotencia) DO NOTHING",
                (s["id"], red, texto, origen, enlace, tarea_id, f"{clave}@{red}", ahora,
                 ahora + p.paquete.chat.caducidad_s * SEGUNDO))
            ids.append(p.db.valor("SELECT id FROM mensajes_chat WHERE clave_idempotencia = ?", (f"{clave}@{red}",)))
    p.fila.avisador.notificar()
    return ids


def encolar_enlace(p: "NucleoPersonaje", clave: str, *, motivo: str, tarea_id: int | None = None,
                   forzar: bool = False) -> list[int]:
    """Pega un link de chat.yaml. Sin `forzar`, respeta los candados (y regresa [] si no toca)."""
    s = p.fila.sesion_con_voz()
    if s is None or clave not in p.paquete.chat.enlaces:
        return []
    if not forzar and not enlace_disponible(p, clave, s["id"])[0]:
        return []
    return encolar(p, texto=p.paquete.chat.texto_enlace(clave), origen="enlace", enlace=clave,
                   clave=f"enlace-{s['id']}-{clave}-{motivo}", tarea_id=tarea_id, sesion_id=s["id"])


def paso_de_receta(p: "NucleoPersonaje", tarea: dict, paso: dict) -> None:
    """El paso `chat` de una receta: a la bandeja. Si algo falla, alarma; la voz sigue."""
    from ..errores import ErrorVtshow
    enlace = paso["parametros"].get("enlace")
    try:
        encolar(p, texto=paso["texto"], origen="enlace" if enlace else "receta", enlace=enlace,
                clave=f"t{tarea['id']}p{paso['n']}", tarea_id=tarea["id"], sesion_id=tarea["sesion_id"])
    except ErrorVtshow as e:
        p.salud.alarma("chat", "aviso", f"el paso de chat de la tarea {tarea['id']} no salió: {e.codigo}")


def revisar(p: "NucleoPersonaje", texto: str, *, origen: str) -> str:
    """Lo mismo que se revisa al encolar, para fallar antes (al encolar la receta, no al aire)."""
    return _revisar(p, texto, origen=origen)


def tras_decir(p: "NucleoPersonaje", tarea: dict, textos: list[str], payload: dict) -> None:
    """Al cerrar una tarea: los links que pidió el Cerebro y los de las redes que se mencionaron."""
    pedidos = [payload["enlace"]] if payload.get("enlace") else []
    for clave in pedidos:
        encolar_enlace(p, clave, motivo=f"t{tarea['id']}", tarea_id=tarea["id"], forzar=True)
    for texto in textos:
        for clave in enlaces_mencionados(p, texto):
            if clave not in pedidos:
                encolar_enlace(p, clave, motivo=f"t{tarea['id']}", tarea_id=tarea["id"])


# ── mandar (lo hace la ingesta) ───────────────────────────────────

def tomar(p: "NucleoPersonaje", dueno: str, red: str) -> dict | None:
    ahora = p.reloj.ahora()
    with p.db.tx():
        _caducar(p, ahora)
        if p.db.uno("SELECT 1 FROM mensajes_chat WHERE red = ? AND estado = 'enviando'", (red,)):
            return None
        ultimo = p.db.valor("SELECT MAX(enviado_en) FROM mensajes_chat WHERE red = ? AND estado = 'enviado'", (red,))
        if ultimo is not None and ahora - ultimo < p.paquete.chat.min_entre_mensajes_ms:
            return None
        fila = p.db.uno("SELECT id FROM mensajes_chat WHERE red = ? AND estado = 'pendiente' "
                        "ORDER BY creado_en, id LIMIT 1", (red,))
        if fila is None:
            return None
        p.db.ejecutar("UPDATE mensajes_chat SET estado = 'enviando', lease_dueno = ?, lease_hasta = ?, "
                      "intentos = intentos + 1 WHERE id = ?", (dueno, ahora + LEASE_CHAT_MS, fila["id"]))
        return mensaje(p, fila["id"])


def tomar_esperando(p: "NucleoPersonaje", dueno: str, red: str, espera_ms: int) -> dict | None:
    limite = time.monotonic() + max(espera_ms, 0) / 1000
    while True:
        version = p.fila.avisador.version
        m = tomar(p, dueno, red)
        restante = limite - time.monotonic()
        if m is not None or restante <= 0:
            return m
        p.fila.avisador.esperar(version, min(restante, 1.0))


def mensaje(p: "NucleoPersonaje", mensaje_id: int) -> dict:
    fila = p.db.uno("SELECT id, red, texto, origen, enlace, estado, intentos, creado_en, enviado_en, error "
                    "FROM mensajes_chat WHERE id = ?", (mensaje_id,))
    if fila is None:
        raise NoEncontrado("mensaje_chat", f"no existe el mensaje {mensaje_id}")
    return dict(fila)


def _propio(p: "NucleoPersonaje", mensaje_id: int, dueno: str) -> dict:
    fila = p.db.uno("SELECT * FROM mensajes_chat WHERE id = ?", (mensaje_id,))
    if fila is None:
        raise NoEncontrado("mensaje_chat", f"no existe el mensaje {mensaje_id}")
    if fila["estado"] != "enviando" or fila["lease_dueno"] != dueno:
        raise InvarianteRota("mensaje_ajeno", f"el mensaje {mensaje_id} está {fila['estado']} "
                                              f"({fila['lease_dueno'] or 'sin dueño'})")
    return dict(fila)


def enviado(p: "NucleoPersonaje", mensaje_id: int, dueno: str) -> dict:
    with p.db.tx():
        _propio(p, mensaje_id, dueno)
        p.db.ejecutar("UPDATE mensajes_chat SET estado = 'enviado', enviado_en = ?, lease_dueno = NULL, "
                      "lease_hasta = NULL WHERE id = ?", (p.reloj.ahora(), mensaje_id))
    p.salud.latido("ingesta", f"chat {mensaje_id}")
    p.fila.avisador.notificar()
    return mensaje(p, mensaje_id)


def fallido(p: "NucleoPersonaje", mensaje_id: int, dueno: str, error: str) -> dict:
    with p.db.tx():
        m = _propio(p, mensaje_id, dueno)
        if m["intentos"] < MAX_INTENTOS:
            p.db.ejecutar("UPDATE mensajes_chat SET estado = 'pendiente', error = ?, lease_dueno = NULL, "
                          "lease_hasta = NULL WHERE id = ?", (error, mensaje_id))
        else:
            p.db.ejecutar("UPDATE mensajes_chat SET estado = 'fallido', error = ?, lease_dueno = NULL, "
                          "lease_hasta = NULL WHERE id = ?", (error, mensaje_id))
            p.salud.alarma("chat", "aviso", f"no se pudo mandar al chat de {m['red']}: {error}",
                           clave=f"chat-fallido-{m['red']}")
    p.fila.avisador.notificar()
    return mensaje(p, mensaje_id)


def _caducar(p: "NucleoPersonaje", ahora: int) -> int:
    cur = p.db.ejecutar("UPDATE mensajes_chat SET estado = 'caducado' WHERE estado = 'pendiente' AND caduca_en <= ?",
                        (ahora,))
    return cur.rowcount


def recuperar(p: "NucleoPersonaje") -> int:
    """Leases vencidos vuelven a la bandeja; lo viejo caduca."""
    ahora = p.reloj.ahora()
    with p.db.tx():
        cur = p.db.ejecutar("UPDATE mensajes_chat SET estado = 'pendiente', lease_dueno = NULL, lease_hasta = NULL "
                            "WHERE estado = 'enviando' AND lease_hasta < ?", (ahora,))
        cambios = cur.rowcount + _caducar(p, ahora)
    if cambios:
        p.fila.avisador.notificar()
    return cambios


def cancelar(p: "NucleoPersonaje", sesion_id: int) -> int:
    cur = p.db.ejecutar("UPDATE mensajes_chat SET estado = 'cancelado', lease_dueno = NULL, lease_hasta = NULL "
                        "WHERE sesion_id = ? AND estado IN ('pendiente','enviando')", (sesion_id,))
    return cur.rowcount
