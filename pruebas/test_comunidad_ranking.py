"""El ranking de fans portado del sistema actual (issue #40).

La fórmula vive en el `comunidad.yaml` del personaje (pesos y niveles); el
motor solo la ejecuta: `Comunidad.recalcular_ranking` la aplica sobre las
interacciones y deja la tabla `ranking`, que se recalcula al cerrar la sesión
y se ve en la ficha de la persona (`ver_persona` del MCP). Todos los nombres
y datos de estas pruebas son inventados.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import yaml

from vtshow.personajes.paquete import ComunidadYaml, RankingYaml

TZ = ZoneInfo("America/Mexico_City")
DIA1 = int(datetime(2026, 1, 5, 12, tzinfo=TZ).timestamp() * 1000)
DIA2 = int(datetime(2026, 1, 6, 12, tzinfo=TZ).timestamp() * 1000)

_contador = {"n": 0}


def _fan(p, nombre: str, red: str = "instagram"):
    pid = p.comunidad.crear_persona(nombre)
    iid, _ = p.comunidad.identidad(red, f"id-{nombre}", nombre, persona_id=pid)
    return pid, iid


def _decir(p, iid, cuando: int, *, tipo: str = "comentario", url: str | None = None,
           clasificacion: str | None = None, red: str = "instagram",
           sesion_id: int | None = None):
    _contador["n"] += 1
    return p.comunidad.registrar_interaccion(
        identidad_id=iid, red=red, mensaje_id=f"ej{_contador['n']}", tipo=tipo,
        texto="mensaje de ejemplo", registrada_por="muse", ocurrio_en=cuando,
        url=url, clasificacion=clasificacion, sesion_id=sesion_id)


def _sesion(p) -> int:
    """Una sesión de verdad, ya terminada: `interacciones.sesion_id` es una llave foránea y
    solo puede haber una sesión activa a la vez."""
    sid = p.abrir_sesion(turno_ref=None, inicio=p.reloj.ahora(), fin=p.reloj.ahora() + 3_600_000)
    p.poner_estado_sesion(sid, "en_vivo")
    p.poner_estado_sesion(sid, "terminada")
    return sid


def _fila(p, pid: int):
    return p.db.uno("SELECT puntos, nivel FROM ranking WHERE persona_id = ?", (pid,))


# ── la fórmula es la del sistema actual y vive en el paquete ─────

def test_la_formula_del_paquete_es_la_del_sistema_actual(p, personajes_dir):
    cfg = p.paquete.comunidad.ranking
    assert (cfg.por_comentario, cfg.por_respuesta_hilo, cfg.por_post_distinto_extra,
            cfg.por_dia_activo_extra, cfg.por_positivo, cfg.por_negativo) == (10, 20, 6, 10, 3, -4)
    assert [(n.nombre, n.minimo) for n in cfg.niveles] == [
        ("S", 100), ("A", 60), ("B", 40), ("C", 20), ("D", None)]
    # La plantilla trae la misma fórmula: un personaje nuevo nace con ella.
    crudo = yaml.safe_load((personajes_dir / "_plantilla" / "comunidad.yaml").read_text(encoding="utf-8"))
    assert ComunidadYaml(**crudo).ranking == cfg


def test_niveles_por_borde():
    cfg = RankingYaml()
    assert [cfg.nivel_para(x) for x in (100, 99, 60, 59, 40, 39, 20, 19, 0, -7)] == \
        ["S", "A", "A", "B", "B", "C", "C", "D", "D", "D"]


# ── el cálculo ────────────────────────────────────────────────────

def test_ejemplo_numerico(p):
    """Ejemplo inventado, con la fórmula del sistema actual:
    3 comentarios (30) + 1 respuesta en hilo (20) + 1 post distinto extra (6)
    + 1 día activo extra (10) + 1 positiva (3) − 1 vulgar (4) = 65 → nivel A."""
    pid, iid = _fan(p, "Fan Ejemplo")
    _decir(p, iid, DIA1, url="https://ejemplo.test/p/1", clasificacion="positivo")
    _decir(p, iid, DIA1, url="https://ejemplo.test/p/2")
    _decir(p, iid, DIA2, url="https://ejemplo.test/p/1")
    _decir(p, iid, DIA2, tipo="respuesta_hilo", clasificacion="vulgar")
    assert p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking) == 1
    fila = _fila(p, pid)
    assert (fila["puntos"], fila["nivel"]) == (65, "A")
    ficha = p.comunidad.persona(pid)
    assert (ficha["puntos"], ficha["nivel"]) == (65, "A")


def test_mas_participacion_nunca_baja_el_puntaje(p):
    cfg = RankingYaml()
    base = dict(comentarios=2, respuestas_hilo=1, posts_distintos=2, dias_activos=2,
                positivos=1, negativos=0)
    for campo in ("comentarios", "respuestas_hilo", "posts_distintos", "dias_activos", "positivos"):
        mas = dict(base, **{campo: base[campo] + 1})
        assert cfg.calcular(**mas) >= cfg.calcular(**base)
    # Y en la tabla: dos fans iguales salvo un comentario más.
    _, ia = _fan(p, "Fan Base")
    _, ib = _fan(p, "Fan Activa")
    for iid in (ia, ib):
        _decir(p, iid, DIA1)
    _decir(p, ib, DIA1)
    p.comunidad.recalcular_ranking(cfg)
    puntos = [f["puntos"] for f in p.db.todos("SELECT puntos FROM ranking ORDER BY puntos")]
    assert puntos == [10, 20]


def test_recalcular_es_idempotente_y_repetir_no_cambia(p):
    pid, iid = _fan(p, "Fan Constante")
    _, es_nueva = _decir(p, iid, DIA1, clasificacion="positivo")
    assert es_nueva
    cfg = p.paquete.comunidad.ranking
    p.comunidad.recalcular_ranking(cfg)
    antes = [dict(f) for f in p.db.todos("SELECT persona_id, puntos, nivel FROM ranking")]
    # La misma interacción otra vez (idempotente por red + mensaje_id) y otro recálculo.
    repetida = p.db.uno("SELECT identidad_id, red, mensaje_id, tipo FROM interacciones")
    _, es_nueva = p.comunidad.registrar_interaccion(
        identidad_id=repetida["identidad_id"], red=repetida["red"],
        mensaje_id=repetida["mensaje_id"], tipo=repetida["tipo"], texto="otro texto",
        registrada_por="muse", ocurrio_en=DIA2, clasificacion="positivo")
    assert not es_nueva
    p.comunidad.recalcular_ranking(cfg)
    despues = [dict(f) for f in p.db.todos("SELECT persona_id, puntos, nivel FROM ranking")]
    assert antes == despues


def test_se_recalcula_al_cerrar_la_sesion(p, reloj):
    pid, iid = _fan(p, "Fan Del Cierre")
    _decir(p, iid, DIA1)
    sid = p.abrir_sesion(turno_ref=None, inicio=reloj.ahora(), fin=reloj.ahora() + 3_600_000)
    p.poner_estado_sesion(sid, "en_vivo")
    assert _fila(p, pid) is None
    p.poner_estado_sesion(sid, "terminada")
    fila = _fila(p, pid)
    assert (fila["puntos"], fila["nivel"]) == (10, "D")


def test_fuera_el_manager_y_quien_no_es_fan(p):
    pid_m, iid_m = _fan(p, "La Manager")
    p.comunidad.poner_rol(pid_m, "manager")
    _decir(p, iid_m, DIA1)
    pid_x, iid_x = _fan(p, "No Es Fan")
    p.comunidad.agregar_regla(pid_x, "no_es_fan")
    _decir(p, iid_x, DIA1)
    pid_f, iid_f = _fan(p, "Fan Comun")
    _decir(p, iid_f, DIA1)
    assert p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking) == 1
    assert _fila(p, pid_m) is None and _fila(p, pid_x) is None
    assert _fila(p, pid_f) is not None


def test_persona_unificada_suma_todas_sus_redes(p):
    pid_a, iid_a = _fan(p, "Fan Multi", red="instagram")
    pid_b = p.comunidad.crear_persona("Fan Multi YT")
    iid_b, _ = p.comunidad.identidad("youtube", "id-multi-yt", "fanmulti", persona_id=pid_b)
    p.comunidad.vincular(iid_a, iid_b, "confirmado", "es la misma persona", "manager")
    _decir(p, iid_a, DIA1)
    _decir(p, iid_b, DIA1, red="youtube")
    p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking)
    canonica = p.comunidad.canonica(pid_a)
    assert _fila(p, canonica)["puntos"] == 20
    assert p.db.valor("SELECT COUNT(*) FROM ranking") == 1


def test_una_persona_olvidada_no_vuelve_al_ranking(p):
    """`olvidar()` borra su fila del ranking; recalcular al cerrar la siguiente sesión (sus interacciones siguen
    ahí, sin texto) no puede deshacer el olvido."""
    pid, iid = _fan(p, "Fan Olvidada")
    _decir(p, iid, DIA1, clasificacion="positivo")
    cfg = p.paquete.comunidad.ranking
    p.comunidad.recalcular_ranking(cfg)
    assert _fila(p, pid) is not None
    p.comunidad.olvidar(pid)
    assert _fila(p, pid) is None
    assert p.comunidad.recalcular_ranking(cfg) == 0
    assert _fila(p, pid) is None


# ── qué cuenta como comentario (#122) ────────────────────────────

def test_solo_comentario_y_post_cuentan_como_comentario(p):
    """Decisión del manager (2026-12-21): `dm`, `whisper`, `donacion`, `sub` y
    `bits` no suman como comentario; `comentario` y `post` sí, con el peso de
    siempre (2 × 10 = 20, un solo día activo, sin posts con URL ni positivos)."""
    pid, iid = _fan(p, "Fan Tipos")
    _decir(p, iid, DIA1, tipo="comentario")
    _decir(p, iid, DIA1, tipo="post")
    for tipo in ("dm", "whisper", "donacion", "sub", "bits"):
        _decir(p, iid, DIA1, tipo=tipo)
    p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking)
    assert _fila(p, pid)["puntos"] == 20


def test_el_chat_cuenta_con_tope_por_sesion(p):
    """El chat cuenta como comentario hasta el tope por sesión del personaje
    (3 en el paquete): 10 mensajes en una sesión dan 30, no los 100 que daban
    el nivel máximo; en otra sesión el conteo vuelve a correr hasta el tope."""
    cfg = p.paquete.comunidad.ranking
    assert cfg.chat_tope_por_sesion == 3
    pid, iid = _fan(p, "Fan Chat")
    primera, segunda = _sesion(p), _sesion(p)
    for _ in range(10):
        _decir(p, iid, DIA1, tipo="chat", sesion_id=primera, red="twitch")
    p.comunidad.recalcular_ranking(cfg)
    assert _fila(p, pid)["puntos"] == 30
    for _ in range(10):
        _decir(p, iid, DIA1, tipo="chat", sesion_id=segunda, red="twitch")
    p.comunidad.recalcular_ranking(cfg)
    assert _fila(p, pid)["puntos"] == 60


def test_el_chat_sin_sesion_comparte_un_solo_tope(p):
    """El chat que no ocurrió durante un stream (`sesion_id` vacío) no es de ninguna
    sesión: todo él comparte un solo tope, así que fuera del aire nadie suma más de
    3 comentarios de chat."""
    cfg = p.paquete.comunidad.ranking
    pid, iid = _fan(p, "Fan Chat Suelto")
    for dia in (DIA1, DIA2):
        for _ in range(5):
            _decir(p, iid, dia, tipo="chat", red="twitch")
    p.comunidad.recalcular_ranking(cfg)
    assert _fila(p, pid)["puntos"] == 30 + 10   # 3 de chat + un día activo extra


def test_los_tipos_que_cuentan_viven_en_el_paquete(p, personajes_dir):
    """Los tipos que cuentan y el tope son datos del personaje: están en su
    `comunidad.yaml` (la plantilla trae los mismos) y no en el motor."""
    cfg = p.paquete.comunidad.ranking
    assert cfg.tipos_comentario == ["comentario", "post"]
    crudo = yaml.safe_load((personajes_dir / "_plantilla" / "comunidad.yaml").read_text(encoding="utf-8"))
    assert ComunidadYaml(**crudo).ranking == cfg


def test_un_paquete_sin_esos_datos_usa_la_decision_del_manager():
    """Un `comunidad.yaml` hecho antes de #122 (sin `tipos_comentario` ni `chat_tope_por_sesion`)
    sigue cargando y aplica la decisión: solo comentario y post, y el chat hasta 3 por sesión."""
    cfg = RankingYaml()
    assert cfg.tipos_comentario == ["comentario", "post"]
    assert cfg.chat_tope_por_sesion == 3
