"""Importar la comunidad del sistema actual (`fans.json`) a la base del personaje.

Ese archivo es DATO DE FANS: vive fuera del repo, y de él solo salen de aquí
conteos — nunca nombres, textos ni notas — en el resumen, en los logs o en un
error. El formato completo está en `docs/comunidad-importar.md`.

Reglas del importador (reescritura del intento cerrado sin mezclar):

- **Validación antes de escribir:** todo el archivo se valida y se normaliza
  primero (`_Plan`). Un error solo dice el tipo de problema y la posición
  (`people[2].platform_ids: se esperaba un objeto`), jamás un valor del archivo.
- **Atómico:** toda la escritura va dentro de `p.db.tx()`; como `Base.tx()`
  anida con SAVEPOINT, un error a media importación revierte también lo que
  las funciones de `Comunidad` escribieron por su cuenta. Todo o nada.
- **Escrituras solo por `Comunidad`** (identidad, crear_persona, poner_rol,
  registrar_interaccion, agregar_tema, agregar_regla, vincular,
  restringir_interacciones_de). Las únicas lecturas SQL directas son dos
  consultas puntuales de identidad (por `(red, id)` y por usuario dentro de
  una red), porque `Comunidad` no ofrece esa búsqueda.
- **Privacidad por lista blanca:** solo las fuentes públicas conocidas de
  `_FUENTES_PUBLICAS` entran como interacciones. Cualquier otra fuente —
  privada o desconocida — no se importa y solo se cuenta.
- **Identidad por red:** la búsqueda por username solo mira identidades de la
  MISMA red. Nunca se unen dos personas de redes distintas por el nombre.
- **Idempotente:** personas sin `platform_ids` reciben una identidad estable
  (red `otra`, id = su llave en el archivo); las interacciones sin id se
  saltan y se cuentan (nunca se colapsan en `"None"`); una referencia de
  vínculo sin plataforma reutiliza una identidad ya existente de la persona.
- **`no_recordar` también al reimportar:** si la regla aparece después de la
  primera importación, se borran texto y url de lo ya guardado y se marca
  restringido, igual que hace `olvidar()` con las interacciones.
- **Motor genérico:** ningún rol ni campo propio de un personaje o equipo
  concreto vive fijo aquí. Los roles del archivo se traducen solo a los
  valores genéricos del esquema; un mapeo propio se pasa con `mapeo_roles`.
"""
from __future__ import annotations

import calendar
import math
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING

from ..errores import ErrorVtshow

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje


class ErrorImportar(ErrorVtshow):
    """El archivo no pasa la validación. El detalle solo trae tipo y posición."""
    estado_http = 422


# Redes que acepta el esquema de identidades.
_REDES = {
    "instagram": "instagram", "threads": "threads", "youtube": "youtube",
    "facebook": "facebook", "tiktok": "tiktok", "twitch": "twitch",
    "ko-fi": "kofi", "kofi": "kofi", "discord": "discord", "otra": "otra",
}

# Roles genéricos del esquema de personas. Nada específico de un personaje:
# un nombre de rol propio se traduce fuera, vía `mapeo_roles`.
_ROLES = {"fan": "fan", "manager": "manager", "equipo": "equipo",
          "propia": "propia", "otra_vtuber": "otra_vtuber"}

# Tipos de regla que acepta el esquema de reglas_fan.
_TIPOS_REGLA = ("no_recordar", "ignorar_tema", "tono_serio_y_escalar",
                "permiso_contenido", "no_es_fan")
_ALIAS_REGLA = {"tono_serio": "tono_serio_y_escalar", "serio": "tono_serio_y_escalar"}

# LISTA BLANCA de fuentes públicas: fuente normalizada -> tipo de interacción.
# Todo lo que no esté aquí (dm, whisper, mensaje directo, inbox, o cualquier
# fuente desconocida) NO se importa; solo se cuenta.
_FUENTES_PUBLICAS = {
    "comentario": "comentario", "comentarios": "comentario", "comment": "comentario",
    "publicacion": "post", "post": "post",
    "chat": "chat", "chat_stream": "chat", "chat_en_vivo": "chat", "stream_chat": "chat",
    "respuesta": "respuesta_hilo", "respuesta_hilo": "respuesta_hilo",
    "reply": "respuesta_hilo", "hilo": "respuesta_hilo",
    "reaccion": "reaccion", "reaction": "reaccion",
}

# sentiment del archivo -> clasificacion que acepta el CHECK de interacciones.
_SENTIMIENTOS = {
    "positivo": "positivo", "positive": "positivo", "pos": "positivo",
    "neutral": "neutral", "neutro": "neutral",
    "negativo": "negativo", "negative": "negativo", "neg": "negativo",
    "vulgar": "vulgar",
}

_EVIDENCIA_VINCULO = "importado del archivo de comunidad del sistema actual (la evidencia original no se importa)"


def _norm(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto).lower().strip())
                   if not unicodedata.combining(c))


def _clave_fuente(fuente: str) -> str:
    return _norm(fuente).replace("-", "_").replace(" ", "_")


def _red(plataforma) -> str:
    return _REDES.get(_norm(plataforma or ""), "otra")


def _es_desconocida(plataforma) -> bool:
    n = _norm(plataforma or "")
    return bool(n) and n not in _REDES


def _clave_red(plataforma) -> str:
    """Clave de búsqueda por red: una plataforma desconocida no colapsa en «otra»."""
    n = _norm(plataforma or "")
    if not n:
        return "otra"
    if n in _REDES:
        return _REDES[n]
    return f"otra:{n}"


def _id_en_red(plataforma, idp) -> str:
    """Id dentro de su red: en una plataforma desconocida lleva su prefijo (bluesky:123)."""
    n = _norm(plataforma or "")
    if n and n not in _REDES:
        return f"{n}:{idp}"
    return str(idp)


def _error(posicion: str, problema: str) -> ErrorImportar:
    # Solo tipo de problema y posición: ningún valor del archivo.
    return ErrorImportar("archivo_invalido", f"{posicion}: {problema}")


def _es_texto(valor) -> bool:
    return isinstance(valor, str)


def _es_id(valor) -> bool:
    return isinstance(valor, (str, int)) and not isinstance(valor, bool)


_MS_MAX = 253402300799999  # 9999-12-31 en milisegundos


def _ms(fecha, posicion: str) -> int | None:
    """Fecha del archivo a milisegundos. Un formato irreconocible es error de validación."""
    if fecha is None or fecha == "":
        return None
    if isinstance(fecha, (int, float)) and not isinstance(fecha, bool):
        if isinstance(fecha, float) and not math.isfinite(fecha):
            raise _error(posicion, "la fecha no es un número finito")
        try:
            resultado = int(fecha) if abs(fecha) >= 100_000_000_000 else int(fecha * 1000)
        except (OverflowError, ValueError):
            raise _error(posicion, "la fecha está fuera de rango") from None
        if abs(resultado) > _MS_MAX:
            raise _error(posicion, "la fecha está fuera de rango")
        return resultado
    if not isinstance(fecha, str):
        raise _error(posicion, "se esperaba una fecha en texto o un número")
    try:
        resultado = int(datetime.fromisoformat(fecha.replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        raise _error(posicion, "la fecha no tiene un formato válido") from None
    if abs(resultado) > _MS_MAX:
        raise _error(posicion, "la fecha está fuera de rango")
    return resultado


# ── validación y normalización (no escribe nada) ──────────────────

class _PersonaPlan:
    def __init__(self, cruda: dict, i: int):
        pos = f"people[{i}]"
        key = cruda.get("key")
        username = cruda.get("username")
        for campo, valor in (("key", key), ("username", username), ("name", cruda.get("name"))):
            if valor is not None and not _es_texto(valor):
                raise _error(f"{pos}.{campo}", "se esperaba texto")
        self.key_explicita = bool(key and str(key).strip())
        self.username = str(username).strip() if username else None
        nombre = cruda.get("name")
        self.nombre = nombre.strip() if nombre and nombre.strip() else self.username
        if cruda.get("role") is not None and not _es_texto(cruda["role"]):
            raise _error(f"{pos}.role", "se esperaba texto")
        self.rol_crudo = _norm(cruda["role"]) if cruda.get("role") else "fan"
        # Solo un `role` presente en el archivo manda sobre el rol guardado:
        # una entrada sin `role` no debe pisar el que el manager puso a mano.
        self.tiene_rol = bool(cruda.get("role"))

        pids = cruda.get("platform_ids")
        if pids is None:
            pids = {}
        if not isinstance(pids, dict):
            raise _error(f"{pos}.platform_ids", "se esperaba un objeto")
        self.platform_ids: list[tuple[str, str]] = []
        self.claves_red: set[str] = set()
        for plataforma, idp in pids.items():
            if not _es_texto(plataforma):
                raise _error(f"{pos}.platform_ids", "las plataformas son texto")
            if not _es_id(idp) or str(idp).strip() == "":
                raise _error(f"{pos}.platform_ids", "cada id es texto o número no vacío")
            self.platform_ids.append((_red(plataforma), _id_en_red(plataforma, idp)))
            self.claves_red.add(_clave_red(plataforma))

        plataformas = cruda.get("platforms")
        if plataformas is not None:
            if not isinstance(plataformas, list) or any(not _es_texto(x) for x in plataformas):
                raise _error(f"{pos}.platforms", "se esperaba una lista de texto")
        self.redes_declaradas = {_red(x) for x in plataformas or []} | {r for r, _ in self.platform_ids}
        self.claves_red |= {_clave_red(x) for x in plataformas or []}
        # Llave efectiva: la explícita manda; sin ella, una construida con la
        # red o los platform_ids, para que el mismo username en dos redes
        # nunca sea la misma llave.
        if not self.key_explicita and not self.username:
            raise _error(pos, "falta un identificador (key o username)")
        if self.key_explicita:
            self.key = str(key).strip()
        elif self.platform_ids:
            detalle = ",".join(f"{r}:{i}" for r, i in sorted(self.platform_ids))
            self.key = f"{self.username or ''}|{detalle}"
        elif self.claves_red:
            self.key = f"{self.username or ''}|{','.join(sorted(self.claves_red))}"
        else:
            self.key = str(username or "").strip()
        if not self.key.strip("|,"):
            raise _error(pos, "falta un identificador (key o username)")

        temas = cruda.get("temas")
        if temas is None:
            temas = []
        if not isinstance(temas, list):
            raise _error(f"{pos}.temas", "se esperaba una lista")
        self.temas: list[str] = []
        for j, tema in enumerate(temas):
            if not _es_texto(tema) or not tema.strip():
                raise _error(f"{pos}.temas[{j}]", "el tema es texto no vacío")
            if tema.strip() not in self.temas:
                self.temas.append(tema.strip())

        self.reglas = _reglas_de(cruda, pos)

        cumple = cruda.get("cumpleanos")
        self.cumpleanos: tuple[int, int] | None = None
        if cumple is not None:
            if not isinstance(cumple, dict):
                raise _error(f"{pos}.cumpleanos", "se esperaba un objeto con dia y mes")
            dia, mes = cumple.get("dia"), cumple.get("mes")
            if not (isinstance(dia, int) and not isinstance(dia, bool) and 1 <= dia <= 31
                    and isinstance(mes, int) and not isinstance(mes, bool) and 1 <= mes <= 12):
                raise _error(f"{pos}.cumpleanos", "dia y mes son enteros en rango")
            # Sin año: febrero admite 29, pero no 30 ni 31 (ni el 31 de abril, etc.).
            if dia > calendar.monthrange(2000, mes)[1]:
                raise _error(f"{pos}.cumpleanos", "ese dia no existe en ese mes")
            self.cumpleanos = (dia, mes)


def _reglas_de(persona: dict, pos: str) -> list[tuple[str, dict]]:
    """Reglas genéricas de una persona: campo `reglas` y etiquetas conocidas.

    Lo que no es una regla del motor se ignora (una etiqueta cualquiera no es
    un error del archivo); una regla mal formada sí.
    """
    reglas: list[tuple[str, dict]] = []

    def agregar(tipo: str, parametros: dict) -> None:
        clave = (tipo, tuple(sorted((k, str(v)) for k, v in parametros.items())))
        if clave not in [(t, tuple(sorted((k, str(v)) for k, v in p.items()))) for t, p in reglas]:
            reglas.append((tipo, parametros))

    crudas = persona.get("reglas")
    if crudas is not None and not isinstance(crudas, list):
        raise _error(f"{pos}.reglas", "se esperaba una lista")
    for j, r in enumerate(crudas or []):
        if isinstance(r, str):
            tipo = _ALIAS_REGLA.get(_norm(r), _norm(r))
            if tipo in _TIPOS_REGLA:
                agregar(tipo, {})
        elif isinstance(r, dict):
            if r.get("tipo") is not None and not _es_texto(r["tipo"]):
                raise _error(f"{pos}.reglas[{j}].tipo", "se esperaba texto")
            if r.get("parametros") is not None and not isinstance(r["parametros"], dict):
                raise _error(f"{pos}.reglas[{j}].parametros", "se esperaba un objeto")
            tipo = _ALIAS_REGLA.get(_norm(r.get("tipo") or ""), _norm(r.get("tipo") or ""))
            if tipo in _TIPOS_REGLA:
                agregar(tipo, dict(r.get("parametros") or {}))
        else:
            raise _error(f"{pos}.reglas[{j}]", "se esperaba texto u objeto")

    tags = persona.get("tags")
    if tags is not None and (not isinstance(tags, list) or any(not _es_texto(t) for t in tags)):
        raise _error(f"{pos}.tags", "se esperaba una lista de texto")
    for etiqueta in tags or []:
        e = _norm(etiqueta)
        if e in _TIPOS_REGLA:
            agregar(e, {})
        elif e in _ALIAS_REGLA:
            agregar(_ALIAS_REGLA[e], {})
        elif e.startswith("ignorar_tema:"):
            tema = etiqueta.split(":", 1)[1].strip()
            if tema:
                agregar("ignorar_tema", {"tema": tema})
    return reglas


class _InteraccionPlan:
    def __init__(self, cruda: dict, i: int):
        pos = f"interactions[{i}]"
        for campo in ("platform", "source", "author_username", "author_name", "text", "post_url", "sentiment"):
            valor = cruda.get(campo)
            if valor is not None and not _es_texto(valor):
                raise _error(f"{pos}.{campo}", "se esperaba texto")
        if cruda.get("author_id") is not None and not _es_id(cruda["author_id"]):
            raise _error(f"{pos}.author_id", "se esperaba texto o número")
        temas = cruda.get("temas")
        if temas is not None and (not isinstance(temas, list) or any(not _es_texto(t) for t in temas)):
            raise _error(f"{pos}.temas", "se esperaba una lista de texto")

        self.red = _red(cruda.get("platform"))
        self.clave_red = _clave_red(cruda.get("platform"))
        self.plataforma_desconocida = _es_desconocida(cruda.get("platform"))
        self.tipo = _FUENTES_PUBLICAS.get(_clave_fuente(cruda.get("source") or ""))
        self.es_publica = self.tipo is not None

        mensaje_id = None
        for campo in ("id", "comment_id", "message_id"):
            valor = cruda.get(campo)
            if valor is not None and not _es_id(valor):
                raise _error(f"{pos}.{campo}", "se esperaba texto o número")
            if mensaje_id is None and valor is not None and str(valor).strip() != "":
                mensaje_id = str(valor)
        if mensaje_id is not None and self.plataforma_desconocida:
            mensaje_id = _id_en_red(cruda.get("platform"), mensaje_id)
        self.mensaje_id = mensaje_id            # None = sin id: se salta y se cuenta
        self.author_id = (_id_en_red(cruda.get("platform"), cruda["author_id"])
                          if cruda.get("author_id") is not None else None)
        self.author_username = cruda.get("author_username") or None
        self.author_name = cruda.get("author_name") or None
        self.texto = cruda.get("text")
        self.url = cruda.get("post_url")
        self.ocurrio_en = _ms(cruda.get("created_at"), f"{pos}.created_at")
        sentimiento = cruda.get("sentiment")
        self.clasificacion = _SENTIMIENTOS.get(_norm(sentimiento)) if sentimiento else None


def _refs_vinculo(entrada, pos: str) -> tuple | None:
    """Las dos referencias de un vínculo, en las formas que usa el archivo."""
    if isinstance(entrada, (list, tuple)):
        if len(entrada) != 2:
            raise _error(pos, "un vínculo trae exactamente dos referencias")
        return entrada[0], entrada[1]
    if isinstance(entrada, str):
        raise _error(pos, "un vínculo trae exactamente dos referencias")
    if not isinstance(entrada, dict):
        raise _error(pos, "un vínculo es una lista de dos referencias o un objeto")
    for a, b in (("a", "b"), ("key_a", "key_b"), ("persona_a", "persona_b"),
                 ("de", "a"), ("uno", "otro"), ("key", "otra_key")):
        if entrada.get(a) and entrada.get(b):
            return entrada[a], entrada[b]
    for campo in ("keys", "personas", "cuentas", "usuarios", "par"):
        par = entrada.get(campo)
        if isinstance(par, (list, tuple)) and len(par) >= 2:
            return par[0], par[1]
    return None


class _Plan:
    """El archivo entero, validado y normalizado. Construirlo no escribe nada."""

    def __init__(self, datos):
        if not isinstance(datos, dict):
            raise _error("raiz", "se esperaba un objeto")
        personas = datos.get("people")
        if personas is None:
            personas = []
        if not isinstance(personas, list):
            raise _error("people", "se esperaba una lista")
        self.personas: list[_PersonaPlan] = []
        for i, p in enumerate(personas):
            if not isinstance(p, dict):
                raise _error(f"people[{i}]", "se esperaba un objeto")
            self.personas.append(_PersonaPlan(p, i))

        interacciones = datos.get("interactions")
        if interacciones is None:
            interacciones = []
        if not isinstance(interacciones, list):
            raise _error("interactions", "se esperaba una lista")
        self.interacciones: list[_InteraccionPlan] = []
        for i, it in enumerate(interacciones):
            if not isinstance(it, dict):
                raise _error(f"interactions[{i}]", "se esperaba un objeto")
            self.interacciones.append(_InteraccionPlan(it, i))

        entre = datos.get("identidades_entre_redes")
        if entre is None:
            entre = {}
        if not isinstance(entre, dict):
            raise _error("identidades_entre_redes", "se esperaba un objeto")
        self.vinculos: list[tuple[str, tuple]] = []
        for campo, estado in (("vinculos_confirmados", "confirmado"),
                              ("vinculos_probables", "probable"),
                              ("no_confundir", "no_confundir")):
            lista = entre.get(campo)
            if lista is None:
                continue
            if not isinstance(lista, list):
                raise _error(f"identidades_entre_redes.{campo}", "se esperaba una lista")
            for j, entrada in enumerate(lista):
                refs = _refs_vinculo(entrada, f"identidades_entre_redes.{campo}[{j}]")
                if refs is not None:
                    for ref in refs:
                        if not isinstance(ref, (str, dict)):
                            raise _error(f"identidades_entre_redes.{campo}[{j}]",
                                         "cada referencia es texto u objeto")
                    self.vinculos.append((estado, refs))

        # Índices del archivo. El de username va POR RED: jamás cruza redes.
        self.por_key: dict[str, _PersonaPlan] = {}
        self.por_plataforma_id: dict[tuple[str, str], _PersonaPlan] = {}
        self.por_usuario_red: dict[tuple[str, str], _PersonaPlan] = {}
        self.por_usuario_persona: dict[str, _PersonaPlan] = {}
        self.conteos_usuario: dict[str, int] = {}
        for persona in self.personas:
            if persona.username:
                clave_u = _norm(persona.username)
                self.conteos_usuario[clave_u] = self.conteos_usuario.get(clave_u, 0) + 1
        for i, persona in enumerate(self.personas):
            if persona.key in self.por_key:
                raise _error(f"people[{i}].key", "llave duplicada en el archivo")
            self.por_key[persona.key] = persona
            if persona.username:
                self.por_usuario_persona.setdefault(_norm(persona.username), persona)
                claves = persona.claves_red or {"otra"}
                for clave in claves:
                    self.por_usuario_red.setdefault((clave, _norm(persona.username)), persona)
            for red, idp in persona.platform_ids:
                self.por_plataforma_id.setdefault((red, idp), persona)

    def conteos(self) -> dict:
        return {
            "personas": len(self.personas),
            "identidades": sum(max(len(p.platform_ids), 1) for p in self.personas),
            "interacciones_publicas": sum(1 for i in self.interacciones if i.es_publica and i.mensaje_id),
            "no_publicas_descartadas": sum(1 for i in self.interacciones if not i.es_publica),
            "sin_id_descartadas": sum(1 for i in self.interacciones if i.es_publica and not i.mensaje_id),
            "temas": sum(len(p.temas) for p in self.personas),
            "reglas": sum(len(p.reglas) for p in self.personas),
            "vinculos": len(self.vinculos),
        }


# ── importación ───────────────────────────────────────────────────

def importar(p: "NucleoPersonaje", datos: dict, *, fuente: str, guardar: bool = True,
             mapeo_roles: dict | None = None) -> dict:
    """Importa el archivo ya leído. Con `guardar=False` solo cuenta y valida.

    El resumen trae SOLO conteos: ningún nombre, texto ni nota del archivo.
    `mapeo_roles`: traducción de roles propios del sistema de origen a los
    roles genéricos del esquema (el motor no fija ninguno).
    """
    plan = _Plan(datos)                       # valida TODO antes de escribir
    resumen = {"fuente": fuente, **plan.conteos(), "guardadas": 0, "ya_estaban": 0,
               "sin_autor_descartadas": 0, "temas_sin_fuente": 0, "vinculos_saltados": 0,
               "textos_borrados_no_recordar": 0}
    if not guardar:
        return resumen

    roles = dict(_ROLES)
    for crudo, destino in (mapeo_roles or {}).items():
        if _norm(destino) in _ROLES.values():
            roles[_norm(crudo)] = _norm(destino)

    com = p.comunidad
    persona_id: dict[str, int] = {}                  # key del archivo -> persona canónica
    identidad_de: dict[str, dict[str, int]] = {}     # key -> red -> identidad_id
    publica_de: dict[str, int] = {}                  # key -> interacción pública no restringida
    rol_de_key: dict[str, str] = {}                  # key -> rol explícito del archivo (si trae `role`)

    def persona_por_usuario_en_red(red: str, username: str | None) -> int | None:
        """Lectura puntual: persona de una identidad con ese usuario EN ESA RED."""
        if not username:
            return None
        objetivo = _norm(username)
        for fila in p.db.todos("SELECT persona_id, usuario FROM identidades WHERE red = ?", (red,)):
            if fila["usuario"] and _norm(fila["usuario"]) == objetivo:
                return com.canonica(fila["persona_id"])
        return None

    def asegurar_persona(persona: _PersonaPlan) -> int:
        if persona.key in persona_id:
            return persona_id[persona.key]
        pid: int | None = None
        ids: dict[str, int] = {}
        for red, idp in persona.platform_ids:
            if pid is None:
                # (red, id) no existe: ¿ya hay una identidad con este usuario en ESTA red?
                fila = p.db.uno("SELECT persona_id FROM identidades WHERE red = ? AND id_plataforma = ?",
                                (red, idp))
                if fila is None:
                    pid = persona_por_usuario_en_red(red, persona.username)
            iid, pid = com.identidad(red, idp, persona.username, nombre=persona.nombre, persona_id=pid)
            ids[red] = iid
        if not persona.platform_ids:
            # Identidad estable para reimportar sin duplicar: red «otra», id = su
            # llave. Se busca/crea por identidad() SIN crear la persona antes:
            # si la identidad ya existe, la persona es la que ya estaba.
            iid, pid = com.identidad("otra", persona.key, persona.username,
                                     nombre=persona.nombre, persona_id=pid)
            ids["otra"] = iid
        if pid is None:
            pid = com.crear_persona(persona.nombre or persona.key)
        rol = roles.get(persona.rol_crudo, "fan")
        # El rol NO se pone aquí: dos personas que un vínculo confirmado va a
        # unir se pelearían el rol según el orden del archivo (no idempotente).
        # Se decide UNA vez por persona canónica tras el paso de vínculos, y
        # solo si el archivo trae `role` (sin `role`, no se pisa el del Núcleo).
        if persona.tiene_rol:
            rol_de_key[persona.key] = rol
        persona_id[persona.key] = pid
        identidad_de[persona.key] = ids
        reglas = list(persona.reglas)
        if rol in ("equipo", "propia", "otra_vtuber"):
            reglas.append(("no_es_fan", {}))
        for tipo, parametros in reglas:
            vigentes = {(r["tipo"], tuple(sorted((k, str(v)) for k, v in r["parametros"].items())))
                        for r in com.reglas_vigentes(pid)}
            if (tipo, tuple(sorted((k, str(v)) for k, v in parametros.items()))) not in vigentes:
                com.agregar_regla(pid, tipo, parametros, creada_por="muse")
        if persona.cumpleanos:
            com.poner_cumpleanos(pid, persona.cumpleanos[0], persona.cumpleanos[1])
        return pid

    def persona_de_interaccion(inter: _InteraccionPlan) -> tuple[str, int, int] | None:
        """(key, persona_id, identidad_id) del autor; None si no hay con qué identificarlo."""
        red = inter.red
        persona = None
        if inter.author_id is not None:
            persona = plan.por_plataforma_id.get((red, inter.author_id))
        if persona is None and inter.author_username:
            persona = plan.por_usuario_red.get((inter.clave_red, _norm(inter.author_username)))
        if persona is None and inter.author_username:
            # Respaldo sin red: solo para una persona sin platform_ids Y sin red
            # declarada. Si declaró redes, su username ya se buscó POR ESA RED
            # arriba; caer a otra red uniría a dos personas distintas.
            candidata = plan.por_usuario_persona.get(_norm(inter.author_username))
            if (candidata is not None and not candidata.platform_ids
                    and not candidata.redes_declaradas):
                persona = candidata
        if persona is not None:
            pid = asegurar_persona(persona)
            ids = identidad_de[persona.key]
            if red in ids:
                return persona.key, pid, ids[red]
            if inter.author_id is not None:
                iid, pid = com.identidad(red, inter.author_id,
                                         inter.author_username, nombre=inter.author_name, persona_id=pid)
                ids[red] = iid
                return persona.key, pid, iid
            # Sin author_id no se inventa un id_plataforma con el username, y
            # solo se reutiliza una identidad de la RED de la interacción
            # (arriba ya se descartó: `red` no está en `ids`). Reutilizar la de
            # otra red pondría un comentario de YouTube bajo Instagram.
            return None
        # Autor que no está en people[]: primero lo que ya exista en ESTA red.
        if inter.author_id is not None:
            fila = p.db.uno("SELECT id, persona_id FROM identidades WHERE red = ? AND id_plataforma = ?",
                            (red, inter.author_id))
            if fila is not None:
                return f"{red}:{inter.author_id}", com.canonica(fila["persona_id"]), fila["id"]
        pid_previo = persona_por_usuario_en_red(red, inter.author_username)
        if pid_previo is not None and inter.author_id is None and inter.author_username:
            objetivo = _norm(inter.author_username)
            for fila in p.db.todos("SELECT id, usuario FROM identidades WHERE red = ?", (red,)):
                if fila["usuario"] and _norm(fila["usuario"]) == objetivo:
                    return f"{red}:{inter.author_username}", pid_previo, fila["id"]
        if inter.author_id is None:
            # Sin author_id no se inventa un id_plataforma con el username.
            return None
        iid, pid = com.identidad(red, inter.author_id, inter.author_username, nombre=inter.author_name,
                                 persona_id=pid_previo)
        return f"{red}:{inter.author_id}", pid, iid

    # Nota (baja conocida): la transacción de Base es BEGIN IMMEDIATE, así que
    # una importación grande frena otras escrituras del Núcleo mientras dura.
    # Acotarlo pediría cambiar Base.tx() para todos; queda anotado, sin tocar.
    with p.db.tx():                           # UNA sola transacción: todo o nada
        for persona in plan.personas:
            asegurar_persona(persona)

        for inter in plan.interacciones:
            if not inter.es_publica:
                continue                      # privada o desconocida: ya contada, no entra
            if not inter.mensaje_id:
                continue                      # sin id: ya contada, nunca se colapsa en "None"
            resuelto = persona_de_interaccion(inter)
            if resuelto is None:
                resumen["sin_autor_descartadas"] += 1
                continue
            key, pid, iid = resuelto
            sin_texto = com.tiene_regla(pid, "no_recordar")
            inter_id, nueva = com.registrar_interaccion(
                identidad_id=iid, red=inter.red, mensaje_id=inter.mensaje_id,
                tipo=inter.tipo or "comentario",
                texto=None if sin_texto else inter.texto,
                registrada_por="muse", ocurrio_en=inter.ocurrio_en,
                url=None if sin_texto else inter.url, restringida=sin_texto,
                clasificacion=inter.clasificacion)
            resumen["guardadas" if nueva else "ya_estaban"] += 1
            if not sin_texto:
                publica_de.setdefault(key, inter_id)

        # no_recordar también sobre lo que YA estaba guardado (regla agregada
        # entre dos importaciones): se limpia lo guardado, no solo lo nuevo.
        for persona in plan.personas:
            if any(tipo == "no_recordar" for tipo, _ in persona.reglas):
                resumen["textos_borrados_no_recordar"] += com.restringir_interacciones_de(
                    persona_id[persona.key])

        for persona in plan.personas:
            fuente_inter = publica_de.get(persona.key)
            for tema in persona.temas:
                if fuente_inter is None:
                    resumen["temas_sin_fuente"] += 1
                else:
                    com.agregar_tema(persona_id[persona.key], tema, fuente_inter)

        def resolver_ref(ref) -> tuple[int, int] | None:
            """Referencia de vínculo -> (identidad_id, persona_id), o None si no se puede."""
            red_ref: str | None = None
            id_ref: str | None = None
            persona: _PersonaPlan | None = None
            clave_ref: str | None = None
            if isinstance(ref, dict):
                cruda_red = ref.get("platform") or ref.get("plataforma") or ref.get("red")
                if cruda_red:
                    red_ref = _red(cruda_red)
                    clave_ref = _clave_red(cruda_red)
                if ref.get("id") is not None:
                    id_ref = _id_en_red(cruda_red, ref["id"]) if cruda_red else str(ref["id"])
                if ref.get("key"):
                    persona = plan.por_key.get(str(ref["key"]))
                if persona is None and red_ref and id_ref is not None:
                    persona = plan.por_plataforma_id.get((red_ref, id_ref))
                if persona is None and clave_ref and (ref.get("username") or ref.get("usuario")):
                    persona = plan.por_usuario_red.get(
                        (clave_ref, _norm(ref.get("username") or ref.get("usuario"))))
                if persona is None and red_ref is None and (ref.get("username") or ref.get("usuario")):
                    # Sin plataforma en la referencia sí vale el respaldo global;
                    # con plataforma, jamás se cae a buscar en cualquier red.
                    # Pero si ese username empata con MÁS de una persona (p. ej.
                    # el mismo nombre en redes distintas), no se adivina: la
                    # referencia no se resuelve y el vínculo se salta y se cuenta.
                    clave_u = _norm(ref.get("username") or ref.get("usuario"))
                    if plan.conteos_usuario.get(clave_u, 0) <= 1:
                        persona = plan.por_usuario_persona.get(clave_u)
            else:
                texto = str(ref)
                con_red = False
                if ":" in texto:
                    red_c, _, resto = texto.partition(":")
                    if _norm(red_c) in _REDES and resto:
                        con_red = True
                        red_ref = _red(red_c)
                        clave_ref = _clave_red(red_c)
                        persona = (plan.por_plataforma_id.get((red_ref, resto))
                                   or plan.por_usuario_red.get((clave_ref, _norm(resto))))
                    elif resto and _norm(red_c) and " " not in red_c.strip():
                        # Plataforma desconocida: su prefijo distingue la red.
                        con_red = True
                        red_ref = "otra"
                        clave_ref = _clave_red(red_c)
                        id_ref = _id_en_red(red_c, resto)
                        persona = (plan.por_plataforma_id.get((red_ref, id_ref))
                                   or plan.por_usuario_red.get((clave_ref, _norm(resto))))
                if persona is None and not con_red:
                    # Una key es única en el archivo; un username que empata
                    # con más de una persona, no: no se resuelve (se salta).
                    persona = plan.por_key.get(texto)
                    if persona is None and plan.conteos_usuario.get(_norm(texto), 0) <= 1:
                        persona = plan.por_usuario_persona.get(_norm(texto))
            if persona is None:
                return None
            pid = asegurar_persona(persona)
            ids = identidad_de.get(persona.key) or {}
            if red_ref and red_ref in ids:
                return ids[red_ref], pid
            if red_ref and id_ref is not None:
                iid, pid = com.identidad(red_ref, id_ref, persona.username, persona_id=pid)
                ids[red_ref] = iid
                identidad_de[persona.key] = ids
                return iid, pid
            if red_ref:
                # La persona no tiene identidad en esa red en el archivo: se
                # reutiliza una existente; no se inventa un id.
                for (r, idp), otra in plan.por_plataforma_id.items():
                    if otra is persona and r == red_ref:
                        iid, pid = com.identidad(r, idp, persona.username, persona_id=pid)
                        ids[r] = iid
                        identidad_de[persona.key] = ids
                        return iid, pid
            if not ids:
                return None
            # Sin plataforma (o sin id en esa red): una identidad existente.
            return next(iter(ids.values())), pid

        for estado, refs in plan.vinculos:
            a = resolver_ref(refs[0])
            b = resolver_ref(refs[1])
            if a is None or b is None or a[0] == b[0]:
                resumen["vinculos_saltados"] += 1
                continue
            com.vincular(a[0], b[0], estado, _EVIDENCIA_VINCULO,
                         "manager" if estado != "probable" else "muse")

        # Rol tras unir: UN solo rol por persona canónica, ya fusionada. Entre
        # los roles explícitos del grupo gana cualquiera distinto de «fan»
        # sobre «fan» (el primero no-fan en orden del archivo); así importar
        # dos veces el mismo archivo deja el mismo rol. Un grupo sin ningún
        # `role` explícito no se toca: queda el rol que ya hubiera en el Núcleo.
        roles_por_canonica: dict[int, str] = {}
        for persona in plan.personas:
            rol_explicito = rol_de_key.get(persona.key)
            if rol_explicito is None or persona.key not in persona_id:
                continue
            canonica = com.canonica(persona_id[persona.key])
            previo = roles_por_canonica.get(canonica)
            if previo is None or (previo == "fan" and rol_explicito != "fan"):
                roles_por_canonica[canonica] = rol_explicito
        for canonica, rol_final in roles_por_canonica.items():
            com.poner_rol(canonica, rol_final)

        # Privacidad tras unir: un vínculo confirmado pudo fusionar a alguien
        # con `no_recordar` DESPUÉS de guardar las interacciones de la otra
        # persona. Se vuelve a restringir con el id canónico (restringir_*
        # resuelve la canónica) y cualquier no_recordar ya guardado.
        for persona in plan.personas:
            pid = persona_id.get(persona.key)
            if pid is not None and com.tiene_regla(pid, "no_recordar"):
                resumen["textos_borrados_no_recordar"] += com.restringir_interacciones_de(pid)
    return resumen
