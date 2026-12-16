"""La Biblia del personaje: su personalidad por capas, nunca un solo archivo.

    personajes/<slug>/biblia/
      biblia.yaml               orden de las capas y reglas mecánicas (largo, estilo, ambiente)
      personalidad_publica.md   capa 1: autoridad máxima (misma en todos los canales)
      canon_core.md             capa 2: el núcleo corto que va SIEMPRE
      canon_stream.md           manual operativo de referencia (no se inyecta entero)
      modulos/*.md              un tema cada uno; llegan solo si el tema sale
                                (primera línea: <!-- tags: a, b, c -->)
      gustos.md                 gustos declarados; entra como un módulo más
      tarjetas.yaml             situaciones típicas, con su frecuencia en código
      ejemplos_oro.json         [{"tags": [...], "situacion": "...", "respuesta": "..."}]
      emociones.yaml            emociones válidas, filtros de voz y su candado

Cuando dos capas fijas se contradicen, manda la de más arriba en
`capas_fijas`. El armado por turno no es RAG de vectores: el corpus es
chico, y las etiquetas puntuadas contra el mensaje son más predecibles.
Los formatos de módulos y ejemplos son los mismos del Director, para
copiarlos tal cual.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

_TAGS = re.compile(r"^\s*<!--\s*tags:\s*(.*?)\s*-->", re.DOTALL)


def normalizar(texto: str) -> str:
    sin_acentos = unicodedata.normalize("NFKD", texto or "")
    sin_acentos = "".join(c for c in sin_acentos if not unicodedata.combining(c))
    return " ".join(sin_acentos.casefold().split())


# ── configuración ─────────────────────────────────────────────────

class Gustos(BaseModel):
    archivo: str = "gustos.md"
    tags: list[str] = []


class ModulosCfg(BaseModel):
    max_por_turno: int = Field(2, ge=0, le=5)
    forzados: dict[str, list[str]] = {}   # tipo de turno → módulos que siempre suman
    gustos: Gustos = Gustos()


class EjemplosCfg(BaseModel):
    archivo: str = "ejemplos_oro.json"
    max_por_turno: int = Field(3, ge=0, le=6)


class SalidaCfg(BaseModel):
    largo_maximo: int = Field(220, ge=40)
    largo_libre_con: list[str] = []        # emociones que pueden pasar del largo (p. ej. sonidera)
    max_preguntas_seguidas: int = Field(2, ge=1)
    similitud_maxima: float = Field(0.86, gt=0, le=1)
    ultimas_para_comparar: int = Field(12, ge=1)


class Patron(BaseModel):
    nombre: str
    patron: str
    largo_maximo: int | None = None        # solo cuenta si la línea mide esto o menos
    excepto_si_sigue: str | None = None    # p. ej. «padre de familia» no es slang


class AmbienteCfg(BaseModel):
    serio: str | None = None               # mensajes que apagan el humor
    chiste_prohibido_en_serio: str | None = None


MODOS_RITMO = ("tranquilo", "normal", "concurrido")


class Umbral(BaseModel):
    mensajes_por_min: float = Field(ge=0)
    espectadores: int | None = Field(None, ge=0)


class RitmoCfg(BaseModel):
    """Cuánta gente hay decide cómo se platica (ver vtshow/nucleo/ritmo.py)."""
    ventana_min: int = Field(3, ge=1, le=30)
    tranquilo: Umbral = Umbral(mensajes_por_min=3, espectadores=15)     # hasta aquí (incluido)
    concurrido: Umbral = Umbral(mensajes_por_min=10, espectadores=40)   # desde aquí
    # Líneas extra sobre lo mismo, por modo: con poca gente se desarrolla cada cosa.
    continuaciones_maximas: dict[str, int] = {"tranquilo": 3, "normal": 1, "concurrido": 0}
    continuar_dentro_de_s: int = Field(120, ge=5)
    responder_en_concurrido: int = Field(5, ge=1, le=15)                # mensajes que ve el Cerebro
    espera_maxima_s: dict[str, int | None] = {"tranquilo": None, "normal": 180, "concurrido": 60}

    @model_validator(mode="after")
    def _coherente(self):
        if self.tranquilo.mensajes_por_min >= self.concurrido.mensajes_por_min:
            raise ValueError("ritmo: el umbral de «tranquilo» debe ser menor que el de «concurrido»")
        for campo in ("espera_maxima_s", "continuaciones_maximas"):
            desconocidos = set(getattr(self, campo)) - set(MODOS_RITMO)
            if desconocidos:
                raise ValueError(f"ritmo.{campo}: modos desconocidos {sorted(desconocidos)}")
        if any(not 0 <= n <= 6 for n in self.continuaciones_maximas.values()):
            raise ValueError("ritmo.continuaciones_maximas: entre 0 y 6 por modo")
        return self


VARIABLES_IMPROVISAR = {"nombre", "nombres", "cantidad", "titulo", "artista"}


class ImprovisarCfg(BaseModel):
    """Lo que el Cerebro escribe en el momento en vez de una frase fija (ver nucleo/redacciones.py)."""
    gracia_s: float = Field(2.5, ge=0, le=10)       # cuánto espera la voz antes de usar el respaldo
    descripciones: dict[str, str] = {}             # tipo (saludo, bits, follow…) → qué decir
    saludos_en_concurrido: bool = False            # con mucha gente, los saludos van con frase


class SaludosCfg(BaseModel):
    """Volver a saludar (regla del manager, 2026-12-16: el enfoque al público es cercano)."""
    volver_a_saludar: bool = True
    ausencia_min: int = Field(20, ge=1)            # quien vuelve a escribir tras este rato sin aparecer
    entre_saludos_min: int = Field(10, ge=1)       # un «hola» otra vez, si pasó esto desde su último saludo
    max_por_persona: int = Field(3, ge=1, le=10)   # saludos por stream, contando el primero
    en_concurrido: bool = False                    # con mucha gente, solo el primer saludo es seguro
    patron: str = (r"^\W*(hola+s?|holi+s?|holis|buenas|buenos dias|buenas (tardes|noches)|wenas|que onda|"
                   r"ya (volvi|llegue|regrese|estoy aqui)|volvi|regrese|hey)\b")


class BibliaYaml(BaseModel):
    capas_fijas: list[str] = ["personalidad_publica.md", "canon_core.md"]
    modulos: ModulosCfg = ModulosCfg()
    ejemplos: EjemplosCfg = EjemplosCfg()
    salida: SalidaCfg = SalidaCfg()
    estilo: list[Patron] = []
    ambiente: AmbienteCfg = AmbienteCfg()
    ritmo: RitmoCfg = RitmoCfg()
    improvisar: ImprovisarCfg = ImprovisarCfg()
    saludos: SaludosCfg = SaludosCfg()


class Filtro(BaseModel):
    filtro: str
    degrada_a: str | None = None           # si llega muy pronto, se dice con esta emoción y sin filtro


class EmocionesYaml(BaseModel):
    validas: list[str]
    por_defecto: str = "neutral"
    por_tipo: dict[str, str] = {}          # saludo, alerta, manager, sistema → emoción
    filtros_de_voz: dict[str, Filtro] = {}
    min_lineas_entre_filtros: int = Field(12, ge=0)


class Frecuencia(BaseModel):
    max_por_sesion: int | None = Field(None, ge=0)
    min_entre_min: int | None = Field(None, ge=0)


class Disparadores(BaseModel):
    eventos: list[str] = []                # llegada, sub, bits, follow, pedido_cancion, silencio...
    tags: list[str] = []


class Tarjeta(BaseModel):
    codigo: str
    nombre: str
    disparadores: Disparadores = Disparadores()
    como: str = ""
    tono: str = ""
    no_hace: str = ""
    frecuencia: Frecuencia = Frecuencia()


class TarjetasYaml(BaseModel):
    tarjetas: list[Tarjeta] = []


# ── la Biblia cargada ─────────────────────────────────────────────

@dataclass
class Modulo:
    nombre: str
    tags: list[str]
    texto: str


@dataclass
class Ejemplo:
    tags: list[str]
    situacion: str
    respuesta: str


@dataclass
class Biblia:
    ruta: Path
    config: BibliaYaml
    capas_fijas: list[tuple[str, str]]
    modulos: list[Modulo]
    ejemplos: list[Ejemplo]
    tarjetas: list[Tarjeta]
    emociones: EmocionesYaml
    faltantes: list[str] = field(default_factory=list)   # capas declaradas que aún no existen

    def tarjeta(self, codigo: str) -> Tarjeta | None:
        return next((t for t in self.tarjetas if t.codigo == codigo), None)

    def emocion_para(self, tipo: str) -> str:
        return self.emociones.por_tipo.get(tipo, self.emociones.por_defecto)

    def filtro_de(self, emocion: str) -> Filtro | None:
        return self.emociones.filtros_de_voz.get(emocion)

    def situacion(self, senal: str, tipo: str = "reply", evento: str | None = None) -> dict:
        """Lo pertinente para UN mensaje: su tarjeta, hasta N módulos y hasta N ejemplos."""
        texto = normalizar(senal)
        puntos = lambda tags: sum(1 for t in tags if normalizar(t) and normalizar(t) in texto)

        mejor, mejor_puntos = None, 0
        for t in self.tarjetas:
            p = puntos(t.disparadores.tags) + (5 if evento and evento in t.disparadores.eventos else 0)
            if p > mejor_puntos:
                mejor, mejor_puntos = t, p

        forzados = set(self.config.modulos.forzados.get(tipo, []))
        modulos = []
        for m in self.modulos:
            p = puntos(m.tags) + (3 if m.nombre in forzados else 0)
            if p > 0:
                modulos.append((p, m))
        modulos.sort(key=lambda x: -x[0])

        ejemplos = [(puntos(e.tags), e) for e in self.ejemplos]
        ejemplos = sorted((x for x in ejemplos if x[0] > 0), key=lambda x: -x[0])
        return {
            "tarjeta": mejor.model_dump() if mejor else None,
            "modulos": [{"nombre": m.nombre, "texto": m.texto}
                        for _, m in modulos[: self.config.modulos.max_por_turno]],
            "ejemplos": [{"situacion": e.situacion, "respuesta": e.respuesta}
                         for _, e in ejemplos[: self.config.ejemplos.max_por_turno]],
        }

    def es_saludo(self, texto: str) -> bool:
        """Un mensaje que solo saluda («hola», «buenas», «ya volví»): lo responde el saludo, no el chat."""
        normal = normalizar(texto)
        m = re.search(self.config.saludos.patron, normal) if normal and "?" not in normal else None
        if m is None:
            return False
        resto = re.sub(r"[^\w\s]", " ", normal[m.end():]).split()
        return len(resto) <= 2   # «hola a todos», «ya volví», «hola, soy Ana»; «qué onda con el ska» ya es plática

    def es_serio(self, texto: str) -> bool:
        patron = self.config.ambiente.serio
        return bool(patron and re.search(patron, normalizar(texto)))


def _yaml(ruta: Path) -> dict:
    with ruta.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _modulo(ruta: Path, tags_extra: list[str] | None = None) -> Modulo:
    texto = ruta.read_text(encoding="utf-8")
    tags = list(tags_extra or [])
    m = _TAGS.match(texto)
    if m:
        tags += [t.strip() for t in m.group(1).split(",") if t.strip()]
        texto = texto[m.end():].strip()
    return Modulo(ruta.name, tags, texto.strip())


def cargar(ruta: Path) -> Biblia:
    ruta = Path(ruta)
    config = BibliaYaml(**_yaml(ruta / "biblia.yaml"))
    capas, faltantes = [], []
    for nombre in config.capas_fijas:
        archivo = ruta / nombre
        if archivo.is_file():
            capas.append((nombre, archivo.read_text(encoding="utf-8").strip()))
        else:
            faltantes.append(nombre)
    modulos = [_modulo(m) for m in sorted((ruta / "modulos").glob("*.md"))] if (ruta / "modulos").is_dir() else []
    gustos = ruta / config.modulos.gustos.archivo
    if gustos.is_file():
        modulos.append(_modulo(gustos, config.modulos.gustos.tags))
    ejemplos = []
    archivo_ej = ruta / config.ejemplos.archivo
    if archivo_ej.is_file():
        for e in json.loads(archivo_ej.read_text(encoding="utf-8")):
            ejemplos.append(Ejemplo(list(e.get("tags", [])), e["situacion"], e["respuesta"]))
    tarjetas = TarjetasYaml(**_yaml(ruta / "tarjetas.yaml")).tarjetas if (ruta / "tarjetas.yaml").is_file() else []
    return Biblia(ruta, config, capas, modulos, ejemplos, tarjetas, EmocionesYaml(**_yaml(ruta / "emociones.yaml")),
                  faltantes)


def validar(ruta: Path, expresiones_avatar: list[str]) -> list[str]:
    ruta = Path(ruta)
    problemas: list[str] = []
    for nombre in ["biblia.yaml", "canon_core.md", "emociones.yaml"]:
        if not (ruta / nombre).is_file():
            problemas.append(f"biblia/: falta {nombre}")
    if problemas:
        return problemas
    try:
        b = cargar(ruta)
    except (ValidationError, yaml.YAMLError, json.JSONDecodeError, KeyError, TypeError) as e:
        return [f"biblia/: {e}"]

    if "canon_core.md" not in b.config.capas_fijas:
        problemas.append("biblia.yaml: el núcleo (canon_core.md) debe ir en capas_fijas")
    e = b.emociones
    faltan = set(e.validas) - set(expresiones_avatar)
    if faltan:
        problemas.append(f"emociones.yaml: el avatar no tiene expresión para {sorted(faltan)}")
    for tipo, emocion in {**e.por_tipo, "por_defecto": e.por_defecto}.items():
        if emocion not in e.validas:
            problemas.append(f"emociones.yaml: «{tipo}» usa la emoción desconocida «{emocion}»")
    for emocion, f in e.filtros_de_voz.items():
        if emocion not in e.validas:
            problemas.append(f"emociones.yaml: filtro para la emoción desconocida «{emocion}»")
        if f.degrada_a and f.degrada_a not in e.validas:
            problemas.append(f"emociones.yaml: «{emocion}» degrada a la emoción desconocida «{f.degrada_a}»")
    for emocion in b.config.salida.largo_libre_con:
        if emocion not in e.validas:
            problemas.append(f"biblia.yaml: largo_libre_con usa la emoción desconocida «{emocion}»")
    nombres = {m.nombre for m in b.modulos}
    for tipo, lista in b.config.modulos.forzados.items():
        for nombre in lista:
            if nombre not in nombres and (ruta / "modulos").is_dir():
                problemas.append(f"biblia.yaml: el módulo forzado «{nombre}» ({tipo}) no existe")
    for m in b.modulos:
        if not m.tags:
            problemas.append(f"biblia/modulos/{m.nombre}: sin etiquetas (<!-- tags: … -->), nunca se elegiría")
    codigos = [t.codigo for t in b.tarjetas]
    if len(codigos) != len(set(codigos)):
        problemas.append("tarjetas.yaml: hay códigos de tarjeta repetidos")
    for p in b.config.estilo:
        for campo in ("patron", "excepto_si_sigue"):
            valor = getattr(p, campo)
            if valor:
                try:
                    re.compile(valor)
                except re.error as err:
                    problemas.append(f"biblia.yaml: el patrón «{p.nombre}» no compila: {err}")
    try:
        re.compile(b.config.saludos.patron)
    except re.error as err:
        problemas.append(f"biblia.yaml: saludos.patron no compila: {err}")
    for campo in ("serio", "chiste_prohibido_en_serio"):
        valor = getattr(b.config.ambiente, campo)
        if valor:
            try:
                re.compile(valor)
            except re.error as err:
                problemas.append(f"biblia.yaml: ambiente.{campo} no compila: {err}")
    import string
    for tipo, descripcion in b.config.improvisar.descripciones.items():
        try:
            campos = {c for _, c, _, _ in string.Formatter().parse(descripcion) if c}
        except ValueError as err:
            problemas.append(f"biblia.yaml: improvisar.descripciones.{tipo}: {err}")
            continue
        raras = campos - VARIABLES_IMPROVISAR
        if raras:
            problemas.append(f"biblia.yaml: improvisar.descripciones.{tipo} usa variables desconocidas {sorted(raras)}")
    return problemas
