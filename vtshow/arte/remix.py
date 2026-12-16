"""Saca las expresiones de un modelo de PNGTuber Remix (.pngRemix) como capas PNG.

El .pngRemix es un Variant de Godot 4 serializado (``var_to_bytes``) con 4 bytes de
largo al frente. Aquí solo se LEE: nada de este módulo escribe un .pngRemix.

``extraer()`` deja en el destino:

- ``capas/<nombre>.png``: cada imagen del modelo, con los bytes exactos que guardó
  Remix (no se recomprime nada);
- ``avatar_capas.json``: por estado (expresión), sus capas con centro, tamaño, z,
  cuándo se ven según la boca (siempre, callada o hablando) y sus cuadros de
  animación; su movimiento callada y hablando; y la configuración de la boca;

y regresa el manifiesto (archivo + SHA-256 + bytes) que va en
``personajes/<slug>/arte/manifiesto.yaml``. Los binarios nunca entran al repo.

Lo que el avatar web no sabe dibujar (escala, rotación, parpadeo, física, mezcla
que no sea normal…) no se ignora en silencio: sale en ``avisos``.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
import unicodedata
from dataclasses import dataclass
from pathlib import Path

FORMATO = 1


class ModeloInvalido(ValueError):
    """El archivo no es un .pngRemix que se sepa leer."""


# ── lector de Variant de Godot 4 ──────────────────────────────────

@dataclass(frozen=True)
class Objeto:
    clase: str
    propiedades: dict


class _Lector:
    def __init__(self, datos: bytes, pos: int = 0):
        self.b, self.p = datos, pos

    def _u(self, fmt: str, n: int):
        if self.p + n > len(self.b):
            raise ModeloInvalido("el archivo se corta a la mitad")
        v = struct.unpack_from(fmt, self.b, self.p)[0]
        self.p += n
        return v

    def u32(self) -> int:
        return self._u("<I", 4)

    def i32(self) -> int:
        return self._u("<i", 4)

    def i64(self) -> int:
        return self._u("<q", 8)

    def f32(self) -> float:
        return self._u("<f", 4)

    def f64(self) -> float:
        return self._u("<d", 8)

    def crudo(self, n: int) -> bytes:
        if self.p + n > len(self.b):
            raise ModeloInvalido("el archivo se corta a la mitad")
        v = self.b[self.p:self.p + n]
        self.p += n + (-n) % 4
        return bytes(v)

    def texto(self) -> str:
        return self.crudo(self.u32()).decode("utf-8")

    def _tipo_contenedor(self, k: int) -> None:
        if k == 1:
            self.u32()
        elif k in (2, 3):
            self.texto()

    def valor(self):
        h = self.u32()
        t, doble = h & 0xFFFF, bool(h & (1 << 16))
        real = self.f64 if doble else self.f32
        if t == 0:
            return None
        if t == 1:
            return bool(self.u32())
        if t == 2:
            return self.i64() if doble else self.i32()
        if t == 3:
            return real()
        if t in (4, 21, 22):          # String, StringName, NodePath (como texto)
            return self.texto()
        if t == 5:                    # Vector2
            return (real(), real())
        if t == 6:                    # Vector2i
            return (self.i32(), self.i32())
        if t == 7:                    # Rect2
            return tuple(real() for _ in range(4))
        if t == 9:                    # Vector3
            return tuple(real() for _ in range(3))
        if t == 11:                   # Transform2D
            return tuple(real() for _ in range(6))
        if t == 12:                   # Vector4
            return tuple(real() for _ in range(4))
        if t == 20:                   # Color
            return tuple(self.f32() for _ in range(4))
        if t == 24:                   # Object
            if doble:
                return Objeto("ObjectID", {"id": self.i64()})
            clase = self.texto()
            if not clase:
                return None
            props = {}
            for _ in range(self.u32()):
                nombre = self.texto()
                props[nombre] = self.valor()
            return Objeto(clase, props)
        if t == 27:                   # Dictionary (con o sin tipo)
            self._tipo_contenedor((h >> 16) & 3)
            self._tipo_contenedor((h >> 18) & 3)
            n = self.u32() & 0x7FFFFFFF
            salida = {}
            for _ in range(n):
                k = self.valor()
                salida[k if isinstance(k, (str, int, float, bool)) or k is None else repr(k)] = self.valor()
            return salida
        if t == 28:                   # Array (con o sin tipo)
            self._tipo_contenedor((h >> 16) & 3)
            n = self.u32() & 0x7FFFFFFF
            return [self.valor() for _ in range(n)]
        if t == 29:                   # PackedByteArray
            return self.crudo(self.u32())
        if t == 30:
            return [self.i32() for _ in range(self.u32())]
        if t == 31:
            return [self.i64() for _ in range(self.u32())]
        if t == 32:
            return [self.f32() for _ in range(self.u32())]
        if t == 33:
            return [self.f64() for _ in range(self.u32())]
        if t == 34:
            return [self.texto() for _ in range(self.u32())]
        raise ModeloInvalido(f"tipo de Godot que no se sabe leer: {t} (byte {self.p - 4})")


def leer(datos: bytes) -> dict:
    """El proyecto completo como dict de Python. Revisa que se lea todo, sin bytes de más."""
    if len(datos) < 8:
        raise ModeloInvalido("archivo demasiado chico")
    largo = struct.unpack_from("<I", datos, 0)[0]
    if largo + 4 != len(datos):
        raise ModeloInvalido("el largo del encabezado no coincide con el archivo")
    lector = _Lector(datos, 4)
    proyecto = lector.valor()
    if lector.p != len(datos):
        raise ModeloInvalido("sobran bytes después del proyecto")
    if not isinstance(proyecto, dict):
        raise ModeloInvalido("el proyecto no es un diccionario")
    for clave in ("sprites_array", "settings_dict", "input_array", "image_manager_data"):
        if clave not in proyecto:
            raise ModeloInvalido(f"no es un proyecto de PNGTuber Remix: falta «{clave}»")
    return proyecto


# ── expresiones ───────────────────────────────────────────────────

_PNG = b"\x89PNG\r\n\x1a\n"
# Lo que el avatar web dibuja: si un estado usa otra cosa, sale un aviso.
_NEUTROS = {
    "scale": (1.0, 1.0), "rotation": 0.0, "offset": (0.0, 0.0), "blend_mode": "Normal", "should_blink": False,
    "clip": 0, "physics": False, "rainbow": False, "fade": False, "one_shot": False, "vframes": 1,
    "non_animated_sheet": False, "tint": (1.0, 1.0, 1.0, 1.0), "colored": (1.0, 1.0, 1.0, 1.0),
}


def _tamano_png(datos: bytes) -> tuple[int, int]:
    if datos[:8] != _PNG or datos[12:16] != b"IHDR":
        raise ModeloInvalido("una imagen del modelo no es PNG")
    return struct.unpack(">II", datos[16:24])


def _nombre_archivo(nombre: str, usados: set[str]) -> str:
    base = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-") or "capa"
    candidato, n = base, 2
    while candidato in usados:
        candidato, n = f"{base}-{n}", n + 1
    usados.add(candidato)
    return f"{candidato}.png"


def _r(x) -> float:
    """Los valores de Remix son de interfaz: 4 decimales bastan (y quitan el ruido de float32)."""
    return round(float(x or 0), 4)


def _movimiento(params: dict, tipo: str) -> dict:
    return {"tipo": tipo, "x_amp": _r(params.get("xAmp")), "x_frec": _r(params.get("xFrq")),
            "y_amp": _r(params.get("yAmp")), "y_frec": _r(params.get("yFrq"))}


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def describir(proyecto: dict) -> tuple[dict, dict[str, bytes]]:
    """(descripción de estados y capas, {ruta relativa: bytes PNG}). No toca el disco."""
    imagenes: dict = {}
    usados: set[str] = set()
    for img in proyecto["image_manager_data"]:
        datos = img.get("runtime_texture")
        if not isinstance(datos, (bytes, bytearray)):
            raise ModeloInvalido(f"la imagen «{img.get('image_name')}» no trae su PNG")
        ancho, alto = _tamano_png(datos)
        imagenes[img["id"]] = {"ruta": f"capas/{_nombre_archivo(str(img['image_name']), usados)}",
                               "datos": bytes(datos), "ancho": ancho, "alto": alto,
                               "hoja": bool(img.get("sprite_sheet")), "nombre": img["image_name"]}

    nombres = [str(x["state_name"]) for x in proyecto["input_array"]]
    ajustes = proyecto["settings_dict"]["states"]
    sprites = proyecto["sprites_array"]
    if len(ajustes) != len(nombres) or any(len(sp["states"]) != len(nombres) for sp in sprites):
        raise ModeloInvalido("el número de estados no cuadra entre sprites, ajustes y teclas")
    if len(set(nombres)) != len(nombres):
        raise ModeloInvalido("hay dos estados con el mismo nombre")

    avisos: list[str] = []
    usadas: set = set()
    estados = []
    for i, nombre in enumerate(nombres):
        capas = []
        for sp in sprites:
            st = sp["states"][i]
            if not st.get("visible"):
                continue
            if float(sp.get("parent_id") or 0) != 0:
                avisos.append(f"{nombre}: «{sp['sprite_name']}» cuelga de otra capa (no soportado)")
            img = imagenes.get(sp["image_id"])
            if img is None:
                raise ModeloInvalido(f"{nombre}: «{sp['sprite_name']}» apunta a una imagen que no existe")
            usadas.add(sp["image_id"])
            for clave, neutro in _NEUTROS.items():
                v = st.get(clave, neutro)
                if isinstance(neutro, tuple) and isinstance(v, (tuple, list)):
                    distinto = any(abs(float(a) - float(b)) > 1e-6 for a, b in zip(v, neutro))
                else:
                    distinto = v != neutro
                if distinto:
                    avisos.append(f"{nombre}: «{sp['sprite_name']}» usa {clave}={v!r} (el avatar web no lo dibuja)")
            cuadros = int(st.get("hframes") or 1)
            if cuadros > 1 and img["ancho"] % cuadros:
                avisos.append(f"{nombre}: «{sp['sprite_name']}» mide {img['ancho']} px y no se divide en {cuadros} cuadros")
            pos = st.get("position") or (0.0, 0.0)
            habla = "siempre" if not st.get("should_talk") else ("hablando" if st.get("open_mouth") else "callada")
            capas.append({"imagen": img["ruta"], "nombre": sp["sprite_name"],
                          "centro": [_r(pos[0]), _r(pos[1])], "tamano": [img["ancho"] // cuadros, img["alto"]],
                          "z": int(st.get("z_index") or 0), "se_ve": habla,
                          "cuadros": cuadros, "fps": _r(st.get("animation_speed") or 1)})
        capas.sort(key=lambda c: c["z"])   # sort estable: a igual z, el orden del modelo
        if not capas:
            avisos.append(f"{nombre}: no tiene ninguna capa visible")
        elif not any(c["se_ve"] == "hablando" for c in capas):
            avisos.append(f"{nombre}: al hablar no cambia nada (no tiene capa de boca abierta)")
        aj = ajustes[i]
        estados.append({
            "indice": i, "nombre": nombre,
            "animada": any(c["cuadros"] > 1 for c in capas),
            "movimiento": {"callada": _movimiento(aj.get("state_param_mc") or {}, str(aj.get("current_mc_anim"))),
                           "hablando": _movimiento(aj.get("state_param_mo") or {}, str(aj.get("current_mo_anim")))},
            "capas": capas,
        })

    sin_uso = sorted(str(img["nombre"]) for iid, img in imagenes.items() if iid not in usadas)
    s = proyecto["settings_dict"]
    descripcion = {
        "formato": FORMATO,
        "version_remix": str(proyecto.get("version", "")),
        "boca": {"sensibilidad": _r(s.get("sensitivity_limit")), "volumen_limite": _r(s.get("volume_limit")),
                 "retardo": _r(s.get("volume_delay"))},
        "estados": estados,
        "imagenes_sin_uso": sin_uso,
        "avisos": avisos,
    }
    archivos = {img["ruta"]: img["datos"] for iid, img in imagenes.items() if iid in usadas}
    return descripcion, archivos


def extraer(origen: Path, destino: Path) -> dict:
    """Escribe capas/*.png y avatar_capas.json en `destino`. Regresa el resumen con el manifiesto."""
    datos = Path(origen).read_bytes()
    descripcion, archivos = describir(leer(datos))
    descripcion["origen"] = {"archivo": Path(origen).name, "sha256": _sha(datos), "bytes": len(datos)}
    destino = Path(destino)
    (destino / "capas").mkdir(parents=True, exist_ok=True)
    manifiesto = [{"archivo": Path(origen).name, "sha256": _sha(datos), "bytes": len(datos), "uso": "modelo fuente"}]
    for ruta, png in sorted(archivos.items()):
        (destino / ruta).write_bytes(png)
        manifiesto.append({"archivo": ruta, "sha256": _sha(png), "bytes": len(png)})
    json_bytes = (json.dumps(descripcion, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    (destino / "avatar_capas.json").write_bytes(json_bytes)
    manifiesto.append({"archivo": "avatar_capas.json", "sha256": _sha(json_bytes), "bytes": len(json_bytes)})
    return {"estados": [e["nombre"] for e in descripcion["estados"]], "capas": len(archivos),
            "avisos": descripcion["avisos"], "imagenes_sin_uso": descripcion["imagenes_sin_uso"],
            "manifiesto": manifiesto}


def verificar(destino: Path, manifiesto: list[dict]) -> list[str]:
    """Lo que no coincide entre los archivos en disco y el manifiesto (vacío = todo bien)."""
    problemas = []
    for item in manifiesto:
        if item.get("uso") == "modelo fuente":
            continue
        ruta = Path(destino) / item["archivo"]
        if not ruta.is_file():
            problemas.append(f"falta {item['archivo']}")
        elif _sha(ruta.read_bytes()) != item["sha256"]:
            problemas.append(f"{item['archivo']} no coincide con su SHA-256")
    return problemas
