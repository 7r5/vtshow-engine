"""La copia de los respaldos en la nube, cifrada (#127, destino: Google Drive): subida, verificación con cryptcheck,
retención, alarma por edad y la configuración guiada. Con `rclone` de verdad y un almacenamiento LOCAL en lugar de
Drive (el mismo `crypt` encima): lo único que no se prueba aquí es la conversación con Google, que solo se prueba en el NAS.

Sin `rclone` estas pruebas se saltan; en CI (VTSHOW_EXIGIR_RCLONE=1) fallarían si no lo hay."""
import base64
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from vtshow import nube_config, respaldo_nube
from vtshow.cli import main
from vtshow.reloj import DIA, HORA, RelojFalso
from vtshow.respaldo import respaldar, restaurar
from vtshow.respaldo_fuera import copiar_fuera
from vtshow.respaldo_fuera import ESTADO as ESTADO_PASO

from conftest import RAIZ
from test_respaldo_fuera import base

RCLONE = shutil.which("rclone")
EXIGIR = os.environ.get("VTSHOW_EXIGIR_RCLONE") == "1"
pytestmark = pytest.mark.skipif(RCLONE is None and not EXIGIR, reason="falta rclone (el CI lo instala y exige)")

CLAVE = "clave-de-prueba-que-no-es-de-nadie-0123456789"
SAL = "sal-de-prueba-que-tampoco-es-de-nadie-9876543210"


def _ocultar(clave: str) -> str:
    return subprocess.run([RCLONE, "obscure", "-"], input=clave, capture_output=True, text=True, check=True).stdout.strip()


def _entorno(tmp_path: Path, almacen: Path, **extra) -> dict:
    """Un remoto `nube:` de tipo crypt sobre una carpeta local, solo por variables de entorno (ningún archivo de configuración)."""
    return {"RCLONE_CONFIG": str(tmp_path / "no-existe.conf"), "RCLONE_CONFIG_NUBE_TYPE": "crypt",
            "RCLONE_CONFIG_NUBE_REMOTE": str(almacen), "RCLONE_CONFIG_NUBE_PASSWORD": _ocultar(CLAVE),
            "RCLONE_CONFIG_NUBE_PASSWORD2": _ocultar(SAL), **extra}


class Mundo:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.reloj = RelojFalso()
        self.datos = tmp_path / "datos"
        self.respaldos = tmp_path / "respaldos"
        self.paso = tmp_path / "paso"
        self.almacen = tmp_path / "almacen"
        self.almacen.mkdir()
        self.ejecutar = respaldo_nube.ejecutor(RCLONE, entorno=_entorno(tmp_path, self.almacen))
        self.llamadas: list[str] = []
        self.filas = 5

    def dia(self, avanzar_dias: float = 0):
        """Un día más: respaldo nuevo de las dos bases y la carpeta de paso al día (lo que haría `copia-fuera`)."""
        self.reloj.avanzar(int(avanzar_dias * DIA))
        self.filas += 1
        respaldar(base(self.datos / "anfitrion.db", 3), self.respaldos / "anfitrion", self.reloj)
        respaldar(base(self.datos / "pixela.db", self.filas), self.respaldos / "pixela", self.reloj, prefijo="pixela-nucleo")
        return copiar_fuera(self.respaldos, self.paso, self.reloj)

    def subir(self, **kw):
        def con_cuenta(argumentos):
            self.llamadas.append(argumentos[0])
            return self.ejecutar(argumentos)
        return respaldo_nube.subir(self.paso, "nube:", self.reloj, ejecutar=kw.pop("ejecutar", con_cuenta), **kw)

    def en_la_nube(self) -> list[str]:
        salida = subprocess.run([RCLONE, "lsf", "-R", "--files-only", "nube:"], capture_output=True, text=True,
                                env={**os.environ, **_entorno(self.tmp, self.almacen)}, check=True).stdout
        return sorted(l for l in salida.splitlines() if l)


@pytest.fixture
def mundo(tmp_path):
    return Mundo(tmp_path)


def test_sube_cifrado_comprueba_y_se_puede_restaurar_con_los_mismos_conteos(mundo):
    paso = mundo.dia()
    estado = mundo.subir()
    assert estado["errores"] == [] and estado["copia_ms"] == paso["ultima_copia_ms"] and len(estado["subidas"]) == 2
    assert [m for m in mundo.llamadas][:2] == ["copy", "cryptcheck"], "primero sube, luego comprueba"
    # en el almacenamiento NADA se lee: ni los nombres de las bases ni el contenido de SQLite
    crudos = [p for p in mundo.almacen.rglob("*") if p.is_file()]
    assert len(crudos) == 2
    for p in crudos:
        assert "pixela" not in str(p.relative_to(mundo.almacen)) and "anfitrion" not in str(p.relative_to(mundo.almacen)), p
        assert b"SQLite format" not in p.read_bytes() and b"fan0" not in p.read_bytes()
    # y con la clave se descifra: la restauración da los mismos conteos de filas que el origen
    assert mundo.en_la_nube() == sorted(f"{b['base']}/{b['archivo']}" for b in paso["bases"])
    restaurado = mundo.tmp / "restaurado"
    subprocess.run([RCLONE, "copy", "nube:", str(restaurado)], check=True, env={**os.environ, **_entorno(mundo.tmp, mundo.almacen)})
    for b in paso["bases"]:
        copia = restaurado / b["base"] / b["archivo"]
        destino = restaurar(copia, mundo.tmp / f"{b['base']}-listo.db")
        filas = sqlite3.connect(destino).execute("SELECT COUNT(*) FROM fans").fetchone()[0]
        assert filas == (3 if b["base"] == "anfitrion" else mundo.filas)


def test_si_la_ultima_ya_esta_subida_no_vuelve_a_subir(mundo):
    mundo.dia()
    mundo.subir()
    antes = len(mundo.llamadas)
    again = mundo.subir()
    assert again["sin_cambios"] is True and len(mundo.llamadas) == antes, "no se llamó a rclone"


def test_la_alarma_es_la_edad_de_lo_verificado_en_la_nube(mundo):
    assert respaldo_nube.revisar(mundo.paso, mundo.reloj)[0] is False, "nunca hubo subida"
    mundo.dia()
    mundo.subir()
    al_dia, texto = respaldo_nube.revisar(mundo.paso, mundo.reloj)
    assert al_dia and "al día" in texto
    mundo.reloj.avanzar(25 * HORA)
    assert respaldo_nube.revisar(mundo.paso, mundo.reloj)[0] is True
    mundo.reloj.avanzar(2 * HORA)
    al_dia, texto = respaldo_nube.revisar(mundo.paso, mundo.reloj)
    assert not al_dia and "27." in texto and "tope 26 h" in texto


def test_una_subida_que_no_cuadra_no_adelanta_la_edad_y_dice_por_que(mundo):
    primera = mundo.dia()
    mundo.subir()
    nueva = mundo.dia(avanzar_dias=1)

    def estropea_la_nube_antes_de_comprobar(argumentos):
        codigo = mundo.ejecutar(argumentos)
        if argumentos[0] == "copy":                          # alguien (o el disco) cambia un byte allá
            archivo = max((p for p in mundo.almacen.rglob("*") if p.is_file()), key=lambda p: p.stat().st_mtime)
            datos = bytearray(archivo.read_bytes())
            datos[-1] ^= 0xFF
            archivo.write_bytes(bytes(datos))
        return codigo

    estado = mundo.subir(ejecutar=estropea_la_nube_antes_de_comprobar)
    assert estado["errores"] and "cryptcheck" in estado["errores"][0]
    assert estado["copia_ms"] == primera["ultima_copia_ms"] != nueva["ultima_copia_ms"], "lo verificado sigue siendo lo de ayer"
    mundo.reloj.avanzar(27 * HORA)
    assert respaldo_nube.revisar(mundo.paso, mundo.reloj)[0] is False


def test_sin_copia_completa_de_paso_no_sube_nada(mundo):
    mundo.paso.mkdir()
    estado = mundo.subir()
    assert "no tiene una copia completa" in estado["errores"][0] and mundo.en_la_nube() == []
    assert estado["copia_ms"] is None


def test_sin_rclone_lo_dice_y_no_se_cae(mundo):
    mundo.dia()
    estado = respaldo_nube.subir(mundo.paso, "nube:", mundo.reloj, ejecutar=respaldo_nube.ejecutor("rclone-que-no-existe"))
    assert estado["errores"] and "no está `rclone-que-no-existe`" in estado["errores"][0] and estado["copia_ms"] is None


def test_la_retencion_borra_solo_lo_viejo_y_deja_siempre_las_tres_mas_nuevas(mundo):
    for dias in (0, 5, 5, 5, 5):                               # días 0, 5, 10, 15, 20
        mundo.dia(avanzar_dias=dias)
        assert mundo.subir()["errores"] == []
    nombres = mundo.en_la_nube()
    por_base: dict[str, list[str]] = {}
    for n in nombres:
        por_base.setdefault(n.split("/")[0], []).append(n)
    assert {b: len(v) for b, v in por_base.items()} == {"anfitrion": 3, "pixela": 3}, nombres
    # el más viejo que queda tiene 10 días: lo de 15 y 20 días atrás se fue, lo de 14 o menos se queda
    paso = json.loads((mundo.paso / ESTADO_PASO).read_text("utf-8"))
    assert paso["ultima_copia_ms"] == mundo.reloj.ahora()


def test_si_la_carpeta_de_paso_se_vacia_la_nube_no_se_vacia_con_ella(mundo):
    mundo.dia()
    mundo.subir()
    shutil.rmtree(mundo.paso)
    mundo.paso.mkdir()
    assert mundo.subir()["errores"] and len(mundo.en_la_nube()) == 2


def test_la_linea_de_comandos_revisa_y_sube(mundo, monkeypatch, capsys):
    mundo.dia()
    for k, v in _entorno(mundo.tmp, mundo.almacen).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("vtshow.reloj.RelojReal", lambda: mundo.reloj)         # la línea de comandos usa el reloj del mundo
    assert main(["subir-copias", "--copia", str(mundo.paso), "--rclone", RCLONE, "--revisar"]) == 1
    assert main(["subir-copias", "--copia", str(mundo.paso), "--rclone", RCLONE]) == 0
    assert "cifrados en nube:" in capsys.readouterr().out
    assert main(["subir-copias", "--copia", str(mundo.paso), "--rclone", RCLONE, "--revisar"]) == 0


# ── la configuración guiada ───────────────────────────────────────

def test_el_blob_de_rclone_pide_el_permiso_minimo():
    assert json.loads(base64.urlsafe_b64decode(nube_config.BLOB + "==")) == {"scope": "drive.file"}
    assert f'rclone authorize "drive" "{nube_config.BLOB}"' in nube_config.instrucciones_pc()


def test_el_codigo_de_google_se_valida():
    ok = {"access_token": "a", "token_type": "Bearer", "refresh_token": "r", "expiry": "2026-12-22T00:00:00Z"}
    assert nube_config._token_valido(json.dumps(ok)) == ok
    for malo in ("no es json", "[]", json.dumps({"access_token": "a"}), json.dumps({"refresh_token": "r"})):
        with pytest.raises(respaldo_nube.NubeError):
            nube_config._token_valido(malo)


def _teclas(*respuestas):
    cola = list(respuestas)
    return lambda _pregunta: cola.pop(0)


def test_las_claves_generadas_se_muestran_una_vez_y_hay_que_confirmar_que_se_guardaron():
    mostrado: list[str] = []
    # el manager «apunta» lo que se mostró y reescribe los últimos caracteres
    def oculta(pregunta):
        texto = "".join(mostrado)
        clave = next(l.split(":", 1)[1].strip() for l in texto.splitlines() if "Clave (frase)" in l)
        sal = next(l.split(":", 1)[1].strip() for l in texto.splitlines() if l.strip().startswith("Sal:"))
        return (clave if "la clave" in pregunta else sal)[-nube_config.FIN_CONFIRMACION:]
    clave, sal = nube_config.pedir_claves(oculta, _teclas("s"), mostrado.append)
    assert clave != sal and len(clave) >= 40 and clave in "".join(mostrado) and sal in "".join(mostrado)
    with pytest.raises(respaldo_nube.NubeError, match="no coincide"):
        nube_config.pedir_claves(_teclas("xxxxxx"), _teclas("s"), lambda _t: None)


def test_las_claves_tecleadas_se_piden_dos_veces_y_no_pueden_ser_cortas_ni_iguales():
    larga, otra = "a" * 24, "b" * 24
    assert nube_config.pedir_claves(_teclas(larga, larga, otra, otra), _teclas("n"), lambda _t: None) == (larga, otra)
    for respuestas in ((larga, "otra-distinta-123456789012"), ("corta", "corta"), (larga, larga, larga, larga)):
        with pytest.raises(respaldo_nube.NubeError):
            nube_config.pedir_claves(_teclas(*respuestas), _teclas("n"), lambda _t: None)


def test_el_archivo_de_configuracion_nace_0600_no_trae_las_claves_en_claro_y_rclone_lo_lee(tmp_path):
    token = {"access_token": "AT", "token_type": "Bearer", "refresh_token": "RT", "expiry": "2026-12-22T00:00:00Z"}
    texto = nube_config.texto_config(token, _ocultar(CLAVE), _ocultar(SAL))
    ruta = tmp_path / "config" / "rclone.conf"
    nube_config.escribir_privado(ruta, texto)
    assert stat.S_IMODE(ruta.stat().st_mode) == 0o600 and CLAVE not in ruta.read_text() and SAL not in ruta.read_text()
    assert "scope = drive.file" in texto and "filename_encryption = standard" in texto and "directory_name_encryption = true" in texto
    remotos = subprocess.run([RCLONE, "--config", str(ruta), "listremotes"], capture_output=True, text=True, check=True).stdout.split()
    assert remotos == ["almacen:", "nube:"]
    with pytest.raises(respaldo_nube.NubeError, match="ya existe"):
        nube_config.escribir_privado(ruta, texto)
    nube_config.escribir_privado(ruta, texto + "\n", forzar=True)


def test_configurar_de_punta_a_punta_escribe_prueba_y_no_deja_nada_en_claro(tmp_path):
    """Con un almacenamiento local en lugar de Drive: se escribe la configuración con las claves tecleadas y se corre la prueba."""
    token = json.dumps({"access_token": "AT", "token_type": "Bearer", "refresh_token": "RT", "expiry": "2026-12-22T00:00:00Z"})
    config = tmp_path / "rclone.conf"
    almacen = tmp_path / "almacen"
    almacen.mkdir()
    dicho: list[str] = []

    def con_entrada(argumentos, texto):
        r = subprocess.run([RCLONE, *argumentos], input=texto, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def con_config(ruta):
        # el remoto `nube` leído del archivo que se acaba de escribir, pero con el almacenamiento apuntando a una carpeta local
        return respaldo_nube.ejecutor(RCLONE, entorno={"RCLONE_CONFIG": str(ruta), "RCLONE_CONFIG_ALMACEN_TYPE": "alias",
                                                       "RCLONE_CONFIG_ALMACEN_REMOTE": str(almacen)})

    larga, otra = "a" * 24, "b" * 24
    codigo = nube_config.configurar(config, con_entrada, oculta=_teclas(token, larga, larga, otra, otra), visible=_teclas("n"),
                                    salida=dicho.append, ejecutar_con_config=con_config, carpeta_local=tmp_path, marca="t")
    assert codigo == 0 and config.exists() and stat.S_IMODE(config.stat().st_mode) == 0o600
    texto = "\n".join(dicho)
    assert "la nube responde y cifra" in texto and larga not in texto and otra not in texto and token not in texto
    assert larga not in config.read_text() and "RT" in config.read_text()           # el token sí va en el archivo, las claves no en claro
    assert not [p for p in almacen.rglob("*") if p.is_file()], "la prueba no deja archivos"


def test_si_la_prueba_falla_no_queda_una_configuracion_a_medias_y_la_vieja_sigue_entera(tmp_path):
    token = json.dumps({"access_token": "AT", "token_type": "Bearer", "refresh_token": "RT", "expiry": "2026-12-22T00:00:00Z"})
    config = tmp_path / "config" / "rclone.conf"

    def con_entrada(argumentos, texto):
        r = subprocess.run([RCLONE, *argumentos], input=texto, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    (tmp_path / "es-un-archivo").write_text("x")

    def sin_nube(ruta):                  # la nube no responde: el almacenamiento al que apunta el remoto cifrado no se puede ni crear
        return respaldo_nube.ejecutor(RCLONE, entorno={"RCLONE_CONFIG": str(ruta), "RCLONE_CONFIG_ALMACEN_TYPE": "alias",
                                                       "RCLONE_CONFIG_ALMACEN_REMOTE": str(tmp_path / "es-un-archivo" / "almacen")})

    larga, otra = "a" * 24, "b" * 24
    for _ in range(2):                  # sin archivo previo, y con uno previo y --forzar
        antes = config.read_text() if config.exists() else None
        if antes is None:
            config.parent.mkdir(parents=True, exist_ok=True)
        with pytest.raises(respaldo_nube.NubeError):
            nube_config.configurar(config, con_entrada, oculta=_teclas(token, larga, larga, otra, otra), visible=_teclas("n"),
                                   salida=lambda _t: None, ejecutar_con_config=sin_nube, carpeta_local=tmp_path, marca="t", forzar=True)
        assert sorted(p.name for p in config.parent.iterdir()) == (["rclone.conf"] if antes is not None else []), "sin restos de la prueba fallida"
        assert (config.read_text() if config.exists() else None) == antes
        config.write_text("[de-antes]\ntype = local\n")           # la segunda vuelta ya tiene una configuración de antes


def test_la_prueba_se_da_cuenta_si_el_cifrado_de_nombres_no_esta_activo(tmp_path):
    almacen = tmp_path / "almacen"
    almacen.mkdir()
    env = _entorno(tmp_path, almacen, RCLONE_CONFIG_NUBE_FILENAME_ENCRYPTION="off", RCLONE_CONFIG_NUBE_DIRECTORY_NAME_ENCRYPTION="false",
                   RCLONE_CONFIG_ALM_TYPE="alias", RCLONE_CONFIG_ALM_REMOTE=str(almacen))
    with pytest.raises(respaldo_nube.NubeError, match="en claro"):
        nube_config.probar(respaldo_nube.ejecutor(RCLONE, entorno=env), almacen="alm:", cifrado="nube:", carpeta_local=tmp_path, marca="t")


# ── el despliegue ─────────────────────────────────────────────────

COMPOSE = yaml.safe_load((RAIZ / "despliegue" / "compose.yaml").read_text("utf-8"))


def test_el_servicio_de_la_nube_esta_apagado_y_solo_lee_la_carpeta_de_paso():
    s = COMPOSE["services"]["copia-nube"]
    assert s["profiles"] == ["copia-nube"] and "ports" not in s
    montajes = {m["target"]: m for m in s["volumes"] if isinstance(m, dict)}
    assert montajes["/copia"]["read_only"] is True, "solo lee lo que dejó copia-fuera"
    assert montajes["/config"]["bind"]["create_host_path"] is False, "una ruta mal escrita no crea la carpeta de las claves en cualquier lado"
    assert "nube-estado:/estado" in s["volumes"] and "nube-estado" in COMPOSE["volumes"], "el estado de la subida va en su propio volumen"
    assert s["environment"]["RCLONE_CONFIG"] == "/config/rclone.conf"
    assert s["depends_on"]["copia-fuera"]["condition"] == "service_healthy"


def test_la_salud_de_la_nube_es_la_edad_de_la_ultima_copia_verificada_y_el_tope_es_26_h():
    s = COMPOSE["services"]["copia-nube"]
    cmd = [str(x) for x in s["command"]]
    prueba = [str(x) for x in s["healthcheck"]["test"]]
    assert cmd[:2] == ["vtshow", "subir-copias"] and "--cada-min" in cmd
    assert "--revisar" in prueba and prueba[prueba.index("--maximo-h") + 1] == "26"
    assert "--copia" in prueba and prueba[prueba.index("--copia") + 1] == cmd[cmd.index("--copia") + 1] == "/copia"


def test_la_imagen_de_la_nube_parte_de_la_del_nucleo_y_fija_la_version_de_rclone():
    texto = (RAIZ / "despliegue" / "Dockerfile.nube").read_text("utf-8")
    assert "ARG BASE_NUCLEO=vtshow-nucleo:" in texto and "FROM ${BASE_NUCLEO}" in texto and ":latest" not in texto
    version = [l for l in (RAIZ / "despliegue" / "rclone.version").read_text("utf-8").splitlines() if l and not l.startswith("#")]
    assert len(version) == 1 and re.fullmatch(r"1\.\d+\.\d+ [0-9a-f]{64} [0-9a-f]{64}", version[0]), "rclone va en una versión fija y con su SHA-256"
    assert "instalar_rclone.py $(grep -v '^#' /tmp/rclone.version)" in texto, "la imagen instala justo lo que fija ese archivo"
    s = COMPOSE["services"]["copia-nube"]
    assert s["build"]["dockerfile"] == "despliegue/Dockerfile.nube" and s["image"].startswith("vtshow-nucleo-nube:")


# ── el instalador de rclone de la imagen ──────────────────────────

def _instalador():
    import importlib.util
    spec = importlib.util.spec_from_file_location("instalar_rclone", RAIZ / "despliegue" / "instalar_rclone.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_el_instalador_no_instala_lo_que_no_coincide_con_su_sha256():
    import hashlib
    inst = _instalador()
    datos = b"un zip cualquiera"
    inst.verificar(datos, hashlib.sha256(datos).hexdigest())
    inst.verificar(datos, hashlib.sha256(datos).hexdigest().upper())
    with pytest.raises(SystemExit, match="no es el esperado"):
        inst.verificar(datos + b"!", hashlib.sha256(datos).hexdigest())


def test_el_instalador_saca_solo_el_binario_del_zip():
    import io
    import zipfile
    inst = _instalador()

    def zip_con(*nombres: str) -> bytes:
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for n in nombres:
                z.writestr(n, f"contenido de {n}")
        return b.getvalue()

    assert inst.binario_del_zip(zip_con("rclone-v1.68.2-linux-amd64/rclone", "rclone-v1.68.2-linux-amd64/rclone.1",
                                        "rclone-v1.68.2-linux-amd64/README.txt")) == b"contenido de rclone-v1.68.2-linux-amd64/rclone"
    with pytest.raises(SystemExit):
        inst.binario_del_zip(zip_con("x/README.txt"))
    with pytest.raises(SystemExit):
        inst.binario_del_zip(zip_con("a/rclone", "b/rclone"))
