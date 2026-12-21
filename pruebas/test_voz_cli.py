"""`vtshow voz` y la simulación con la voz real, de punta a punta y sin red."""
import wave

import pytest

from vtshow.cli import main
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import HORA, RelojFalso
from vtshow.adaptadores.voz import ReproductorFalso, VozReal
from vtshow.simulacion import Escenario, Simulacion
from vtshow.voz.proveedores import Murmullo
from vtshow.voz.servicio import ServicioVoz

from conftest import RAIZ
from dobles_voz import LLAVE, VOZ_ID


@pytest.fixture(autouse=True)
def entorno_limpio(monkeypatch):
    for nombre in ("ELEVENLABS_API_KEY", "VTSHOW_VOZ"):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setenv("VTSHOW_VOZ_LOCAL", "murmullo")


def vtshow(tmp_path, *args):
    return main(["--datos", str(tmp_path / "datos"), "--personajes", str(RAIZ / "personajes"), "voz", *args])


def test_estado_dice_que_suena_la_voz_de_pruebas_y_por_que(tmp_path, capsys):
    assert vtshow(tmp_path, "estado") == 0
    salida = capsys.readouterr().out
    assert "voz de PRUEBAS" in salida and "key de ElevenLabs" in salida


def test_estado_dice_cuanto_pesa_la_cache_y_su_tope_sin_podar(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("VTSHOW_VOZ_CACHE_MAX_MB", "1")
    assert vtshow(tmp_path, "decir", "Hola, soy una voz de pruebas", "--sin-sonido") == 0
    capsys.readouterr()
    assert vtshow(tmp_path, "estado") == 0
    salida = capsys.readouterr().out
    assert "1 audios" in salida and "de un tope de 1.0 MB" in salida, salida
    monkeypatch.setenv("VTSHOW_VOZ_CACHE_MAX_MB", "0")
    assert vtshow(tmp_path, "estado") == 0
    assert "sin tope" in capsys.readouterr().out


def test_estado_no_poda_aunque_la_cache_pase_del_tope(tmp_path, capsys, monkeypatch):
    assert vtshow(tmp_path, "decir", "Hola, soy una voz de pruebas", "--sin-sonido") == 0
    antes = sorted((tmp_path / "datos" / "voz").rglob("*.wav"))
    assert antes
    import os
    for a in antes:
        os.utime(a, (1, 1))                                                          # nada reciente que proteger
    from vtshow.voz import servicio as mod
    monkeypatch.setattr(mod, "tope_de_cache", lambda config, entorno=None: 1)       # un tope de 1 byte
    assert vtshow(tmp_path, "estado") == 0
    assert sorted((tmp_path / "datos" / "voz").rglob("*.wav")) == antes, "mirar el estado no borra nada"


def test_un_tope_mal_escrito_se_dice_con_claridad(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("VTSHOW_VOZ_CACHE_MAX_MB", "2GB")
    with pytest.raises(ValueError, match="VTSHOW_VOZ_CACHE_MAX_MB"):
        vtshow(tmp_path, "estado")


def test_decir_guarda_un_wav_completo_sin_gastar_ni_salir_a_la_red(tmp_path, capsys):
    destino = tmp_path / "hola.wav"
    assert vtshow(tmp_path, "decir", "Hola, soy una voz de pruebas", "--sin-sonido", "--guardar", str(destino)) == 0
    with wave.open(str(destino)) as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getnframes() / w.getframerate() > 1
    assert "recién hecha" in capsys.readouterr().out
    assert vtshow(tmp_path, "decir", "Hola, soy una voz de pruebas", "--sin-sonido") == 0
    assert "de la caché" in capsys.readouterr().out


def test_decir_con_emocion_aplica_el_filtro_de_la_biblia(tmp_path, capsys):
    normal, sonidera = tmp_path / "a.wav", tmp_path / "b.wav"
    assert vtshow(tmp_path, "decir", "Saludos para toda la familia", "--sin-sonido", "--guardar", str(normal)) == 0
    assert vtshow(tmp_path, "decir", "Saludos para toda la familia", "--emocion", "sonidera", "--sin-sonido",
                  "--guardar", str(sonidera)) == 0
    assert "filtro grave_eco" in capsys.readouterr().out
    dur = lambda ruta: (lambda w: w.getnframes() / w.getframerate())(wave.open(str(ruta)))
    assert abs(dur(sonidera) - dur(normal) - 0.5) < 0.01, "la voz sonidera trae la cola de su eco"


def test_decir_con_una_emocion_que_no_existe_se_niega(tmp_path):
    with pytest.raises(SystemExit, match="no es una emoción"):
        vtshow(tmp_path, "decir", "Hola", "--emocion", "furiosa", "--sin-sonido")


def test_decir_algo_que_no_se_puede_decir_falla_con_su_motivo(tmp_path, capsys):
    assert vtshow(tmp_path, "decir", "¡¡...!!", "--sin-sonido") == 1
    assert "voz_texto_invalido" in capsys.readouterr().err


def test_con_local_no_se_usa_la_key_aunque_este(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ELEVENLABS_API_KEY", LLAVE)
    from conftest import poner_secretos
    poner_secretos(tmp_path / "datos", "pixela", {"elevenlabs_voz_id": VOZ_ID})
    assert vtshow(tmp_path, "estado", "--local") == 0
    salida = capsys.readouterr().out
    assert "voz de PRUEBAS" in salida and LLAVE not in salida and VOZ_ID not in salida


def test_probar_recorre_las_voces_del_personaje_y_guarda_los_wav(tmp_path, capsys):
    assert vtshow(tmp_path, "probar", "--sin-sonido", "--guardar", str(tmp_path / "wavs")) == 0
    salida = capsys.readouterr().out
    assert "todo salió" in salida and "sonidera (grave_eco)" in salida and "cibernetica (robotico)" in salida
    assert len(list((tmp_path / "wavs").glob("*.wav"))) == 5, "dos líneas normales y una por cada filtro"


def test_la_simulacion_con_la_voz_real_pasa_cada_linea_por_la_capa_de_voz(tmp_path):
    reloj = RelojFalso()
    n = Nucleo(datos=tmp_path / "datos", personajes_dir=RAIZ / "personajes", reloj=reloj)
    n.alta_personaje("pixela")
    servicio = ServicioVoz(Murmullo(), tmp_path / "voz", reloj=reloj, motivo="simulación")
    voz = VozReal(servicio, ReproductorFalso(reloj), reloj)
    reporte = Simulacion(n, "pixela", Escenario(duracion_ms=HORA, saludos_sonidero=2), voz=voz).correr()
    assert reporte.ok, reporte.problemas
    v = reporte.metricas["voz"]
    assert v["cortadas"] == 0 and v["tramos_de_sonidero"] == 4 and v["lineas"] > 100 and v["de_pruebas"] is True


def test_la_simulacion_nota_una_bocina_que_corta_las_frases(tmp_path):
    """Regla rota a propósito: una bocina que da por terminada cada frase a la mitad."""
    class BocinaQueCorta(ReproductorFalso):
        def iniciar(self, clave, dicho):
            super().iniciar(clave, dicho)
            inicio, fin, cortado = self._sonando[clave]
            self._sonando[clave] = (inicio, inicio + (fin - inicio) // 2, cortado)

    reloj = RelojFalso()
    n = Nucleo(datos=tmp_path / "datos", personajes_dir=RAIZ / "personajes", reloj=reloj)
    n.alta_personaje("pixela")
    voz = VozReal(ServicioVoz(Murmullo(), tmp_path / "voz", reloj=reloj), BocinaQueCorta(reloj), reloj)
    reporte = Simulacion(n, "pixela", Escenario(duracion_ms=HORA), voz=voz).correr()
    assert any("no sonaron lo que dura su audio" in x for x in reporte.problemas), reporte.problemas
