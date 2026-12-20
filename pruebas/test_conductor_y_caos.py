"""El Conductor: pasos verificados, recuperación de escena y caídas a media canción."""
import json

import pytest

from vtshow.conductor import ConductorCaido
from vtshow.nucleo.fila import LEASE_MS
from vtshow.reloj import SEGUNDO

from conftest import Mundo, cancion_en_fila, en_vivo, pasar_gracia


def pasos(p, tid):
    return [dict(x) for x in p.db.todos("SELECT n, tipo, estado, verificacion FROM pasos WHERE tarea_id = ? "
                                        "ORDER BY n", (tid,))]


def test_la_cancion_cumple_su_receta_completa(p, reloj, mundo):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    mundo.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert all(x["estado"] == "hecho" for x in pasos(p, tid))
    escenas = [nombre for _, nombre in mundo.escena.historial]
    assert escenas[-2:] == ["CANTO", "EN VIVO"]
    presentacion = mundo.voz.registro[0]
    canto = next(t for t, n in mundo.escena.historial if n == "CANTO")
    assert presentacion.fin <= canto, "la presentación debe sonar completa antes de cambiar a CANTO"


def test_obs_que_ignora_el_primer_cambio_se_reintenta(p, reloj):
    m = Mundo(p, reloj, rebeldes={"CANTO": 1})
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"


def test_si_el_regreso_a_en_vivo_no_se_logra_falla_con_alarma(p, reloj):
    m = Mundo(p, reloj, rebeldes={"EN VIVO": 99})
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m.vaciar()
    t = p.fila.detalle(tid)
    assert t["estado"] == "fallida" and "escena" in t["error"]
    mensajes = [a["mensaje"] for a in p.salud.alarmas_abiertas()]
    assert any("falló en el paso" in x for x in mensajes)
    assert any("no se pudo regresar" in x for x in mensajes)


def test_cortar_a_media_cancion_regresa_a_en_vivo(p, reloj, mundo):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    reloj.en(reloj.ahora() + 40 * SEGUNDO,
             lambda: p.app.comandos["pixela"].recibir(clave="corte", comando="saltar_cancion"))
    mundo.vaciar()
    assert p.fila.detalle(tid)["estado"] == "interrumpida"
    assert mundo.escena.actual() == "EN VIVO"


def numero_del_paso(p, tid, tipo):
    return p.db.valor("SELECT MIN(n) FROM pasos WHERE tarea_id = ? AND tipo = ?", (tid, tipo))


@pytest.mark.parametrize("n", range(1, 8))
@pytest.mark.parametrize("momento", ["empezado", "hecho"])
def test_caida_entre_pasos_retoma_sin_repetir(p, reloj, mundo, n, momento):
    """Se mata al Conductor en cada paso de la canción; el siguiente retoma donde quedó."""
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    presentacion = p.db.valor("SELECT texto FROM pasos WHERE tarea_id = ? AND n = 1", (tid,))
    with pytest.raises(ConductorCaido):
        mundo.conductor(dueno="c1", falla=(n, momento)).ejecutar_una()
    reloj.avanzar(LEASE_MS + SEGUNDO)
    p.fila.recuperar()
    assert p.fila.detalle(tid)["estado"] == "pendiente"
    mundo.conductor(dueno="c2").ejecutar_una()

    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert all(x["estado"] in ("hecho", "saltado") for x in pasos(p, tid))
    assert mundo.escena.actual() == "EN VIVO"
    if n > 1 or momento == "hecho":
        assert mundo.voz.veces_dicho(presentacion) == 1, "la presentación no se repite"
    k = numero_del_paso(p, tid, "cantar")
    medio = f"t{tid}p{k}"
    if n > k or (n == k and momento == "hecho"):
        assert mundo.escena.veces_reproducido(medio) == 1, "la canción no vuelve a empezar"
    assert mundo.escena.canto_limpio() and mundo.avatar.actual() == "feliz", "el canto queda cerrado"
    assert p.db.valor("SELECT COUNT(*) FROM mensajes_chat WHERE tarea_id = ?", (tid,)) == 1, \
        "el aviso del chat no se duplica"


def test_caida_a_media_cancion_retoma_sin_volver_a_empezar(p, reloj, mundo):
    """Se mata al Conductor con la canción a la mitad: el siguiente sigue vigilando la misma, no la reinicia."""
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    k = numero_del_paso(p, tid, "cantar")
    with pytest.raises(ConductorCaido):
        mundo.conductor(dueno="c1", falla=(k, "durante")).ejecutar_una()
    reloj.avanzar(LEASE_MS + SEGUNDO)
    p.fila.recuperar()
    mundo.conductor(dueno="c2").ejecutar_una()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert mundo.escena.veces_reproducido(f"t{tid}p{k}") == 1, "la canción no vuelve a empezar"
    evidencia = json.loads(p.db.valor("SELECT verificacion FROM pasos WHERE tarea_id = ? AND n = ?", (tid, k)))
    assert evidencia["recuperado"] and evidencia["canto"] == "terminado"
    assert mundo.escena.canto_limpio() and mundo.avatar.actual() == "feliz"


def test_caida_a_media_linea_no_la_corta_ni_la_repite(p, reloj, mundo):
    """El Conductor se cae con una línea sonando (no con una canción): el siguiente la deja
    terminar y la da por dicha una sola vez y entera. La regla «ninguna frase se corta»
    también vale tras una caída; solo un corte pedido la rompe."""
    en_vivo(p, reloj)
    texto = "una línea lo bastante larga para seguir sonando cuando el Conductor se cae"
    tid = p.fila.encolar(tipo="linea", prioridad=0, origen="manager", clave="linea-1", texto=texto)

    def caer():
        raise ConductorCaido("caída a media línea")

    reloj.en(reloj.ahora() + 300, caer)
    with pytest.raises(ConductorCaido):
        mundo.conductor(dueno="c1").ejecutar_una()
    reloj.avanzar(LEASE_MS + SEGUNDO)
    p.fila.recuperar()
    mundo.conductor(dueno="c2").ejecutar_una()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert mundo.voz.veces_dicho(texto) == 1, "la línea no se repite desde el principio"
    audio = mundo.voz.registro[0]
    assert not audio.cortado and audio.fin - audio.inicio == mundo.voz.duracion(texto), "la frase sonó entera"


def test_conductor_por_http_contra_la_api(nucleo, p, reloj, mundo):
    """El mismo Conductor, hablando por HTTP con tokens reales."""
    from fastapi.testclient import TestClient
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    from vtshow.conductor import ClienteHttp, Conductor

    tokens = Tokens()
    token = tokens.nuevo("conductor", ["pixela"])
    cliente = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    c = Conductor(ClienteHttp("http://testserver", "pixela", token, cliente=cliente), mundo.voz, mundo.escena,
                  mundo.avatar, reloj, escena_en_vivo="EN VIVO")
    assert c.ejecutar_una()["id"] == tid
    assert p.fila.detalle(tid)["estado"] == "hecha"
