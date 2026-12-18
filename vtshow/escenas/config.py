"""Las escenas de un personaje: qué se ve y qué suena en cada una.

    personajes/<slug>/escenas/escenario.yaml    escenas, capas, música y transición
    personajes/<slug>/escenas/manifiesto.yaml   cada archivo binario, con su SHA-256 (viven en datos/)
    personajes/<slug>/escenas/paginas/          las páginas HTML que van encima (texto: sí van en el repo)

Las coordenadas son las del lienzo de diseño (1920×1080 por defecto, las de una colección de OBS): la
página las escala a la salida. Una capa se coloca como un elemento de OBS: esquina superior izquierda en
(x, y), escala (negativa = en espejo), giro en grados sobre esa esquina; o `caja` [x, y, ancho, alto]
para que quepa entero y centrado dentro.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .medidas import medir

CARPETA = "escenas"
_SEGMENTO = re.compile(r"[A-Za-z0-9_ .()\-ÁÉÍÓÚÑáéíóúñ]+")
_CON_MEDIDAS = {"imagen", "video"}


def ruta_segura(valor: str) -> str:
    """Una ruta relativa, con «/», sin «..» ni nada que se salga de su carpeta."""
    partes = PurePosixPath(valor).parts
    if (not valor or "\\" in valor or valor.startswith("/") or ":" in valor
            or any(p in (".", "..") or not _SEGMENTO.fullmatch(p) for p in partes)
            or "/".join(partes) != valor):
        raise ValueError(f"ruta no permitida: «{valor}»")
    return valor


class _Estricto(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Lienzo(_Estricto):
    ancho: int = Field(1920, ge=320, le=7680)
    alto: int = Field(1080, ge=240, le=4320)


class Croma(_Estricto):
    """Quitar un fondo de color a una imagen, con los mismos números que el filtro de OBS (0 a 1)."""
    color: str = Field("#00ff00", pattern=r"^#[0-9a-fA-F]{6}$")
    similitud: float = Field(0.4, ge=0, le=1)
    suavidad: float = Field(0.08, gt=0, le=1)
    derrame: float = Field(0.1, gt=0, le=1)


class _Archivo(_Estricto):
    archivo: str

    @field_validator("archivo")
    @classmethod
    def _ruta(cls, v):
        return ruta_segura(v)


class _Colocada(_Estricto):
    nombre: str = ""
    x: float = 0
    y: float = 0
    escala: float | tuple[float, float] = 1.0
    rot: float = 0

    @property
    def escalas(self) -> tuple[float, float]:
        return self.escala if isinstance(self.escala, tuple) else (self.escala, self.escala)


class _Visual(_Colocada, _Archivo):
    caja: tuple[float, float, float, float] | None = None
    mezcla: Literal["normal", "suma"] = "normal"


class CapaImagen(_Visual):
    tipo: Literal["imagen"]
    croma: Croma | None = None


class CapaVideo(_Visual):
    tipo: Literal["video"]
    sonido: bool = False
    volumen: float = Field(1.0, ge=0, le=1)


class CapaPagina(_Colocada, _Archivo):
    tipo: Literal["pagina"]
    ancho: int = Field(1920, ge=1, le=7680)
    alto: int = Field(1080, ge=1, le=4320)
    persistente: bool = False      # se queda viva al cambiar de escena (una fuente de OBS que no se apaga)


class CapaChat(_Colocada):
    tipo: Literal["chat"]


class CapaAvatar(_Estricto):
    """Dónde va el avatar: pantalla = (x, y) + modelo × escala, en el lienzo de diseño."""
    tipo: Literal["avatar"]
    x: float
    y: float
    escala: float = Field(gt=0, le=10)


class CapaLetra(_Colocada):
    tipo: Literal["letra"]
    ancho: int = Field(1000, ge=100, le=7680)
    alto: int = Field(170, ge=40, le=4320)
    tam: int = Field(52, ge=8, le=200)


Capa = Annotated[CapaImagen | CapaVideo | CapaPagina | CapaChat | CapaAvatar | CapaLetra, Field(discriminator="tipo")]


class Transicion(_Archivo):
    corte_ms: int = Field(850, ge=0, le=5000)     # cuándo cambia la escena debajo del video (el «punto» del stinger)
    volumen: float = Field(1.0, ge=0, le=1)


class Lista(_Estricto):
    archivos: list[str] = Field(min_length=1)
    volumen: float = Field(1.0, ge=0, le=1)
    azar: bool = False

    @field_validator("archivos")
    @classmethod
    def _rutas(cls, v):
        return [ruta_segura(x) for x in v]


class Medio(_Archivo):
    volumen: float = Field(1.0, ge=0, le=1)


class Chat(_Archivo):
    archivo: str = "chat.html"
    ancho: int = Field(560, ge=100, le=3840)
    alto: int = Field(968, ge=100, le=4320)


class Escena(_Estricto):
    nombre: str = Field(min_length=1, max_length=100)        # como la llama escenas.yaml (y OBS)
    id: str = Field(pattern=r"^[a-z0-9-]{1,40}$")            # la de la URL: /escena/<id>
    musica: str | None = None
    capas: list[Capa] = []

    @model_validator(mode="after")
    def _una_de_cada(self):
        for tipo in ("avatar", "chat", "letra"):
            if sum(c.tipo == tipo for c in self.capas) > 1:
                raise ValueError(f"la escena «{self.nombre}» tiene dos capas «{tipo}»")
        return self


class Escenario(_Estricto):
    lienzo: Lienzo = Lienzo()
    inicial: str
    transicion: Transicion | None = None
    fuente_letra: str | None = None     # la tipografía de la letra del karaoke: un archivo del manifiesto (con su SHA-256)

    @field_validator("fuente_letra")
    @classmethod
    def _fuente(cls, v):
        return None if v is None else ruta_segura(v)
    chat: Chat = Chat()
    musica: dict[str, Lista] = {}
    medios: dict[str, Medio] = {}           # lo que piden las recetas y los efectos, por su nombre lógico
    escenas: list[Escena] = Field(min_length=1)

    @model_validator(mode="after")
    def _coherente(self):
        nombres = [e.nombre for e in self.escenas]
        ids = [e.id for e in self.escenas]
        for que, lista in (("nombre", nombres), ("id", ids)):
            repetidos = sorted({x for x in lista if lista.count(x) > 1})
            if repetidos:
                raise ValueError(f"escenas con el {que} repetido: {', '.join(repetidos)}")
        if self.inicial not in nombres:
            raise ValueError(f"la escena inicial «{self.inicial}» no existe")
        for e in self.escenas:
            if e.musica is not None and e.musica not in self.musica:
                raise ValueError(f"la escena «{e.nombre}» pide la música «{e.musica}», que no está declarada")
        return self

    def archivos(self) -> dict[str, str]:
        """Todo binario que se usa → el tipo de uso («imagen» y «video» necesitan medidas)."""
        usados: dict[str, str] = {}
        for e in self.escenas:
            for c in e.capas:
                if c.tipo in _CON_MEDIDAS:
                    usados[c.archivo] = c.tipo
        if self.transicion:
            usados[self.transicion.archivo] = "transicion"
        if self.fuente_letra:
            usados[self.fuente_letra] = "fuente"
        for lista in self.musica.values():
            usados.update({a: "audio" for a in lista.archivos})
        for m in self.medios.values():
            usados.setdefault(m.archivo, "audio")
        return usados

    def paginas(self) -> set[str]:
        usadas = {c.archivo for e in self.escenas for c in e.capas if c.tipo == "pagina"}
        if any(c.tipo == "chat" for e in self.escenas for c in e.capas):
            usadas.add(self.chat.archivo)
        return usadas


class Entrada(_Archivo):
    origen: str | None = None       # dónde está en la carpeta de la que se trae (si no, igual que `archivo`)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    ancho: int | None = Field(None, ge=1)
    alto: int | None = Field(None, ge=1)

    @field_validator("origen")
    @classmethod
    def _origen(cls, v):
        return None if v is None else ruta_segura(v)


class Manifiesto(_Estricto):
    carpeta: str
    archivos: list[Entrada] = []

    @field_validator("carpeta")
    @classmethod
    def _ruta(cls, v):
        return ruta_segura(v)

    @model_validator(mode="after")
    def _sin_repetidos(self):
        nombres = [a.archivo for a in self.archivos]
        repetidos = sorted({x for x in nombres if nombres.count(x) > 1})
        if repetidos:
            raise ValueError(f"archivos repetidos en el manifiesto: {', '.join(repetidos)}")
        return self

    def por_nombre(self) -> dict[str, Entrada]:
        return {a.archivo: a for a in self.archivos}


class EscenasIncompletas(Exception):
    def __init__(self, problemas: list[str]):
        super().__init__("; ".join(problemas))
        self.problemas = problemas


@dataclass
class Montaje:
    ruta: Path                  # personajes/<slug>/escenas
    escenario: Escenario
    manifiesto: Manifiesto

    @property
    def paginas(self) -> Path:
        return self.ruta / "paginas"

    def carpeta_arte(self, datos: Path) -> Path:
        return Path(datos) / self.manifiesto.carpeta


def _yaml(ruta: Path):
    return yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}


def hay(paquete_ruta: Path) -> bool:
    return (Path(paquete_ruta) / CARPETA / "escenario.yaml").is_file()


def cargar(paquete_ruta: Path) -> Montaje:
    ruta = Path(paquete_ruta) / CARPETA
    problemas, partes = [], {}
    for nombre, modelo in (("escenario.yaml", Escenario), ("manifiesto.yaml", Manifiesto)):
        try:
            partes[nombre] = modelo(**_yaml(ruta / nombre))
        except FileNotFoundError:
            problemas.append(f"falta escenas/{nombre}")
        except (ValidationError, TypeError, yaml.YAMLError) as e:
            problemas.append(f"escenas/{nombre}: {e}")
    if problemas:
        raise EscenasIncompletas(problemas)
    return Montaje(ruta, partes["escenario.yaml"], partes["manifiesto.yaml"])


def validar(paquete_ruta: Path, nombres_usados: dict[str, str] | None = None) -> list[str]:
    """Todo lo que se revisa sin tener el arte: que cada referencia exista. Lista vacía = válido.
    `nombres_usados` es el escenas.yaml del personaje: toda escena que el Conductor puede pedir tiene que estar."""
    try:
        m = cargar(paquete_ruta)
    except EscenasIncompletas as e:
        return e.problemas
    problemas: list[str] = []
    entradas = m.manifiesto.por_nombre()
    for archivo, uso in m.escenario.archivos().items():
        entrada = entradas.get(archivo)
        if entrada is None:
            problemas.append(f"escenas: «{archivo}» no está en el manifiesto")
        elif uso in _CON_MEDIDAS and not (entrada.ancho and entrada.alto):
            problemas.append(f"escenas/manifiesto.yaml: «{archivo}» necesita ancho y alto")
    for pagina in sorted(m.escenario.paginas()):
        if not (m.paginas / pagina).is_file():
            problemas.append(f"escenas: falta la página paginas/{pagina}")
    existentes = {e.nombre for e in m.escenario.escenas}
    for logica, nombre in (nombres_usados or {}).items():
        if nombre not in existentes:
            problemas.append(f"escenas.yaml: {logica} apunta a «{nombre}», que no está en escenas/escenario.yaml")
    return problemas


# ── el arte en datos/ ─────────────────────────────────────────────

def sha256(ruta: Path) -> str:
    h = hashlib.sha256()
    with ruta.open("rb") as f:
        while bloque := f.read(1 << 20):
            h.update(bloque)
    return h.hexdigest()


def revisar_arte(m: Montaje, datos: Path) -> list[str]:
    """Cada archivo del manifiesto está en datos/ y es exactamente el registrado."""
    carpeta = m.carpeta_arte(datos)
    problemas = []
    for a in m.manifiesto.archivos:
        ruta = carpeta / a.archivo
        if not ruta.is_file():
            problemas.append(f"falta {ruta}")
        elif ruta.stat().st_size != a.bytes or sha256(ruta) != a.sha256:
            problemas.append(f"{ruta}: no es el archivo registrado (SHA-256 distinto)")
    return problemas


def traer(m: Montaje, desde: Path, datos: Path) -> list[str]:
    """Copia a datos/ los archivos del manifiesto desde una carpeta (solo la lee). Un archivo que no coincide
    con su SHA-256 no se copia. Regresa los problemas."""
    carpeta = m.carpeta_arte(datos)
    problemas = []
    for a in m.manifiesto.archivos:
        origen = Path(desde) / (a.origen or a.archivo)
        destino = carpeta / a.archivo
        if destino.is_file() and destino.stat().st_size == a.bytes and sha256(destino) == a.sha256:
            continue
        if not origen.is_file():
            problemas.append(f"falta en el origen: {origen}")
        elif sha256(origen) != a.sha256:
            problemas.append(f"{origen}: cambió desde que se registró (SHA-256 distinto); no se copia")
        else:
            destino.parent.mkdir(parents=True, exist_ok=True)
            parcial = destino.with_name(destino.name + ".parcial")
            shutil.copyfile(origen, parcial)
            parcial.replace(destino)
    return problemas


def registrar(paquete_ruta: Path, desde: Path) -> list[str]:
    """Vuelve a calcular SHA-256, tamaño y medidas del manifiesto a partir de la carpeta de origen
    (cuando un archivo cambió a propósito). Regresa los archivos que cambiaron."""
    ruta = Path(paquete_ruta) / CARPETA / "manifiesto.yaml"
    m = Manifiesto(**_yaml(ruta))
    cambiados = []
    for a in m.archivos:
        origen = Path(desde) / (a.origen or a.archivo)
        if not origen.is_file():
            raise EscenasIncompletas([f"falta en el origen: {origen}"])
        nuevo = (sha256(origen), origen.stat().st_size)
        medidas = medir(origen) or (a.ancho, a.alto)
        if nuevo != (a.sha256, a.bytes) or medidas != (a.ancho, a.alto):
            cambiados.append(a.archivo)
            a.sha256, a.bytes = nuevo
            a.ancho, a.alto = medidas
    escribir_manifiesto(ruta, m)
    return cambiados


def escribir_manifiesto(ruta: Path, m: Manifiesto) -> None:
    lineas = [
        "# Los binarios de las escenas (imágenes, videos, música, fuentes) no van en el repo: viven en",
        "# $VTSHOW_DATOS/<carpeta>, y aquí se registra cada uno con su SHA-256. `origen` es su ruta en la carpeta",
        "# de la que se traen (`vtshow escenas traer --desde …`).",
        f"carpeta: {m.carpeta}",
        "archivos:",
    ]
    for a in m.archivos:
        campos = {k: v for k, v in a.model_dump().items() if v is not None}
        lineas.append("- " + json.dumps(campos, ensure_ascii=False))     # JSON es YAML válido, una entrada por línea
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8", newline="\n")
