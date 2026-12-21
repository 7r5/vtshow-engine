"""El token de la cocina viene de un archivo y no de una variable de entorno de Windows (#130)."""
import os
import stat
import sys

import pytest
import yaml
from fastapi.testclient import TestClient

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.cli import main
from vtshow.cocina import token as t
from vtshow.cocina.cliente import ClienteHttp
from vtshow.cocina.pc import ConfigPC
from vtshow.cocina.revision import revisar
from vtshow.instalacion import revisar as revisar_instalacion

from cocina_comun import config

SECRETO = "vts" + "_este-token-no-puede-salir-en-ningun-mensaje-0123456789"      # partido: el escaneo de secretos del repo no lo toma por una clave


def _archivo(carpeta, contenido=SECRETO + "\n", nombre="token-cocina.txt", modo=0o600):
    ruta = carpeta / nombre
    ruta.write_bytes(contenido if isinstance(contenido, bytes) else contenido.encode("utf-8"))
    os.chmod(ruta, modo)
    return ruta


# ── de dónde sale ─────────────────────────────────────────────────

def test_un_archivo_bueno_da_el_token_sin_espacios_ni_saltos(tmp_path):
    token = t.leer_token(_archivo(tmp_path, f"  {SECRETO}\r\n"), "VTSHOW_TOKEN_COCINA", {})
    assert (token.valor, token.origen, token.problema) == (SECRETO, "archivo", None)


def test_con_bom_de_windows_powershell_tambien_se_lee(tmp_path):
    token = t.leer_token(_archivo(tmp_path, b"\xef\xbb\xbf" + SECRETO.encode()), "X", {})
    assert token.valor == SECRETO


@pytest.mark.parametrize("contenido, dice", [
    (b"", "está vacío"),
    (b"  \r\n \n", "está vacío"),
    ("a\nb".encode(), "solo el token, en una línea"),
    (f"token = {SECRETO}".encode(), "solo el token, en una línea"),
    (b"\xff\xfe" + SECRETO.encode("utf-16-le"), "UTF-16"),
    (b"\x80\x81\x82", "no es texto UTF-8"),
])
def test_un_archivo_malo_es_un_error_claro_y_nunca_trae_el_valor(tmp_path, contenido, dice):
    token = t.leer_token(_archivo(tmp_path, contenido), "X", {"X": "otro-token"})
    assert token.valor is None and dice in token.problema
    assert SECRETO not in token.problema and "otro-token" not in token.problema


def test_un_archivo_ausente_o_una_carpeta_es_un_error_y_no_cae_a_la_variable(tmp_path):
    for ruta in (tmp_path / "no-existe.txt", tmp_path):
        token = t.leer_token(ruta, "X", {"X": "el-de-la-variable"})
        assert token.valor is None and token.problema, "con archivo configurado, solo se mira el archivo"
    assert "no existe el archivo del token" in t.leer_token(tmp_path / "no-existe.txt", "X", {}).problema


def verificar_el_archivo_manda_sobre_la_variable(tmp_path):
    ruta = _archivo(tmp_path)
    token = t.leer_token(ruta, "X", {"X": "el-de-la-variable"})
    assert token.valor == SECRETO and token.origen == "archivo"
    token = t.leer_token(None, "X", {"X": "el-de-la-variable"}, archivo_cli=ruta)
    assert token.valor == SECRETO, "--token-archivo manda sobre la variable"
    otro = _archivo(tmp_path, "otro-token\n", "otro.txt")
    assert t.leer_token(ruta, "X", {}, archivo_cli=otro).valor == "otro-token", "y sobre el archivo de la configuración"
    assert t.leer_token(None, "X", {"X": "el-de-la-variable"}).origen == "entorno"
    assert t.leer_token(None, "X", {}).valor is None


def test_el_archivo_manda_sobre_la_variable(tmp_path):
    verificar_el_archivo_manda_sobre_la_variable(tmp_path)


def test_si_se_vuelve_a_leer_la_variable_antes_que_el_archivo_la_prueba_falla(tmp_path, monkeypatch):
    """Mutación: la variable gana sobre el archivo (como antes de #130)."""
    real = t.leer_token

    def variable_primero(token_archivo, token_env, entorno=None, archivo_cli=None):
        entorno = os.environ if entorno is None else entorno
        if (entorno.get(token_env) or "").strip():
            return t.Token(valor=entorno[token_env].strip(), origen="entorno")
        return real(token_archivo, token_env, entorno, archivo_cli)

    monkeypatch.setattr(t, "leer_token", variable_primero)
    with pytest.raises(AssertionError):
        verificar_el_archivo_manda_sobre_la_variable(tmp_path)


def test_sin_archivo_y_sin_variable_el_mensaje_dice_que_hacer_sin_inventar_nada():
    token = t.leer_token(None, "VTSHOW_TOKEN_COCINA", {})
    assert token.valor is None and "token_archivo" in token.problema and "VTSHOW_TOKEN_COCINA" in token.problema


def test_el_token_no_sale_en_el_repr(tmp_path):
    token = t.leer_token(_archivo(tmp_path), "X", {})
    assert SECRETO not in repr(token) and SECRETO not in str(token)


# ── la configuración ──────────────────────────────────────────────

def _yaml(tmp_path, **extra):
    base = {"api": "http://nas:8770", "script": "x.py", "trabajo": "t", "canciones": "c", "con_nombre": "n",
            "estado": "e", "guia": "g"}
    ruta = tmp_path / "cocina-pc.yaml"
    ruta.write_text(yaml.safe_dump({**base, **extra}), encoding="utf-8")
    return ruta


def test_token_archivo_relativo_se_cuenta_desde_la_carpeta_de_la_configuracion(tmp_path):
    cfg = ConfigPC.desde_yaml(_yaml(tmp_path, token_archivo="secretos/token.txt"))
    assert cfg.token_archivo == (tmp_path / "secretos" / "token.txt").resolve()
    absoluta = tmp_path / "otra" / "t.txt"
    assert ConfigPC.desde_yaml(_yaml(tmp_path, token_archivo=str(absoluta))).token_archivo == absoluta
    assert ConfigPC.desde_yaml(_yaml(tmp_path)).token_archivo is None


# ── permisos ──────────────────────────────────────────────────────

@pytest.mark.skipif(sys.platform == "win32", reason="los modos 0600/0644 son de POSIX; en Windows se revisa con icacls (prueba de abajo)")
def test_un_archivo_que_leen_otros_usuarios_se_marca_en_posix(tmp_path):
    mal = t.revisar_permisos(_archivo(tmp_path, modo=0o644))
    assert mal[0][0] == "mal" and "chmod 600" in mal[0][1]
    assert t.revisar_permisos(_archivo(tmp_path, nombre="b.txt", modo=0o600))[0][0] == "bien"


ICACLS_BIEN = """C:\\Users\\yo\\vtshow\\token.txt DESKTOP\\yo:(F)
                                  NT AUTHORITY\\SYSTEM:(F)

Successfully processed 1 files; Failed processing 0 files
"""
ICACLS_HEREDA = """C:\\Users\\yo\\vtshow\\token.txt NT AUTHORITY\\SYSTEM:(I)(F)
                                  BUILTIN\\Administrators:(I)(F)
                                  DESKTOP\\yo:(I)(F)

Successfully processed 1 files; Failed processing 0 files
"""
ICACLS_ABIERTO_ES = """C:\\Users\\yo\\vtshow\\token.txt DESKTOP\\yo:(F)
                                  BUILTIN\\Usuarios:(R)
                                  Todos:(R)

Se procesaron correctamente 1 archivos; error al procesar 0 archivos
"""


def test_el_analisis_de_icacls_distingue_lo_solo_tuyo_de_lo_heredado_y_de_los_grupos_amplios():
    ruta = "C:\\Users\\yo\\vtshow\\token.txt"
    assert t.analizar_icacls(ICACLS_BIEN, ruta) == []
    assert t.analizar_icacls(ICACLS_HEREDA, ruta) == ["hereda los permisos de la carpeta donde está"]
    abierto = t.analizar_icacls(ICACLS_ABIERTO_ES, ruta)
    assert "lo puede leer «BUILTIN\\Usuarios»" in abierto and "lo puede leer «Todos»" in abierto


def test_en_windows_los_permisos_abiertos_se_marcan_con_su_arreglo(tmp_path, monkeypatch):
    ruta = _archivo(tmp_path)
    monkeypatch.setattr(t, "ES_WINDOWS", True)
    monkeypatch.setattr(t, "_icacls", lambda r: ICACLS_HEREDA.replace("C:\\Users\\yo\\vtshow\\token.txt", str(r)))
    nivel, texto = t.revisar_permisos(ruta)[0]
    assert nivel == "mal" and "/inheritance:r" in texto and str(ruta) in texto
    monkeypatch.setattr(t, "_icacls", lambda r: ICACLS_BIEN.replace("C:\\Users\\yo\\vtshow\\token.txt", str(r)))
    assert t.revisar_permisos(ruta)[0][0] == "bien"
    monkeypatch.setattr(t, "_icacls", lambda r: None)
    assert t.revisar_permisos(ruta)[0][0] == "aviso", "si no se pueden leer, no se inventa un «bien»"


def test_icacls_se_corre_sin_ventana(tmp_path, monkeypatch):
    """La PC no debe abrir ventanas: el comando lleva las banderas de sin_ventana (vacías fuera de Windows)."""
    visto = {}

    def falso(cmd, **kw):
        visto.update(cmd=cmd, kw=kw)
        raise OSError("sin icacls")
    monkeypatch.setattr(t.subprocess, "run", falso)
    monkeypatch.setattr(t, "sin_ventana", lambda extra=0: {"creationflags": 0x08000000})
    assert t._icacls(tmp_path / "x") is None
    assert visto["cmd"][0] == "icacls" and visto["kw"]["creationflags"] == 0x08000000


# ── lo que dicen `cocina revisar`, `cocina servir` y `setup` ──────

@pytest.fixture
def pc(tmp_path, monkeypatch):
    monkeypatch.delenv("VTSHOW_TOKEN_COCINA", raising=False)
    (tmp_path / "trabajo").mkdir()
    return tmp_path


def con_api(nucleo, cliente="cocina"):
    tokens = Tokens()
    token = tokens.nuevo(cliente, ["pixela"])
    return ClienteHttp("http://nucleo.test", token, cliente=TestClient(crear_app(nucleo, tokens, programar_cada_s=None))), token


def texto(lineas):
    return "\n".join(("✓ " if ok else "✗ ") + t_ for ok, t_ in lineas)


def test_revisar_con_el_token_en_un_archivo_lo_dice_sin_el_valor_y_la_api_lo_reconoce(pc, nucleo):
    cliente, token = con_api(nucleo)
    archivo = _archivo(pc, token + "\n")
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable, token_archivo=archivo)
    todo = texto(revisar(cfg, cliente, None))
    assert f"el token se lee del archivo {archivo}" in todo
    assert "reconoce como «cocina» con alcance cocina" in todo
    assert token not in todo and "ojo: el token viene de la variable" not in todo


def test_revisar_avisa_que_la_variable_es_el_ultimo_recurso(pc, nucleo, monkeypatch):
    cliente, token = con_api(nucleo)
    monkeypatch.setenv("VTSHOW_TOKEN_COCINA", token)
    todo = texto(revisar(config(pc, yt_dlp=sys.executable, ffprobe=sys.executable), cliente, None))
    assert "ojo: el token viene de la variable VTSHOW_TOKEN_COCINA: es el último recurso" in todo
    assert token not in todo


def test_revisar_con_el_archivo_vacio_es_un_error_aunque_la_variable_exista(pc, nucleo, monkeypatch):
    monkeypatch.setenv("VTSHOW_TOKEN_COCINA", "x")
    cfg = config(pc, yt_dlp=sys.executable, ffprobe=sys.executable, token_archivo=_archivo(pc, ""))
    todo = texto(revisar(cfg, None, None))
    assert "✗ el archivo del token de la cocina está vacío" in todo and "reconoce como" not in todo


def test_cocina_servir_sin_token_dice_que_hacer_y_no_imprime_nada_secreto(pc, capsys):
    cfg = pc / "cocina-pc.yaml"
    cfg.write_text(yaml.safe_dump({"api": "http://nas:8770", "script": "x.py", "trabajo": "t", "canciones": "c",
                                   "con_nombre": "n", "estado": str(pc / "estado"), "guia": "g",
                                   "yt_dlp": "yt-dlp", "token_archivo": str(pc / "no-hay.txt")}), encoding="utf-8")
    assert main(["cocina", "servir", "--config", str(cfg), "--una-vez"]) == 2
    salida = capsys.readouterr().out
    assert "no existe el archivo del token de la cocina" in salida


def test_la_linea_de_comandos_manda_sobre_la_configuracion(pc, capsys):
    cfg = pc / "cocina-pc.yaml"
    cfg.write_text(yaml.safe_dump({"api": "http://nas:8770", "script": "x.py", "trabajo": "t", "canciones": "c",
                                   "con_nombre": "n", "estado": str(pc / "estado"), "guia": "g",
                                   "yt_dlp": "yt-dlp", "token_archivo": str(pc / "no-hay.txt")}), encoding="utf-8")
    vacio = _archivo(pc, "", "vacio.txt")
    assert main(["cocina", "servir", "--config", str(cfg), "--una-vez", "--token-archivo", str(vacio)]) == 2
    assert "está vacío" in capsys.readouterr().out


def test_setup_revisa_el_archivo_del_token_de_la_cocina(pc, tmp_path):
    datos, personajes = pc / "datos", pc / "personajes"
    datos.mkdir(), personajes.mkdir()
    cfg = _yaml(pc, token_archivo=str(pc / "no-hay.txt"))
    lineas = revisar_instalacion(datos, personajes, entorno={}, cocina_config=cfg)
    cocina = [(n, x) for n, x in lineas if x.startswith("cocina:")]
    assert ("mal", f"cocina: no existe el archivo del token de la cocina: {pc / 'no-hay.txt'}") in cocina
    archivo = _archivo(pc, modo=0o600)
    cfg = _yaml(pc, token_archivo=str(archivo))
    cocina = [(n, x) for n, x in revisar_instalacion(datos, personajes, entorno={}, cocina_config=cfg) if x.startswith("cocina:")]
    assert ("bien", f"cocina: el token se lee del archivo {archivo}") in cocina
    assert not any(SECRETO in x for _, x in cocina)
    cfg = _yaml(pc)
    cocina = [(n, x) for n, x in revisar_instalacion(datos, personajes, entorno={"VTSHOW_TOKEN_COCINA": "x"}, cocina_config=cfg)
              if x.startswith("cocina:")]
    assert any(n == "aviso" and "último recurso" in x for n, x in cocina)


def _icacls_real(ruta):
    import subprocess
    return subprocess.run(["icacls", str(ruta)], capture_output=True).stdout.decode("utf-8", errors="replace")


@pytest.mark.skipif(sys.platform != "win32", reason="icacls solo existe en Windows; en Linux se prueba con su salida de muestra (arriba)")
def test_en_windows_de_verdad_el_arreglo_documentado_deja_el_archivo_solo_del_usuario(tmp_path):
    import subprocess
    ruta = _archivo(tmp_path)
    nuevo = _icacls_real(ruta)
    antes = t.revisar_permisos(ruta)
    # Un archivo nuevo hereda los permisos de su carpeta si, y solo si, icacls los marca (I): el análisis tiene que decir lo mismo.
    assert ("(I)" in nuevo) == (antes[0][0] == "mal"), (antes, nuevo)
    subprocess.run(["icacls", str(ruta), "/inheritance:r", "/grant:r", f"{os.environ['USERNAME']}:F"],
                   check=True, capture_output=True)                  # el comando de docs/cocina-pc.md
    salida = _icacls_real(ruta)
    despues = t.revisar_permisos(ruta)
    assert despues[0][0] == "bien" and "(I)" not in salida, (despues, salida)


@pytest.mark.skipif(sys.platform != "win32", reason="icacls solo existe en Windows")
def test_en_windows_de_verdad_un_grupo_amplio_en_el_archivo_se_marca(tmp_path):
    import subprocess
    ruta = _archivo(tmp_path)
    subprocess.run(["icacls", str(ruta), "/grant", "*S-1-1-0:R"], check=True, capture_output=True)    # «Todos», por su SID: sin depender del idioma
    salida = _icacls_real(ruta)
    r = t.revisar_permisos(ruta)
    assert r[0][0] == "mal" and "lo puede leer" in r[0][1], (r, salida)
