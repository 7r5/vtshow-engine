"""Paquete de personaje: todo lo propio de una VTuber, en datos y configuración.

    personajes/<slug>/
      personaje.yaml    identidad pública, zona horaria, canales, horarios, voz
      biblia/           la personalidad por capas (ver vtshow.personajes.biblia)
      frases.yaml       plantillas de saludos, acuses, presentaciones
      limites.yaml      temas vetados, términos internos, afirmaciones prohibidas
      manager.yaml      qué puede decir del manager dentro del roleo
      escenas.yaml      nombre lógico → escena real
      escenas/          (opcional) las escenas web: escenario.yaml, manifiesto.yaml y paginas/
      avatar.yaml       expresiones y parámetros del avatar
      chat.yaml         (opcional) lo que escribe en el chat: links de sus redes y candados
      canto.yaml        (opcional) cómo canta: expresiones por género, balanceo, voz guía
      cerebro.yaml      (opcional) el LLM: modelo, precios, presupuesto, memoria de streams
      comunidad.yaml    (opcional) la fórmula del ranking de fans: pesos y niveles
      recetas/*.md      secciones del show

Nunca entran al paquete: secretos, datos vivos ni binarios (solo su SHA-256).
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, ValidationInfo, field_validator,
                      model_validator)

from ..errores import Rechazado
from ..escenas import config as _escenas
from ..recetas import Receta, RecetaInvalida, cargar as cargar_receta, validar as validar_receta, variables_de
from ..voz import filtros as _filtros_de_voz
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
    "sub": {"nombre", "cantidad"},
    "sub_regalo": {"nombre", "cantidad"},
    "donacion": {"nombre", "cantidad"},
    "bits": {"nombre", "cantidad"},
    "follow": {"nombre"},
    "acuse_cancion": {"nombre", "titulo"},
    "pedir_link": {"nombre"},
    "cancion_ya_pedida": {"nombre", "titulo"},
    "cancion_ya_cantada": {"nombre", "titulo"},
    "pedidos_de_mas": {"nombre"},
    "presentacion_cancion": {"titulo", "artista", "nombre"},
    "comentario_cancion": {"titulo", "nombre"},
    "apertura": set(),
    "despedida": {"proximo"},
    "respuesta_dm": set(),
}

# Frases opcionales: no se exigen (un personaje sin ellas registra el evento
# sin alerta hablada), pero si existen sus variables SÍ se validan. Sin esto,
# una variable mal escrita (p. ej. `{viewers}` en `raid`) pasaba `validar` y
# reventaba con KeyError al formatear la frase en vivo, en plena raid.
FRASES_OPCIONALES: dict[str, set[str]] = {
    "raid": {"nombre", "cantidad"},
    "canje": {"nombre"},
}

_SLUG = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_HORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# Lo que nunca entra al repo dentro de un paquete: va en datos/, con su SHA-256 en un manifiesto.
_BINARIOS = {".pngremix", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp3", ".wav", ".ogg", ".mp4", ".webm",
             ".mov", ".woff", ".woff2", ".ttf", ".otf", ".zip"}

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


class AjustesVoz(BaseModel):
    """Los ajustes de la voz en ElevenLabs. Sin ellos vale lo que la voz trae guardado allá."""
    estabilidad: float = Field(0.5, ge=0, le=1)
    similitud: float = Field(0.75, ge=0, le=1)
    estilo: float = Field(0.0, ge=0, le=1)
    potenciar_hablante: bool = True
    velocidad: float = Field(1.0, ge=0.7, le=1.2)


class Voz(BaseModel):
    proveedor: Literal["elevenlabs", "local"] = "elevenlabs"   # sin key de ElevenLabs suena la local de pruebas
    modelo: str | None = None
    secreto_voz_id: str = Field(description="Nombre de la clave en el archivo de secretos")
    ajustes: AjustesVoz | None = None
    pronunciaciones: dict[str, str] = {}      # «como está escrito» → «como se dice»; se aplica antes de sintetizar
    # Tope duro del Núcleo para lo que le pide precalentar quien NO es el Conductor (el Cerebro): letras por hora.
    # Lo que pasa del tope no se sintetiza (suena igual, solo que se sintetiza al decirlo). Ver docs/decisiones.md.
    precalentar_max_caracteres_hora: int = Field(30_000, ge=1)
    # Tope de la caché de audio en el disco del Núcleo, en MB (0 = sin tope). Se poda lo menos usado, nunca lo de la
    # última hora. VTSHOW_VOZ_CACHE_MAX_MB lo cambia sin tocar el paquete. Ver docs/decisiones.md (#128).
    cache_max_mb: int = Field(2048, ge=0)

    @field_validator("pronunciaciones")
    @classmethod
    def _pronunciaciones(cls, v: dict[str, str]) -> dict[str, str]:
        for escrito, dicho in v.items():
            if not str(escrito).strip() or not str(dicho).strip():
                raise ValueError("cada pronunciación necesita lo escrito y cómo se dice, sin dejarlos vacíos")
        return v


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


REDES_DE_CHAT = {"twitch", "youtube"}
LARGO_CHAT = {"twitch": 500, "youtube": 200}
_CLAVE_ENLACE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class Enlace(BaseModel):
    etiqueta: str = Field(min_length=1, max_length=80)
    url: str
    palabras: list[str] = []            # si lo que dice las menciona, el link se pega solo en el chat

    @field_validator("url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not re.fullmatch(r"https://[^\s]+", v):
            raise ValueError(f"el link «{v}» debe ser https y sin espacios")
        return v


class ChatYaml(BaseModel):
    """Lo que el personaje escribe en el chat como la cuenta del canal."""
    redes: list[str] = ["twitch"]
    formato_enlace: str = "{etiqueta} 💜 {url}"
    min_entre_enlaces_s: int = Field(180, ge=0)      # candado del Director: un link cada 3 min
    mismo_enlace_cada_min: int = Field(15, ge=0)
    min_entre_mensajes_ms: int = Field(1500, ge=0)   # ritmo de envío por red
    caducidad_s: int = Field(120, ge=10)             # lo que no salió en 2 min ya no se manda
    enlaces: dict[str, Enlace] = {}

    @field_validator("redes")
    @classmethod
    def _redes(cls, v: list[str]) -> list[str]:
        raras = set(v) - REDES_DE_CHAT
        if raras:
            raise ValueError(f"redes de chat desconocidas {sorted(raras)}; usa {sorted(REDES_DE_CHAT)}")
        return v

    @property
    def largo_maximo(self) -> int:
        return min((LARGO_CHAT[r] for r in self.redes), default=500)

    def texto_enlace(self, clave: str) -> str:
        e = self.enlaces[clave]
        return self.formato_enlace.format(etiqueta=e.etiqueta, url=e.url)


class PerfilBalanceo(BaseModel):
    amplitud_px: float = Field(12, ge=0, le=80)      # de lado a lado
    rebote_px: float = Field(4, ge=0, le=40)         # arriba y abajo
    golpes_por_tiempo: float = Field(1, gt=0, le=4)  # vaivenes por cada tiempo del compás


class CantoYaml(BaseModel):
    """Cómo canta el personaje (portado de canto_vivo.py del sistema actual)."""
    expresion_final: str = "feliz"                   # al terminar de cantar, verificada
    cada_expresion_s: float = Field(14, ge=3, le=120)
    rotacion: dict[str, list[str]] = {"sin_sombrero": ["feliz"]}
    alias_genero: dict[str, str] = {}                # como viene el género → clave de `rotacion`
    balanceo: dict[str, PerfilBalanceo] = {"por_defecto": PerfilBalanceo()}
    guia_adelanto_ms: int = Field(0, ge=-2000, le=2000)   # solo para canciones SIN envolvente (guía tocada aparte)
    boca_adelanto_ms: int = Field(0, ge=-500, le=500)      # ajuste fino de la envolvente (retardo del códec, etc.)
    fin_sostenido_ms: int = Field(2000, ge=0, le=10000)
    deriva_maxima_ms: int = Field(80, ge=10, le=1000)

    @model_validator(mode="after")
    def _coherente(self):
        if not self.rotacion.get("sin_sombrero"):
            raise ValueError("canto.yaml: «rotacion» necesita «sin_sombrero» (lo que se usa sin género conocido)")
        vacias = [g for g, lista in self.rotacion.items() if not lista]
        if vacias:
            raise ValueError(f"canto.yaml: rotaciones vacías {vacias}")
        raros = {a: g for a, g in self.alias_genero.items() if g not in self.rotacion}
        if raros:
            raise ValueError(f"canto.yaml: alias a géneros sin rotación {raros}")
        if "por_defecto" not in self.balanceo:
            raise ValueError("canto.yaml: «balanceo» necesita «por_defecto»")
        return self

    def expresiones(self) -> set[str]:
        return {e for lista in self.rotacion.values() for e in lista} | \
            {k for k in self.balanceo if k != "por_defecto"} | {self.expresion_final}


RAZONAMIENTOS = {"none", "low", "medium", "high", "xhigh", "max"}
# Meta: sin `reasoning_effort` el valor por defecto es «max» (lento y caro) y «none» da 400 en un modelo que razona.
# Por eso con Meta siempre va uno explícito, y «none» o null no pasan.
RAZONAMIENTOS_META = {"minimal", "low", "medium", "high", "xhigh", "max"}
PROVEEDORES = ("openai", "meta")


class Precio(BaseModel):
    """Lo que cobra el modelo. Se copia de la página de precios de OpenAI; el código no lo adivina."""
    entrada: float = Field(ge=0)          # USD por millón de tokens de entrada
    cacheada: float = Field(ge=0)         # entrada que ya estaba en la caché del prompt
    salida: float = Field(ge=0)           # incluye los tokens de razonamiento
    # La entrada que se ESCRIBE en la caché del prompt. OpenAI (gpt-6-luna) la cobra a 1.25× la normal con la vida por
    # defecto de 30 min (#36). Si el yaml no la pone vale 1.25× la entrada: un paquete escrito antes de que existiera este
    # campo no subestima el gasto, y un proveedor que no reporta escrituras (Meta) no se ve afectado.
    escritura: float | None = Field(None, ge=0)

    @model_validator(mode="after")
    def _cacheada_no_cuesta_mas(self):
        if self.cacheada > self.entrada:
            raise ValueError("la entrada cacheada no puede costar más que la normal")
        if self.escritura is None:
            self.escritura = round(self.entrada * 1.25, 10)
        return self


class PresupuestoYaml(BaseModel):
    """Topes duros del gasto en el LLM. Se cuentan en la base del personaje: reiniciar no los borra."""
    diario_usd: float = Field(1.0, gt=0)
    mensual_usd: float = Field(15.0, gt=0)
    llamadas_por_minuto: int = Field(15, ge=1)       # cada intento HTTP cuenta, también los fallidos
    llamadas_por_hora: int = Field(500, ge=1)
    tokens_entrada_max: int = Field(16_000, ge=500)  # un prompt más grande no se manda
    alarma_en: float = Field(0.8, gt=0, lt=1)        # avisa al manager al llegar a esta fracción

    @model_validator(mode="after")
    def _coherente(self):
        if self.diario_usd > self.mensual_usd:
            raise ValueError("cerebro.yaml: el tope diario no puede pasar del mensual")
        if self.llamadas_por_minuto > self.llamadas_por_hora:
            raise ValueError("cerebro.yaml: las llamadas por minuto no pueden pasar de las de la hora")
        return self


class CortaCircuitoYaml(BaseModel):
    """Si OpenAI falla seguido, se deja de llamar un rato (y cada vez más) en vez de insistir."""
    fallas_seguidas: int = Field(4, ge=1)
    pausa_s: int = Field(60, ge=1)
    pausa_maxima_s: int = Field(900, ge=1)


class PrecalentarVozYaml(BaseModel):
    """Que el Cerebro deje listo el audio de cada línea que el Núcleo acepta, antes de que la voz llegue a ella.

    Solo adelanta lo que de todos modos se iba a pagar al decirla, así que lo único que puede costar de más es una
    línea aceptada que nunca se llegue a decir. Por eso tiene sus propios topes (además del tope duro del Núcleo) y su
    corta-circuito, y nada de esto detiene al Cerebro: precalentar es una ayuda, no un paso."""
    activo: bool = True
    lineas_por_hora: int = Field(120, ge=1)
    caracteres_por_hora: int = Field(15_000, ge=1)
    cola_max: int = Field(8, ge=1, le=100)            # lo que espera su turno; lo que sobra se descarta
    fallas_seguidas: int = Field(3, ge=1)
    pausa_s: int = Field(120, ge=1)
    pausa_maxima_s: int = Field(1_800, ge=1)

    @model_validator(mode="after")
    def _coherente(self):
        if self.pausa_maxima_s < self.pausa_s:
            raise ValueError("cerebro.yaml, voz: la pausa máxima no puede ser menor que la inicial")
        return self


class MemoriaYaml(BaseModel):
    """Memoria de streams y de fans: qué se importa, cuándo se consulta y cuánto le llega al LLM."""
    activa: bool = True
    tipos: list[str] = ["stream"]             # «stream», «bitacora»; el canon ya vive en la Biblia
    k: int = Field(3, ge=0, le=8)             # recuerdos por turno, como máximo
    largo_fragmento: int = Field(700, ge=200, le=3000)
    largo_total: int = Field(1800, ge=200, le=6000)
    coincidencias_minimas: int = Field(2, ge=1, le=6)   # palabras del mensaje que debe tener el recuerdo
    por_persona: bool = True                  # lo que pasó con quien escribe, si su nombre está en la memoria
    nombre_minimo: int = Field(4, ge=2)       # nombres más cortos dan coincidencias falsas
    disparadores: list[str] = [               # lo que «huele a recuerdo» (sobre el texto sin acentos)
        r"te acuerdas|te acordas|recuerdas|te recuerdas|te acuerdes",
        r"\bayer\b|anoche|antier|la semana pasada|el otro dia|la otra vez|aquella vez|esa vez",
        r"la ultima vez|stream (?:pasado|anterior|de ayer)|el stream de",
        r"cuando (?:hiciste|cantaste|dijiste|jugaste|estuvo|vino)|la primera vez",
    ]
    excluir: list[str] = [                    # un fragmento con esto no se importa nunca
        r"\bDMs?\b", r"mensajes? directos?", r"mensajes? privados?",
        r"contrase[ñn]a|password|token|api[ _-]?key|sk-[A-Za-z0-9_-]{8,}",
    ]

    @field_validator("tipos")
    @classmethod
    def _tipos(cls, v: list[str]) -> list[str]:
        raros = set(v) - {"stream", "bitacora"}
        if raros:
            raise ValueError(f"tipos de memoria desconocidos {sorted(raros)}; usa «stream» o «bitacora»")
        return v

    @field_validator("disparadores", "excluir")
    @classmethod
    def _regex(cls, v: list[str]) -> list[str]:
        for patron in v:
            try:
                re.compile(patron)
            except re.error as e:
                raise ValueError(f"expresión regular inválida «{patron}»: {e}") from e
        return v


class PerfilYaml(BaseModel):
    """Una forma de armar el Cerebro: con qué proveedor, qué modelo y cuánto razona. Lo que no pone, lo hereda de
    arriba. Un nombre mal escrito es un error (con Meta, un `razonamiento` perdido sería el máximo, el más caro)."""
    model_config = ConfigDict(extra="forbid")
    proveedor: Literal["openai", "meta"]
    modelo: str
    razonamiento: str | None = None
    temperatura: float | None = Field(None, ge=0, le=2)
    max_salida_tokens: int | None = Field(None, ge=50, le=4000)
    espera_max_s: float | None = Field(None, gt=0, le=120)


class CerebroYaml(BaseModel):
    """El LLM del personaje. Sin precio para el modelo no arranca: nunca se gasta a ciegas.

    `perfil` elige entre las formas de `perfiles` (p. ej. «gpt» u «ember»): sus campos pasan por encima de los de
    arriba, y lo que se lee en todo el sistema (`modelo`, `proveedor`, `razonamiento`...) ya es lo elegido.
    Cambiar de LLM es cambiar esa palabra y reiniciar el Cerebro; probar el otro sin tocar nada es
    `vtshow cerebro probar --perfil ember`."""
    proveedor: Literal["openai", "meta"] = "openai"
    modelo: str = "gpt-6-luna"
    razonamiento: str | None = "low"          # reasoning.effort; null = no se manda (con Meta siempre va uno)
    temperatura: float | None = Field(None, ge=0, le=2)   # null = no se manda (hay modelos que no la aceptan)
    max_salida_tokens: int = Field(500, ge=50, le=4000)
    espera_max_s: float = Field(20, gt=0, le=120)
    intentos_por_mensaje: int = Field(2, ge=1, le=4)  # llamadas al LLM por el mismo grupo de mensajes
    tema_cada_min: int = Field(10, ge=1)              # con el mismo tema del manager y sin chat
    poll_s: float = Field(3, ge=0.5, le=60)
    perfil: str | None = None                         # cuál de `perfiles` está en uso (null = los campos de arriba)
    perfiles: dict[str, PerfilYaml] = {}
    precios_al: str = "2026-12-22"
    precios: dict[str, Precio] = {
        "gpt-6-luna": Precio(entrada=0.10, cacheada=0.01, escritura=0.125, salida=0.50),
        "gpt-4o-mini": Precio(entrada=0.15, cacheada=0.075, salida=0.60),
        "muse-ember-1.1": Precio(entrada=0.07, cacheada=0.002, salida=0.35),
        "muse-ember-1.0": Precio(entrada=0.10, cacheada=0.004, salida=0.50),
    }
    presupuesto: PresupuestoYaml = PresupuestoYaml()
    corta_circuito: CortaCircuitoYaml = CortaCircuitoYaml()
    voz: PrecalentarVozYaml = PrecalentarVozYaml()    # precalentar el audio de cada línea aceptada
    memoria: MemoriaYaml = MemoriaYaml()

    _crudo: dict = PrivateAttr(default_factory=dict)  # lo que había en el archivo, antes de elegir perfil

    @model_validator(mode="wrap")
    @classmethod
    def _elegir_perfil(cls, datos, handler):
        """Pone encima de los campos de arriba los del perfil elegido, y guarda el original para `con_perfil`."""
        if not isinstance(datos, dict):
            return handler(datos)
        crudo = copy.deepcopy(datos)
        nombre = datos.get("perfil")
        efectivo = dict(datos)
        if nombre is not None:
            perfiles = datos.get("perfiles") or {}
            if nombre not in perfiles:
                raise ValueError(f"cerebro.yaml: el perfil «{nombre}» no existe; hay {sorted(perfiles) or 'ninguno'}")
            perfil = perfiles[nombre]
            if isinstance(perfil, BaseModel):
                perfil = perfil.model_dump(exclude_unset=True)
            efectivo.update(perfil if isinstance(perfil, dict) else {})
        obj = handler(efectivo)
        obj._crudo = crudo
        return obj

    @field_validator("razonamiento")
    @classmethod
    def _razonamiento(cls, v: str | None) -> str | None:
        if v is not None and v not in RAZONAMIENTOS | RAZONAMIENTOS_META:
            raise ValueError(f"razonamiento «{v}» desconocido; usa {sorted(RAZONAMIENTOS | RAZONAMIENTOS_META)} o null")
        return v

    @model_validator(mode="after")
    def _con_precio(self, info: ValidationInfo):
        if self.modelo not in self.precios:
            raise ValueError(f"cerebro.yaml: el modelo «{self.modelo}» no tiene precio en «precios»; "
                             "sin precio no se puede llevar el gasto")
        if self.corta_circuito.pausa_maxima_s < self.corta_circuito.pausa_s:
            raise ValueError("cerebro.yaml: la pausa máxima del corta-circuito no puede ser menor que la inicial")
        if self.proveedor == "meta" and self.razonamiento not in RAZONAMIENTOS_META:
            raise ValueError("cerebro.yaml: con Meta el razonamiento tiene que ser uno de "
                             f"{sorted(RAZONAMIENTOS_META)}: sin mandarlo piensa al máximo y «none» da error 400")
        if self.proveedor == "openai" and self.razonamiento == "minimal":
            raise ValueError("cerebro.yaml: «minimal» es de Meta; con OpenAI usa none, low, medium, high, xhigh, max o null")
        if not (info.context or {}).get("sin_perfiles"):
            for nombre in self.perfiles:                  # cada perfil tiene que servir ANTES de necesitarlo
                try:
                    self.con_perfil(nombre)
                except ValueError as e:
                    raise ValueError(f"cerebro.yaml, perfil «{nombre}»: {e}") from None
        return self

    def con_perfil(self, nombre: str | None) -> "CerebroYaml":
        """El mismo archivo, pero con otro perfil elegido (`None` = los campos de arriba, sin perfil)."""
        if nombre is not None and nombre not in self.perfiles:
            raise ValueError(f"no hay un perfil «{nombre}»; hay {sorted(self.perfiles) or 'ninguno'}")
        crudo = {**copy.deepcopy(self._crudo), "perfil": nombre}
        return CerebroYaml.model_validate(crudo, context={"sin_perfiles": True})

    def para(self, proveedor: str) -> "CerebroYaml":
        """Esta configuración, pero con el primer perfil de ese proveedor si el que está en uso es de otro. Es lo que
        usa la simulación para correr contra un OpenAI o un Meta de mentiras sin importar cuál esté en uso."""
        if self.proveedor == proveedor:
            return self
        for nombre, perfil in self.perfiles.items():
            if perfil.proveedor == proveedor:
                return self.con_perfil(nombre)
        raise ValueError(f"cerebro.yaml no tiene ningún perfil de {proveedor}")

    @property
    def precio(self) -> Precio:
        return self.precios[self.modelo]


class NivelRanking(BaseModel):
    nombre: str
    minimo: int | None = None      # puntaje mínimo del nivel; None = el fondo: lo que no llega al anterior

    @field_validator("nombre")
    @classmethod
    def _nombre(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in ("S", "A", "B", "C", "D"):
            raise ValueError(f"nivel «{v}» desconocido; la tabla ranking solo admite S, A, B, C, D")
        return v


class RankingYaml(BaseModel):
    """La fórmula del ranking de fans, portada del sistema actual (fans-db/ranking.py,
    orden del manager del 2026-11-18): cuánto vale cada participación y en qué nivel
    cae cada puntaje. Es del personaje, no del motor: otra VTuber puede premiar otra
    cosa sin tocar código; el motor solo ejecuta estos números.

    En el sistema actual un «comentario» es cada interacción del fan; una «respuesta
    en hilo» es su respuesta dentro de un hilo de la VTuber. Aquí las interacciones
    ya son filas propias y qué cuenta como comentario lo deciden estos datos
    (decisión del manager del 2026-12-21, #122): solo los tipos de
    `tipos_comentario` cuentan con `por_comentario`; el `chat` en vivo también
    cuenta, pero hasta `chat_tope_por_sesion` mensajes por sesión y persona, para
    que una sola sesión de chat no infle el nivel; los demás tipos (`dm`,
    `whisper`, `donacion`, `sub`, `bits`, …) no cuentan como comentario. La
    «respuesta_hilo» sigue con su propio peso. Un «post distinto» es una URL
    distinta en la misma red (el post_id del sistema actual) y un «día activo», un
    día con interacciones en la zona horaria del personaje."""
    por_comentario: int = Field(10, ge=0)
    tipos_comentario: list[str] = ["comentario", "post"]   # qué tipos cuentan con por_comentario (#122)
    chat_tope_por_sesion: int = Field(3, ge=0)             # el chat cuenta como comentario hasta este tope por sesión (#122)
    por_respuesta_hilo: int = Field(20, ge=0)
    por_post_distinto_extra: int = Field(6, ge=0)
    por_dia_activo_extra: int = Field(10, ge=0)
    por_positivo: int = Field(3, ge=0)
    por_negativo: int = Field(-4, le=0)
    # Clasificaciones que restan. En este motor la clasificación solo admite
    # positivo/neutral/negativo/vulgar; «duda» y «reclamo» vienen del sistema
    # actual y quedan por si el esquema los suma.
    negativos: list[str] = ["vulgar", "negativo", "duda", "reclamo"]
    niveles: list[NivelRanking] = [
        NivelRanking(nombre="S", minimo=100),
        NivelRanking(nombre="A", minimo=60),
        NivelRanking(nombre="B", minimo=40),
        NivelRanking(nombre="C", minimo=20),
        NivelRanking(nombre="D", minimo=None),
    ]

    @model_validator(mode="after")
    def _niveles_coherentes(self):
        nombres = [n.nombre for n in self.niveles]
        if sorted(nombres) != ["A", "B", "C", "D", "S"] or len(set(nombres)) != 5:
            raise ValueError("ranking: los niveles son S, A, B, C y D, una vez cada uno, de mayor a menor")
        minimos = [n.minimo for n in self.niveles]
        if minimos[-1] is not None or any(m is None for m in minimos[:-1]):
            raise ValueError("ranking: solo el último nivel va sin mínimo (es el fondo)")
        if any(a <= b for a, b in zip(minimos[:-1], minimos[1:-1])):
            raise ValueError("ranking: los mínimos de los niveles van bajando en orden")
        return self

    def calcular(self, *, comentarios: int, respuestas_hilo: int, posts_distintos: int,
                 dias_activos: int, positivos: int, negativos: int) -> int:
        return (self.por_comentario * comentarios
                + self.por_respuesta_hilo * respuestas_hilo
                + self.por_post_distinto_extra * max(0, posts_distintos - 1)
                + self.por_dia_activo_extra * max(0, dias_activos - 1)
                + self.por_positivo * positivos
                + self.por_negativo * negativos)

    def nivel_para(self, puntos: int) -> str:
        for nivel in self.niveles:
            if nivel.minimo is None or puntos >= nivel.minimo:
                return nivel.nombre
        return self.niveles[-1].nombre


class ComunidadYaml(BaseModel):
    """Lo de la comunidad que es del personaje: hoy, la fórmula del ranking de fans.
    La migración 0001 ya lo anunció: «la fórmula vive en personajes/<slug>/comunidad.yaml»."""
    ranking: RankingYaml = RankingYaml()


class EscenasYaml(BaseModel):
    escenas: dict[str, str]


class _Estricto(BaseModel):
    """Una clave que no se conoce es un error de dedo, no algo que se ignore en silencio."""
    model_config = ConfigDict(extra="forbid")


class RespiracionYaml(_Estricto):
    amplitud_px: float = Field(4, ge=0, le=40)       # hasta dónde sube y baja (± desde su sitio)
    periodo_ms: int = Field(3800, ge=500, le=30000)


class FlotarYaml(_Estricto):
    """El movimiento «Float» del modelo: un vaivén lento. El modelo trae una amplitud y una frecuencia, pero
    dibujarlas como «Wobble» hace temblar al avatar (#21): de ahí solo se toma qué ejes se mueven, hacia qué
    lado y, como máximo, cuánto."""
    amplitud_px: float = Field(16, ge=0, le=200)     # lo más que se aleja de su sitio (nunca más que el modelo)
    periodo_ms: int = Field(4000, ge=1000, le=30000)  # cuánto tarda en subir, bajar y volver


class BocaYaml(_Estricto):
    """Boca binaria (abierta/cerrada). Al cantar sigue la ENVOLVENTE que mide la cocina (0 a 1, relativo a la voz más
    fuerte de la canción: `umbral_envolvente`); la voz que habla (y una canción sin envolvente) sigue el volumen RMS
    absoluto (0 a 1: `umbral`)."""
    umbral: float = Field(0.08, gt=0, lt=1)          # abre al llegar a este volumen
    histeresis: float = Field(0.02, ge=0, lt=1)      # cierra por debajo de umbral − histeresis
    suavizado_ms: int = Field(60, ge=0, le=500)      # no cambia más seguido que esto (sin parpadeo)
    umbral_envolvente: float = Field(0.06, gt=0, lt=1)       # lo mismo, sobre la envolvente de la cocina (255 = 1.0); 0.06 = veredicto a oído del manager (#20, 2026-12-21): el más sensible de los medidos
    histeresis_envolvente: float = Field(0.02, ge=0, lt=1)   # el par medido de 0.06 en el PR #113 (0.06/0.02)

    @model_validator(mode="after")
    def _coherente(self):
        if self.histeresis >= self.umbral:
            raise ValueError("boca: la histéresis tiene que ser menor que el umbral")
        if self.histeresis_envolvente >= self.umbral_envolvente:
            raise ValueError("boca: la histéresis de la envolvente tiene que ser menor que su umbral")
        return self


class BalanceoAvatarYaml(_Estricto):
    """Perfil de reserva: el que usa el avatar si una cara llega sin perfil propio en el plan de la canción."""
    amplitud_px: float = Field(12, ge=0, le=80)
    rebote_px: float = Field(4, ge=0, le=40)
    golpes_por_tiempo: float = Field(1, gt=0, le=4)


class EncuadreYaml(_Estricto):
    """Encuadre fijo (si no se pone, todo el modelo cabe centrado): pantalla = centro + (x, y) + modelo × escala."""
    escala: float = Field(gt=0, le=10)
    x: float = 0
    y: float = 0


class MemoriaYaml(_Estricto):
    presupuesto_mb: int = Field(256, ge=32, le=4096)   # imágenes decodificadas que el avatar guarda a la vez


class SincroniaYaml(_Estricto):
    ajuste_ms: int = Field(0, ge=-500, le=500)         # lo que tarda el video en salir respecto al audio (se calibra en el pod)


class AvatarYaml(BaseModel):
    """Los estados REALES del modelo y cómo llega a ellos cada emoción del Cerebro.

    Un nombre que el modelo no tiene nunca llega al avatar: `estado_de` lo traduce
    (emoción → su estado) o cae a la `base`."""
    modelo: dict = {}
    base: str
    estados: list[str] = Field(min_length=1)
    emociones: dict[str, str] = {}
    respiracion: RespiracionYaml = RespiracionYaml()
    flotar: FlotarYaml = FlotarYaml()
    boca: BocaYaml = BocaYaml()
    balanceo: BalanceoAvatarYaml = BalanceoAvatarYaml()
    encuadre: EncuadreYaml | None = None
    memoria: MemoriaYaml = MemoriaYaml()
    sincronia: SincroniaYaml = SincroniaYaml()

    @model_validator(mode="after")
    def _coherente(self):
        if len(set(self.estados)) != len(self.estados):
            raise ValueError("estados repetidos")
        if self.base not in self.estados:
            raise ValueError(f"la base «{self.base}» no es un estado del modelo")
        malas = sorted(f"{k} → {v}" for k, v in self.emociones.items() if v not in self.estados)
        if malas:
            raise ValueError(f"emociones que apuntan a estados que no existen: {', '.join(malas)}")
        return self

    @property
    def expresiones(self) -> list[str]:
        """Todo nombre que se puede pedir: los estados y las emociones traducibles."""
        return list(dict.fromkeys([*self.estados, *self.emociones]))

    def estado_de(self, nombre: str | None) -> str:
        if nombre in self.estados:
            return nombre
        return self.emociones.get(nombre or "", self.base)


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
    chat: ChatYaml = field(default_factory=ChatYaml)
    canto: CantoYaml = field(default_factory=CantoYaml)
    cerebro: CerebroYaml = field(default_factory=CerebroYaml)
    comunidad: ComunidadYaml = field(default_factory=ComunidadYaml)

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
        chat=ChatYaml(**_yaml(ruta / "chat.yaml")) if (ruta / "chat.yaml").is_file() else ChatYaml(),
        canto=CantoYaml(**_yaml(ruta / "canto.yaml")) if (ruta / "canto.yaml").is_file() else CantoYaml(),
        cerebro=CerebroYaml(**_yaml(ruta / "cerebro.yaml")) if (ruta / "cerebro.yaml").is_file() else CerebroYaml(),
        comunidad=ComunidadYaml(**_yaml(ruta / "comunidad.yaml")) if (ruta / "comunidad.yaml").is_file() else ComunidadYaml(),
    )


def cargar_cerebro(ruta: Path) -> CerebroYaml:
    """Solo el cerebro.yaml de un paquete (con su perfil ya elegido), sin abrir nada más: sirve para saber con qué
    proveedor se va a hablar antes de arrancar el Núcleo."""
    archivo = Path(ruta) / "cerebro.yaml"
    return CerebroYaml(**_yaml(archivo)) if archivo.is_file() else CerebroYaml()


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
    if (ruta / "chat.yaml").is_file():
        modelos["chat.yaml"] = ChatYaml
    if (ruta / "canto.yaml").is_file():
        modelos["canto.yaml"] = CantoYaml
    if (ruta / "cerebro.yaml").is_file():
        modelos["cerebro.yaml"] = CerebroYaml
    if (ruta / "comunidad.yaml").is_file():
        modelos["comunidad.yaml"] = ComunidadYaml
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

    for emocion, f in paquete.biblia.emociones.filtros_de_voz.items():
        try:
            _filtros_de_voz.revisar(f.filtro, f.parametros)
        except Rechazado as e:
            problemas.append(f"biblia/emociones.yaml: el filtro de voz de «{emocion}»: {e.detalle}")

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

    for clave, permitidas in FRASES_OPCIONALES.items():
        for frase in paquete.frases.get(clave) or []:
            if not isinstance(frase, str):
                problemas.append(f"frases.yaml: «{clave}» tiene una opción que no es texto")
                continue
            sobran = variables_de(frase) - permitidas
            if sobran:
                problemas.append(f"frases.yaml: «{clave}» usa variables no permitidas {sorted(sobran)}")

    chat = paquete.chat
    for clave in chat.enlaces:
        if not _CLAVE_ENLACE.match(clave):
            problemas.append(f"chat.yaml: la clave «{clave}» va en minúsculas, sin espacios")
    sobran = variables_de(chat.formato_enlace) - {"etiqueta", "url"}
    if sobran:
        problemas.append(f"chat.yaml: formato_enlace usa variables no permitidas {sorted(sobran)}")
    else:
        for clave in chat.enlaces:
            if len(chat.texto_enlace(clave)) > chat.largo_maximo:
                problemas.append(f"chat.yaml: el link «{clave}» no cabe en el chat ({chat.largo_maximo} caracteres)")

    sin_expresion = sorted(paquete.canto.expresiones() - set(paquete.avatar.expresiones))
    if sin_expresion:
        problemas.append(f"canto.yaml: expresiones que el avatar no tiene: {', '.join(sin_expresion)}")

    faltan = RECETAS_REQUERIDAS - paquete.recetas.keys()
    if faltan:
        problemas.append(f"recetas/: faltan {sorted(faltan)}")
    for receta in paquete.recetas.values():
        problemas.extend(validar_receta(receta, frases=paquete.frases, escenas=paquete.escenas,
                                        expresiones=paquete.avatar.expresiones, enlaces=set(chat.enlaces)))

    if _escenas.hay(ruta):
        problemas.extend(_escenas.validar(ruta, paquete.escenas))

    manifiesto = ruta / "arte" / "manifiesto.yaml"
    for archivo in ruta.rglob("*"):
        if archivo == manifiesto or archivo == ruta / "escenas" / "manifiesto.yaml":
            continue  # sus hashes SHA-256 no son secretos
        if archivo.is_file() and archivo.suffix in {".yaml", ".yml", ".md", ".txt", ".json", ".html", ".js", ".css"}:
            texto = archivo.read_text(encoding="utf-8", errors="ignore")
            for patron in _POSIBLES_SECRETOS:
                if patron.search(texto):
                    problemas.append(f"{archivo.relative_to(ruta)}: parece contener un secreto; "
                                     "los secretos van en datos/secretos/, nunca en el paquete")
                    break
        if archivo.is_file() and archivo.suffix.lower() in _BINARIOS:
            problemas.append(f"{archivo.relative_to(ruta)}: los binarios no van en el repo; "
                             "registra su SHA-256 en arte/manifiesto.yaml o escenas/manifiesto.yaml")
    if manifiesto.is_file():
        for i, item in enumerate(_yaml(manifiesto).get("archivos", []) or []):
            if not isinstance(item, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("sha256", ""))):
                problemas.append(f"arte/manifiesto.yaml: la entrada {i + 1} necesita archivo y sha256 de 64 hex")
    return problemas
