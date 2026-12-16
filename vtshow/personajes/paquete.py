"""Paquete de personaje: todo lo propio de una VTuber, en datos y configuración.

    personajes/<slug>/
      personaje.yaml    identidad pública, zona horaria, canales, horarios, voz
      biblia/           la personalidad por capas (ver vtshow.personajes.biblia)
      frases.yaml       plantillas de saludos, acuses, presentaciones
      limites.yaml      temas vetados, términos internos, afirmaciones prohibidas
      manager.yaml      qué puede decir del manager dentro del roleo
      escenas.yaml      nombre lógico → escena real
      avatar.yaml       expresiones y parámetros del avatar
      recetas/*.md      secciones del show

Nunca entran al paquete: secretos, datos vivos ni binarios (solo su SHA-256).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..recetas import Receta, RecetaInvalida, cargar as cargar_receta, validar as validar_receta, variables_de
from . import biblia as _biblia
from .biblia import Biblia

DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
ESCENAS_REQUERIDAS = {"EN_VIVO", "CANTO", "ESPERA", "DESPEDIDA"}
EXPRESIONES_REQUERIDAS = {"neutral", "feliz"}
RECETAS_REQUERIDAS = {"cancion", "apertura", "cierre", "sub"}

# Frase → variables que puede usar.
FRASES_REQUERIDAS: dict[str, set[str]] = {
    "saludo_uno": {"nombre"},
    "saludo_varios": {"nombres"},
    "saludo_generico": set(),
    "saludo_cumpleanos": {"nombre"},
    "sub": {"nombre"},
    "donacion": {"nombre"},
    "bits": {"nombre", "cantidad"},
    "follow": {"nombre"},
    "acuse_cancion": {"nombre", "titulo"},
    "pedir_link": {"nombre"},
    "presentacion_cancion": {"titulo", "artista", "nombre"},
    "comentario_cancion": {"titulo", "nombre"},
    "apertura": set(),
    "despedida": {"proximo"},
    "respuesta_dm": set(),
}

_SLUG = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_HORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_POSIBLES_SECRETOS = [
    re.compile(r"oauth:[a-z0-9]{20,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}"),
    re.compile(r"client_secret\s*[:=]", re.IGNORECASE),
    re.compile(r"\b[A-Fa-f0-9]{40,}\b"),
]


class Horario(BaseModel):
    dia: str
    inicio: str
    fin: str

    @field_validator("dia")
    @classmethod
    def _dia(cls, v: str) -> str:
        v = v.lower().replace("é", "e").replace("á", "a")
        if v not in DIAS:
            raise ValueError(f"día inválido: {v}")
        return v

    @field_validator("inicio", "fin")
    @classmethod
    def _hora(cls, v: str) -> str:
        if not _HORA.match(v):
            raise ValueError(f"hora inválida «{v}»; usa HH:MM")
        return v


class Voz(BaseModel):
    proveedor: str = "elevenlabs"
    modelo: str | None = None
    secreto_voz_id: str = Field(description="Nombre de la clave en el archivo de secretos")


class PersonajeYaml(BaseModel):
    slug: str
    nombre_publico: str
    zona_horaria: str
    idioma: str = "es-MX"
    canales: dict[str, str] = {}
    horarios: list[Horario] = []
    voz: Voz
    firma: str | None = None

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError("el slug va en minúsculas, sin espacios: a-z, 0-9 y guion")
        return v

    @field_validator("zona_horaria")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except ZoneInfoNotFoundError as e:
            raise ValueError(f"zona horaria desconocida: {v}") from e
        return v


class LimitesYaml(BaseModel):
    temas_vetados: list[str] = []
    terminos_internos: list[str] = []
    afirmaciones_prohibidas: list[str] = []
    ignorar_usuarios: list[str] = []
    no_negar_que_es_ia: bool = True


class ManagerYaml(BaseModel):
    alias_publico: str                  # cómo se le dice al aire
    papel: str = "manager"
    usuarios: dict[str, str] = {}       # red → usuario, para reconocerlo en el chat
    puede_decir: list[str] = []


class EscenasYaml(BaseModel):
    escenas: dict[str, str]


class AvatarYaml(BaseModel):
    expresiones: list[str]
    respiracion: dict = {}
    boca: dict = {}
    balanceo: dict = {}


@dataclass
class Paquete:
    ruta: Path
    personaje: PersonajeYaml
    biblia: Biblia
    frases: dict[str, list[str]]
    limites: LimitesYaml
    manager: ManagerYaml
    escenas: dict[str, str]
    avatar: AvatarYaml
    recetas: dict[str, Receta] = field(default_factory=dict)

    @property
    def slug(self) -> str:
        return self.personaje.slug

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.personaje.zona_horaria)

    def proximo_stream(self, ahora_ms: int) -> str:
        """Texto «el jueves a las 19:00 (hora de México)» para despedidas."""
        if not self.personaje.horarios:
            return "pronto"
        ahora = datetime.fromtimestamp(ahora_ms / 1000, self.tz)
        mejor = None
        for h in self.personaje.horarios:
            for extra in range(0, 8):
                dia = ahora.date() + timedelta(days=extra)
                if DIAS[dia.weekday()] != h.dia:
                    continue
                hh, mm = (int(x) for x in h.inicio.split(":"))
                inicio = datetime.combine(dia, time(hh, mm), self.tz)
                if inicio > ahora and (mejor is None or inicio < mejor[0]):
                    mejor = (inicio, h)
        if mejor is None:
            return "pronto"
        inicio, h = mejor
        return f"el {h.dia} a las {h.inicio}"


def _yaml(ruta: Path) -> dict:
    with ruta.open(encoding="utf-8") as f:
        contenido = yaml.safe_load(f)
    return contenido or {}


class PaqueteInvalido(ValueError):
    def __init__(self, problemas: list[str]):
        super().__init__("; ".join(problemas))
        self.problemas = problemas


def cargar(ruta: Path) -> Paquete:
    problemas = validar(ruta)
    if problemas:
        raise PaqueteInvalido(problemas)
    return _cargar_sin_validar(ruta)


def _cargar_sin_validar(ruta: Path) -> Paquete:
    personaje = PersonajeYaml(**_yaml(ruta / "personaje.yaml"))
    frases = {k: list(v) for k, v in _yaml(ruta / "frases.yaml").items()}
    recetas = {}
    for archivo in sorted((ruta / "recetas").glob("*.md")):
        recetas[archivo.stem] = cargar_receta(archivo)
    return Paquete(
        ruta=ruta,
        personaje=personaje,
        biblia=_biblia.cargar(ruta / "biblia"),
        frases=frases,
        limites=LimitesYaml(**_yaml(ruta / "limites.yaml")),
        manager=ManagerYaml(**_yaml(ruta / "manager.yaml")),
        escenas=EscenasYaml(**_yaml(ruta / "escenas.yaml")).escenas,
        avatar=AvatarYaml(**_yaml(ruta / "avatar.yaml")),
        recetas=recetas,
    )


def validar(ruta: Path) -> list[str]:
    """Todo lo que se puede revisar sin arrancar el show. Lista vacía = válido."""
    ruta = Path(ruta)
    problemas: list[str] = []
    if not ruta.is_dir():
        return [f"{ruta} no es una carpeta"]
    for nombre in ["personaje.yaml", "frases.yaml", "limites.yaml",
                   "manager.yaml", "escenas.yaml", "avatar.yaml"]:
        if not (ruta / nombre).is_file():
            problemas.append(f"falta {nombre}")
    for carpeta in ["recetas", "biblia"]:
        if not (ruta / carpeta).is_dir():
            problemas.append(f"falta la carpeta {carpeta}/")
    if problemas:
        return problemas

    modelos = {
        "personaje.yaml": PersonajeYaml, "limites.yaml": LimitesYaml, "manager.yaml": ManagerYaml,
        "escenas.yaml": EscenasYaml, "avatar.yaml": AvatarYaml,
    }
    for nombre, modelo in modelos.items():
        try:
            modelo(**_yaml(ruta / nombre))
        except (ValidationError, TypeError, yaml.YAMLError) as e:
            problemas.append(f"{nombre}: {e}")
    if problemas:
        return problemas
    expresiones = AvatarYaml(**_yaml(ruta / "avatar.yaml")).expresiones
    problemas.extend(_biblia.validar(ruta / "biblia", expresiones))
    if problemas:
        return problemas

    paquete = None
    try:
        paquete = _cargar_sin_validar(ruta)
    except RecetaInvalida as e:
        problemas.append(f"receta: {e}")
    except (yaml.YAMLError, ValueError) as e:
        problemas.append(str(e))
    if paquete is None:
        return problemas

    if paquete.slug != ruta.name:
        problemas.append(f"el slug «{paquete.slug}» no coincide con la carpeta «{ruta.name}»")

    faltan = ESCENAS_REQUERIDAS - paquete.escenas.keys()
    if faltan:
        problemas.append(f"escenas.yaml: faltan {sorted(faltan)}")
    faltan = EXPRESIONES_REQUERIDAS - set(paquete.avatar.expresiones)
    if faltan:
        problemas.append(f"avatar.yaml: faltan expresiones {sorted(faltan)}")

    for clave, permitidas in FRASES_REQUERIDAS.items():
        opciones = paquete.frases.get(clave)
        if not opciones:
            problemas.append(f"frases.yaml: falta «{clave}»")
            continue
        for frase in opciones:
            if not isinstance(frase, str):
                problemas.append(f"frases.yaml: «{clave}» tiene una opción que no es texto")
                continue
            sobran = variables_de(frase) - permitidas
            if sobran:
                problemas.append(f"frases.yaml: «{clave}» usa variables no permitidas {sorted(sobran)}")

    faltan = RECETAS_REQUERIDAS - paquete.recetas.keys()
    if faltan:
        problemas.append(f"recetas/: faltan {sorted(faltan)}")
    for receta in paquete.recetas.values():
        problemas.extend(validar_receta(receta, frases=paquete.frases, escenas=paquete.escenas,
                                        expresiones=paquete.avatar.expresiones))

    manifiesto = ruta / "arte" / "manifiesto.yaml"
    for archivo in ruta.rglob("*"):
        if archivo == manifiesto:
            continue  # sus hashes SHA-256 no son secretos
        if archivo.is_file() and archivo.suffix in {".yaml", ".yml", ".md", ".txt", ".json"}:
            texto = archivo.read_text(encoding="utf-8", errors="ignore")
            for patron in _POSIBLES_SECRETOS:
                if patron.search(texto):
                    problemas.append(f"{archivo.relative_to(ruta)}: parece contener un secreto; "
                                     "los secretos van en datos/secretos/, nunca en el paquete")
                    break
        if archivo.is_file() and archivo.suffix in {".pngRemix", ".png", ".mp3", ".wav"}:
            problemas.append(f"{archivo.relative_to(ruta)}: los binarios no van en el repo; "
                             "registra su SHA-256 en arte/manifiesto.yaml")
    if manifiesto.is_file():
        for i, item in enumerate(_yaml(manifiesto).get("archivos", []) or []):
            if not isinstance(item, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("sha256", ""))):
                problemas.append(f"arte/manifiesto.yaml: la entrada {i + 1} necesita archivo y sha256 de 64 hex")
    return problemas
