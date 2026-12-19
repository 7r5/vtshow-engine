"""El importador del `fans.json` del sistema actual (#39).

El archivo de prueba se genera aquí mismo, con gente inventada: ningún dato
real entra a una prueba. Lo que se exige:

- `--revisar` (guardar=False) cuenta y no escribe nada.
- Importar crea personas, identidades, interacciones públicas, temas y
  reglas pasando por Comunidad; reimportar no duplica.
- Los DMs no se importan y lo privado (`nombre_real_privado`, notas) no
  aparece en ninguna parte de la base.
- El resumen trae solo conteos: ningún nombre del archivo.
"""
from __future__ import annotations

import json
from pathlib import Path

from vtshow.nucleo import importar_fans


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
             "role": "equipo_lunika", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": "i1", "author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T10:00:00Z",
             "platform": "instagram", "source": "comentario", "text": "me encantan los videojuegos",
             "replies": [], "rika_reply_status": "enviada", "temas": ["videojuegos"]},
            {"id": "i2", "author_username": "fan_serio", "author_name": "Fan Serio",
             "author_id": "222", "created_at": "2026-01-01T11:00:00Z",
             "platform": "instagram", "source": "comentario", "text": "un tema delicado",
             "replies": [], "rika_reply_status": "enviada", "temas": []},
            {"id": "i3", "author_username": "fan_uno", "author_name": "Fan Uno",
             "author_id": "111", "created_at": "2026-01-01T12:00:00Z",
             "platform": "instagram", "source": "dm", "text": "TEXTO-DM-CANARIO",
             "replies": [], "rika_reply_status": "enviada", "temas": []},
            {"id": "i4", "author_username": "fan_privado", "author_name": "Fan Privado",
             "author_id": "333", "created_at": "2026-01-01T13:00:00Z",
             "platform": "threads", "source": "comentario", "text": "TEXTO-NO-RECORDAR-CANARIO",
             "replies": [], "rika_reply_status": "enviada", "temas": []},
            {"id": "i5", "author_username": "del_equipo", "author_name": "Del Equipo",
             "author_id": "444", "created_at": "2026-01-01T14:00:00Z",
             "platform": "twitch", "source": "chat", "text": "todo listo por aqui",
             "replies": [], "rika_reply_status": "no_aplica_manager_o_equipo", "temas": []},
        ],
        "identidades_entre_redes": {
            "vinculos_confirmados": [{"a": "fan_uno", "b": "fan_serio"}],
            "vinculos_probables": [],
            "no_confundir": [],
        },
    }


def test_revisar_cuenta_y_no_escribe(p):
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json", guardar=False)
    assert r["personas"] == 4 and r["interacciones"] == 4 and r["dms_descartadas"] == 1
    assert p.db.valor("SELECT COUNT(*) FROM personas") == 0
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 0


def test_importar_crea_la_comunidad(p):
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json")
    assert r["guardadas"] == 4
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE fusionada_en IS NULL") == 3  # fan_uno y fan_serio se fusionan
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 4
    uno = p.comunidad.buscar("fan_uno")
    assert uno and uno[0]["nombre_publico"]
    pid = uno[0]["id"]
    persona = p.comunidad.persona(pid)
    assert {i["red"] for i in persona["identidades"]} >= {"instagram", "youtube"}
    assert "videojuegos" in persona["temas"]
    assert p.comunidad.tiene_regla(pid, "tono_serio_y_escalar")  # venía de fan_serio, fusionado
    equipo = p.comunidad.buscar("del_equipo")[0]
    assert p.comunidad.persona(equipo["id"])["rol"] == "equipo"
    assert p.comunidad.tiene_regla(equipo["id"], "no_es_fan")


def test_reimportar_no_duplica(p):
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json")
    assert r["guardadas"] == 0 and r["ya_estaban"] == 4
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 4
    assert p.db.valor("SELECT COUNT(*) FROM reglas_fan") == 3  # tono_serio, no_recordar, no_es_fan


def test_los_dms_no_se_importan(p):
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    assert p.db.valor("SELECT COUNT(*) FROM interacciones WHERE tipo = 'dm'") == 0
    assert p.db.valor("SELECT COUNT(*) FROM interacciones WHERE texto LIKE '%TEXTO-DM-CANARIO%'") == 0


def test_no_recordar_entra_sin_texto(p):
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    fila = p.db.uno("SELECT texto, restringida FROM interacciones WHERE mensaje_id = 'i4'")
    assert fila["texto"] is None and fila["restringida"] == 1


def test_lo_privado_no_aparece_en_la_base(p, datos):
    importar_fans.importar(p, fans_falso(), fuente="fans.json")
    crudo = Path(p.db.ruta).read_bytes()
    for canario in (b"NOMBRE-REAL-CANARIO", b"NOTA-PRIVADA-CANARIO", b"TEXTO-DM-CANARIO",
                    b"TEXTO-NO-RECORDAR-CANARIO"):
        assert canario not in crudo


def test_el_resumen_no_lleva_nombres(p):
    r = importar_fans.importar(p, fans_falso(), fuente="fans.json")
    salida = json.dumps(r, ensure_ascii=False)
    for nombre in ("fan_uno", "fan_serio", "Fan Uno", "del_equipo"):
        assert nombre not in salida
