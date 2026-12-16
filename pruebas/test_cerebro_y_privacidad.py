"""Lo que el Cerebro ve, lo que puede proponer y lo que nunca sale al aire."""
import json

import pytest

from vtshow.errores import Rechazado
from vtshow.nucleo import cerebro
from vtshow.nucleo.app import Nucleo
from vtshow.nucleo.eventos import Evento, procesar

from conftest import chat, en_vivo, poner_secretos

CANARIO = "CANARIO-7f3a-NO-DEBE-SALIR"


def proponer(p, texto, **kw):
    proponer.n = getattr(proponer, "n", 0) + 1
    return cerebro.proponer(p, texto=texto, clave=f"prop-{proponer.n}", **kw)


@pytest.fixture
def con_secretos(datos, personajes_dir, reloj):
    poner_secretos(datos, "pixela", {"terminos_protegidos": ["Nombre Real Del Manager"]})
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p = n.alta_personaje("pixela")
    en_vivo(p, reloj)
    return p


def test_el_contexto_nunca_trae_dms_ni_lo_restringido(p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "me encanta el ska")
    identidad, _ = p.comunidad.identidad("instagram", "ig-ana", "ana")
    p.comunidad.registrar_interaccion(identidad_id=identidad, red="instagram", mensaje_id="dm1", tipo="dm",
                                      texto=f"esto es privado {CANARIO}", registrada_por="muse")
    procesar(p, Evento("twitch", "automod_retenido", "am1", "twitch-beto", "beto", texto=CANARIO))
    ctx = json.dumps(cerebro.contexto(p), ensure_ascii=False)
    assert "me encanta el ska" in ctx
    assert CANARIO not in ctx


def test_sin_mensajes_ni_tema_no_se_inventa_nada(p, reloj):
    en_vivo(p, reloj)
    with pytest.raises(Rechazado) as e:
        proponer(p, "Hoy hablemos de pasteles")
    assert e.value.codigo == "sin_fuente"


def test_con_tema_del_manager_si_puede_hablar(p, reloj):
    en_vivo(p, reloj)
    r = p.app.comandos["pixela"].recibir(clave="t1", comando="poner_tema", args={"tema": "el nuevo outfit"})
    tema_id = r["resultado"]["tema_id"]
    assert cerebro.contexto(p)["tema_manager"]["tema"] == "el nuevo outfit"
    assert proponer(p, "¿Qué les parece mi nuevo outfit?", tema_id=tema_id)


def test_responde_solo_a_mensajes_publicos_de_la_sesion(p, reloj):
    en_vivo(p, reloj)
    identidad, _ = p.comunidad.identidad("instagram", "ig-ana", "ana")
    dm, _ = p.comunidad.registrar_interaccion(identidad_id=identidad, red="instagram", mensaje_id="dm1",
                                              tipo="dm", texto="privado", registrada_por="muse")
    with pytest.raises(Rechazado) as e:
        proponer(p, "Respondo tu DM", atiende=[dm])
    assert e.value.codigo == "fuente_invalida"


def test_al_cerrar_la_linea_el_mensaje_queda_atendido(p, reloj, mundo):
    en_vivo(p, reloj)
    iid = chat(p, "ana", "¿qué juegas hoy?")["interaccion_id"]
    proponer(p, "Ana, hoy cantamos", atiende=[iid])
    mundo.vaciar()
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (iid,)) == "atendido"
    assert cerebro.contexto(p)["mensajes"] == []


@pytest.mark.parametrize("texto, motivo", [
    ("Mi creador se llama Nombre Real Del Manager", "termino_protegido"),
    ("Funciono con Meta Muse por dentro", "termino_interno"),
    ("¡Ya acabaron las pruebas!", "termino_interno"),
    ("Escríbeme a alguien@correo.com", "dato_personal"),
    ("Mi número es 55 1234 5678", "dato_personal"),
])
def test_el_filtro_bloquea_lo_que_nunca_sale(con_secretos, texto, motivo):
    p = con_secretos
    iid = chat(p, "ana", "cuéntame algo")["interaccion_id"]
    with pytest.raises(Rechazado) as e:
        proponer(p, texto, atiende=[iid])
    assert e.value.codigo == "filtro_salida" and e.value.detalle == motivo
    assert "Nombre Real" not in e.value.detalle


def test_el_filtro_tambien_aplica_a_las_ordenes_del_manager(con_secretos):
    r = con_secretos.app.comandos["pixela"].recibir(clave="d1", comando="decir",
                                                 args={"texto": "Saludos a Nombre Real Del Manager"})
    assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "filtro_salida"


def test_no_se_repite_lo_ya_dicho(p, reloj, mundo):
    en_vivo(p, reloj)
    a = chat(p, "ana", "hola")["interaccion_id"]
    proponer(p, "¡Qué gusto verte!", atiende=[a])
    mundo.vaciar()
    b = chat(p, "beto", "hola")["interaccion_id"]
    with pytest.raises(Rechazado) as e:
        proponer(p, "¡Qué gusto verte!", atiende=[b])
    assert e.value.codigo == "repetida"


def test_el_cerebro_en_pausa_no_propone(p, reloj):
    en_vivo(p, reloj)
    iid = chat(p, "ana", "hola")["interaccion_id"]
    p.app.comandos["pixela"].recibir(clave="pz", comando="pausar", args={"que": "cerebro", "minutos": 5})
    with pytest.raises(Rechazado) as e:
        proponer(p, "algo", atiende=[iid])
    assert e.value.codigo == "cerebro_en_pausa"


def test_las_reglas_por_fan_llegan_como_indicaciones_y_nunca_como_datos(p, reloj):
    en_vivo(p, reloj)
    r = chat(p, "edu", "hola")
    p.comunidad.agregar_regla(r["persona_id"], "no_recordar", {"tema": "el premio"})
    chat(p, "edu", "¿qué tal?")
    mensaje = cerebro.contexto(p)["mensajes"][0]
    assert any("el premio" in i for i in mensaje["indicaciones"])


def test_persona_con_escalamiento_avisa_al_manager_sin_detalles(p, reloj):
    en_vivo(p, reloj)
    r = chat(p, "dieg", "hola")
    p.comunidad.agregar_regla(r["persona_id"], "tono_serio_y_escalar")
    chat(p, "dieg", "otra vez yo")
    alarmas = [a["mensaje"] for a in p.salud.alarmas_abiertas()]
    assert any("escalamiento" in a for a in alarmas)
    assert not any("otra vez yo" in a for a in alarmas)


def test_dm_guarda_su_texto_solo_hasta_la_retencion(p, reloj):
    from vtshow.reloj import DIA
    identidad, _ = p.comunidad.identidad("instagram", "ig-ana", "ana")
    iid, _ = p.comunidad.registrar_interaccion(identidad_id=identidad, red="instagram", mensaje_id="dm1",
                                               tipo="dm", texto="privado", registrada_por="muse")
    reloj.avanzar(31 * DIA)
    p.recuperar()
    assert p.db.valor("SELECT texto FROM interacciones WHERE id = ?", (iid,)) is None
