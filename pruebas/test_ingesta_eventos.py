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
    assert ev["tipo"] == "automod_retenido" and ev["mensaje_id"] == "automod:retenido-1"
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
        "broadcaster_user_id": "111", "moderator_user_id": "222"}   # el bot, que es el moderador
    assert por_tipo["channel.raid"]["condition"] == {"to_broadcaster_user_id": "111"}
    assert por_tipo["automod.message.hold"]["condition"] == {
        "broadcaster_user_id": "111", "moderator_user_id": "222"}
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


def test_una_sub_regalada_no_se_convierte_por_receptor():
    """Twitch manda channel.subscribe con is_gift=true por cada receptor del
    regalo: convertirlos daría una alerta por persona. Se descartan; el
    agradecimiento es el de channel.subscription.gift, con su cantidad."""
    assert convertir("channel.subscribe", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "tier": "1000", "is_gift": True}) is None


def test_cheer_anonimo_se_mapea_a_la_identidad_fija():
    ev = convertir("channel.cheer", {
        "is_anonymous": True, "user_id": None, "user_login": None, "user_name": None,
        "broadcaster_user_id": "111", "message": "Cheer100", "bits": 100})
    assert ev["usuario_id"] == "anonimo" and ev["usuario"] == "anonimo" and ev["nombre"] == "Anónimo"
    assert ev["datos"]["cantidad"] == 100


def test_regalo_anonimo_se_mapea_a_la_identidad_fija_y_lleva_cantidad():
    ev = convertir("channel.subscription.gift", {
        "user_id": None, "user_login": None, "user_name": None,
        "broadcaster_user_id": "111", "total": 3, "tier": "1000",
        "cumulative_total": 3, "is_anonymous": True})
    assert ev["nombre"] == "Anónimo" and ev["usuario"] == "anonimo"
    assert ev["datos"]["cantidad"] == 3 and ev["datos"]["anonimo"] is True


def test_cheer_anonimo_no_truena_el_nucleo(p, reloj, tmp_path):
    en_vivo(p, reloj)
    cruda = _notificacion_cruda("channel.cheer", {
        "is_anonymous": True, "user_id": None, "user_login": None, "user_name": None,
        "broadcaster_user_id": "111", "message": "Cheer100", "bits": 100}, "meta-bits-anon")
    ad = _adaptador_con(p, tmp_path, [cruda])
    ad.bucle_entrada(max_mensajes=2)
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM tareas WHERE tipo = 'alerta'")]
    assert any("Anónimo" in (x or "") for x in textos), textos


def test_cada_tipo_usa_el_token_que_twitch_exige(tmp_path):
    """Subs/bits/canjes van con el token DEL CANAL; chat, follow y AutoMod, con el del bot."""
    falso = t.HelixFalso()
    cred, ruta = t.credenciales(tmp_path)
    helix = falso.helix(cred, ruta)
    assert helix.suscribir_todo("sesion-1") == []
    por_tipo = {}
    for peticion, sub in zip(falso.peticiones, falso.suscripciones):
        por_tipo[sub["type"]] = peticion.headers["Authorization"]
    for tipo in ("channel.subscribe", "channel.subscription.gift", "channel.subscription.message",
                 "channel.cheer", "channel.channel_points_custom_reward_redemption.add"):
        assert por_tipo[tipo] == "Bearer token-del-canal", tipo
    for tipo in ("channel.chat.message", "channel.follow", "automod.message.hold", "channel.raid"):
        assert por_tipo[tipo] == "Bearer token-de-acceso-viejo", tipo


def test_sin_oauth_del_canal_los_demas_tipos_si_se_suscriben(tmp_path):
    """Sin el OAuth del canal (pendiente del manager) la sesión no se tumba:
    fallan solo los tipos del canal y chat/follow/AutoMod quedan suscritos."""
    falso = t.HelixFalso()
    cred, ruta = t.credenciales(tmp_path, canal_access_token="", canal_refresh_token="")
    # credenciales() exige el par; se simula la ausencia quitándolo del objeto ya cargado.
    cred.canal_access_token = cred.canal_refresh_token = None
    helix = falso.helix(cred, ruta)
    fallos = helix.suscribir_todo("sesion-1")
    assert {f["tipo"] for f in fallos} == {
        "channel.subscribe", "channel.subscription.gift", "channel.subscription.message",
        "channel.cheer", "channel.channel_points_custom_reward_redemption.add"}
    assert {s["type"] for s in falso.suscripciones} == {
        "channel.chat.message", "channel.follow", "channel.raid", "automod.message.hold"}


def test_una_suscripcion_fallida_no_tumba_las_demas(tmp_path):
    """Un 403 en un tipo se registra como fallo y el resto, chat incluido, se suscribe."""
    import httpx as _httpx
    from vtshow.ingesta.twitch import Helix

    def manejar(request):
        import json as _json
        cuerpo = _json.loads(request.content or b"{}")
        if cuerpo.get("type") == "channel.follow":
            return _httpx.Response(403, json={"message": "missing scope"})
        return _httpx.Response(202, json={"data": [{"id": "sub-1", "status": "enabled"}]})

    cred, ruta = t.credenciales(tmp_path)
    helix = Helix(cred, ruta, cliente=_httpx.Client(transport=_httpx.MockTransport(manejar)))
    fallos = helix.suscribir_todo("sesion-1")
    assert [f["tipo"] for f in fallos] == ["channel.follow"]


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


# ── re-review del #106: lo que el `except` se tragaba, la cantidad del regalo
#    y el agradecimiento de raids y canjes ─────────────────────────────


def test_un_error_irreparable_al_suscribir_sube_y_no_se_traga(tmp_path):
    """`ErrorIrreparable` (el par rotado no se pudo guardar) NO es un fallo de
    suscripción más: sube de `suscribir_todo` para que el servicio pare, no
    sigue con credenciales muertas registrado como un fallo por tipo."""
    import pytest

    from vtshow.ingesta.secretos import ErrorIrreparable

    falso = t.HelixFalso()
    cred, ruta = t.credenciales(tmp_path)
    helix = falso.helix(cred, ruta)
    original = helix._suscribir

    def rota(session_id, tipo, version, condicion, *, canal=False):
        if tipo == "channel.follow":
            raise ErrorIrreparable("el par de tokens nuevo no se pudo guardar")
        return original(session_id, tipo, version, condicion, canal=canal)

    helix._suscribir = rota
    with pytest.raises(ErrorIrreparable):
        helix.suscribir_todo("sesion-1")


def test_el_fallo_del_chat_es_fatal_para_la_sesion(tmp_path):
    """Si `channel.chat.message` falla (403), la sesión no sigue viva sin chat:
    el error sube de `suscribir_todo` y el bucle de entrada reconecta en fresco.
    El aislamiento es para los demás tipos, no para el chat."""
    import httpx as _httpx
    import pytest

    from vtshow.ingesta.secretos import ErrorTwitch
    from vtshow.ingesta.twitch import Helix

    def manejar(request):
        import json as _json
        cuerpo = _json.loads(request.content or b"{}")
        if cuerpo.get("type") == "channel.chat.message":
            return _httpx.Response(403, json={"message": "missing scope"})
        return _httpx.Response(202, json={"data": [{"id": "sub-1", "status": "enabled"}]})

    cred, ruta = t.credenciales(tmp_path)
    helix = Helix(cred, ruta, cliente=_httpx.Client(transport=_httpx.MockTransport(manejar)))
    with pytest.raises(ErrorTwitch):
        helix.suscribir_todo("sesion-1")


def test_el_regalo_de_subs_se_agadece_con_su_cantidad(p, reloj, tmp_path):
    """La alerta de quien regala usa el total: un regalo de 5 no suena como una
    sub suelta. La cantidad llega a la tarea de alerta de la receta `sub`."""
    en_vivo(p, reloj)
    cruda = _notificacion_cruda("channel.subscription.gift", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "total": 5, "tier": "1000",
        "cumulative_total": 5, "is_anonymous": False}, "meta-regalo-1")
    ad = _adaptador_con(p, tmp_path, [cruda])
    ad.bucle_entrada(max_mensajes=2)
    filas = p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'")
    assert len(filas) == 1
    pasos = p.db.todos("SELECT parametros FROM pasos WHERE tarea_id = ?", (filas[0]["id"],))
    todo = " ".join(str(f["parametros"] or "") for f in pasos)
    assert "Ana" in todo and "5" in todo, todo


def test_la_raid_y_el_canje_se_agradecen_por_nombre(p, reloj, tmp_path):
    """#33 pide agradecer raids y canjes por nombre, como subs y bits."""
    en_vivo(p, reloj)
    mensajes = [
        _notificacion_cruda("channel.raid", {
            "from_broadcaster_user_id": "777", "from_broadcaster_user_login": "canalvecino",
            "from_broadcaster_user_name": "CanalVecino", "to_broadcaster_user_id": "111",
            "viewers": 42}, "meta-raid-1"),
        _notificacion_cruda("channel.channel_points_custom_reward_redemption.add", {
            "id": "canje-1", "user_id": "999", "user_login": "ana", "user_name": "Ana",
            "broadcaster_user_id": "111", "user_input": "¡ese sombrero!",
            "status": "unfulfilled", "redeemed_at": "2026-12-18T14:00:00.000Z",
            "reward": {"id": "rec-1", "title": "Cambia el sombrero", "cost": 300}}, "meta-canje-1"),
    ]
    ad = _adaptador_con(p, tmp_path, mensajes)
    ad.bucle_entrada(max_mensajes=3)
    textos = [f["texto"] for f in p.db.todos(
        "SELECT texto FROM tareas WHERE tipo = 'alerta' ORDER BY id")]
    assert any("CanalVecino" in (x or "") and "42" in (x or "") for x in textos), textos
    assert any("Ana" in (x or "") for x in textos), textos


# ── re-review del #106 (16:30): el respaldo del regalo y la validación de
#    las frases raid/canje ─────────────────────────────────────────────


def test_el_respaldo_del_regalo_es_su_frase_propia(p, reloj, tmp_path):
    """Si el Cerebro no llega a tiempo, un regalo suena con la frase
    `sub_regalo` («gracias por regalar 5 subs»), no con la de la sub suelta
    («gracias por la sub»): quien regala no se suscribió."""
    en_vivo(p, reloj)
    cruda = _notificacion_cruda("channel.subscription.gift", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "total": 5, "tier": "1000",
        "cumulative_total": 5, "is_anonymous": False}, "meta-regalo-2")
    ad = _adaptador_con(p, tmp_path, [cruda])
    ad.bucle_entrada(max_mensajes=2)
    filas = p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'")
    assert len(filas) == 1
    textos = [f["texto"] or "" for f in p.db.todos(
        "SELECT texto FROM pasos WHERE tarea_id = ?", (filas[0]["id"],))]
    assert any("Ana" in x and "regalar 5 subs" in x for x in textos), textos
    assert not any("gracias por la sub" in x for x in textos), textos


def test_el_respaldo_de_la_sub_suelta_sigue_siendo_el_de_sub(p, reloj, tmp_path):
    """La sub suelta no usa la frase del regalo: su respaldo es el de siempre
    y no lleva cantidad."""
    en_vivo(p, reloj)
    cruda = _notificacion_cruda("channel.subscribe", {
        "user_id": "999", "user_login": "ana", "user_name": "Ana",
        "broadcaster_user_id": "111", "tier": "1000", "is_gift": False}, "meta-sub-1")
    ad = _adaptador_con(p, tmp_path, [cruda])
    ad.bucle_entrada(max_mensajes=2)
    filas = p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'")
    assert len(filas) == 1
    textos = [f["texto"] or "" for f in p.db.todos(
        "SELECT texto FROM pasos WHERE tarea_id = ?", (filas[0]["id"],))]
    assert any("Ana" in x and "gracias por la sub" in x for x in textos), textos
    assert not any("regalar" in x for x in textos), textos


def test_una_lista_vacia_de_raid_o_canje_no_tumba_la_entrada(p, reloj, tmp_path):
    """Re-review del #106 (19:32): `raid: []` o `canje: []` cuenta como
    frase AUSENTE, no como «tiene frases»: antes pasaba la revisión de
    `eventos._alerta` y `elegir_frase` lanzaba RecetaInvalida, tumbando
    `bucle_entrada`. El evento se registra sin alerta hablada y el bucle
    sigue con el mensaje siguiente."""
    en_vivo(p, reloj)
    p.paquete.frases["raid"] = []
    p.paquete.frases["canje"] = []
    mensajes = [
        _notificacion_cruda("channel.raid", {
            "from_broadcaster_user_id": "777", "from_broadcaster_user_login": "canalvecino",
            "from_broadcaster_user_name": "CanalVecino", "to_broadcaster_user_id": "111",
            "viewers": 42}, "meta-raid-vacia"),
        _notificacion_cruda("channel.channel_points_custom_reward_redemption.add", {
            "id": "canje-vacio", "user_id": "999", "user_login": "ana", "user_name": "Ana",
            "broadcaster_user_id": "111", "user_input": "¡ese sombrero!",
            "status": "unfulfilled", "redeemed_at": "2026-12-18T14:00:00.000Z",
            "reward": {"id": "rec-1", "title": "Cambia el sombrero", "cost": 300}}, "meta-canje-vacio"),
        t.mensaje_chat("m-despues", "sigo aquí"),
    ]
    ad = _adaptador_con(p, tmp_path, mensajes)
    ad.bucle_entrada(max_mensajes=4)
    assert p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'") == []
    textos = [f["texto"] for f in p.db.todos("SELECT texto FROM interacciones ORDER BY id")]
    assert "sigo aquí" in textos, textos


def test_una_frase_raid_o_canje_con_variable_mala_no_pasa_validar(personajes_dir):
    """`raid` y `canje` no son obligatorias, pero si existen se validan sus
    variables: una mal escrita (`{viewers}`) pasaba `validar` y en vivo el
    `.format` reventaba con KeyError en la primera raid, matando
    `bucle_entrada` sin dejar alerta."""
    import yaml

    from vtshow.personajes.paquete import validar

    assert validar(personajes_dir / "pixela") == []
    ruta = personajes_dir / "pixela" / "frases.yaml"
    frases = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    frases["raid"] = ["¡{nombre}, gracias por esa raid con {viewers} personas!"]
    frases["canje"] = ["¡{nombre}, gracias por tu canje de {recompensa}!"]
    ruta.write_text(yaml.safe_dump(frases, allow_unicode=True), encoding="utf-8")
    problemas = validar(personajes_dir / "pixela")
    assert any("raid" in x and "viewers" in x for x in problemas), problemas
    assert any("canje" in x and "recompensa" in x for x in problemas), problemas
