"""Los eventos de comunidad y dinero de Twitch (#33) contra el Twitch de mentira del #32.

Cada carga copia la forma de la documentación oficial de EventSub (verificada
el 2026-12-20; la tabla de tipos, versiones y scopes vive en
`docs/decisiones.md`), con nombres inventados. Nada sale a la red.
"""
import json

from vtshow.ingesta.cliente import ClienteLocal
from vtshow.ingesta.twitch import AdaptadorTwitch, RegistroEnviados, evento_desde_notificacion

import test_ingesta_twitch as t
from conftest import en_vivo


def notif(tipo: str, evento: dict, meta_id: str = "meta-1") -> dict:
    return {"subscription": {"type": tipo}, "event": evento}


def convertir(tipo, evento, meta_id="meta-1"):
    return evento_desde_notificacion(notif(tipo, evento), meta_id)


# ── conversión por tipo ───────────────────────────────────────────

def test_follow_se_convierte():
    ev = convertir("channel.follow", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "followed_at": "2026-12-18T14:00:00.000Z"})
    assert ev["tipo"] == "follow" and ev["mensaje_id"] == "meta-1"
    assert ev["usuario"] == "ana" and ev["usuario_id"] == "999"
    assert ev["ocurrio_en"] == 1797602400000


def test_sub_nueva_se_convierte():
    ev = convertir("channel.subscribe", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "tier": "1000", "is_gift": False})
    assert ev["tipo"] == "sub" and ev["datos"]["tier"] == "1000" and ev["datos"]["es_regalo"] is False


def test_subs_de_regalo_se_convierte_con_cantidad():
    ev = convertir("channel.subscription.gift", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "total": 5, "tier": "1000",
        "cumulative_total": 12, "is_anonymous": False})
    assert ev["tipo"] == "sub" and ev["datos"]["cantidad"] == 5 and ev["datos"]["es_regalo"] is True


def test_resub_con_mensaje_se_convierte():
    ev = convertir("channel.subscription.message", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "tier": "1000",
        "message": {"text": "¡un año ya!", "emotes": []},
        "cumulative_months": 12, "streak_months": 12, "duration_months": 1})
    assert ev["tipo"] == "sub" and ev["texto"] == "¡un año ya!" and ev["datos"]["meses"] == 12


def test_bits_se_convierten_con_cantidad():
    ev = convertir("channel.cheer", {
        "is_anonymous": False, "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "message": "Cheer250 ¡vamos!", "bits": 250})
    assert ev["tipo"] == "bits" and ev["datos"]["cantidad"] == 250 and ev["texto"] == "Cheer250 ¡vamos!"


def test_raid_se_convierte_con_espectadores():
    ev = convertir("channel.raid", {
        "from_broadcaster_user_id": "555", "from_broadcaster_user_login": "canalvecino",
        "from_broadcaster_user_name": "CanalVecino", "to_broadcaster_user_id": "111", "viewers": 42})
    assert ev["tipo"] == "raid" and ev["usuario"] == "canalvecino" and ev["datos"]["cantidad"] == 42


def test_canje_se_convierte_con_su_id_propio():
    ev = convertir("channel.channel_points_custom_reward_redemption.add", {
        "id": "canje-1", "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "user_input": "la del sombrero", "status": "unfulfilled",
        "reward": {"id": "r-1", "title": "Cambia el sombrero", "prompt": "", "cost": 300},
        "redeemed_at": "2026-12-18T14:00:00.000Z"}, meta_id="meta-9")
    assert ev["tipo"] == "canje" and ev["mensaje_id"] == "canje-1"      # el id del canje, no el de la metadata
    assert ev["datos"]["recompensa"] == "Cambia el sombrero" and ev["datos"]["cantidad"] == 300
    assert ev["texto"] == "la del sombrero"


def test_mensaje_retenido_por_automod_se_convierte():
    ev = convertir("automod.message.hold", {
        "broadcaster_user_id": "111", "user_id": "999", "user_login": "ana",
        "message_id": "retenido-1", "message": {"text": "texto retenido", "fragments": []},
        "category": "harassment", "held_at": "2026-12-18T14:00:00.000Z"}, meta_id="meta-9")
    assert ev["tipo"] == "automod_retenido" and ev["mensaje_id"] == "retenido-1"
    assert ev["texto"] == "texto retenido" and ev["datos"]["categoria"] == "harassment"


def test_sin_id_de_metadata_no_hay_evento_sin_id_propio():
    """Un follow sin message_id de metadata no se puede deduplicar: no se convierte."""
    assert convertir("channel.follow", {"user_id": "999", "user_login": "ana"}, meta_id=None) is None


def test_un_tipo_desconocido_no_se_convierte():
    assert convertir("channel.update", {"broadcaster_user_id": "111"}) is None


# ── la tabla de suscripciones ─────────────────────────────────────

def test_la_sesion_se_suscribe_a_todos_los_tipos(tmp_path):
    falso = t.HelixFalso()
    cred, ruta = t.credenciales(tmp_path)
    helix = falso.helix(cred, ruta)
    helix.suscribir_todo("sesion-1")
    por_tipo = {s["type"]: s for s in falso.suscripciones}
    assert por_tipo["channel.follow"]["version"] == "2"
    assert por_tipo["channel.follow"]["condition"] == {
        "broadcaster_user_id": "111", "moderator_user_id": "111"}
    assert por_tipo["channel.raid"]["condition"] == {"to_broadcaster_user_id": "111"}
    assert por_tipo["automod.message.hold"]["condition"] == {
        "broadcaster_user_id": "111", "moderator_user_id": "111"}
    assert set(por_tipo) == {
        "channel.chat.message", "channel.follow", "channel.subscribe",
        "channel.subscription.gift", "channel.subscription.message", "channel.cheer",
        "channel.raid", "channel.channel_points_custom_reward_redemption.add",
        "automod.message.hold"}
    assert all(s["transport"] == {"method": "websocket", "session_id": "sesion-1"}
               for s in falso.suscripciones)


# ── de punta a punta contra el Núcleo de verdad ───────────────────

def _notificacion_cruda(tipo, evento, meta_id):
    return json.dumps({"metadata": {"message_type": "notification", "message_id": meta_id},
                       "payload": {"subscription": {"type": tipo}, "event": evento}})


def _adaptador_con(p, tmp_path, mensajes):
    cred, ruta = t.credenciales(tmp_path)
    falso = t.HelixFalso()
    return AdaptadorTwitch(ClienteLocal(p), falso.helix(cred, ruta),
                           transporte=t.TransporteFalso([t.bienvenida()] + mensajes),
                           enviados=RegistroEnviados(tmp_path / "enviados.json"))


def test_bits_y_follow_se_agradecen_por_nombre_en_vivo(p, reloj, tmp_path):
    en_vivo(p, reloj)
    mensajes = [
        _notificacion_cruda("channel.cheer", {
            "is_anonymous": False, "user_id": "999", "user_login": "ana", "user_name": "Ana",
            "broadcaster_user_id": "111", "message": "Cheer250", "bits": 250}, "meta-bits-1"),
        _notificacion_cruda("channel.follow", {
            "user_id": "998", "user_login": "beto", "user_name": "Beto",
            "broadcaster_user_id": "111", "followed_at": "2026-12-18T14:00:00.000Z"}, "meta-follow-1"),
    ]
    ad = _adaptador_con(p, tmp_path, mensajes)
    ad.bucle_entrada(max_mensajes=3)
    tipos = [f["tipo"] for f in p.db.todos("SELECT tipo FROM interacciones ORDER BY id")]
    assert tipos == ["bits"]                                   # el follow no es interacción, es alerta
    textos = [f["texto"] for f in p.db.todos(
        "SELECT texto FROM tareas WHERE tipo = 'alerta' ORDER BY id")]
    assert any("Ana" in (x or "") and "250" in (x or "") for x in textos), textos
    assert any("Beto" in (x or "") for x in textos), textos


def test_una_reentrega_de_eventsub_no_duplica_el_agradecimiento(p, reloj, tmp_path):
    en_vivo(p, reloj)
    cruda = _notificacion_cruda("channel.cheer", {
        "is_anonymous": False, "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "message": "Cheer100", "bits": 100}, "meta-bits-1")
    ad = _adaptador_con(p, tmp_path, [cruda, cruda])
    ad.bucle_entrada(max_mensajes=3)
    assert len(p.db.todos("SELECT id FROM interacciones")) == 1
    assert len(p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'")) == 1


def test_el_retenido_por_automod_queda_restringido_y_no_suena(p, reloj, tmp_path):
    en_vivo(p, reloj)
    cruda = _notificacion_cruda("automod.message.hold", {
        "broadcaster_user_id": "111", "user_id": "999", "user_login": "ana",
        "message_id": "retenido-1", "message": {"text": "texto retenido", "fragments": []},
        "category": "harassment", "held_at": "2026-12-18T14:00:00.000Z"}, "meta-automod-1")
    ad = _adaptador_con(p, tmp_path, [cruda])
    ad.bucle_entrada(max_mensajes=2)
    filas = p.db.todos("SELECT restringida FROM interacciones")
    assert len(filas) == 1 and filas[0]["restringida"] == 1
    assert p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'") == []


def test_mensaje_retenido_v2_lee_la_categoria_de_automod():
    """En la v2 de `automod.message.hold` la categoría va dentro de `automod` y el motivo en `reason`."""
    ev = convertir("automod.message.hold", {
        "broadcaster_user_id": "111", "user_id": "999", "user_login": "ana",
        "message_id": "retenido-2", "message": {"text": "otro retenido", "fragments": []},
        "held_at": "2026-12-18T14:00:00.000Z", "reason": "automod",
        "automod": {"category": "harassment", "level": 2, "boundaries": []},
        "blocked_term": None}, meta_id="meta-10")
    assert ev["tipo"] == "automod_retenido"
    assert ev["datos"]["categoria"] == "harassment" and ev["datos"]["motivo"] == "automod"
