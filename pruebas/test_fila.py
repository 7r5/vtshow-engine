"""La fila: prioridad, caducidad, frenos, leases y cierre atómico."""
import pytest

from vtshow.errores import InvarianteRota
from vtshow.nucleo.fila import LEASE_MS
from vtshow.reloj import MINUTO, SEGUNDO

from conftest import chat, en_vivo, pasar_gracia


def linea(p, clave, prioridad=5, origen="cerebro", **kw):
    return p.fila.encolar(tipo="linea", prioridad=prioridad, origen=origen, clave=clave, texto=f"texto {clave}", **kw)


def test_sin_sesion_no_se_encola(p):
    with pytest.raises(InvarianteRota) as e:
        linea(p, "a")
    assert e.value.codigo == "sin_sesion_activa"


def test_se_toma_por_prioridad_y_luego_por_antiguedad(p, reloj):
    en_vivo(p, reloj)
    linea(p, "chat", prioridad=5)
    reloj.avanzar(10)
    linea(p, "saludo-2", prioridad=1)
    reloj.avanzar(10)
    linea(p, "orden", prioridad=2)
    orden = []
    while (t := p.fila.tomar("c")) is not None:
        orden.append(t["clave_idempotencia"])
        p.fila.terminar(t["id"], "c")
    assert orden == ["saludo-2", "orden", "chat"]


def test_una_voz_a_la_vez(p, reloj):
    en_vivo(p, reloj)
    linea(p, "a")
    linea(p, "b")
    assert p.fila.tomar("c")["clave_idempotencia"] == "a"
    assert p.fila.tomar("c") is None


def test_lo_que_se_enfrio_se_descarta(p, reloj):
    en_vivo(p, reloj)
    tid = linea(p, "frio", caduca_en=reloj.ahora() + 90 * SEGUNDO)
    reloj.avanzar(2 * MINUTO)
    assert p.fila.tomar("c") is None
    assert p.fila.detalle(tid)["estado"] == "caducada"


def test_freno_silencio_detiene_la_fila_y_caduca_solo(p, reloj):
    en_vivo(p, reloj)
    linea(p, "a")
    p.db.ejecutar("INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) VALUES "
                  "('silencio', 'manager', 'prueba', ?, ?)", (reloj.ahora(), reloj.ahora() + 10 * MINUTO))
    assert p.fila.tomar("c") is None
    reloj.avanzar(11 * MINUTO)
    assert p.fila.tomar("c") is not None


def test_solo_ordenes_deja_pasar_al_manager_y_no_al_cerebro(p, reloj):
    en_vivo(p, reloj)
    linea(p, "del-cerebro", prioridad=0, origen="cerebro")
    linea(p, "del-manager", prioridad=2, origen="manager")
    p.db.ejecutar("INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) VALUES "
                  "('solo_ordenes', 'manager', 'prueba', ?, ?)", (reloj.ahora(), reloj.ahora() + MINUTO))
    assert p.fila.tomar("c")["clave_idempotencia"] == "del-manager"


def test_encolar_es_idempotente(p, reloj):
    en_vivo(p, reloj)
    assert linea(p, "misma") == linea(p, "misma")
    assert p.db.valor("SELECT COUNT(*) FROM tareas") == 1


def test_lease_vencido_regresa_la_tarea_y_al_agotar_reintentos_falla(p, reloj):
    en_vivo(p, reloj)
    tid = linea(p, "a")
    for intento in range(3):
        assert p.fila.tomar(f"c{intento}")["id"] == tid
        reloj.avanzar(LEASE_MS + 1)
        p.fila.recuperar()
    t = p.fila.detalle(tid)
    assert t["estado"] == "fallida" and "reintentos" in t["error"]
    assert any("agotó" in a["mensaje"] for a in p.salud.alarmas_abiertas())


def test_latido_mantiene_el_lease(p, reloj):
    en_vivo(p, reloj)
    tid = linea(p, "a")
    p.fila.tomar("c")
    for _ in range(10):
        reloj.avanzar(5 * SEGUNDO)
        assert p.fila.latido(tid, "c")["continuar"]
        p.fila.recuperar()
    assert p.fila.detalle(tid)["estado"] == "tomada"


def test_otro_conductor_no_puede_cerrar_una_tarea_ajena(p, reloj):
    en_vivo(p, reloj)
    tid = linea(p, "a")
    p.fila.tomar("c1")
    with pytest.raises(InvarianteRota) as e:
        p.fila.terminar(tid, "c2")
    assert e.value.codigo == "tarea_ajena"


def test_cerrar_guarda_todo_junto(p, reloj):
    """Línea dicha, mensaje atendido y saludo dado: en la misma transacción."""
    en_vivo(p, reloj)
    chat(p, "ana", "hola")
    assert p.fila.tomar("c") is None, "con la voz libre, espera unos segundos la redacción del saludo"
    pasar_gracia(p, reloj)
    saludo = p.fila.tomar("c")
    assert saludo["tipo"] == "saludo"
    p.fila.terminar(saludo["id"], "c")
    assert p.db.valor("SELECT saludada_en FROM llegadas") is not None
    assert p.db.valor("SELECT COUNT(*) FROM lineas_dichas WHERE tarea_id = ?", (saludo["id"],)) == 1


def test_si_el_cierre_falla_no_se_guarda_nada(p, reloj, mundo):
    en_vivo(p, reloj)
    from conftest import cancion_en_fila
    tid = cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    t = p.fila.tomar("c")
    assert t["id"] == tid
    p.fila.marcar_sonando(tid, "c")
    p.fila.paso_empezar(tid, 1, "c")
    p.fila.paso_verificar(tid, 1, "c", {"evento": "fin_audio"})
    with pytest.raises(InvarianteRota) as e:
        p.fila.terminar(tid, "c")
    assert e.value.codigo == "tarea_con_pasos_pendientes"
    assert p.fila.detalle(tid)["estado"] == "sonando"
    assert p.db.valor("SELECT COUNT(*) FROM lineas_dichas") == 0


def test_espera_larga_despierta_al_encolar(p, reloj):
    """Long-poll con reloj real: una tarea urgente se toma en menos de 2 s."""
    import threading
    import time
    en_vivo(p, reloj)
    resultado = {}

    def esperar():
        inicio = time.monotonic()
        resultado["tarea"] = p.fila.tomar_esperando("c", 5_000)
        resultado["segundos"] = time.monotonic() - inicio

    hilo = threading.Thread(target=esperar)
    hilo.start()
    time.sleep(0.3)
    linea(p, "urgente", prioridad=0, origen="alerta")
    hilo.join(5)
    assert resultado["tarea"]["clave_idempotencia"] == "urgente"
    assert resultado["segundos"] < 2
