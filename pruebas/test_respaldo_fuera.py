"""La copia de los respaldos fuera del pool (#127): copia verificada, retención, estado y la alarma de «copia vieja»."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from vtshow.cli import main
from vtshow.reloj import HORA, RelojFalso
from vtshow.respaldo import RespaldoInvalido, respaldar, restaurar
from vtshow.respaldo_fuera import ESTADO, copiar_fuera, revisar

from conftest import RAIZ


def base(ruta: Path, filas: int) -> Path:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE IF NOT EXISTS fans (id INTEGER PRIMARY KEY, nombre TEXT)")
    con.executemany("INSERT INTO fans (nombre) VALUES (?)", [(f"fan{i}",) for i in range(filas)])
    con.commit()
    con.close()
    return ruta


@pytest.fixture
def mundo(tmp_path):
    """Respaldos de dos bases (el anfitrión y un personaje) hechos con `respaldar` real, y un reloj falso."""
    reloj = RelojFalso()
    datos = tmp_path / "datos"
    respaldos = tmp_path / "respaldos"
    respaldar(base(datos / "anfitrion.db", 3), respaldos / "anfitrion", reloj)
    respaldar(base(datos / "pixela.db", 7), respaldos / "pixela", reloj, prefijo="pixela-nucleo")
    return reloj, respaldos, tmp_path / "afuera"


def test_copia_el_mas_reciente_de_cada_base_y_deja_el_estado(mundo):
    reloj, respaldos, afuera = mundo
    reloj.avanzar(HORA)
    nuevo = respaldar(base(respaldos.parent / "datos" / "anfitrion.db", 5), respaldos / "anfitrion", reloj)
    estado = copiar_fuera(respaldos, afuera, reloj)
    assert estado["errores"] == [] and {b["base"] for b in estado["bases"]} == {"anfitrion", "pixela"}
    de_anfitrion = next(b for b in estado["bases"] if b["base"] == "anfitrion")
    assert de_anfitrion["archivo"] == nuevo.name, "la más reciente, no la primera"
    assert de_anfitrion["bytes"] == nuevo.stat().st_size and len(de_anfitrion["sha256"]) == 64
    assert [p.name for p in (afuera / "anfitrion").glob("*.db")] == [nuevo.name]
    guardado = json.loads((afuera / ESTADO).read_text("utf-8"))
    assert guardado["ultima_copia_ms"] == reloj.ahora() and guardado["bases"] == estado["bases"]


def test_se_restaura_desde_la_copia_con_los_mismos_conteos(mundo, tmp_path):
    """El paso 4 del issue: la restauración sale de la copia de afuera, no del respaldo original."""
    reloj, respaldos, afuera = mundo
    copiar_fuera(respaldos, afuera, reloj)
    copia = next((afuera / "pixela").glob("*.db"))
    restaurada = restaurar(copia, tmp_path / "restaurado" / "pixela.db")
    con = sqlite3.connect(restaurada)
    assert con.execute("SELECT COUNT(*) FROM fans").fetchone()[0] == 7
    con.close()


def test_una_segunda_pasada_con_el_mismo_respaldo_no_vuelve_a_copiar(mundo):
    reloj, respaldos, afuera = mundo
    copiar_fuera(respaldos, afuera, reloj)
    copia = next((afuera / "anfitrion").glob("*.db"))
    antes = copia.stat().st_mtime_ns
    reloj.avanzar(HORA)
    estado = copiar_fuera(respaldos, afuera, reloj)
    assert copia.stat().st_mtime_ns == antes and estado["ultima_copia_ms"] == reloj.ahora()


def test_un_respaldo_danado_no_se_copia_y_la_edad_no_avanza(mundo):
    reloj, respaldos, afuera = mundo
    copiar_fuera(respaldos, afuera, reloj)
    primera = reloj.ahora()
    reloj.avanzar(HORA)
    malo = respaldos / "pixela" / "pixela-nucleo-99990101T000000000000Z.db"
    malo.write_bytes(b"esto no es una base sqlite" * 100)
    estado = copiar_fuera(respaldos, afuera, reloj)
    assert any(e.startswith("pixela:") for e in estado["errores"])
    assert not (afuera / "pixela" / malo.name).exists() and not list(afuera.rglob("*.tmp"))
    assert estado["ultima_copia_ms"] == primera, "con una base que falla, la última copia COMPLETA sigue siendo la anterior"
    assert any(b["base"] == "anfitrion" for b in estado["bases"]), "las demás bases sí se copian"


def test_una_carpeta_sin_respaldos_o_sin_origen_es_un_error(mundo, tmp_path):
    reloj, respaldos, afuera = mundo
    (respaldos / "vacia").mkdir()
    estado = copiar_fuera(respaldos, afuera, reloj)
    assert any("vacia" in e and "ningún respaldo" in e for e in estado["errores"])
    estado = copiar_fuera(tmp_path / "no_existe", tmp_path / "otro", reloj)
    assert estado["errores"] and estado["ultima_copia_ms"] is None


def test_retencion_borra_lo_viejo_pero_deja_las_tres_mas_nuevas(mundo):
    reloj, respaldos, afuera = mundo
    carpeta = afuera / "anfitrion"
    carpeta.mkdir(parents=True)
    # diez copias viejas, de hace 20 a 11 días
    for dias in range(20, 10, -1):
        marca = (reloj.ahora() - dias * 24 * HORA) / 1000
        nombre = f"anfitrion-{datetime.fromtimestamp(marca, timezone.utc).strftime('%Y%m%dT%H%M%S%f')}Z.db"
        (carpeta / nombre).write_bytes(b"x")
    copiar_fuera(respaldos, afuera, reloj, conservar_dias=14)
    quedan = sorted(p.name for p in carpeta.glob("*.db"))
    assert len(quedan) == 1 + 4, "la nueva más las 4 de entre 11 y 14 días: lo de más de 14 días se borró"
    copiar_fuera(respaldos, afuera, reloj, conservar_dias=0)
    assert len(list(carpeta.glob("*.db"))) == 3, "aunque todo sea «viejo», las 3 más nuevas se quedan"


def test_revisar_la_edad_de_la_ultima_copia_completa(mundo):
    reloj, respaldos, afuera = mundo
    assert revisar(afuera, reloj)[0] is False, "sin estado: nunca hubo copia"
    copiar_fuera(respaldos, afuera, reloj)
    al_dia, texto = revisar(afuera, reloj)
    assert al_dia and "al día" in texto
    reloj.avanzar(26 * HORA)
    assert revisar(afuera, reloj)[0] is True, "26 h justas todavía cabe"
    reloj.avanzar(HORA // 2)
    viejo, texto = revisar(afuera, reloj)
    assert viejo is False and "26.5 h" in texto and "tope 26 h" in texto
    assert revisar(afuera, reloj, maximo_h=48)[0] is True


def test_un_estado_ilegible_cuenta_como_nunca_copiado(mundo):
    reloj, respaldos, afuera = mundo
    afuera.mkdir()
    (afuera / ESTADO).write_text("{no es json", encoding="utf-8")
    assert revisar(afuera, reloj)[0] is False


def test_no_toca_el_origen(mundo):
    reloj, respaldos, afuera = mundo
    antes = {p: p.stat().st_mtime_ns for p in respaldos.rglob("*.db")}
    copiar_fuera(respaldos, afuera, reloj)
    assert {p: p.stat().st_mtime_ns for p in respaldos.rglob("*")if p.is_file()} == antes


def test_la_copia_corrupta_en_el_camino_se_detecta(mundo, monkeypatch):
    """Si lo que queda en el destino no es igual al origen (disco malo, red que corta), no se da por copiado."""
    reloj, respaldos, afuera = mundo
    from vtshow import respaldo_fuera

    def copia_mala(origen, destino):
        Path(destino).write_bytes(Path(origen).read_bytes()[:-5] + b"XXXXX")
        return destino
    monkeypatch.setattr(respaldo_fuera.shutil, "copyfile", copia_mala)
    estado = copiar_fuera(respaldos, afuera, reloj)
    assert len(estado["errores"]) == 2 and not list(afuera.rglob("*.db")) and estado["ultima_copia_ms"] is None


def test_la_cli_copia_y_revisa(mundo, capsys):
    reloj, respaldos, afuera = mundo
    assert main(["copiar-respaldos", "--origen", str(respaldos), "--destino", str(afuera)]) == 0
    assert "2 base(s) copiadas" in capsys.readouterr().out
    assert main(["copiar-respaldos", "--revisar", "--destino", str(afuera)]) == 0
    assert "al día" in capsys.readouterr().out
    assert main(["copiar-respaldos", "--revisar", "--destino", str(afuera / "otro")]) == 1
    assert capsys.readouterr().out.startswith("✗ nunca se completó")
    assert main(["copiar-respaldos", "--destino", str(afuera)]) == 2          # sin --origen


def test_la_cli_con_un_respaldo_malo_sale_con_1(mundo, capsys):
    reloj, respaldos, afuera = mundo
    (respaldos / "pixela" / "pixela-nucleo-99990101T000000000000Z.db").write_bytes(b"basura" * 50)
    assert main(["copiar-respaldos", "--origen", str(respaldos), "--destino", str(afuera)]) == 1
    assert "✗ pixela:" in capsys.readouterr().out


# ── el despliegue ────────────────────────────────────────────────────

COMPOSE = yaml.safe_load((RAIZ / "despliegue" / "compose.yaml").read_text("utf-8"))


def test_el_servicio_de_la_copia_esta_apagado_y_nunca_crea_el_destino_ni_escribe_los_respaldos():
    s = COMPOSE["services"]["copia-fuera"]
    assert s["profiles"] == ["copia-fuera"], "apagado hasta que el manager elija el destino"
    montajes = {m["target"]: m for m in s["volumes"]}
    assert montajes["/respaldos"]["read_only"] is True
    assert montajes["/copia"]["bind"]["create_host_path"] is False, "un destino mal escrito no se crea en el mismo disco"
    assert "ports" not in s


def test_la_salud_del_servicio_es_la_edad_de_la_ultima_copia_y_el_tope_es_26_h():
    s = COMPOSE["services"]["copia-fuera"]
    cmd = [str(x) for x in s["command"]]
    prueba = [str(x) for x in s["healthcheck"]["test"]]
    assert cmd[:2] == ["vtshow", "copiar-respaldos"] and cmd[cmd.index("--cada-h") + 1] == "24"
    assert "--revisar" in prueba and prueba[prueba.index("--maximo-h") + 1] == "26"
    assert s["depends_on"]["respaldo"]["condition"] == "service_healthy"
