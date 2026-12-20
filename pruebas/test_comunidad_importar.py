"""El importador del archivo de comunidad del sistema actual (#97, reemplaza #88).

El archivo de prueba se genera aquí mismo, con gente inventada: ningún dato
real entra a una prueba. Lo que se exige:

- Validación completa ANTES de escribir: cada forma hostil da un error que
  solo dice tipo y posición (sin nombres ni contenido) y no escribe nada.
- Atómico: un error a media importación deja la base exactamente igual.
- Privacidad por lista blanca: fuentes privadas o desconocidas no entran.
- Identidad por red: el mismo username en dos redes son dos personas.
- Idempotente: reimportar no duplica; sin id se salta y se cuenta;
  `no_recordar` agregado después limpia lo ya guardado.
- El canario de privacidad lee la base DESPUÉS de vaciar el WAL.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from vtshow.cli import main
from vtshow.nucleo import importar_fans
from vtshow.nucleo.importar_fans import ErrorImportar


def fans_falso() -> dict:
    return {
        "account": "cuenta_falsa",
        "generated_at": "2026-01-01T00:00:00Z",
        "people": [
            {"key": "fan_uno", "username": "fan_uno", "name": "Fan Uno",
             "first_seen": "2026-01-01", "last_seen": "2026-01-02",
             "notas": "NOTA-PRIVADA-CANARIO", "nombre_real_privado": "NOMBRE-REAL-CANARIO",
             "platform_ids": {"instagram": "111", "youtube": "yt-1"},
             "platforms": ["instagram", "youtube"], "role": "fan",
             "tags": [], "temas": ["videojuegos"]},
            {"key": "fan_serio", "username": "fan_serio", "name": "Fan Serio",
             "first_seen": "2026-01-01", "last_seen": "2026-01-02", "notas": "",
             "platform_ids": {"instagram": "222"}, "platforms": ["instagram"],
             "role": "fan", "tags": ["tono_serio"], "temas": []},
            {"key": "fan_privado", "username": "fan_privado", "name": "Fan Privado",
             "first_seen": "2026-01-01", "last_seen": "2026-01-02", "notas": "",
             "platform_ids": {"threads": "333"}, "platforms": ["threads"],
             "role": "fan", "tags": ["no_recordar"], "temas": []},
            {"key": "del_equipo", "username": "del_equipo", "name": "Del Equipo",
             "first_seen": "2026-01-01", "last_seen": "2026-01-02", "notas": "",
             "platform_ids": {"twitch": "444"}, "platforms": ["twitch"],
             "role": "equipo", "tags": [], "temas": []},
            {"key": "sin_plataforma", "username": "sin_plataforma", "name": "Sin Plataforma",
             "first_seen": "2026-01-01", "last_seen": "2026-01-02", "notas": "",
             "platforms": [], "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "i1", "author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T10:00:00Z",
             "platform": "instagram", "source": "comentario", "text": "me encantan los videojuegos",
             "post_url": "https://ejemplo.invalid/p/1", "sentiment": "positive",
             "replies": [], "temas": ["videojuegos"]},
            {"id": "i2", "author_username": "fan_serio", "author_name": "Fan Serio",
             "author_id": "222", "created_at": "2026-01-01T11:00:00Z",
             "platform": "instagram", "source": "comentario", "text": "un tema delicado",
             "sentiment": "sentimiento_raro", "replies": [], "temas": []},
            {"id": "i3", "author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T12:00:00Z",
             "platform": "instagram", "source": "dm", "text": "TEXTO-DM-CANARIO",
             "replies": [], "temas": []},
            {"id": "i4", "author_username": "fan_privado", "author_name": "Fan Privado",
             "author_id": "333", "created_at": "2026-01-01T13:00:00Z",
             "platform": "threads", "source": "comentario", "text": "TEXTO-NO-RECORDAR-CANARIO",
             "post_url": "https://ejemplo.invalid/p/4", "replies": [], "temas": []},
            {"id": "i5", "author_username": "del_equipo", "author_name": "Del Equipo",
             "author_id": "444", "created_at": "2026-01-01T14:00:00Z",
             "platform": "twitch", "source": "chat", "text": "todo listo por aqui",
             "replies": [], "temas": []},
            {"author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T15:00:00Z",
             "platform": "instagram", "source": "comentario", "text": "sin id, no entra",
             "replies": [], "temas": []},
            {"id": "i7", "author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T16:00:00Z",
             "platform": "instagram", "source": "whisper", "text": "TEXTO-WHISPER-CANARIO",
             "replies": [], "temas": []},
            {"id": "i8", "author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T17:00:00Z",
             "platform": "instagram", "source": "fuente_rara_desconocida", "text": "TEXTO-DESCONOCIDO-CANARIO",
             "replies": [], "temas": []},
            {"id": "i9", "author_username": "sin_plataforma", "author_name": "Sin Plataforma",
             "author_id": "999", "created_at": "2026-01-01T18:00:00Z",
             "platform": "youtube", "source": "comentario", "text": "hola desde un video",
             "replies": [], "temas": []},
        ],
        "identidades_entre_redes": {
            "vinculos_confirmados": [{"a": "fan_uno", "b": "fan_serio"}],
            "vinculos_probables": [],
            "no_confundir": [],
        },
    }


def conteos(p) -> dict:
    return {t: p.db.valor(f"SELECT COUNT(*) FROM {t}") for t in
            ("personas", "identidades", "interacciones", "temas_fan", "reglas_fan", "vinculos_identidad")}


# ── revisar / importar / reimportar ───────────────────────────────

def test_revisar_cuenta_y_no_escribe(p):
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json", guardar=False)
    assert r["personas"] == 5 and r["interacciones_publicas"] == 5
    assert r["no_publicas_descartadas"] == 3 and r["sin_id_descartadas"] == 1
    assert all(v == 0 for v in conteos(p).values())


def test_importar_crea_la_comunidad(p):
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json")
    assert r["guardadas"] == 5 and r["ya_estaban"] == 0
    # fan_uno y fan_serio se fusionan por el vínculo confirmado: 5 personas -> 4 canónicas.
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 4
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 5
    uno = p.comunidad.buscar("fan_uno")
    persona = p.comunidad.persona(uno[0]["id"])
    assert {i["red"] for i in persona["identidades"]} >= {"instagram", "youtube"}
    assert "videojuegos" in persona["temas"]
    assert p.comunidad.tiene_regla(uno[0]["id"], "tono_serio_y_escalar")  # venía de fan_serio, fusionado
    equipo = p.comunidad.buscar("del_equipo")[0]
    assert p.comunidad.persona(equipo["id"])["rol"] == "equipo"
    assert p.comunidad.tiene_regla(equipo["id"], "no_es_fan")
    # sentiment se mapea a los valores del CHECK; el desconocido se descarta a None.
    assert p.db.valor("SELECT clasificacion FROM interacciones WHERE mensaje_id = 'i1'") == "positivo"
    assert p.db.valor("SELECT clasificacion FROM interacciones WHERE mensaje_id = 'i2'") is None


def test_reimportar_no_duplica(p):
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    antes = conteos(p)
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json")
    assert r["guardadas"] == 0 and r["ya_estaban"] == 5
    assert r["sin_id_descartadas"] == 1
    assert conteos(p) == antes
    # La persona sin platform_ids tiene UNA identidad estable (red «otra», id = su llave).
    assert p.db.valor("SELECT COUNT(*) FROM identidades WHERE red = 'otra' AND id_plataforma = 'sin_plataforma'") == 1


def test_mapeo_de_roles_es_opcion_no_codigo_fijo(p):
    datos = fans_falso()
    datos["people"][3]["role"] = "staff_interno"
    importar_fans.importar(p, datos, fuente="fans.json", mapeo_roles={"staff_interno": "equipo"})
    equipo = p.comunidad.buscar("del_equipo")[0]
    assert p.comunidad.persona(equipo["id"])["rol"] == "equipo"


# ── privacidad por lista blanca ───────────────────────────────────

@pytest.mark.parametrize("fuente", ["dm", "whisper", "direct_message", "dm-instagram",
                                    "mensaje privado", "mensaje_directo", "inbox", "carta_papel", ""])
def test_fuentes_no_publicas_no_entran(p, fuente):
    datos = fans_falso()
    datos["interactions"] = [
        {"id": "x1", "author_username": "fan_uno", "author_id": "111",
         "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
         "source": fuente, "text": "TEXTO-SECRETO-CANARIO", "temas": []}]
    r = importar_fans.importar(p, datos, fuente="fans.json")
    assert r["no_publicas_descartadas"] == 1 and r["guardadas"] == 0
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 0


def test_no_recordar_entra_sin_texto(p):
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    fila = p.db.uno("SELECT texto, url, restringida FROM interacciones WHERE mensaje_id = 'i4'")
    assert fila["texto"] is None and fila["url"] is None and fila["restringida"] == 1


def test_no_recordar_agregado_entre_importaciones_limpia_lo_guardado(p):
    datos = fans_falso()
    datos["people"][0]["tags"] = []
    datos["identidades_entre_redes"]["vinculos_confirmados"] = []
    importar_fans.importar(p, datos, fuente="fans.json")
    fila = p.db.uno("SELECT texto, url FROM interacciones WHERE mensaje_id = 'i1'")
    assert fila["texto"] is not None and fila["url"] is not None
    datos["people"][0]["tags"] = ["no_recordar"]       # la regla llega DESPUÉS
    r = importar_fans.importar(p, datos, fuente="fans.json")
    assert r["textos_borrados_no_recordar"] >= 1
    fila = p.db.uno("SELECT texto, url, restringida FROM interacciones WHERE mensaje_id = 'i1'")
    assert fila["texto"] is None and fila["url"] is None and fila["restringida"] == 1


def test_canario_de_privacidad_tras_checkpoint(p):
    """Lee el archivo de la base DESPUÉS de vaciar el WAL: si un DM se colara,
    su texto estaría en el archivo y esta prueba fallaría."""
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    p.db.conexion.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    crudo = Path(p.db.ruta).read_bytes()
    for canario in (b"NOMBRE-REAL-CANARIO", b"NOTA-PRIVADA-CANARIO", b"TEXTO-DM-CANARIO",
                    b"TEXTO-WHISPER-CANARIO", b"TEXTO-DESCONOCIDO-CANARIO",
                    b"TEXTO-NO-RECORDAR-CANARIO"):
        assert canario not in crudo
    assert p.db.valor("SELECT COUNT(*) FROM interacciones WHERE tipo IN ('dm','whisper')") == 0


def test_el_resumen_no_lleva_nombres(p):
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json")
    salida = json.dumps(r, ensure_ascii=False)
    for nombre in ("fan_uno", "fan_serio", "Fan Uno", "del_equipo", "sin_plataforma"):
        assert nombre not in salida


# ── identidad por red ─────────────────────────────────────────────

def test_mismo_username_en_dos_redes_son_dos_personas(p):
    datos = {
        "people": [
            {"key": "uno_ig", "username": "mismo_nombre", "name": "Uno IG",
             "platform_ids": {"instagram": "a1"}, "role": "fan", "tags": [], "temas": []},
            {"key": "uno_yt", "username": "mismo_nombre", "name": "Uno YT",
             "platform_ids": {"youtube": "b2"}, "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "m1", "author_username": "mismo_nombre", "author_id": "a1",
             "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "desde instagram", "temas": []},
            {"id": "m2", "author_username": "mismo_nombre", "author_id": "b2",
             "created_at": "2026-01-01T11:00:00Z", "platform": "youtube",
             "source": "comentario", "text": "desde youtube", "temas": []},
        ],
        "identidades_entre_redes": {},
    }
    importar_fans.importar(p, datos, fuente="fans.json")
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 2
    assert p.db.valor("SELECT COUNT(*) FROM identidades") == 2
    duenos = {f["red"]: f["persona_id"] for f in p.db.todos("SELECT red, persona_id FROM identidades")}
    assert duenos["instagram"] != duenos["youtube"]


def test_vinculo_sin_plataforma_reutiliza_identidad_existente(p):
    datos = fans_falso()
    datos["identidades_entre_redes"]["vinculos_confirmados"] = [{"a": "fan_privado", "b": "del_equipo"}]
    importar_fans.importar(p, datos, fuente="fans.json")
    # Solo las identidades del archivo: el vínculo no inventó ninguna nueva.
    assert p.db.valor("SELECT COUNT(*) FROM identidades") == 7
    assert p.db.valor("SELECT COUNT(*) FROM vinculos_identidad") == 1


# ── atomicidad ────────────────────────────────────────────────────

def test_error_a_media_importacion_deja_la_base_igual(p, monkeypatch):
    antes = conteos(p)
    original = p.comunidad.registrar_interaccion
    llamadas = {"n": 0}

    def falla_a_la_segunda(**kw):
        llamadas["n"] += 1
        if llamadas["n"] == 2:
            raise RuntimeError("fallo simulado a media importación")
        return original(**kw)

    monkeypatch.setattr(p.comunidad, "registrar_interaccion", falla_a_la_segunda)
    with pytest.raises(RuntimeError):
        importar_fans.importar(p, fans_falso(), fuente="fans.json")
    assert conteos(p) == antes


# ── entrada hostil: validación antes de escribir ──────────────────

CASOS_HOSTILES = [
    ("raiz_no_objeto", lambda d: None),
    ("people_no_lista", lambda d: d.update(people={"x": 1})),
    ("persona_no_objeto", lambda d: d.update(people=["CANARIO-NO-TEXTO"])),
    ("platform_ids_no_objeto", lambda d: d["people"][0].update(platform_ids=["111"])),
    ("name_no_texto", lambda d: d["people"][0].update(name={"valor": "CANARIO-NOMBRE"})),
    ("tema_vacio", lambda d: d["people"][0].update(temas=[""])),
    ("tema_no_texto", lambda d: d["people"][0].update(temas=[123])),
    ("post_url_no_texto", lambda d: d["interactions"][0].update(post_url={"u": "CANARIO-URL"})),
    ("text_no_texto", lambda d: d["interactions"][0].update(text=["CANARIO-TEXTO"])),
    ("fecha_invalida", lambda d: d["interactions"][0].update(created_at="no-es-una-fecha")),
    ("interaccion_no_objeto", lambda d: d.update(interactions=[42])),
    ("sin_identificador", lambda d: d["people"][0].update(key=None, username=None)),
    ("vinculos_no_objeto", lambda d: d.update(identidades_entre_redes=["x"])),
]


@pytest.mark.parametrize("nombre,mutacion", CASOS_HOSTILES, ids=[c[0] for c in CASOS_HOSTILES])
def test_entrada_hostil_error_seguro_y_sin_escrituras(p, nombre, mutacion):
    datos = fans_falso()
    mutacion(datos)
    if nombre == "raiz_no_objeto":
        datos = ["CANARIO-RAIZ"]
    with pytest.raises(ErrorImportar) as e:
        importar_fans.importar(p, datos, fuente="fans.json")
    mensaje = str(e.value)
    assert "CANARIO" not in mensaje and "Traceback" not in mensaje
    assert all(v == 0 for v in conteos(p).values())


# ── CLI ───────────────────────────────────────────────────────────

def _archivo(tmp_path, datos, nombre="fans.json", bom=False) -> Path:
    ruta = tmp_path / nombre
    texto = json.dumps(datos, ensure_ascii=False)
    ruta.write_bytes((b"\xef\xbb\xbf" if bom else b"") + texto.encode("utf-8"))
    return ruta


def _alta(datos_dir, personajes_dir):
    assert main(["--datos", str(datos_dir), "--personajes", str(personajes_dir),
                 "personaje", "alta", "pixela"]) == 0


def test_cli_revisar_con_bom_no_escribe(datos, personajes_dir, tmp_path, capsys):
    _alta(datos, personajes_dir)
    ruta = _archivo(tmp_path, fans_falso(), bom=True)
    assert main(["--datos", str(datos), "--personajes", str(personajes_dir),
                 "comunidad", "importar", str(ruta), "--personaje", "pixela", "--revisar"]) == 0
    salida = capsys.readouterr().out
    assert "personas" in salida and "fan_uno" not in salida
    import sqlite3
    db = datos / "personajes" / "pixela" / "nucleo.db"
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM personas").fetchone()[0] == 0


def test_cli_importa_y_error_sin_contenido(datos, personajes_dir, tmp_path, capsys):
    _alta(datos, personajes_dir)
    ruta = _archivo(tmp_path, fans_falso())
    assert main(["--datos", str(datos), "--personajes", str(personajes_dir),
                 "comunidad", "importar", str(ruta), "--personaje", "pixela"]) == 0
    salida = capsys.readouterr().out
    assert "guardadas" in salida and "Fan Uno" not in salida and "TEXTO-DM-CANARIO" not in salida

    malo = fans_falso()
    malo["people"][0]["name"] = {"valor": "CANARIO-CLI"}
    ruta_mala = _archivo(tmp_path, malo, nombre="malo.json")
    assert main(["--datos", str(datos), "--personajes", str(personajes_dir),
                 "comunidad", "importar", str(ruta_mala), "--personaje", "pixela"]) == 2
    salida = capsys.readouterr().out
    assert "CANARIO-CLI" not in salida and "Traceback" not in salida


# ── review 2 (PR #101): llaves, fusiones entre redes, CLI, privacidad ──

def test_llave_duplicada_se_rechaza_sin_escribir(p):
    datos = fans_falso()
    datos["people"].append(dict(datos["people"][0]))   # misma key "fan_uno"
    with pytest.raises(ErrorImportar):
        importar_fans.importar(p, datos, fuente="fans.json")
    assert all(v == 0 for v in conteos(p).values())


def test_sin_key_el_mismo_username_en_dos_redes_son_dos_personas(p):
    datos = {
        "people": [
            {"username": "mismo", "name": "IG", "platform_ids": {"instagram": "a1"},
             "role": "fan", "tags": [], "temas": []},
            {"username": "mismo", "name": "YT", "platform_ids": {"youtube": "b2"},
             "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [], "identidades_entre_redes": {},
    }
    importar_fans.importar(p, datos, fuente="fans.json")
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 2


def test_respaldo_sin_platform_ids_no_absorbe_autor_de_otra_red(p):
    datos = {
        "people": [
            {"key": "solo_ig", "username": "compartido", "name": "Solo IG",
             "platforms": ["instagram"], "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "y1", "author_username": "compartido", "author_id": "yt-9",
             "created_at": "2026-01-01T10:00:00Z", "platform": "youtube",
             "source": "comentario", "text": "desde youtube", "temas": []},
        ],
        "identidades_entre_redes": {},
    }
    importar_fans.importar(p, datos, fuente="fans.json")
    dueno = p.db.valor(
        "SELECT i.persona_id FROM interacciones x JOIN identidades i ON i.id = x.identidad_id "
        "WHERE x.mensaje_id = 'y1'")
    solo_ig = p.comunidad.buscar("solo_ig")[0]["id"]
    assert dueno != solo_ig
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 2


def test_vinculo_con_plataforma_no_cae_a_username_de_otra_red(p):
    datos = fans_falso()
    datos["identidades_entre_redes"]["vinculos_confirmados"] = [
        {"a": {"platform": "youtube", "username": "fan_serio"},
         "b": {"platform": "twitch", "username": "del_equipo"}}]
    r = importar_fans.importar(p, datos, fuente="fans.json")
    # fan_serio no tiene identidad de YouTube por username: la referencia no se
    # resuelve en otra red y el vínculo se salta, sin fusionar a nadie por él.
    assert r["vinculos_saltados"] == 1
    assert p.db.valor("SELECT COUNT(*) FROM vinculos_identidad") == 0


def test_plataformas_desconocidas_con_el_mismo_id_no_colisionan(p):
    datos = {
        "people": [
            {"key": "en_bluesky", "username": "azul", "name": "Azul",
             "platform_ids": {"bluesky": "123"}, "role": "fan", "tags": [], "temas": []},
            {"key": "en_mastodon", "username": "mast", "name": "Mast",
             "platform_ids": {"mastodon": "123"}, "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "m1", "author_username": "azul", "author_id": "123",
             "created_at": "2026-01-01T10:00:00Z", "platform": "bluesky",
             "source": "comentario", "text": "en bluesky", "temas": []},
            {"id": "m1", "author_username": "mast", "author_id": "123",
             "created_at": "2026-01-01T11:00:00Z", "platform": "mastodon",
             "source": "comentario", "text": "en mastodon", "temas": []},
        ],
        "identidades_entre_redes": {},
    }
    r = importar_fans.importar(p, datos, fuente="fans.json")
    assert r["guardadas"] == 2
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 2
    assert p.db.valor("SELECT COUNT(*) FROM identidades WHERE id_plataforma = 'bluesky:123'") == 1
    assert p.db.valor("SELECT COUNT(*) FROM identidades WHERE id_plataforma = 'mastodon:123'") == 1
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 2


def test_cumpleanos_inexistente_se_rechaza_al_validar(p):
    datos = fans_falso()
    datos["people"][0]["cumpleanos"] = {"dia": 31, "mes": 2}
    with pytest.raises(ErrorImportar):
        importar_fans.importar(p, datos, fuente="fans.json")
    assert all(v == 0 for v in conteos(p).values())
    datos["people"][0]["cumpleanos"] = {"dia": 29, "mes": 2}   # sin año: sí vale
    importar_fans.importar(p, datos, fuente="fans.json")


def test_no_recordar_aplica_en_la_primera_importacion_tras_un_vinculo(p):
    datos = {
        "people": [
            {"key": "privada", "username": "privada", "name": "Privada",
             "platform_ids": {"instagram": "p1"}, "role": "fan",
             "tags": ["no_recordar"], "temas": []},
            {"key": "publica", "username": "publica", "name": "Publica",
             "platform_ids": {"instagram": "p2"}, "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "n1", "author_username": "publica", "author_id": "p2",
             "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "TEXTO-QUE-NO-DEBE-QUEDAR", "temas": []},
        ],
        "identidades_entre_redes": {
            "vinculos_confirmados": [{"a": "privada", "b": "publica"}],
            "vinculos_probables": [], "no_confundir": []},
    }
    importar_fans.importar(p, datos, fuente="fans.json")   # UNA sola importación
    fila = p.db.uno("SELECT texto, url, restringida FROM interacciones WHERE mensaje_id = 'n1'")
    assert fila["texto"] is None and fila["restringida"] == 1


def test_cambio_de_rol_se_revierte_al_reimportar(p):
    datos = fans_falso()
    importar_fans.importar(p, datos, fuente="fans.json")
    equipo = p.comunidad.buscar("del_equipo")[0]
    assert p.comunidad.persona(equipo["id"])["rol"] == "equipo"
    datos["people"][3]["role"] = "fan"
    importar_fans.importar(p, datos, fuente="fans.json")
    assert p.comunidad.persona(equipo["id"])["rol"] == "fan"


def test_autor_sin_author_id_no_recibe_id_inventado(p):
    datos = {
        "people": [
            {"key": "conocida", "username": "conocida", "name": "Conocida",
             "platform_ids": {"instagram": "c1"}, "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "s1", "author_username": "conocida",
             "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "sin author_id, con identidad real", "temas": []},
            {"id": "s2", "author_username": "fantasma",
             "created_at": "2026-01-01T11:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "nadie sabe quien es", "temas": []},
        ],
        "identidades_entre_redes": {},
    }
    r = importar_fans.importar(p, datos, fuente="fans.json")
    assert r["guardadas"] == 1 and r["sin_autor_descartadas"] == 1
    assert p.db.valor("SELECT COUNT(*) FROM identidades WHERE id_plataforma IN ('conocida', 'fantasma')") == 0


# ── CLI: cualquier error sin traceback, mapeo de roles ────────────

def _correr_cli(datos_dir, personajes_dir, ruta, *extra):
    return main(["--datos", str(datos_dir), "--personajes", str(personajes_dir),
                 "comunidad", "importar", str(ruta), "--personaje", "pixela", *extra])


@pytest.mark.parametrize("contenido", [
    '{"people": [], "interactions": [{"id": "x", "created_at": NaN, "source": "comentario", "platform": "instagram", "author_id": "1"}]}',
    '{"people": [], "interactions": [{"id": "x", "created_at": 1e308, "source": "comentario", "platform": "instagram", "author_id": "1"}]}',
    '{"people": [], "interactions": [{"id": "x", "created_at": Infinity, "source": "comentario", "platform": "instagram", "author_id": "1"}]}',
])
def test_cli_fechas_hostiles_sin_traceback(datos, personajes_dir, tmp_path, capsys, contenido):
    _alta(datos, personajes_dir)
    ruta = tmp_path / "hostil.json"
    ruta.write_text(contenido, encoding="utf-8")
    assert _correr_cli(datos, personajes_dir, ruta) == 2
    salida = capsys.readouterr().out
    assert "Traceback" not in salida


def test_cli_json_muy_anidado_sin_traceback(datos, personajes_dir, tmp_path, capsys):
    _alta(datos, personajes_dir)
    ruta = tmp_path / "anidado.json"
    ruta.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    assert _correr_cli(datos, personajes_dir, ruta) == 2
    assert "Traceback" not in capsys.readouterr().out


def test_cli_mapeo_roles(datos, personajes_dir, tmp_path, capsys):
    _alta(datos, personajes_dir)
    datos_fans = fans_falso()
    datos_fans["people"][3]["role"] = "staff_interno"
    ruta = _archivo(tmp_path, datos_fans)
    assert _correr_cli(datos, personajes_dir, ruta,
                       "--mapeo-roles", '{"staff_interno": "equipo"}') == 0
    capsys.readouterr()
    import sqlite3
    con = sqlite3.connect(datos / "personajes" / "pixela" / "nucleo.db")
    assert con.execute("SELECT rol FROM personas WHERE nombre_publico = 'Del Equipo'").fetchone()[0] == "equipo"


# ── review 3 (PR #101): rol tras vínculos, bajas de identidad ─────

def _datos_vinculadas(orden=("equipo", "fan")):
    roles = {"equipo": "equipo", "fan": "fan"}
    gente = []
    for nombre in orden:
        gente.append({"key": f"p_{nombre}", "username": f"u_{nombre}", "name": nombre.title(),
                      "platform_ids": {"instagram": f"id_{nombre}"},
                      "role": roles[nombre], "tags": [], "temas": []})
    return {"people": gente, "interactions": [],
            "identidades_entre_redes": {
                "vinculos_confirmados": [{"a": "p_equipo", "b": "p_fan"}],
                "vinculos_probables": [], "no_confundir": []}}


def test_rol_de_vinculadas_es_idempotente_y_no_fan_gana(p):
    datos = _datos_vinculadas()
    importar_fans.importar(p, datos, fuente="fans.json")
    canonica = p.comunidad.buscar("u_equipo")[0]
    assert p.comunidad.persona(canonica["id"])["rol"] == "equipo"
    importar_fans.importar(p, datos, fuente="fans.json")   # 2ª vez: mismo rol
    assert p.comunidad.persona(canonica["id"])["rol"] == "equipo"


def test_rol_de_vinculadas_no_depende_del_orden_del_archivo(p):
    datos = _datos_vinculadas(orden=("fan", "equipo"))   # fan primero, equipo después
    importar_fans.importar(p, datos, fuente="fans.json")
    importar_fans.importar(p, datos, fuente="fans.json")
    canonica = p.comunidad.buscar("u_fan")[0]
    assert p.comunidad.persona(canonica["id"])["rol"] == "equipo"


def test_sin_role_en_el_archivo_no_pisa_el_rol_del_nucleo(p):
    datos = {"people": [{"key": "alguien", "username": "alguien", "name": "Alguien",
                         "platform_ids": {"instagram": "a1"}, "tags": [], "temas": []}],
             "interactions": [], "identidades_entre_redes": {}}
    importar_fans.importar(p, datos, fuente="fans.json")
    alguien = p.comunidad.buscar("alguien")[0]
    p.comunidad.poner_rol(alguien["id"], "equipo")   # el manager lo sube a mano
    importar_fans.importar(p, datos, fuente="fans.json")
    assert p.comunidad.persona(alguien["id"])["rol"] == "equipo"


def test_comentario_sin_author_id_no_usa_identidad_de_otra_red(p):
    datos = {
        "people": [{"key": "solo_ig", "username": "solo_ig", "name": "Solo IG",
                    "platform_ids": {"instagram": "ig1"}, "platforms": ["instagram", "youtube"],
                    "role": "fan", "tags": [], "temas": []}],
        "interactions": [
            {"id": "y9", "author_username": "solo_ig",
             "created_at": "2026-01-01T10:00:00Z", "platform": "youtube",
             "source": "comentario", "text": "comentario de youtube", "temas": []}],
        "identidades_entre_redes": {}}
    r = importar_fans.importar(p, datos, fuente="fans.json")
    # La única identidad existente es de Instagram: no sirve para YouTube.
    assert r["guardadas"] == 0 and r["sin_autor_descartadas"] == 1
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 0


def test_vinculo_sin_plataforma_con_username_ambiguo_se_salta(p):
    datos = {
        "people": [
            {"key": "dup_ig", "username": "repetido", "name": "Dup IG",
             "platform_ids": {"instagram": "d1"}, "role": "fan", "tags": [], "temas": []},
            {"key": "dup_yt", "username": "repetido", "name": "Dup YT",
             "platform_ids": {"youtube": "d2"}, "role": "fan", "tags": [], "temas": []},
            {"key": "tercera", "username": "tercera", "name": "Tercera",
             "platform_ids": {"twitch": "d3"}, "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [],
        "identidades_entre_redes": {
            "vinculos_confirmados": [{"a": "repetido", "b": "tercera"}],
            "vinculos_probables": [], "no_confundir": []}}
    r = importar_fans.importar(p, datos, fuente="fans.json")
    assert r["vinculos_saltados"] == 1
    assert p.db.valor("SELECT COUNT(*) FROM vinculos_identidad") == 0
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 3
