"""
Pruebas de las invariantes del esquema del Núcleo v2 de vtshow.

Cada prueba intenta romper una regla del show directamente contra SQLite.
Si alguna pasa sin error, la regla dejó de estar protegida por la base.

Se prueban las migraciones tal como las aplica vtshow (todas, en orden),
directo con sqlite3: si alguna pasa sin error, la regla dejó de estar
protegida por la base.
"""
import json
import sqlite3
import pytest

from vtshow.db.migraciones import _archivos
T0 = 1_766_000_000_000          # un instante fijo (ms); el reloj siempre es inyectado
MIN = 60_000
HORA = 60 * MIN
DIA = 24 * HORA


# ── utilidades ──────────────────────────────────────────────────────

def abrir(tipo: str) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys = ON")
    for _, sql in _archivos(tipo):
        db.executescript(sql)
    return db


def rechaza(db, sql, params=(), contiene=None):
    """Afirma que la base se niega a ejecutar `sql`."""
    with pytest.raises(sqlite3.IntegrityError) as e:
        db.execute(sql, params)
    if contiene:
        assert contiene in str(e.value), str(e.value)


@pytest.fixture
def p():
    """Base de un personaje con una sesión en vivo, una persona y su identidad de Twitch."""
    db = abrir("personaje")
    db.execute("INSERT INTO sesiones (id, estado, inicio_programado, fin_programado, creada_en) "
               "VALUES (1, 'en_vivo', ?, ?, ?)", (T0, T0 + 2 * HORA, T0))
    db.execute("INSERT INTO personas (id, nombre_publico, desde, creada_en) VALUES (1, 'Natsu', ?, ?)", (T0, T0))
    db.execute("INSERT INTO identidades (id, persona_id, red, id_plataforma, usuario, creada_en) "
               "VALUES (1, 1, 'twitch', 'tw-1', 'natsu', ?)", (T0,))
    db.execute("INSERT INTO identidades (id, persona_id, red, id_plataforma, usuario, creada_en) "
               "VALUES (2, 1, 'youtube', 'yt-1', 'natsu_yt', ?)", (T0,))
    return db


@pytest.fixture
def a():
    """Base del anfitrión con dos personajes registrados."""
    db = abrir("anfitrion")
    for slug in ("pixela", "nube"):
        db.execute("INSERT INTO personajes (slug, ruta_datos, zona_horaria, creado_en) "
                   "VALUES (?, ?, 'America/Mexico_City', ?)", (slug, f"datos/personajes/{slug}/", T0))
    return db


def tarea(db, id_, tipo="linea", estado="pendiente", prioridad=5, texto="hola", **extra):
    cols = {"id": id_, "sesion_id": 1, "tipo": tipo, "prioridad": prioridad, "origen": "sistema",
            "estado": estado, "clave_idempotencia": f"t-{id_}", "texto": texto, "encolada_en": T0}
    cols.update(extra)
    nombres = ", ".join(cols)
    marcas = ", ".join("?" for _ in cols)
    db.execute(f"INSERT INTO tareas ({nombres}) VALUES ({marcas})", tuple(cols.values()))


def interaccion(db, id_, tipo="chat", texto="hola", identidad=1, **extra):
    cols = {"id": id_, "identidad_id": identidad, "red": "twitch", "mensaje_id": f"m-{id_}", "tipo": tipo,
            "texto": texto, "registrada_por": "ingesta", "ocurrio_en": T0, "registrada_en": T0}
    cols.update(extra)
    nombres = ", ".join(cols)
    marcas = ", ".join("?" for _ in cols)
    db.execute(f"INSERT INTO interacciones ({nombres}) VALUES ({marcas})", tuple(cols.values()))


def cancion_compuesta(db):
    db.execute("INSERT INTO canciones (id, titulo, creada_en) VALUES (1, 'Prueba', ?)", (T0,))
    tarea(db, 10, tipo="cancion", texto=None, prioridad=2, receta="cancion", cancion_id=1)
    pasos = [(1, "decir", "Esta va para ustedes"), (2, "escena", None), (3, "reproducir_medio", None),
             (4, "escena", None)]
    for n, tipo, texto in pasos:
        db.execute("INSERT INTO pasos (tarea_id, n, tipo, texto) VALUES (10, ?, ?, ?)", (n, tipo, texto))


# ── sesiones ────────────────────────────────────────────────────────

def test_una_sola_sesion_activa(p):
    rechaza(p, "INSERT INTO sesiones (estado, inicio_programado, fin_programado, creada_en) "
               "VALUES ('preflight', ?, ?, ?)", (T0, T0 + HORA, T0))


def test_sesiones_terminadas_no_cuentan_como_activas(p):
    for _ in range(3):
        p.execute("INSERT INTO sesiones (estado, inicio_programado, fin_programado, creada_en) "
                  "VALUES ('terminada', ?, ?, ?)", (T0, T0 + HORA, T0))


# ── la fila ─────────────────────────────────────────────────────────

def test_una_sola_tarea_en_curso_por_sesion(p):
    tarea(p, 1, estado="sonando", lease_dueno="conductor", lease_hasta=T0 + MIN)
    with pytest.raises(sqlite3.IntegrityError):
        tarea(p, 2, estado="tomada", lease_dueno="conductor", lease_hasta=T0 + MIN)


def test_linea_sin_texto_rechazada(p):
    with pytest.raises(sqlite3.IntegrityError):
        tarea(p, 1, tipo="linea", texto=None)


def test_tarea_tomada_sin_lease_rechazada(p):
    with pytest.raises(sqlite3.IntegrityError):
        tarea(p, 1, estado="tomada")


def test_tarea_fallida_exige_error(p):
    with pytest.raises(sqlite3.IntegrityError):
        tarea(p, 1, estado="fallida")


def test_idempotencia_de_tareas(p):
    tarea(p, 1)
    cur = p.execute("INSERT OR IGNORE INTO tareas (sesion_id, tipo, prioridad, origen, clave_idempotencia, "
                    "texto, encolada_en) VALUES (1, 'linea', 5, 'sistema', 't-1', 'otra', ?)", (T0,))
    assert cur.rowcount == 0


def test_fila_respeta_prioridad_y_antiguedad(p):
    tarea(p, 1, prioridad=5, encolada_en=T0)
    tarea(p, 2, prioridad=1, encolada_en=T0 + 2000)
    tarea(p, 3, prioridad=1, encolada_en=T0 + 1000)
    fila = [r[0] for r in p.execute(
        "SELECT id FROM tareas WHERE sesion_id = 1 AND estado = 'pendiente' "
        "ORDER BY prioridad, encolada_en")]
    assert fila == [3, 2, 1]


def test_tomar_es_atomico_y_respeta_caducidad(p):
    tarea(p, 1, prioridad=1, caduca_en=T0 + 1000)      # ya se enfrió cuando se intenta tomar
    tarea(p, 2, prioridad=5)
    ahora = T0 + 5000
    fila = p.execute(
        "UPDATE tareas SET estado = 'tomada', lease_dueno = 'conductor', lease_hasta = ?, "
        "tomada_en = ?, intentos = intentos + 1 "
        "WHERE id = (SELECT id FROM tareas WHERE sesion_id = 1 AND estado = 'pendiente' "
        "            AND (caduca_en IS NULL OR caduca_en > ?) ORDER BY prioridad, encolada_en LIMIT 1) "
        "RETURNING id", (ahora + MIN, ahora, ahora)).fetchall()
    assert fila == [(2,)]


# ── tareas compuestas y pasos ───────────────────────────────────────

def test_paso_decir_sin_texto_rechazado(p):
    p.execute("INSERT INTO canciones (id, titulo, creada_en) VALUES (1, 'Prueba', ?)", (T0,))
    tarea(p, 10, tipo="cancion", texto=None, receta="cancion", cancion_id=1)
    rechaza(p, "INSERT INTO pasos (tarea_id, n, tipo) VALUES (10, 1, 'decir')")


def test_pasos_en_orden(p):
    cancion_compuesta(p)
    rechaza(p, "UPDATE pasos SET estado = 'en_curso' WHERE tarea_id = 10 AND n = 3",
            contiene="en orden")


def test_paso_obligatorio_no_se_salta(p):
    cancion_compuesta(p)
    rechaza(p, "UPDATE pasos SET estado = 'saltado' WHERE tarea_id = 10 AND n = 1")


def test_paso_hecho_exige_verificacion(p):
    cancion_compuesta(p)
    rechaza(p, "UPDATE pasos SET estado = 'hecho' WHERE tarea_id = 10 AND n = 1")
    p.execute("UPDATE pasos SET estado = 'hecho', verificacion = ? WHERE tarea_id = 10 AND n = 1",
              (json.dumps({"evento": "fin_audio"}),))


def test_un_solo_paso_en_curso(p):
    cancion_compuesta(p)
    p.execute("UPDATE pasos SET estado = 'en_curso' WHERE tarea_id = 10 AND n = 1")
    rechaza(p, "UPDATE pasos SET estado = 'verificando' WHERE tarea_id = 10 AND n = 2")


def test_cancion_no_se_cierra_sin_regreso_verificado(p):
    cancion_compuesta(p)
    ok = json.dumps({"verificado": True})
    for n in (1, 2, 3):
        p.execute("UPDATE pasos SET estado = 'hecho', verificacion = ? WHERE tarea_id = 10 AND n = ?", (ok, n))
    rechaza(p, "UPDATE tareas SET estado = 'hecha' WHERE id = 10", contiene="pasos sin terminar")
    p.execute("UPDATE pasos SET estado = 'hecho', verificacion = ? WHERE tarea_id = 10 AND n = 4", (ok,))
    p.execute("UPDATE tareas SET estado = 'hecha' WHERE id = 10")


# ── canciones y cocina ──────────────────────────────────────────────

def test_cancion_lista_exige_archivo_y_hash(p):
    p.execute("INSERT INTO canciones (id, titulo, creada_en) VALUES (1, 'Prueba', ?)", (T0,))
    rechaza(p, "UPDATE canciones SET estado = 'lista', lista_en = ? WHERE id = 1", (T0,))
    p.execute("UPDATE canciones SET estado = 'lista', lista_en = ?, archivo_ref = 'c/1.mp3', "
              "sha256 = 'abc', duracion_ms = 180000 WHERE id = 1", (T0,))


def test_un_link_pendiente_por_persona(p):
    for i in (1, 2):
        sql = ("INSERT INTO pedidos_cancion (persona_id, origen, texto_original, estado, creado_en, actualizado_en) "
               "VALUES (1, 'chat', 'cancion x', 'espera_link', ?, ?)")
        if i == 1:
            p.execute(sql, (T0, T0))
        else:
            rechaza(p, sql, (T0, T0))


def test_una_sola_cocina_viva(a):
    a.execute("INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, estado, lease_dueno, lease_hasta, creado_en) "
              "VALUES ('pixela', 1, 'cocinando', 'pc', ?, ?)", (T0 + HORA, T0))
    rechaza(a, "INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, estado, lease_dueno, lease_hasta, creado_en) "
               "VALUES ('nube', 7, 'cocinando', 'pc', ?, ?)", (T0 + HORA, T0))
    rechaza(a, "INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, estado, lease_dueno, lease_hasta, creado_en) "
               "VALUES ('pixela', 2, 'verificando', 'pc', ?, ?)", (T0 + HORA, T0))


def test_una_cancion_no_se_cocina_dos_veces(a):
    a.execute("INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, creado_en) VALUES ('pixela', 1, ?)", (T0,))
    rechaza(a, "INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, creado_en) VALUES ('pixela', 1, ?)", (T0,))
    a.execute("INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, creado_en) VALUES ('nube', 1, ?)", (T0,))


def test_cocina_lista_exige_archivo_y_hash(a):
    rechaza(a, "INSERT INTO trabajos_cocina (personaje_slug, cancion_ref, estado, creado_en) "
               "VALUES ('pixela', 1, 'lista', ?)", (T0,))


# ── saludos ─────────────────────────────────────────────────────────

def test_un_saludo_por_persona_y_sesion_aunque_cambie_de_red(p):
    p.execute("INSERT INTO llegadas (sesion_id, persona_id, identidad_id, llego_en) VALUES (1, 1, 1, ?)", (T0,))
    cur = p.execute("INSERT OR IGNORE INTO llegadas (sesion_id, persona_id, identidad_id, llego_en) "
                    "VALUES (1, 1, 2, ?)", (T0 + MIN,))
    assert cur.rowcount == 0


def test_saludada_exige_tarea_de_saludo(p):
    rechaza(p, "INSERT INTO llegadas (sesion_id, persona_id, identidad_id, llego_en, saludada_en) "
               "VALUES (1, 1, 1, ?, ?)", (T0, T0))


# ── comunidad y privacidad ──────────────────────────────────────────

def test_no_existe_columna_de_nombre_real(p):
    columnas = {r[1] for r in p.execute("PRAGMA table_xinfo(personas)")}
    assert not any("real" in c for c in columnas), columnas


def test_cumpleanos_sin_anio(p):
    columnas = {r[1] for r in p.execute("PRAGMA table_xinfo(cumpleanos)")}
    assert not ({"anio", "ano", "year", "fecha"} & columnas), columnas


def test_dm_es_privado_aunque_el_cliente_diga_otra_cosa(p):
    interaccion(p, 1, tipo="dm", texto="algo privado", borrar_texto_en=T0 + 30 * DIA)
    assert p.execute("SELECT visibilidad FROM interacciones WHERE id = 1").fetchone()[0] == "privada"
    with pytest.raises(sqlite3.OperationalError):        # la columna generada no se puede escribir
        p.execute("UPDATE interacciones SET visibilidad = 'publica' WHERE id = 1")


def test_dm_con_texto_exige_retencion(p):
    with pytest.raises(sqlite3.IntegrityError):
        interaccion(p, 1, tipo="dm", texto="algo privado")


def test_interaccion_duplicada_es_no_op(p):
    interaccion(p, 1)
    cur = p.execute("INSERT OR IGNORE INTO interacciones (identidad_id, red, mensaje_id, tipo, registrada_por, "
                    "ocurrio_en, registrada_en) VALUES (1, 'twitch', 'm-1', 'chat', 'muse', ?, ?)", (T0, T0))
    assert cur.rowcount == 0


def test_tema_de_fan_no_puede_salir_de_un_dm(p):
    interaccion(p, 1, tipo="dm", texto="mi secreto", borrar_texto_en=T0 + 30 * DIA)
    rechaza(p, "INSERT INTO temas_fan (persona_id, tema, fuente_interaccion_id, creado_en) VALUES (1, 'x', 1, ?)",
            (T0,), contiene="privacidad")


def test_tema_de_fan_no_puede_salir_de_algo_restringido(p):
    interaccion(p, 1, restringida=1)
    rechaza(p, "INSERT INTO temas_fan (persona_id, tema, fuente_interaccion_id, creado_en) VALUES (1, 'x', 1, ?)",
            (T0,), contiene="privacidad")


def test_tema_de_chat_no_puede_salir_de_un_dm(p):
    interaccion(p, 1, tipo="dm", texto="x", borrar_texto_en=T0 + DIA)
    rechaza(p, "INSERT INTO temas (sesion_id, nivel, tema, fuente_interaccion_id, puesto_por, activo_desde) "
               "VALUES (1, 'chat', 'x', 1, 'sistema', ?)", (T0,), contiene="privacidad")


def test_no_hay_temas_inventados(p):
    rechaza(p, "INSERT INTO temas (sesion_id, nivel, tema, puesto_por, activo_desde) "
               "VALUES (1, 'chat', 'pasteles', 'sistema', ?)", (T0,))
    rechaza(p, "INSERT INTO temas (sesion_id, nivel, tema, puesto_por, activo_desde) "
               "VALUES (1, 'manager', 'pasteles', 'sistema', ?)", (T0,))


def test_tarjeta_publica_nunca_contiene_dms(p):
    canario = "CANARIO-7f3a-NO-DEBE-SALIR"
    interaccion(p, 1, texto="me encanta el ska")
    interaccion(p, 2, tipo="dm", texto=canario, borrar_texto_en=T0 + DIA, ocurrio_en=T0 + 10)
    interaccion(p, 3, texto=canario, restringida=1, ocurrio_en=T0 + 20)
    p.execute("INSERT INTO temas_fan (persona_id, tema, fuente_interaccion_id, creado_en) VALUES (1, 'ska', 1, ?)",
              (T0,))
    filas = p.execute("SELECT * FROM v_tarjeta_publica").fetchall()
    assert filas, "la tarjeta debería existir"
    assert canario not in json.dumps(filas, ensure_ascii=False)


def test_cumpleanos_inmutable_y_fecha_valida(p):
    rechaza(p, "INSERT INTO cumpleanos (persona_id, dia, mes, registrado_en) VALUES (1, 31, 2, ?)", (T0,))
    p.execute("INSERT INTO cumpleanos (persona_id, dia, mes, registrado_en) VALUES (1, 3, 3, ?)", (T0,))
    rechaza(p, "UPDATE cumpleanos SET dia = 4 WHERE persona_id = 1", contiene="inmutable")
    p.execute("DELETE FROM cumpleanos WHERE persona_id = 1")          # olvido: permitido


def test_vinculo_sin_evidencia_rechazado(p):
    rechaza(p, "INSERT INTO vinculos_identidad (identidad_a, identidad_b, estado, evidencia, decidido_por, creado_en) "
               "VALUES (1, 2, 'confirmado', '  ', 'muse', ?)", (T0,))


def test_el_sistema_solo_propone_vinculos(p):
    rechaza(p, "INSERT INTO vinculos_identidad (identidad_a, identidad_b, estado, evidencia, decidido_por, creado_en) "
               "VALUES (1, 2, 'confirmado', 'mismo avatar', 'sistema', ?)", (T0,))
    p.execute("INSERT INTO vinculos_identidad (identidad_a, identidad_b, estado, evidencia, decidido_por, creado_en) "
              "VALUES (1, 2, 'probable', 'mismo avatar', 'sistema', ?)", (T0,))


# ── control ─────────────────────────────────────────────────────────

def test_interruptor_sin_caducidad_o_eterno_rechazado(p):
    rechaza(p, "INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) "
               "VALUES ('silencio', 'manager', 'prueba', ?, ?)", (T0, T0))
    rechaza(p, "INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) "
               "VALUES ('silencio', 'manager', 'prueba', ?, ?)", (T0, T0 + 2 * DIA))
    p.execute("INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) "
              "VALUES ('silencio', 'manager', 'prueba', ?, ?)", (T0, T0 + 30 * MIN))


def test_comando_de_riesgo_alto_exige_confirmacion(p):
    p.execute("INSERT INTO comandos (id, clave_idempotencia, autor, comando, riesgo, recibido_en) "
              "VALUES (1, 'c-1', 'manager_via_muse', 'cortar_stream', 'alto', ?)", (T0,))
    rechaza(p, "UPDATE comandos SET estado = 'ejecutando' WHERE id = 1")
    p.execute("UPDATE comandos SET estado = 'ejecutando', confirmado_en = ? WHERE id = 1", (T0 + 5000,))


def test_comando_repetido_es_no_op(p):
    sql = ("INSERT OR IGNORE INTO comandos (clave_idempotencia, autor, comando, riesgo, recibido_en) "
           "VALUES ('c-9', 'manager_via_muse', 'decir', 'bajo', ?)")
    assert p.execute(sql, (T0,)).rowcount == 1
    assert p.execute(sql, (T0,)).rowcount == 0


# ── anfitrión: turnos y autorizaciones ──────────────────────────────

def turno(db, slug, inicio, fin, estado="programado"):
    return db.execute("INSERT INTO turnos (personaje_slug, inicio, fin, estado, creado_en) VALUES (?, ?, ?, ?, ?)",
                      (slug, inicio, fin, estado, T0)).lastrowid


def test_turnos_traslapados_rechazados(a):
    turno(a, "pixela", T0, T0 + 90 * MIN)
    rechaza(a, "INSERT INTO turnos (personaje_slug, inicio, fin, creado_en) VALUES ('nube', ?, ?, ?)",
            (T0 + 60 * MIN, T0 + 3 * HORA, T0), contiene="traslapa")


def test_turnos_respetan_el_margen(a):
    turno(a, "pixela", T0, T0 + 90 * MIN)
    rechaza(a, "INSERT INTO turnos (personaje_slug, inicio, fin, creado_en) VALUES ('nube', ?, ?, ?)",
            (T0 + 95 * MIN, T0 + 3 * HORA, T0))                 # solo 5 min después: margen de 15
    turno(a, "nube", T0 + 105 * MIN, T0 + 3 * HORA)             # 15 min después: válido


def test_reprogramar_no_puede_causar_traslape(a):
    turno(a, "pixela", T0, T0 + 90 * MIN)
    id_lune = turno(a, "nube", T0 + 3 * HORA, T0 + 5 * HORA)
    rechaza(a, "UPDATE turnos SET inicio = ? WHERE id = ?", (T0 + 80 * MIN, id_lune))
    a.execute("UPDATE turnos SET inicio = ? WHERE id = ?", (T0 + 3 * HORA + 25 * MIN, id_lune))


def test_turno_no_arranca_sin_autorizacion(a):
    id_t = turno(a, "pixela", T0, T0 + 90 * MIN)
    rechaza(a, "UPDATE turnos SET estado = 'preflight' WHERE id = ?", (id_t,), contiene="autorizacion")
    a.execute("INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, otorgada_en) "
              "VALUES ('pixela', 'autonomia', ?, ?, 'manager', 'muse', ?)", (T0 - HORA, T0 + 7 * DIA, T0))
    a.execute("UPDATE turnos SET estado = 'preflight' WHERE id = ?", (id_t,))


def test_autorizacion_revocada_no_vale(a):
    id_t = turno(a, "pixela", T0, T0 + 90 * MIN)
    a.execute("INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, otorgada_en, "
              "revocada_en) VALUES ('pixela', 'autonomia', ?, ?, 'manager', 'muse', ?, ?)",
              (T0 - HORA, T0 + 7 * DIA, T0, T0 + 1))
    rechaza(a, "UPDATE turnos SET estado = 'preflight' WHERE id = ?", (id_t,))


def test_autorizacion_de_otro_personaje_no_vale(a):
    id_t = turno(a, "pixela", T0, T0 + 90 * MIN)
    a.execute("INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, otorgada_en) "
              "VALUES ('nube', 'autonomia', ?, ?, 'manager', 'muse', ?)", (T0 - HORA, T0 + 7 * DIA, T0))
    rechaza(a, "UPDATE turnos SET estado = 'preflight' WHERE id = ?", (id_t,))


def test_autorizacion_maxima_30_dias(a):
    rechaza(a, "INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, otorgada_en) "
               "VALUES ('pixela', 'autonomia', ?, ?, 'manager', 'muse', ?)", (T0, T0 + 31 * DIA, T0))


def test_un_solo_turno_activo(a):
    a.execute("INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, otorgada_en) "
              "VALUES ('pixela', 'autonomia', ?, ?, 'manager', 'panel', ?)", (T0 - DIA, T0 + 20 * DIA, T0))
    a.execute("INSERT INTO autorizaciones (personaje_slug, tipo, desde, hasta, otorgada_por, via, otorgada_en) "
              "VALUES ('nube', 'autonomia', ?, ?, 'manager', 'panel', ?)", (T0 - DIA, T0 + 20 * DIA, T0))
    t1 = turno(a, "pixela", T0, T0 + HORA)
    t2 = turno(a, "nube", T0 + 3 * HORA, T0 + 4 * HORA)
    a.execute("UPDATE turnos SET estado = 'preflight' WHERE id = ?", (t1,))
    with pytest.raises(sqlite3.IntegrityError):
        a.execute("UPDATE turnos SET estado = 'preflight' WHERE id = ?", (t2,))


def test_turno_modo_inicio_invalido_rechazado(a):
    """El CHECK nuevo de la migración anfitrión 0004 (#27): solo los dos modos."""
    rechaza(a, "INSERT INTO turnos (personaje_slug, inicio, fin, creado_en, modo_inicio) "
               "VALUES ('pixela', ?, ?, ?, 'cuando_sea')", (T0, T0 + HORA, T0))
    a.execute("INSERT INTO turnos (personaje_slug, inicio, fin, creado_en, modo_inicio) "
              "VALUES ('pixela', ?, ?, ?, 'al_aire_en_espera')", (T0, T0 + HORA, T0))
    a.execute("INSERT INTO turnos (personaje_slug, inicio, fin, creado_en, modo_inicio) "
              "VALUES ('nube', ?, ?, ?, 'abrir_tarde')", (T0 + 3 * HORA, T0 + 4 * HORA, T0))
    a.execute("INSERT INTO turnos (personaje_slug, inicio, fin, creado_en, modo_inicio) "
              "VALUES ('nube', ?, ?, ?, NULL)", (T0 + 6 * HORA, T0 + 7 * HORA, T0))


def test_sesion_modo_inicio_invalido_rechazado(p):
    """El CHECK nuevo de la migración personaje 0010 (#27): solo los dos modos."""
    rechaza(p, "INSERT INTO sesiones (estado, inicio_programado, fin_programado, creada_en, modo_inicio) "
               "VALUES ('terminada', ?, ?, ?, 'cuando_sea')", (T0, T0 + HORA, T0))
    p.execute("INSERT INTO sesiones (estado, inicio_programado, fin_programado, creada_en, modo_inicio) "
              "VALUES ('terminada', ?, ?, ?, 'abrir_tarde')", (T0, T0 + HORA, T0))


def test_slug_de_personaje_valido(a):
    rechaza(a, "INSERT INTO personajes (slug, ruta_datos, zona_horaria, creado_en) "
               "VALUES ('Pixela Dos', 'x/', 'America/Mexico_City', ?)", (T0,))
