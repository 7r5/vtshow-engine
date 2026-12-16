"""Ritmo del chat: cuánta gente hay decide cómo se platica.

- **tranquilo** (poca gente): se responde cada mensaje, uno por uno, y cada
  cosa se puede desarrollar con unas líneas más sobre lo mismo
  («continuaciones»), mientras nadie más esté esperando.
- **normal**: se responde en orden, con a lo más una línea extra por tema;
  lo que espera demasiado se deja ir.
- **concurrido** (el chat escribe más de lo que ella alcanza a responder):
  el Cerebro solo ve los N mensajes con más
  puntaje (preguntas, a quien la menciona, lo serio, el manager); nada de
  continuaciones; lo que espera más de un minuto se deja ir sin mencionarlo.

Lo serio y lo del manager nunca se dejan ir, y el tiempo que un mensaje esperó
mientras ella cantaba no cuenta. El modo sale sobre todo de los mensajes por
minuto (y de cuántos esperan respuesta); los espectadores que reporta la
ingesta (Twitch + YouTube) solo pesan cuando el chat tampoco está quieto. Los
umbrales viven en `biblia.yaml` (`ritmo:`).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from ..personajes.biblia import normalizar
from ..reloj import MINUTO, SEGUNDO

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

AUDIENCIA_VIGENTE_MS = 10 * MINUTO
MAX_PENDIENTES_A_PUNTUAR = 200

PAUTAS = {
    "tranquilo": ("Hay poca gente: responde cada mensaje, uno por uno y por su nombre, con calma. "
                  "Cuando nadie esté esperando puedes desarrollar lo último que dijiste con «continua» "
                  "(otra línea sobre lo mismo, que aporte algo nuevo)."),
    "normal": ("Ritmo normal: responde los mensajes en orden; agrupa solo si hablan de lo mismo. "
               "Sin continuaciones mientras haya mensajes esperando."),
    "concurrido": ("Hay mucha gente: solo ves los mensajes más importantes. Respóndelos en corto y por nombre; "
                   "puedes juntar dos o tres en una línea. No menciones a los que no ves. Sin continuaciones."),
}


@dataclass
class Medicion:
    modo: str
    mensajes_por_min: float
    espectadores: int | None
    pendientes: int


def registrar_audiencia(p: "NucleoPersonaje", red: str, espectadores: int, medido_en: int | None = None) -> int:
    s = p.fila.sesion_activa()
    cur = p.db.ejecutar("INSERT INTO audiencia (sesion_id, red, espectadores, medido_en) VALUES (?, ?, ?, ?)",
                        (s["id"] if s else None, red, espectadores, medido_en or p.reloj.ahora()))
    return cur.lastrowid


def espectadores(p: "NucleoPersonaje") -> int | None:
    """La última medición de cada red, sumadas. None si la ingesta no ha reportado."""
    desde = p.reloj.ahora() - AUDIENCIA_VIGENTE_MS
    filas = p.db.todos(
        "SELECT a.espectadores FROM audiencia a WHERE a.medido_en >= ? AND a.id = ("
        " SELECT b.id FROM audiencia b WHERE b.red = a.red ORDER BY b.medido_en DESC, b.id DESC LIMIT 1)",
        (desde,))
    return sum(f["espectadores"] for f in filas) if filas else None


def medir(p: "NucleoPersonaje") -> Medicion:
    cfg = p.paquete.biblia.config.ritmo
    s = p.fila.sesion_activa()
    if s is None:
        return Medicion("tranquilo", 0.0, None, 0)
    ahora = p.reloj.ahora()
    # Al empezar el show la ventana es lo que lleva al aire (mínimo un minuto), para no subestimar.
    inicio = s["inicio_real"] or ahora
    ventana = max(min(cfg.ventana_min * MINUTO, ahora - inicio), MINUTO)
    n = p.db.valor("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? AND tipo = 'chat' AND ocurrio_en > ?",
                   (s["id"], ahora - ventana))
    mpm = round(n / (ventana / MINUTO), 2)
    gente = espectadores(p)
    pendientes = p.db.valor("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? AND tipo = 'chat' "
                            "AND estado_atencion = 'nuevo' AND restringida = 0", (s["id"],))
    # Lo que manda es cuánto escribe el chat (y si ya no le alcanza la voz para responder todo);
    # los espectadores solo pesan cuando el chat tampoco está quieto: 40 personas mirando en
    # silencio no son un chat concurrido.
    sin_responder = pendientes_reales(p, s["id"])
    mucha_gente = cfg.concurrido.espectadores is not None and gente is not None and gente >= cfg.concurrido.espectadores
    poca_gente = gente is None or cfg.tranquilo.espectadores is None or gente <= cfg.tranquilo.espectadores
    if mpm >= cfg.concurrido.mensajes_por_min or sin_responder >= 2 * cfg.responder_en_concurrido or \
            (mucha_gente and mpm > cfg.tranquilo.mensajes_por_min):
        modo = "concurrido"
    elif mpm <= cfg.tranquilo.mensajes_por_min and poca_gente:
        modo = "tranquilo"
    else:
        modo = "normal"
    return Medicion(modo, mpm, gente, pendientes)


# ── a quién se responde ───────────────────────────────────────────

def puntaje(p: "NucleoPersonaje", mensaje: dict) -> int:
    """Qué tan importante es responder este mensaje cuando no se puede responder todo."""
    texto = mensaje.get("texto") or ""
    normal = normalizar(texto)
    puntos = 0
    if mensaje.get("es_emote"):
        return -3
    if texto.strip().endswith("?") or texto.strip().startswith("¿"):
        puntos += 3
    nombre = normalizar(p.paquete.personaje.nombre_publico)
    if nombre and nombre in normal:
        puntos += 3
    if len(texto) >= 25:
        puntos += 1
    elif len(texto) < 8:
        puntos -= 2
    if mensaje.get("nivel") in ("S", "A"):
        puntos += 1
    if mensaje.get("primero"):
        puntos += 1
    if mensaje.get("ambiente") == "serio":
        puntos += 4
    if mensaje.get("escalar"):
        puntos += 2
    if mensaje.get("es_manager"):
        puntos += 10
    return puntos


def siempre_visible(mensaje: dict) -> bool:
    return mensaje.get("ambiente") == "serio" or bool(mensaje.get("es_manager")) or bool(mensaje.get("escalar"))


def elegir(mensajes: list[dict], m: Medicion, cfg) -> tuple[list[dict], int]:
    """Los mensajes que verá el Cerebro (en orden de llegada) y cuántos se quedan sin mostrar."""
    if m.modo != "concurrido":
        return mensajes, 0
    cupo = cfg.responder_en_concurrido
    forzados = [x for x in mensajes if siempre_visible(x)]
    resto = sorted((x for x in mensajes if not siempre_visible(x)),
                   key=lambda x: (-x["puntaje"], x["ocurrio_en"], x["id"]))
    elegidos = forzados + resto[: max(cupo - len(forzados), 0)]
    elegidos.sort(key=lambda x: (x["ocurrio_en"], x["id"]))
    return elegidos, len(mensajes) - len(elegidos)


# ── continuaciones ────────────────────────────────────────────────

def ultima_linea_del_cerebro(p: "NucleoPersonaje", sesion_id: int) -> dict | None:
    fila = p.db.uno("SELECT id, estado, terminada_en, payload FROM tareas WHERE sesion_id = ? AND origen = 'cerebro' "
                    "AND estado IN ('pendiente','tomada','sonando','hecha') ORDER BY encolada_en DESC, id DESC LIMIT 1",
                    (sesion_id,))
    return dict(fila) if fila else None


def puede_continuar(p: "NucleoPersonaje", m: Medicion, sesion_id: int) -> dict | None:
    """Si el Cerebro puede decir otra línea sobre lo último que dijo, a cuál y cuántas le quedan."""
    from ..db import de_json
    cfg = p.paquete.biblia.config.ritmo
    maximo = cfg.continuaciones_maximas.get(m.modo, 0)
    if maximo == 0:
        return None
    if pendientes_reales(p, sesion_id):
        return None
    ultima = ultima_linea_del_cerebro(p, sesion_id)
    if ultima is None or ultima["estado"] == "pendiente":
        return None
    if ultima["estado"] == "hecha" and p.reloj.ahora() - ultima["terminada_en"] > cfg.continuar_dentro_de_s * SEGUNDO:
        return None
    if p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND estado = 'pendiente' AND origen = 'cerebro'",
                (sesion_id,)):
        return None
    hechas = de_json(ultima["payload"], {}).get("hilo", {}).get("n", 0)
    quedan = maximo - hechas
    return {"tarea_id": ultima["id"], "quedan": quedan} if quedan > 0 else None


def pendientes_reales(p: "NucleoPersonaje", sesion_id: int) -> int:
    """Mensajes de chat (no emotes) que esperan respuesta."""
    return p.db.valor("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? AND tipo = 'chat' "
                      "AND estado_atencion = 'nuevo' AND restringida = 0 AND es_emote = 0", (sesion_id,))


# ── dejar ir lo que esperó demasiado ──────────────────────────────

def depurar(p: "NucleoPersonaje") -> int:
    """Marca como ignorados los mensajes que esperaron más de lo que permite el modo. Lo serio se queda."""
    s = p.fila.sesion_activa()
    if s is None or s["estado"] != "en_vivo":
        return 0
    m = medir(p)
    espera = p.paquete.biblia.config.ritmo.espera_maxima_s.get(m.modo)
    if espera is None:
        return 0
    # Mientras canta (o corre una sección) nadie puede ser respondido: esa espera no cuenta.
    en_curso = p.fila.en_curso()
    if en_curso and en_curso["tipo"] in ("cancion", "seccion"):
        return 0
    voz_libre_desde = p.db.valor(
        "SELECT MAX(terminada_en) FROM tareas WHERE sesion_id = ? AND tipo IN ('cancion','seccion') "
        "AND terminada_en IS NOT NULL", (s["id"],)) or 0
    limite = p.reloj.ahora() - espera * SEGUNDO
    biblia = p.paquete.biblia
    dejados = 0
    for fila in p.db.todos(
            "SELECT i.id, i.texto, idn.persona_id FROM interacciones i JOIN identidades idn ON idn.id = i.identidad_id "
            "WHERE i.sesion_id = ? AND i.tipo = 'chat' AND i.estado_atencion = 'nuevo' AND MAX(i.ocurrio_en, ?) < ?",
            (s["id"], voz_libre_desde, limite)):
        pid = p.comunidad.canonica(fila["persona_id"])
        rol = p.db.valor("SELECT rol FROM personas WHERE id = ?", (pid,))
        if rol == "manager" or biblia.es_serio(fila["texto"] or "") or \
                p.comunidad.tiene_regla(pid, "tono_serio_y_escalar"):
            continue
        cur = p.db.ejecutar("UPDATE interacciones SET estado_atencion = 'ignorado' WHERE id = ? "
                            "AND estado_atencion = 'nuevo'", (fila["id"],))
        dejados += cur.rowcount
    return dejados


def resumen(m: Medicion, *, sin_mostrar: int, continuar: dict | None) -> dict:
    return {**asdict(m), "sin_mostrar": sin_mostrar, "pauta": PAUTAS[m.modo], "puede_continuar": continuar}
