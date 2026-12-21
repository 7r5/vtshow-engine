"""Pruebas de aceptación del hito 1: shows completos simulados, salud, respaldos y migraciones."""

import os
import shutil
import sqlite3

import pytest

from vtshow.db import Base, migrar
from vtshow.db.migraciones import MigracionAlterada
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import HORA, MINUTO, RelojFalso
from vtshow.respaldo import RespaldoInvalido, respaldar, respaldar_todo, restaurar
from vtshow.simulacion import Escenario, Simulacion

from conftest import chat, en_vivo


@pytest.fixture
def nucleo_sim(datos, personajes_dir):
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("pixela")
    return n


def test_sesion_de_dos_horas_sin_un_saludo_perdido_ni_duplicado(nucleo_sim):
    """300 mensajes, 40 llegadas entre Twitch y YouTube, 2 subs, 3 canciones, un canario en un DM."""
    sim = Simulacion(nucleo_sim, "pixela", Escenario(canario="CANARIO-7f3a", encargos_cierre=["¡Feliz cumpleaños, Pepe!"]))
    reporte = sim.correr()
    assert reporte.ok, reporte.problemas
    m = reporte.metricas
    assert m["llegadas"] == 40 and m["saludos_dados"] == 40
    assert m["canciones_cantadas"] == 3
    assert m["espera_max_sub_ms"] <= 2_000
    assert m["cocina_concurrencia_max"] == 1
    assert m["sesion_estado"] == "terminada"
    assert any(a.texto == "¡Feliz cumpleaños, Pepe!" for a in sim.voz.registro)


@pytest.mark.parametrize("semilla", [1, 2, 3])
def test_otras_noches_tambien_pasan(nucleo_sim, semilla):
    reporte = Simulacion(nucleo_sim, "pixela", Escenario(semilla=semilla, duracion_ms=90 * MINUTO)).correr()
    assert reporte.ok, reporte.problemas


def test_el_corte_del_manager_se_mide_y_no_deja_nada_a_medias(nucleo_sim):
    """Issue #47: la orden de corte (comando de riesgo alto + confirmación, el camino que
    recorre el MCP) termina la sesión en segundos, con la despedida dicha, la última línea
    acabada antes del fin de la sesión y ninguna tarea a medias."""
    sim = Simulacion(nucleo_sim, "pixela", Escenario(duracion_ms=HORA, personas=10, mensajes=60,
                                                     canciones=1, subs=1, cortar_en_ms=56 * MINUTO))
    reporte = sim.correr()
    assert reporte.ok, reporte.problemas
    corte = reporte.metricas["corte"]
    assert corte is not None and corte["voz_desde_corte_ms"] is not None
    assert 0 < corte["voz_desde_corte_ms"] < MINUTO, f"la voz siguió {corte['voz_desde_corte_ms']} ms tras el corte"
    # La sesión cierra tras la pausa de la escena de despedida que pide la receta de cierre.
    assert corte["desde_el_corte_ms"] < 3 * MINUTO
    assert corte["ultima_voz_fin_ms"] <= corte["sesion_terminada_en_ms"]
    despedida = sim.voz.registro[-1]
    assert despedida.inicio == corte["confirmado_en_ms"] and "19:00" in despedida.texto, \
        "la despedida (con la fecha del próximo stream, tal cual) sonó al confirmarse el corte"


def test_si_la_ingesta_muere_hay_alarma_en_menos_de_2_minutos(nucleo_sim):
    """El sábado en que la ingesta murió tres días sin que nadie lo notara, no se repite."""
    from vtshow.adaptadores.falsos import LLMFalso
    avisos = []

    class KumaFalso:
        def latido(self, componente, detalle):
            avisos.append((nucleo_sim.reloj.ahora(), componente))

    nucleo_sim.notificador = KumaFalso()
    p = nucleo_sim.personaje("pixela")
    p.salud.notificador = nucleo_sim.notificador
    cae = 30 * MINUTO
    sim = Simulacion(nucleo_sim, "pixela", Escenario(duracion_ms=HORA, ingesta_cae_en_ms=cae), llm=LLMFalso())
    sim.preparar()
    momento_caida = sim.inicio + cae
    sim.correr_hasta(momento_caida + 2 * MINUTO)
    assert p.fila.sesion_activa()["estado"] == "en_vivo"
    alarma = p.db.uno("SELECT creada_en FROM alarmas WHERE mensaje LIKE 'ingesta sin trabajo%'")
    assert alarma is not None
    assert alarma["creada_en"] - momento_caida < 2 * MINUTO
    ultimos_kuma = [t for t, c in avisos if c == "pixela/ingesta"]
    assert ultimos_kuma and max(ultimos_kuma) <= momento_caida, "Kuma deja de recibir pushes cuando muere"


def _reprogramar_en(sim, momento, nuevo_inicio, modo, clave):
    """Agenda el comando `reprogramar_inicio` para que caiga en `momento` de la simulación."""
    from datetime import datetime
    p = sim.p
    hora = datetime.fromtimestamp(nuevo_inicio / 1000, p.paquete.tz).isoformat()
    sim.reloj.en(momento, lambda: sim.n.comandos["pixela"].recibir(
        clave=clave, comando="reprogramar_inicio", args={"hora": hora, "modo": modo}))


def test_simulacion_reprogramar_al_aire_en_espera_sin_sesion_abierta(nucleo_sim):
    """El comando llega antes de que la sesión abra: a la hora de siempre el show
    sale al aire en la escena de espera, y a la hora nueva abre de verdad (#27)."""
    sim = Simulacion(nucleo_sim, "pixela", Escenario(duracion_ms=HORA, mensajes=40, personas=10,
                                                     canciones=0, subs=0, pedido_sin_encontrar=False))
    sim.preparar()
    nuevo = sim.inicio + 25 * MINUTO
    _reprogramar_en(sim, sim.inicio - 5 * MINUTO, nuevo, "al_aire_en_espera", "sim-rep-1")

    sim.correr_hasta(sim.inicio + MINUTO)
    s = sim.p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] == sim.inicio
    assert sim.p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"espera-{s['id']}",))
    assert sim.p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?",
                        (f"apertura-{s['id']}",)) is None, "la apertura no puede salir antes de la hora nueva"
    assert sim.escena.actual() == sim.p.paquete.escenas["ESPERA"]

    sim.correr_hasta(nuevo + 2 * MINUTO)
    s = sim.p.fila.sesion_activa()
    assert sim.p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ? AND estado = 'hecha'",
                        (f"apertura-{s['id']}",)), "a la hora nueva la apertura se ejecuta"
    assert sim.escena.actual() == sim.p.paquete.escenas["EN_VIVO"]


def test_simulacion_reprogramar_con_la_sesion_ya_abierta(nucleo_sim):
    """El comando llega con la sesión ya abierta (en «espera», tras el preflight):
    el modo se aplica a esa sesión (#27)."""
    sim = Simulacion(nucleo_sim, "pixela", Escenario(duracion_ms=HORA, mensajes=40, personas=10,
                                                     canciones=0, subs=0, pedido_sin_encontrar=False))
    sim.preparar()
    # La sesión abre 10 min antes del inicio (preflight); el comando cae 5 min antes.
    nuevo = sim.inicio + 20 * MINUTO
    _reprogramar_en(sim, sim.inicio - 5 * MINUTO, nuevo, "al_aire_en_espera", "sim-rep-2")

    sim.correr_hasta(sim.inicio - 4 * MINUTO)
    s = sim.p.fila.sesion_activa()
    assert s is not None and s["inicio_programado"] == nuevo and s["aire_desde"] == sim.inicio

    sim.correr_hasta(sim.inicio + MINUTO)
    s = sim.p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] == sim.inicio
    assert sim.escena.actual() == sim.p.paquete.escenas["ESPERA"]

    sim.correr_hasta(nuevo + 2 * MINUTO)
    assert sim.p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ? AND estado = 'hecha'",
                        (f"apertura-{s['id']}",))
    assert sim.escena.actual() == sim.p.paquete.escenas["EN_VIVO"]


def test_respaldo_restaurado_conserva_el_estado(nucleo, p, reloj, datos, personajes_dir, tmp_path, mundo):
    en_vivo(p, reloj)
    chat(p, "ana", "hola")
    mundo.vaciar()
    copias = respaldar_todo(datos, tmp_path / "respaldos", reloj)
    assert len(copias) == 2

    otra = tmp_path / "restaurado"
    restaurar(copias[0], otra / "anfitrion.db")
    restaurar(copias[1], otra / "personajes" / "pixela" / "nucleo.db")
    n2 = Nucleo(datos=otra, personajes_dir=personajes_dir, reloj=reloj)
    p2 = n2.personaje("pixela")
    chat(p2, "ana", "volví", mid="otro")
    assert p2.db.valor("SELECT COUNT(*) FROM llegadas") == 1, "ana ya estaba saludada en el respaldo"
    assert p2.db.valor("SELECT COUNT(*) FROM tareas WHERE tipo = 'saludo'") == 1


def test_restaurar_desde_una_fuente_de_solo_lectura(tmp_path, reloj):
    """El procedimiento de despliegue monta los respaldos en solo lectura al
    restaurar: la comprobación de integridad no puede exigir escribir en la
    fuente (en el NAS, con el montaje en solo lectura, la apertura normal
    fallaba con «unable to open database file»)."""
    if os.geteuid() == 0:
        pytest.skip("como root el chmod de solo lectura no tiene efecto: la prueba no probaría nada")
    origen = tmp_path / "origen.db"
    con = sqlite3.connect(origen)
    # Las bases vivas corren en WAL y sus respaldos llevan esa marca: sin WAL
    # en el origen, el respaldo no es WAL y la prueba pasa aun sin el arreglo.
    assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (7)")
    con.commit()
    con.close()
    copia = respaldar(origen, tmp_path / "respaldos", reloj)
    assert copia.read_bytes()[18:20] == b"\x02\x02", "el respaldo debe llevar la marca WAL (bytes 18 y 19 = 2)"
    fuente_dir = tmp_path / "fuente"
    fuente_dir.mkdir()
    fuente = fuente_dir / "respaldo.db"
    shutil.copy2(copia, fuente)
    fuente.chmod(0o444)
    fuente_dir.chmod(0o555)
    try:
        destino = restaurar(fuente, tmp_path / "restaurado.db")
    finally:
        fuente_dir.chmod(0o755)
        fuente.chmod(0o644)
    con = sqlite3.connect(destino)
    try:
        assert con.execute("SELECT x FROM t").fetchone()[0] == 7
    finally:
        con.close()


def test_restaurar_se_niega_si_el_origen_tiene_wal_al_lado(tmp_path, reloj):
    """immutable=1 ignora el -wal del origen: un origen con -wal es una base
    viva, no un respaldo, y restaurarla perdería lo que guarda ese -wal."""
    origen = tmp_path / "origen.db"
    con = sqlite3.connect(origen)
    con.execute("CREATE TABLE t (x)")
    con.commit()
    con.close()
    copia = respaldar(origen, tmp_path / "respaldos", reloj)
    copia.with_name(copia.name + "-wal").write_bytes(b"wal")
    with pytest.raises(RespaldoInvalido):
        restaurar(copia, tmp_path / "restaurado.db")
    assert not (tmp_path / "restaurado.db").exists()


def test_restaurar_se_niega_si_el_destino_tiene_wal_al_lado(tmp_path, reloj):
    """Con --forzar y el Núcleo corriendo, borrar el -wal vivo del destino
    perdería datos: restaurar se niega y el destino queda intacto."""
    origen = tmp_path / "origen.db"
    con = sqlite3.connect(origen)
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (7)")
    con.commit()
    con.close()
    copia = respaldar(origen, tmp_path / "respaldos", reloj)
    destino = tmp_path / "destino.db"
    destino.write_bytes(b"base viva")
    destino.with_name(destino.name + "-wal").write_bytes(b"wal vivo")
    with pytest.raises(RespaldoInvalido):
        restaurar(copia, destino, forzar=True)
    assert destino.read_bytes() == b"base viva"
    assert destino.with_name(destino.name + "-wal").read_bytes() == b"wal vivo"


def _copia_valida(tmp_path, reloj):
    origen = tmp_path / "origen.db"
    con = sqlite3.connect(origen)
    con.execute("CREATE TABLE t (x)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(500)])
    con.commit()
    con.close()
    return respaldar(origen, tmp_path / "respaldos", reloj)


def test_restaurar_con_forzar_sobre_un_destino_basura(tmp_path, reloj):
    """Restaurar existe justo para cuando la base destino se dañó: un destino
    que ni siquiera es una base («file is not a database») no está bloqueado
    y no debe frenar la restauración ni tronarla con un DatabaseError."""
    copia = _copia_valida(tmp_path, reloj)
    destino = tmp_path / "destino.db"
    destino.write_bytes(b"esto no es una base de datos" * 100)
    restaurar(copia, destino, forzar=True)
    con = sqlite3.connect(destino)
    try:
        assert con.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500
    finally:
        con.close()


def test_restaurar_con_forzar_sobre_una_base_truncada(tmp_path, reloj):
    """Igual con una base real cortada a la mitad («database disk image is
    malformed»): está dañada, no bloqueada, y restaurar la reemplaza."""
    copia = _copia_valida(tmp_path, reloj)
    destino = tmp_path / "destino.db"
    datos = (tmp_path / "origen.db").read_bytes()
    destino.write_bytes(datos[: len(datos) // 2])
    restaurar(copia, destino, forzar=True)
    con = sqlite3.connect(destino)
    try:
        assert con.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500
    finally:
        con.close()


def test_un_respaldo_corrupto_no_se_restaura(tmp_path):
    malo = tmp_path / "malo.db"
    malo.write_bytes(b"esto no es una base de datos" * 100)
    with pytest.raises((RespaldoInvalido, Exception)):
        restaurar(malo, tmp_path / "destino.db")
    assert not (tmp_path / "destino.db").exists()


def test_las_migraciones_corren_una_sola_vez(tmp_path):
    b = Base(tmp_path / "x.db")
    from vtshow.db.migraciones import _archivos
    todas = [v for v, _ in _archivos("personaje")]
    assert todas[:2] == ["0001_v2", "0002_alarmas_clave"]
    assert migrar(b, "personaje", 1) == todas
    assert migrar(b, "personaje", 2) == []


def test_una_migracion_editada_despues_de_aplicarse_detiene_el_arranque(tmp_path):
    b = Base(tmp_path / "x.db")
    migrar(b, "personaje", 1)
    b.ejecutar("UPDATE _migraciones SET sha256 = 'otro' WHERE version = '0001_v2'")
    with pytest.raises(MigracionAlterada):
        migrar(b, "personaje", 2)


def test_una_base_no_se_abre_con_otro_personaje(datos, personajes_dir, reloj):
    from vtshow.cli import main as cli
    from vtshow.errores import InvarianteRota
    from vtshow.nucleo.personaje import NucleoPersonaje
    from vtshow.personajes import cargar
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    n.alta_personaje("pixela")
    assert cli(["--personajes", str(personajes_dir), "personaje", "nuevo", "prueba", "--nombre", "Prueba"]) == 0
    with pytest.raises(InvarianteRota) as e:
        NucleoPersonaje.abrir(datos / "personajes" / "pixela" / "nucleo.db", cargar(personajes_dir / "prueba"), reloj)
    assert e.value.codigo == "base_de_otro_personaje"


def test_un_personaje_nuevo_desde_plantilla_hace_un_show(datos, personajes_dir):
    """Meter a otra VTuber = un paquete nuevo, sin tocar el motor."""
    from vtshow.cli import main as cli
    assert cli(["--personajes", str(personajes_dir), "personaje", "nuevo", "prueba", "--nombre", "Prueba"]) == 0
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("prueba")
    reporte = Simulacion(n, "prueba", Escenario(duracion_ms=HORA, personas=10, mensajes=60, canciones=2,
                                                pedido_sin_encontrar=False)).correr()
    assert reporte.ok, reporte.problemas


def _voz_local(n, tmp_path):
    from vtshow.adaptadores.voz import ReproductorFalso, VozReal
    from vtshow.voz.proveedores import Murmullo
    from vtshow.voz.servicio import ServicioVoz
    return VozReal(ServicioVoz(Murmullo(), tmp_path / "voz", reloj=n.reloj, motivo="simulación"),
                   ReproductorFalso(n.reloj), n.reloj)


def test_un_personaje_desde_plantilla_simula_con_voz_local(datos, personajes_dir, tmp_path):
    """La plantilla no define sonidero: con --voz local la simulación no lo agenda ni lo espera (#99)."""
    from vtshow.cli import main as cli
    assert cli(["--personajes", str(personajes_dir), "personaje", "nuevo", "prueba", "--nombre", "Prueba"]) == 0
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("prueba")
    sim = Simulacion(n, "prueba", Escenario(duracion_ms=HORA, personas=10, mensajes=60, canciones=2,
                                            pedido_sin_encontrar=False, saludos_sonidero=2),
                     voz=_voz_local(n, tmp_path))
    assert sim.filtro_sonidero() is None
    reporte = sim.correr()
    assert reporte.ok, reporte.problemas
    assert reporte.metricas["voz"]["tramos_de_sonidero"] == 0
    # Ni recibido ni rechazado: ningún comando sonidero llegó al Núcleo. Sin esto, agendar
    # siempre pasaba en verde porque el rechazo «sin_receta» dejaba 0 == 0 (review del #102).
    assert sim.p.db.valor("SELECT COUNT(*) FROM comandos WHERE comando = 'saludo_sonidero'") == 0
    assert not reporte.metricas["comandos_sonidero"]


def test_pixela_con_voz_local_sigue_exigiendo_sus_tramos_de_sonidero(nucleo_sim, tmp_path):
    """Si el paquete sí define el sonidero, la revisión sigue contando sus tramos con su filtro."""
    sim = Simulacion(nucleo_sim, "pixela", Escenario(duracion_ms=HORA, personas=10, mensajes=60, canciones=2,
                                                     pedido_sin_encontrar=False, saludos_sonidero=1),
                     voz=_voz_local(nucleo_sim, tmp_path))
    assert sim.filtro_sonidero() == "grave_eco"
    reporte = sim.correr()
    assert reporte.ok, reporte.problemas
    assert reporte.metricas["voz"]["tramos_de_sonidero"] == 2


def test_pixela_con_receta_sonidero_sin_filtro_igual_simula_sus_tramos(datos, personajes_dir, tmp_path):
    """Receta «sonidero» cuyos tramos se dicen con voz normal (sin filtro): la simulación
    igual la agenda y cuenta los tramos por su texto, no la salta (review del #102)."""
    receta = personajes_dir / "pixela" / "recetas" / "sonidero.md"
    receta.write_text(receta.read_text(encoding="utf-8").replace(" [voz: sonidera]", ""), encoding="utf-8")
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("pixela")
    sim = Simulacion(n, "pixela", Escenario(duracion_ms=HORA, personas=10, mensajes=60, canciones=2,
                                            pedido_sin_encontrar=False, saludos_sonidero=1),
                     voz=_voz_local(n, tmp_path))
    assert sim.tiene_receta_sonidero() and sim.filtro_sonidero() is None
    reporte = sim.correr()
    assert reporte.ok, reporte.problemas
    assert reporte.metricas["voz"]["tramos_de_sonidero"] == 2
    assert reporte.metricas["comandos_sonidero"] == {"hecho": 1}


def test_forzar_el_sonidero_a_un_personaje_que_no_lo_define_falla(datos, personajes_dir, tmp_path, monkeypatch):
    """Mutación del #99: si la simulación volviera a suponer el filtro, la prueba de la plantilla fallaría."""
    from vtshow.cli import main as cli
    assert cli(["--personajes", str(personajes_dir), "personaje", "nuevo", "prueba", "--nombre", "Prueba"]) == 0
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("prueba")
    monkeypatch.setattr(Simulacion, "filtro_sonidero", lambda self: "grave_eco")
    sim = Simulacion(n, "prueba", Escenario(duracion_ms=HORA, personas=10, mensajes=60, canciones=2,
                                            pedido_sin_encontrar=False, saludos_sonidero=2),
                     voz=_voz_local(n, tmp_path))
    reporte = sim.correr()
    assert not reporte.ok and any("tramos de sonidero" in x for x in reporte.problemas), reporte.problemas


def test_la_cli_simula_el_sonidero_aunque_el_filtro_no_se_llame_grave_eco(personajes_dir, capsys):
    """Por la CLI (las demás pruebas del sonidero construyen Simulacion directo y no ven esta ruta):
    si la voz sonidera de pixela usa otro filtro (`aguda`), `simular --voz local` igual agenda
    los saludos y cuenta sus 4 tramos. La regla que entró con #86 en la CLI solo agendaba si
    existía un filtro llamado literalmente `grave_eco`, y el sonidero dejaba de probarse en
    silencio («✓ sin problemas» con 0 tramos); la única regla válida es la de
    Simulacion._sonidero_activo() (review de seguimiento del #102)."""
    import json

    from vtshow.cli import main as cli
    emociones = personajes_dir / "pixela" / "biblia" / "emociones.yaml"
    texto = emociones.read_text(encoding="utf-8")
    bloque = "filtro: grave_eco\n    parametros: {tono: 0.40, eco: [0.08, 0.03], ganancia: 1.9}"
    assert bloque in texto
    emociones.write_text(texto.replace(bloque, "filtro: aguda\n    parametros: {tono: 1.16, ganancia: 1.0}"),
                         encoding="utf-8")
    assert cli(["--personajes", str(personajes_dir), "simular", "--slug", "pixela",
                "--horas", "1", "--voz", "local"]) == 0
    salida = capsys.readouterr().out
    metricas, _ = json.JSONDecoder().raw_decode(salida)
    assert metricas["voz"]["tramos_de_sonidero"] == 4
    assert "✓ sin problemas" in salida
