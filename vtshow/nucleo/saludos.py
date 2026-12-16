"""Saludos: a cada persona se le saluda por su nombre al llegar, y otra vez si regresa.

Cada llegada queda en la tabla `llegadas` (durable: un reinicio no repite ni
pierde saludos). Las llegadas se agrupan en un solo saludo pendiente de hasta
4 nombres: si alguien llega a media canción, su saludo espera detrás de la
canción y sale junto con los demás que llegaron, antes de la siguiente.

El primer saludo de cada quien es seguro. Volver a saludar (regla del manager,
2026-12-16: «el enfoque al público es cercano, con las limitaciones del
chat»): a quien vuelve a escribir tras un rato sin aparecer, o vuelve a decir
«hola» después de su último saludo, se le saluda otra vez, con tope por
persona y sin hacerlo con mucha gente (`saludos:` en biblia.yaml). Los
regresos van en su propio saludo agrupado y caducan pronto: si no alcanzó a
decirse en 3 minutos, ya no se dice.

Un mensaje que solo saluda («hola», «buenas», «ya volví») lo responde el
saludo, no el chat: así no se le contesta dos veces.

Las palabras del saludo las escribe el Cerebro en el momento (redacción con
la descripción de `biblia.yaml`, que exige decir cada nombre); la frase de
frases.yaml es el respaldo si no llega a tiempo. Con mucha gente
(ritmo concurrido) los saludos van directo con la frase, sin esperar.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..db import a_json, de_json
from ..recetas import elegir_frase
from ..reloj import MINUTO
from . import redacciones, ritmo

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

MAX_NOMBRES = 4
CADUCIDAD_SALUDO_MS = 15 * MINUTO
CADUCIDAD_REGRESO_MS = 3 * MINUTO
LARGO_MAXIMO_NOMBRE = 25
EVENTOS_DE_REGRESO = ("chat", "llegada")   # una sub o bits ya se agradecen por nombre

# grupo → (frase de uno, frase de varios, tipo de redacción, caducidad)
GRUPOS = {
    1: ("saludo_uno", "saludo_varios", "saludo", CADUCIDAD_SALUDO_MS),
    2: ("saludo_regreso_uno", "saludo_regreso_varios", "saludo_regreso", CADUCIDAD_REGRESO_MS),
}


def _unir(nombres: list[str]) -> str:
    if len(nombres) == 1:
        return nombres[0]
    return ", ".join(nombres[:-1]) + " y " + nombres[-1]


def validos(p: "NucleoPersonaje", nombres: list[str]) -> list[str]:
    return [n for n in nombres if n and len(n) <= LARGO_MAXIMO_NOMBRE and p.filtro.permite(n)]


def _improvisar(p: "NucleoPersonaje") -> bool:
    return p.paquete.biblia.config.improvisar.saludos_en_concurrido or ritmo.medir(p).modo != "concurrido"


def componer(p: "NucleoPersonaje", nombres: list[str], semilla: int | str, grupo: int = 1) -> str:
    """Escribe el saludo. Un nombre que el filtro no permite se omite: el saludo sale igual."""
    uno, varios, _, _ = GRUPOS[grupo]
    validos_ = validos(p, nombres)
    frases = p.paquete.frases
    if not validos_:
        return elegir_frase(frases, "saludo_generico", f"g{semilla}").format()
    if len(validos_) == 1:
        return elegir_frase(frases, uno, f"u{semilla}").format(nombre=validos_[0])
    return elegir_frase(frases, varios, f"v{semilla}").format(nombres=_unir(validos_))


def _responde_el_saludo(p: "NucleoPersonaje", interaccion_id: int | None, texto: str | None, tarea_id: int) -> None:
    """Un «hola» a secas lo contesta el saludo: el Cerebro no lo responde aparte."""
    if interaccion_id and texto and p.paquete.biblia.es_saludo(texto):
        p.db.ejecutar("UPDATE interacciones SET estado_atencion = 'leido', atendida_por_tarea = ? "
                      "WHERE id = ? AND estado_atencion = 'nuevo'", (tarea_id, interaccion_id))


def registrar_llegada(p: "NucleoPersonaje", sesion_id: int, persona_id: int, identidad_id: int, *,
                      evento: str = "chat", texto: str | None = None,
                      interaccion_id: int | None = None) -> int | None:
    """Registra la llegada y la asigna a un saludo. None si ya había llegado (entonces puede ser un regreso)."""
    persona = p.db.uno("SELECT nombre_publico, rol FROM personas WHERE id = ?", (persona_id,))
    if persona is None or persona["rol"] == "propia":
        return None
    ahora = p.reloj.ahora()
    with p.db.tx():
        cur = p.db.ejecutar(
            "INSERT INTO llegadas (sesion_id, persona_id, identidad_id, llego_en, visto_en) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (sesion_id, persona_id) DO NOTHING", (sesion_id, persona_id, identidad_id, ahora, ahora))
        if cur.rowcount == 0:
            _quizas_regreso(p, sesion_id, persona_id, evento=evento, texto=texto, interaccion_id=interaccion_id,
                            ahora=ahora)
            return None
        llegada_id = cur.lastrowid

        if p.comunidad.cumple_hoy(persona_id):
            nombre = persona["nombre_publico"]
            permitido = bool(validos(p, [nombre]))
            frase = elegir_frase(p.paquete.frases, "saludo_cumpleanos", f"c{sesion_id}:{persona_id}").format(
                nombre=nombre) if permitido else componer(p, [], llegada_id)
            tarea_id = redacciones.encolar_linea(
                p, tipo_redaccion="saludo_cumpleanos", variables={"nombre": nombre}, debe_incluir=[nombre],
                improvisar=permitido and _improvisar(p), texto=frase,
                payload={"personas": [persona_id], "cumpleanos": True, **p.voz_de("saludo")},
                tipo="saludo", prioridad=1, origen="sistema", clave=f"saludo-cumple-{sesion_id}-{persona_id}",
                sesion_id=sesion_id, caduca_en=ahora + CADUCIDAD_SALUDO_MS)
        else:
            tarea_id = _agrupar(p, sesion_id, persona_id, f"{llegada_id}", ahora, grupo=1)
        p.db.ejecutar("UPDATE llegadas SET saludo_tarea_id = ? WHERE id = ?", (tarea_id, llegada_id))
        _responde_el_saludo(p, interaccion_id, texto, tarea_id)
    p.fila.avisador.notificar()
    return llegada_id


def _quizas_regreso(p: "NucleoPersonaje", sesion_id: int, persona_id: int, *, evento: str, texto: str | None,
                    interaccion_id: int | None, ahora: int) -> int | None:
    """¿Regresó? (tras un rato sin aparecer, o saludó otra vez). Regresa el id del regreso, o None."""
    llegada = p.db.uno("SELECT id, llego_en, visto_en, saludada_en FROM llegadas WHERE sesion_id = ? "
                       "AND persona_id = ?", (sesion_id, persona_id))
    visto = llegada["visto_en"] or llegada["llego_en"]
    p.db.ejecutar("UPDATE llegadas SET visto_en = ? WHERE id = ?", (ahora, llegada["id"]))
    cfg = p.paquete.biblia.config.saludos
    if not cfg.volver_a_saludar or evento not in EVENTOS_DE_REGRESO or llegada["saludada_en"] is None:
        return None
    if p.db.uno("SELECT 1 FROM regresos r JOIN tareas t ON t.id = r.saludo_tarea_id WHERE r.sesion_id = ? "
                "AND r.persona_id = ? AND r.saludado_en IS NULL AND t.estado IN ('pendiente','tomada','sonando')",
                (sesion_id, persona_id)):
        return None  # ya tiene un saludo de regreso en camino
    regresos = p.db.todos("SELECT saludado_en FROM regresos WHERE sesion_id = ? AND persona_id = ?",
                          (sesion_id, persona_id))
    if 1 + len(regresos) >= cfg.max_por_persona:
        return None
    ausente = ahora - visto
    ultimo_saludo = max([llegada["saludada_en"], *(r["saludado_en"] for r in regresos if r["saludado_en"])])
    if ausente >= cfg.ausencia_min * MINUTO:
        motivo = "volvio"
    elif texto and p.paquete.biblia.es_saludo(texto) and ahora - ultimo_saludo >= cfg.entre_saludos_min * MINUTO:
        motivo = "saludo_otra_vez"
    else:
        return None
    if not cfg.en_concurrido and ritmo.medir(p).modo == "concurrido":
        return None  # con mucha gente solo el primer saludo es seguro; el Cerebro decide si lo responde
    cur = p.db.ejecutar("INSERT INTO regresos (sesion_id, persona_id, llegada_id, regreso_en, ausente_ms, motivo) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (sesion_id, persona_id, llegada["id"], ahora, ausente, motivo))
    regreso_id = cur.lastrowid
    tarea_id = _agrupar(p, sesion_id, persona_id, f"r{regreso_id}", ahora, grupo=2)
    p.db.ejecutar("UPDATE regresos SET saludo_tarea_id = ? WHERE id = ?", (tarea_id, regreso_id))
    _responde_el_saludo(p, interaccion_id, texto, tarea_id)
    return regreso_id


def _agrupar(p: "NucleoPersonaje", sesion_id: int, persona_id: int, sufijo: str, ahora: int, grupo: int) -> int:
    _, _, tipo_redaccion, caducidad = GRUPOS[grupo]
    abierta = p.db.uno(
        "SELECT id, payload, clave_idempotencia FROM tareas WHERE sesion_id = ? AND tipo = 'saludo' "
        "AND estado = 'pendiente' AND json_extract(payload, '$.grupo') = ? ORDER BY encolada_en DESC LIMIT 1",
        (sesion_id, grupo))
    if abierta:
        payload = de_json(abierta["payload"], {})
        if len(payload.get("personas", [])) < MAX_NOMBRES:
            payload["personas"].append(persona_id)
            nombres = validos(p, _nombres(p, payload["personas"]))
            texto = componer(p, nombres, abierta["id"], grupo)
            # Cambió a quién se saluda: la redacción anterior ya no sirve y se pide otra con todos los nombres.
            payload.pop("redaccion", None)
            if nombres and _improvisar(p):
                clave = redacciones.rehacer(
                    p, abierta["id"], clave=f"{abierta['clave_idempotencia']}#r{len(payload['personas'])}",
                    tipo=tipo_redaccion, variables={"nombres": _unir(nombres), "nombre": nombres[0]},
                    debe_incluir=nombres, respaldo=texto, emocion=payload.get("emocion"))
                if clave:
                    payload["redaccion"] = clave
            else:
                redacciones.obsoletar(p, abierta["id"])
            p.db.ejecutar("UPDATE tareas SET texto = ?, payload = ? WHERE id = ?",
                          (texto, a_json(payload), abierta["id"]))
            return abierta["id"]
    nombres = validos(p, _nombres(p, [persona_id]))
    texto = componer(p, nombres, sufijo, grupo)
    prefijo = "saludo" if grupo == 1 else "regreso"
    return redacciones.encolar_linea(
        p, tipo_redaccion=tipo_redaccion, variables={"nombres": _unir(nombres) if nombres else "",
                                                     "nombre": nombres[0] if nombres else ""},
        debe_incluir=nombres, improvisar=bool(nombres) and _improvisar(p), texto=texto,
        payload={"grupo": grupo, "personas": [persona_id], **p.voz_de("saludo")},
        tipo="saludo", prioridad=1, origen="sistema", clave=f"{prefijo}-{sesion_id}-{sufijo}", sesion_id=sesion_id,
        caduca_en=ahora + caducidad)


def _nombres(p: "NucleoPersonaje", personas: list[int]) -> list[str]:
    nombres = []
    for pid in personas:
        fila = p.db.uno("SELECT nombre_publico FROM personas WHERE id = ?", (pid,))
        if fila:
            nombres.append(fila["nombre_publico"])
    return nombres
