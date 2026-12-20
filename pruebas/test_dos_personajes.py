"""Dos personajes en el mismo Núcleo (#41): bases, tokens, memoria y gasto separados.

El recorrido completo de un personaje nuevo (nuevo → validar → alta) y la simulación
con dos personajes en paralelo: nada de uno aparece en el otro.
"""
from pathlib import Path

from fastapi.testclient import TestClient

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.cli import main
from vtshow.nucleo import memoria
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import HORA, MINUTO, RelojFalso
from vtshow.simulacion import Escenario, Simulacion, correr_varias


def _crear_segundo(personajes_dir: Path) -> str:
    assert main(["--personajes", str(personajes_dir), "personaje", "nuevo", "segunda",
                 "--nombre", "Segunda"]) == 0
    return "segunda"


def test_recorrido_completo_nuevo_validar_alta_y_token(datos, personajes_dir, reloj, capsys):
    slug = _crear_segundo(personajes_dir)
    assert main(["validar", str(personajes_dir / slug)]) == 0
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p = n.alta_personaje(slug)
    assert p.db.ruta != n.alta_personaje("pixela").db.ruta
    assert (datos / "personajes" / slug / "nucleo.db").is_file()
    assert (datos / "personajes" / "pixela" / "nucleo.db").is_file()

    # Token de un solo personaje y token de varios, creados con la CLI de verdad
    # (`vtshow token nuevo` los guarda en <datos>/secretos/tokens.yaml y los muestra una vez).
    def token_cli(*slugs):
        args = ["--datos", str(datos), "token", "nuevo", "--cliente", "muse"]
        for s in slugs:
            args += ["--personaje", s]
        assert main(args) == 0
        return capsys.readouterr().out.strip().splitlines()[-1].strip()

    de_una = token_cli(slug)
    de_varias = token_cli(slug, "pixela")
    tokens = Tokens.desde_archivo(datos / "secretos" / "tokens.yaml")   # ya creados: el almacén se lee después
    assert tokens.verificar(de_una).personajes == frozenset({slug})
    assert tokens.verificar(de_varias).personajes == frozenset({slug, "pixela"})


def test_un_token_de_un_personaje_no_ve_al_otro(datos, personajes_dir, reloj):
    slug = _crear_segundo(personajes_dir)
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    n.alta_personaje("pixela")
    n.alta_personaje(slug)
    tokens = Tokens()
    de_pixela = tokens.nuevo("muse", ["pixela"])
    de_ambas = tokens.nuevo("muse", ["pixela", slug])
    cliente = TestClient(crear_app(n, tokens, programar_cada_s=None))

    def fila(token, personaje):
        return cliente.get(f"/v1/personajes/{personaje}/fila",
                           headers={"Authorization": f"Bearer {token}"}).status_code

    assert fila(de_pixela, "pixela") == 200
    assert fila(de_pixela, slug) == 403          # el token de una no ve a la otra
    assert fila(de_ambas, "pixela") == 200
    assert fila(de_ambas, slug) == 200


def _memoria_falsa(marca: str) -> str:
    return (f"# Memoria de streams\n\n## Streams\n\n### 2026-11-20 · Stream de prueba\n"
            f"- La marca secreta de este personaje es {marca}.\n")


def test_dos_personajes_en_el_mismo_nucleo_sin_mezclarse(datos, personajes_dir):
    """Conviven en el mismo Núcleo; los shows van uno tras otro porque el anfitrión admite
    un solo turno activo en la máquina (invariante de turnos traslapados)."""
    slug = _crear_segundo(personajes_dir)
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("pixela")
    n.alta_personaje(slug)
    base = dict(duracion_ms=HORA, personas=10, mensajes=60, canciones=1, pedido_sin_encontrar=False)
    sims = [Simulacion(n, "pixela", Escenario(semilla=7, canario="CANARIO-PIXELA-41",
                                              memoria=_memoria_falsa("MARCA-PIXELA-41"), **base)),
            Simulacion(n, slug, Escenario(semilla=8, canario="CANARIO-SEGUNDA-41",
                                          memoria=_memoria_falsa("MARCA-SEGUNDA-41"), **base))]
    reportes = correr_varias(sims)
    assert all(r.ok for r in reportes), [r.problemas for r in reportes]
    assert [r.metricas["llegadas"] for r in reportes] == [10, 10]

    pa, pb = n.personaje("pixela"), n.personaje(slug)
    assert pa.db.ruta != pb.db.ruta
    # La memoria de cada una vive solo en su base.
    assert memoria.total(pa) > 0 and memoria.total(pb) > 0
    assert pa.db.valor("SELECT COUNT(*) FROM memoria_fragmentos WHERE texto LIKE '%MARCA-SEGUNDA-41%'") == 0
    assert pb.db.valor("SELECT COUNT(*) FROM memoria_fragmentos WHERE texto LIKE '%MARCA-PIXELA-41%'") == 0
    # El canario de una no aparece en las tareas ni en el chat de la otra.
    for p, ajeno in ((pa, "CANARIO-SEGUNDA-41"), (pb, "CANARIO-PIXELA-41")):
        assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE texto LIKE ?", (f"%{ajeno}%",)) == 0
        assert p.db.valor("SELECT COUNT(*) FROM mensajes_chat WHERE texto LIKE ?", (f"%{ajeno}%",)) == 0
    # Cada base solo conoce su propia sesión: ni la fila ni el libro del gasto se comparten.
    for p in (pa, pb):
        assert p.db.valor("SELECT COUNT(*) FROM sesiones") == 1
        assert p.db.valor("SELECT COUNT(*) FROM tareas") > 0


def test_el_gasto_del_cerebro_queda_en_la_base_de_cada_personaje(datos, personajes_dir):
    """Con el Cerebro de verdad contra un proveedor de mentiras (`openai-falso`), el libro del
    gasto de cada personaje trae solo las llamadas de SU show: ninguna fila cae en la ventana
    del otro (con el cerebro «falso» el libro queda vacío y esto no probaría nada)."""
    slug = _crear_segundo(personajes_dir)
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojFalso())
    n.alta_personaje("pixela")
    n.alta_personaje(slug)
    base = dict(duracion_ms=HORA, personas=10, mensajes=60, canciones=1, pedido_sin_encontrar=False,
                cerebro="openai-falso")
    sims = [Simulacion(n, "pixela", Escenario(semilla=7, **base)),
            Simulacion(n, slug, Escenario(semilla=8, **base))]
    reportes = correr_varias(sims)
    assert all(r.ok for r in reportes), [r.problemas for r in reportes]
    libros = []
    for sim in sims:
        tiempos = [f["creado_en"] for f in sim.p.db.todos("SELECT creado_en FROM consumo_llm")]
        assert tiempos, f"el Cerebro de {sim.p.slug} no dejó gasto: la prueba no probaría nada"
        assert all(sim.inicio <= t <= sim.fin + 20 * MINUTO for t in tiempos), \
            f"hay llamadas fuera de la ventana del show de {sim.p.slug}"
        libros.append(tiempos)
    assert max(libros[0]) < min(libros[1]), "el gasto de un show se coló en el libro del otro"


def test_simular_por_cli_con_dos_personajes_falla_si_uno_tiene_problemas(personajes_dir, monkeypatch, capsys):
    """La rama de varios `--slug` de la CLI: reporte por personaje y código 1 si SOLO uno
    de los shows trae problemas (la salida y el código de esa rama no los probaba nadie)."""
    import vtshow.simulacion as simulacion
    slug = _crear_segundo(personajes_dir)
    original = simulacion.Simulacion.correr

    def con_problema(self):
        r = original(self)
        if self.p.slug == slug:
            r.problemas.append("problema inventado de la segunda")
        return r

    monkeypatch.setattr(simulacion.Simulacion, "correr", con_problema)
    codigo = main(["--personajes", str(personajes_dir), "simular",
                   "--slug", "pixela", "--slug", slug, "--horas", "1"])
    assert codigo == 1, "un show con problemas basta para que la CLI salga con 1"
    salida = capsys.readouterr().out
    assert "── pixela ──" in salida and f"── {slug} ──" in salida, "el reporte sale por personaje"
    assert "problema inventado de la segunda" in salida and "✗ hubo problemas" in salida
