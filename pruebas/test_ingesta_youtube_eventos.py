"""Los eventos de dinero y membresía de YouTube (#98) contra el YouTube de mentira.

Super Chats, Super Stickers y membresías llegan en el mismo
`liveChatMessages.list` que el chat: aquí se verifica que se convierten en
los eventos que el Núcleo ya conoce (`donacion`/`sub`), una sola vez, con
la cantidad legible y en micros, que un regalo de N membresías es UNA
alerta, que un regalo recibido solo se cuenta y que un tipo desconocido se
cuenta sin tumbar la ingesta.
"""
from vtshow.ingesta.cliente import ClienteLocal
from vtshow.ingesta.youtube import AdaptadorYouTube, evento_desde_mensaje

import test_ingesta_youtube as t
from conftest import en_vivo

CHAT = t.CHAT


def _adaptador_con_pagina(p, tmp_path, items):
    cred, ruta = t.credenciales(tmp_path)
    paginas = {"": {"nextPageToken": "p2", "pollingIntervalMillis": 1000, "items": items},
               "p2": {"pollingIntervalMillis": 1000, "items": []}}
    return AdaptadorYouTube(ClienteLocal(p), t._api_con_paginas(cred, ruta, paginas), CHAT,
                            dormir=lambda s: None)


# ── conversión, tipo por tipo ─────────────────────────────────────

def test_super_chat_es_donacion_con_cantidad_legible_y_en_micros():
    ev = evento_desde_mensaje(t.mensaje("sc-1", "", tipo="superChatEvent", detalles=t.SUPER_CHAT))
    assert ev["tipo"] == "donacion" and ev["mensaje_id"] == "sc-1"
    assert ev["datos"]["cantidad"] == "$50.00"            # legible, para la frase
    assert ev["datos"]["cantidad_micros"] == 5_000_000    # y en micros, con su moneda
    assert ev["datos"]["moneda"] == "MXN"
    assert ev["texto"] == "¡toma, para el stream!"        # el comentario viaja registrado


def test_super_sticker_es_donacion_sin_texto():
    ev = evento_desde_mensaje(t.mensaje("ss-1", "", tipo="superStickerEvent", detalles={
        "superStickerDetails": {"amountMicros": "2000000", "currency": "MXN",
                                "amountDisplayString": "$20.00",
                                "superStickerMetadata": {"stickerId": "st-1", "altText": "aplauso"}}}))
    assert ev["tipo"] == "donacion" and ev["texto"] is None
    assert ev["datos"]["cantidad"] == "$20.00" and ev["datos"]["cantidad_micros"] == 2_000_000


def test_membresia_nueva_e_hito_son_sub():
    nueva = evento_desde_mensaje(t.mensaje("mb-1", "", tipo="newSponsorEvent", detalles={
        "newSponsorDetails": {"memberLevelName": "Fans", "isUpgrade": False}}))
    assert nueva["tipo"] == "sub" and nueva["datos"]["nivel"] == "Fans"
    hito = evento_desde_mensaje(t.mensaje("mb-2", "", tipo="memberMilestoneChatEvent", detalles={
        "memberMilestoneChatDetails": {"memberCurrentLevelName": "Fans",
                                       "memberTotalDurationMonths": 6,
                                       "userComment": "¡medio año!"}}))
    assert hito["tipo"] == "sub" and hito["datos"]["meses"] == 6
    assert hito["texto"] == "¡medio año!"


def verificar_regalo_una_sola_alerta(p, tmp_path):
    """Un regalo de 5 membresías = un evento `sub` de regalo con cantidad 5, no cinco."""
    ev = evento_desde_mensaje(t.mensaje("rg-1", "", tipo="membershipGiftingEvent", detalles={
        "membershipGiftingDetails": {"giftMembershipsCount": 5,
                                     "giftMembershipsLevelName": "Fans"}}))
    assert ev["tipo"] == "sub" and ev["datos"]["es_regalo"] is True
    assert ev["datos"]["cantidad"] == 5
    return ev


def test_regalo_de_membresias_es_un_solo_evento(p, tmp_path):
    verificar_regalo_una_sola_alerta(p, tmp_path)


def test_regalo_recibido_y_tipo_desconocido_no_se_convierten():
    assert evento_desde_mensaje(t.mensaje("gr-1", "", tipo="giftMembershipReceivedEvent",
                                          detalles={"giftMembershipReceivedDetails": {
                                              "gifterChannelId": "UC-otro",
                                              "memberLevelName": "Fans"}})) is None
    assert evento_desde_mensaje(t.mensaje("xx-1", "", tipo="tipoInventadoEvent")) is None


# ── contra el Núcleo de verdad: una vez, alerta y conteos ─────────

def verificar_eventos_sin_duplicados(p, tmp_path):
    """La página repetida no duplica: ni los eventos ni los conteos."""
    items = [t.mensaje("sc-1", "", tipo="superChatEvent", detalles=t.SUPER_CHAT),
             t.mensaje("gr-1", "", tipo="giftMembershipReceivedEvent"),
             t.mensaje("xx-1", "", tipo="tipoInventadoEvent")]
    ad = _adaptador_con_pagina(p, tmp_path, items)
    assert ad.paso_entrada() == 1                          # solo el Super Chat se entrega
    ad._page_token = None                                  # la misma página llega repetida…
    assert ad.paso_entrada() == 0                          # …y no duplica ni eventos ni conteos
    filas = p.db.todos("SELECT id FROM interacciones")
    assert len(filas) == 1                                 # una sola interacción registrada
    assert ad.conteo_tipos == {"giftMembershipReceivedEvent": 1, "tipoInventadoEvent": 1}
    return ad


def test_los_eventos_llegan_una_sola_vez_y_los_demas_se_cuentan(p, tmp_path):
    verificar_eventos_sin_duplicados(p, tmp_path)


def verificar_super_chat_levanta_alerta(p, reloj, tmp_path):
    """En vivo, un Super Chat levanta UNA alerta de dinero con nombre; su comentario no se lee en ella."""
    en_vivo(p, reloj)
    ad = _adaptador_con_pagina(p, tmp_path, [
        t.mensaje("sc-9", "", tipo="superChatEvent", nombre="Ana", detalles={
            "superChatDetails": {"amountMicros": "5000000", "currency": "MXN",
                                 "amountDisplayString": "$50.00",
                                 "userComment": "texto que no debe leerse"}})])
    assert ad.paso_entrada() == 1
    alertas = [f["texto"] for f in p.db.todos("SELECT texto FROM tareas WHERE tipo = 'alerta'")]
    assert len(alertas) == 1
    assert "Ana" in alertas[0]
    assert "texto que no debe leerse" not in alertas[0]
    return alertas


def test_super_chat_en_vivo_levanta_la_alerta_de_dinero_sin_leer_el_comentario(p, reloj, tmp_path):
    verificar_super_chat_levanta_alerta(p, reloj, tmp_path)


def test_regalo_en_vivo_es_una_sola_alerta(p, reloj, tmp_path):
    en_vivo(p, reloj)
    ad = _adaptador_con_pagina(p, tmp_path, [
        t.mensaje("rg-9", "", tipo="membershipGiftingEvent", nombre="Ana", detalles={
            "membershipGiftingDetails": {"giftMembershipsCount": 5,
                                         "giftMembershipsLevelName": "Fans"}})])
    assert ad.paso_entrada() == 1
    alertas = p.db.todos("SELECT id FROM tareas WHERE tipo = 'alerta'")
    assert len(alertas) == 1                               # no una por membresía regalada
    pasos = p.db.todos("SELECT parametros FROM pasos WHERE tarea_id = ?", (alertas[0]["id"],))
    todo = " ".join(str(f["parametros"] or "") for f in pasos)
    assert "Ana" in todo and "5" in todo, todo             # la alerta de regalo lleva nombre y total
