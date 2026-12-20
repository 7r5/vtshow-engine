"""Pruebas de aceptación del hito 1: shows completos simulados, salud, respaldos y migraciones."""

import pytest

from vtshow.db import Base, migrar
from vtshow.db.migraciones import MigracionAlterada
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import HORA, MINUTO, RelojFalso
from vtshow.respaldo import RespaldoInvalido, respaldar_todo, restaurar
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
