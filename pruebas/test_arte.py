"""Arte: sacar las expresiones de un .pngRemix y registrarlas en el manifiesto (sin binarios en el repo)."""
import json
import shutil
import struct
import zlib

import pytest
import yaml

from vtshow.arte import remix
from vtshow.cli import main

# ── un .pngRemix mínimo, escrito con el mismo formato de Godot ────


def _png(ancho: int, alto: int) -> bytes:
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos))
    filas = b"".join(b"\x00" + b"\x00\x00\x00\x00" * ancho for _ in range(alto))
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 6, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(filas)) + trozo(b"IEND", b""))


class V2(tuple):
    pass


class Obj:
    def __init__(self, clase, props):
        self.clase, self.props = clase, props


def _var(v) -> bytes:
    def s(x: str) -> bytes:
        b = x.encode()
        return struct.pack("<I", len(b)) + b + b"\0" * (-len(b) % 4)
    if v is None:
        return struct.pack("<I", 0)
    if isinstance(v, bool):
        return struct.pack("<II", 1, int(v))
    if isinstance(v, int):
        return struct.pack("<Ii", 2, v) if -2**31 <= v < 2**31 else struct.pack("<Iq", 2 | 1 << 16, v)
    if isinstance(v, float):
        return struct.pack("<If", 3, v)
    if isinstance(v, str):
        return struct.pack("<I", 4) + s(v)
    if isinstance(v, V2):
        return struct.pack("<Iff", 5, *v)
    if isinstance(v, bytes):
        return struct.pack("<II", 29, len(v)) + v + b"\0" * (-len(v) % 4)
    if isinstance(v, Obj):
        out = struct.pack("<I", 24) + s(v.clase) + struct.pack("<I", len(v.props))
        for k, x in v.props.items():
            out += s(k) + _var(x)
        return out
    if isinstance(v, dict):
        out = struct.pack("<II", 27, len(v))
        for k, x in v.items():
            out += _var(k) + _var(x)
        return out
    if isinstance(v, list):
        return struct.pack("<II", 28, len(v)) + b"".join(_var(x) for x in v)
    raise TypeError(type(v))


def _proyecto(estados=("feliz", "bailando"), extra_estado: dict | None = None) -> dict:
    def st(visible, *, talk=None, pos=(0.0, 0.0), z=0, hframes=1, fps=1.0):
        d = {"visible": visible, "should_talk": talk is not None, "open_mouth": talk == "abierta",
             "position": V2(pos), "z_index": z, "hframes": hframes, "animation_speed": fps,
             "scale": V2((1.0, 1.0)), "rotation": 0.0, "offset": V2((0.0, 0.0)), "blend_mode": "Normal"}
        d.update(extra_estado or {}) if visible else None
        return d
    imagenes = [
        {"id": 10, "image_name": "feliz-cerrada", "runtime_texture": _png(8, 12), "sprite_sheet": False},
        {"id": 11, "image_name": "feliz-abierta", "runtime_texture": _png(8, 12), "sprite_sheet": False},
        {"id": 12, "image_name": "bailando (animacion)", "runtime_texture": _png(12, 6), "sprite_sheet": True},
        {"id": 13, "image_name": "bailando-boca-abierta", "runtime_texture": _png(2, 2), "sprite_sheet": False},
        {"id": 14, "image_name": "vieja", "runtime_texture": _png(2, 2), "sprite_sheet": False},
    ]
    sprites = [
        {"sprite_name": "feliz-cerrada", "image_id": 10, "parent_id": 0.0, "states": [st(True, talk="cerrada"), st(False)]},
        {"sprite_name": "feliz-abierta", "image_id": 11, "parent_id": 0.0, "states": [st(True, talk="abierta"), st(False)]},
        {"sprite_name": "bailando (animacion)", "image_id": 12, "parent_id": 0.0,
         "states": [st(False), st(True, pos=(4.0, -2.0), z=2, hframes=3, fps=4.0)]},
        {"sprite_name": "bailando-boca-abierta", "image_id": 13, "parent_id": 0.0,
         "states": [st(False), st(True, talk="abierta", z=1)]},
    ]
    params = {"xAmp": 10.0, "xFrq": 0.5, "yAmp": 9.0, "yFrq": 0.6}
    return {
        "version": "1.4.7",
        "sprites_array": sprites,
        "settings_dict": {"sensitivity_limit": 3.0, "volume_limit": 0.4, "volume_delay": 1.0,
                          "states": [{"current_mc_anim": "Wobble", "current_mo_anim": "Wobble",
                                      "state_param_mc": params, "state_param_mo": params} for _ in estados]},
        "input_array": [{"state_name": n, "hot_key": Obj("InputEventKey", {"keycode": 50, "ctrl_pressed": True})}
                        for n in estados],
        "image_manager_data": imagenes,
        "throwable": {},
    }


def _archivo(tmp_path, proyecto=None, nombre="Modelo-v1.pngRemix"):
    cuerpo = _var(proyecto or _proyecto())
    ruta = tmp_path / nombre
    ruta.write_bytes(struct.pack("<I", len(cuerpo)) + cuerpo)
    return ruta


# ── lectura ───────────────────────────────────────────────────────

def test_saca_estados_y_capas_con_lo_que_necesita_el_avatar(tmp_path):
    r = remix.extraer(_archivo(tmp_path), tmp_path / "salida")
    assert r["estados"] == ["feliz", "bailando"] and r["capas"] == 4 and r["avisos"] == []
    assert r["imagenes_sin_uso"] == ["vieja"]
    d = json.loads((tmp_path / "salida" / "avatar_capas.json").read_text(encoding="utf-8"))
    feliz, bailando = d["estados"]
    assert [c["se_ve"] for c in feliz["capas"]] == ["callada", "hablando"]
    anim = next(c for c in bailando["capas"] if c["cuadros"] > 1)
    assert anim["cuadros"] == 3 and anim["tamano"] == [4, 6] and anim["fps"] == 4.0 and anim["centro"] == [4.0, -2.0]
    assert [c["z"] for c in bailando["capas"]] == [1, 2], "ordenadas por z"
    assert bailando["animada"] and not feliz["animada"]
    assert feliz["movimiento"]["callada"] == {"tipo": "Wobble", "x_amp": 10.0, "x_frec": 0.5, "y_amp": 9.0, "y_frec": 0.6}
    assert d["boca"] == {"sensibilidad": 3.0, "volumen_limite": pytest.approx(0.4), "retardo": 1.0}
    capa = tmp_path / "salida" / anim["imagen"]
    assert capa.read_bytes() == _proyecto()["image_manager_data"][2]["runtime_texture"], "los PNG salen tal cual"
    assert remix.verificar(tmp_path / "salida", r["manifiesto"]) == []


def test_lo_que_el_avatar_web_no_dibuja_sale_como_aviso(tmp_path):
    r = remix.extraer(_archivo(tmp_path, _proyecto(extra_estado={"rotation": 0.5})), tmp_path / "salida")
    assert any("rotation" in a for a in r["avisos"])


@pytest.mark.parametrize("dano", ["largo", "cortado", "estados"])
def test_un_archivo_danado_no_se_lee_a_medias(tmp_path, dano):
    ruta = _archivo(tmp_path)
    datos = ruta.read_bytes()
    if dano == "largo":
        ruta.write_bytes(struct.pack("<I", len(datos)) + datos[4:])
    elif dano == "cortado":
        ruta.write_bytes(struct.pack("<I", len(datos) - 104) + datos[4:-100])
    else:
        proyecto = _proyecto()
        proyecto["input_array"].append({"state_name": "extra", "hot_key": None})
        ruta = _archivo(tmp_path, proyecto)
    with pytest.raises(remix.ModeloInvalido):
        remix.extraer(ruta, tmp_path / "salida")


# ── línea de comandos y manifiesto ────────────────────────────────

@pytest.fixture
def paquete(personajes_dir, tmp_path):
    destino = tmp_path / "pers"
    shutil.copytree(personajes_dir / "pixela", destino / "pixela")
    (destino / "pixela" / "avatar.yaml").write_text(
        "base: feliz\nestados: [feliz, bailando]\nemociones: {neutral: feliz}\n", encoding="utf-8")
    return destino


def test_extraer_y_verificar_desde_la_linea_de_comandos(tmp_path, paquete, capsys):
    modelo = _archivo(tmp_path)
    datos = tmp_path / "datos"
    assert main(["--datos", str(datos), "--personajes", str(paquete), "arte", "extraer", str(modelo),
                 "--personaje", "pixela"]) == 0
    manifiesto = yaml.safe_load((paquete / "pixela" / "arte" / "manifiesto.yaml").read_text(encoding="utf-8"))
    assert manifiesto["modelo"] == "Modelo-v1.pngRemix" and manifiesto["carpeta"] == "arte/pixela/modelo-v1"
    assert len(manifiesto["archivos"]) == 1 + 4 + 1   # el modelo, sus capas y avatar_capas.json
    assert not list((paquete / "pixela").rglob("*.png")), "ningún binario entra al paquete"
    assert main(["--datos", str(datos), "--personajes", str(paquete), "arte", "verificar", "--personaje", "pixela"]) == 0
    capa = next((datos / "arte" / "pixela" / "modelo-v1" / "capas").iterdir())
    capa.write_bytes(capa.read_bytes() + b"x")
    assert main(["--datos", str(datos), "--personajes", str(paquete), "arte", "verificar", "--personaje", "pixela"]) == 1
    assert "no coincide" in capsys.readouterr().out


def test_avisa_si_el_avatar_pide_un_estado_que_el_modelo_no_tiene(tmp_path, paquete, capsys):
    (paquete / "pixela" / "avatar.yaml").write_text("base: feliz\nestados: [feliz, bailando, normal]\n", encoding="utf-8")
    assert main(["--datos", str(tmp_path / "datos"), "--personajes", str(paquete), "arte", "extraer",
                 str(_archivo(tmp_path)), "--personaje", "pixela"]) == 1
    assert "normal" in capsys.readouterr().out


def test_el_avatar_de_pixela_coincide_con_su_manifiesto(personajes_dir):
    """Los 40 estados de avatar.yaml son los del modelo registrado en arte/manifiesto.yaml."""
    m = yaml.safe_load((personajes_dir / "pixela" / "arte" / "manifiesto.yaml").read_text(encoding="utf-8"))
    a = yaml.safe_load((personajes_dir / "pixela" / "avatar.yaml").read_text(encoding="utf-8"))
    assert m["modelo"] == a["modelo"]["archivo"]
    capas = {x["archivo"] for x in m["archivos"]}
    assert "avatar_capas.json" in capas and len(a["estados"]) == 40
    for estado in ("feliz", "sonidera", "charro grito", "cumbia pañuelo", "tomando cafe", "borracha"):
        assert estado in a["estados"]
