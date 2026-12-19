"""Importar la comunidad del sistema actual (`fans.json`) a la base del personaje.

El sistema actual guarda personas, interacciones, temas, reglas por persona y
vínculos entre redes en un solo JSON. Ese archivo es DATO DE FANS: vive fuera
del repo, y de él solo salen de aquí conteos — nunca nombres, textos ni notas —
en el resumen, en los logs o en un error.

Reglas del importador (el formato completo está en `docs/comunidad-importar.md`):

- Las escrituras pasan por `Comunidad` (identidad, registrar_interaccion,
  agregar_tema, agregar_regla, vincular), nunca por SQL directo.
- Idempotente: reimportar el mismo archivo no duplica personas, identidades,
  interacciones, temas ni reglas.
- Los DMs no se importan: ni su texto ni su existencia como interacción.
- Lo privado no se importa: `nombre_real_privado`, las `notas` de las personas,
  los `nota*`/`note` de las interacciones y la `evidencia` de los vínculos se
  quedan en el sistema actual. El vínculo importado lleva una evidencia fija
  que dice de dónde salió, sin copiar la original.
- Una persona con la regla `no_recordar` entra sin textos: sus interacciones
  se registran sin texto y restringidas.
- Los temas de una persona cuelgan de una de sus interacciones públicas
  importadas (el esquema lo exige); sin ninguna, el tema se cuenta como
  saltado, no se inventa una fuente.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .personaje import NucleoPersonaje

_REDES = {
    "instagram": "instagram", "threads": "threads", "youtube": "youtube",
    "facebook": "facebook", "tiktok": "tiktok", "twitch": "twitch",
    "ko-fi": "kofi", "kofi": "kofi", "discord": "discord",
}
_ROLES = {"fan": "fan", "manager": "manager", "equipo_lunika": "equipo",
          "equipo": "equipo", "propia": "propia", "otra_vtuber": "otra_vtuber"}
_TIPOS_REGLA = ("no_recordar", "ignorar_tema", "tono_serio_y_escalar",
                "permiso_contenido", "no_es_fan")
_EVIDENCIA_VINCULO = "importado del fans.json del sistema actual (la evidencia original no se importa)"


def _norm(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto).lower().strip())
                   if not unicodedata.combining(c))


def _red(plataforma: str | None) -> str:
    return _REDES.get(_norm(plataforma or ""), "otra")


def _ms(fecha) -> int | None:
    if not fecha:
        return None
    try:
        return int(datetime.fromisoformat(str(fecha).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _es_dm(interaccion: dict) -> bool:
    fuente = _norm(interaccion.get("source") or "")
    return "dm" in fuente.split("_") or "mensaje_directo" in fuente or fuente in ("dm", "direct")


def _tipo(interaccion: dict) -> str:
    fuente = _norm(interaccion.get("source") or "")
    if "post" in fuente or "publicacion" in fuente:
        return "post"
    if "respuesta" in fuente or "reply" in fuente or "hilo" in fuente:
        return "respuesta_hilo"
    if "chat" in fuente:
        return "chat"
    if "reaccion" in fuente:
        return "reaccion"
    return "comentario"


def _reglas_de(persona: dict) -> list[tuple[str, dict]]:
    """Reglas de una persona del archivo: campo `reglas` y etiquetas conocidas."""
    reglas: list[tuple[str, dict]] = []
    for r in persona.get("reglas") or []:
        if isinstance(r, str) and _norm(r) in _TIPOS_REGLA:
            reglas.append((_norm(r), {}))
        elif isinstance(r, dict) and _norm(r.get("tipo") or "") in _TIPOS_REGLA:
            reglas.append((_norm(r["tipo"]), dict(r.get("parametros") or {})))
    for etiqueta in persona.get("tags") or []:
        e = _norm(etiqueta)
        if e in _TIPOS_REGLA:
            reglas.append((e, {}))
        elif e.startswith("ignorar_tema:"):
            reglas.append(("ignorar_tema", {"tema": str(etiqueta).split(":", 1)[1].strip()}))
        elif e in ("tono_serio", "serio"):
            reglas.append(("tono_serio_y_escalar", {}))
    rol = _ROLES.get(_norm(persona.get("role") or "fan"), "fan")
    if rol in ("equipo", "propia", "otra_vtuber"):
        reglas.append(("no_es_fan", {}))
    vistas: list[tuple[str, dict]] = []
    for tipo, parametros in reglas:
        if (tipo, tuple(sorted(parametros.items()))) not in [(t, tuple(sorted(p.items()))) for t, p in vistas]:
            vistas.append((tipo, parametros))
    return vistas


def _refs_vinculo(entrada) -> tuple | None:
    """Saca las dos referencias de un vínculo, en las formas que usa el archivo."""
    if isinstance(entrada, (list, tuple)) and len(entrada) == 2:
        return entrada[0], entrada[1]
    if not isinstance(entrada, dict):
        return None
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
    """Lo que el archivo trae, ya normalizado. Sin nombres en el resumen."""

    def __init__(self, datos: dict):
        self.personas = [p for p in datos.get("people") or [] if isinstance(p, dict)]
        self.interacciones = [i for i in datos.get("interactions") or [] if isinstance(i, dict)]
        entre = datos.get("identidades_entre_redes") or {}
        self.vinculos = (
            [("confirmado", e) for e in entre.get("vinculos_confirmados") or []]
            + [("probable", e) for e in entre.get("vinculos_probables") or []]
            + [("no_confundir", e) for e in entre.get("no_confundir") or []])
        self.por_key: dict[str, dict] = {}
        self.por_usuario: dict[str, dict] = {}
        self.por_plataforma_id: dict[tuple[str, str], dict] = {}
        for persona in self.personas:
            if persona.get("key"):
                self.por_key[str(persona["key"])] = persona
            if persona.get("username"):
                self.por_usuario[_norm(persona["username"])] = persona
            for plataforma, idp in (persona.get("platform_ids") or {}).items():
                self.por_plataforma_id[(_red(plataforma), str(idp))] = persona

    def resumen(self) -> dict:
        return {
            "personas": len(self.personas),
            "identidades": sum(len(p.get("platform_ids") or {}) for p in self.personas),
            "interacciones": sum(1 for i in self.interacciones if not _es_dm(i)),
            "dms_descartadas": sum(1 for i in self.interacciones if _es_dm(i)),
            "temas": sum(len(p.get("temas") or []) for p in self.personas),
            "reglas": sum(len(_reglas_de(p)) for p in self.personas),
            "vinculos": sum(1 for _ in self.vinculos),
        }


def importar(p: "NucleoPersonaje", datos: dict, *, fuente: str, guardar: bool = True) -> dict:
    """Importa el `fans.json` ya leído. Con `guardar=False` solo cuenta.

    El resumen trae SOLO conteos: ningún nombre, texto ni nota del archivo.
    """
    plan = _Plan(datos)
    resumen = {"fuente": fuente, **plan.resumen(), "guardadas": 0, "ya_estaban": 0,
               "temas_sin_fuente": 0, "vinculos_saltados": 0}
    if not guardar:
        return resumen

    com = p.comunidad
    persona_id: dict[str, int] = {}        # key del archivo -> persona canónica
    identidad_de: dict[str, dict[str, int]] = {}  # key -> red -> identidad_id
    publica_de: dict[str, int] = {}        # key -> una interacción pública importada

    def asegurar_persona(persona: dict) -> int:
        key = str(persona.get("key") or persona.get("username") or "")
        if key in persona_id:
            return persona_id[key]
        pid = None
        ids: dict[str, int] = {}
        nombre = persona.get("name") or persona.get("username")
        for plataforma, idp in (persona.get("platform_ids") or {}).items():
            red = _red(plataforma)
            iid, pid = com.identidad(red, str(idp), persona.get("username"),
                                     nombre=nombre, persona_id=pid)
            ids[red] = iid
        if pid is None:
            pid = com.crear_persona(nombre or key)
        rol = _ROLES.get(_norm(persona.get("role") or "fan"), "fan")
        if rol != "fan":
            com.poner_rol(pid, rol)
        persona_id[key] = pid
        identidad_de[key] = ids
        for tipo, parametros in _reglas_de(persona):
            vigentes = {(r["tipo"], tuple(sorted(r["parametros"].items()))) for r in com.reglas_vigentes(pid)}
            if (tipo, tuple(sorted(parametros.items()))) not in vigentes:
                com.agregar_regla(pid, tipo, parametros, creada_por="muse")
        return pid

    for persona in plan.personas:
        asegurar_persona(persona)

    def persona_de_interaccion(inter: dict) -> tuple[str, int, int]:
        """(key, persona_id, identidad_id) del autor, creándolo si no está en people[]."""
        red = _red(inter.get("platform"))
        autor_id = inter.get("author_id")
        persona = None
        if autor_id is not None:
            persona = plan.por_plataforma_id.get((red, str(autor_id)))
        if persona is None and inter.get("author_username"):
            persona = plan.por_usuario.get(_norm(inter["author_username"]))
        if persona is not None:
            key = str(persona.get("key") or persona.get("username") or "")
            pid = asegurar_persona(persona)
        else:
            key = f"{red}:{inter.get('author_username') or autor_id}"
            if key in persona_id:
                pid = persona_id[key]
            else:
                pid = None
        ids = identidad_de.setdefault(key, {})
        if red not in ids:
            iid, pid = com.identidad(red, str(autor_id or inter.get("author_username") or "?"),
                                     inter.get("author_username"), nombre=inter.get("author_name"),
                                     persona_id=pid)
            ids[red] = iid
            persona_id[key] = pid
        return key, persona_id[key], ids[red]

    for inter in plan.interacciones:
        if _es_dm(inter):
            continue
        key, pid, iid = persona_de_interaccion(inter)
        sin_texto = com.tiene_regla(pid, "no_recordar")
        _, nueva = com.registrar_interaccion(
            identidad_id=iid, red=_red(inter.get("platform")),
            mensaje_id=str(inter.get("id") or inter.get("comment_id") or inter.get("message_id")),
            tipo=_tipo(inter), texto=None if sin_texto else inter.get("text"),
            registrada_por="muse", ocurrio_en=_ms(inter.get("created_at")),
            url=inter.get("post_url"), restringida=sin_texto,
            clasificacion=inter.get("sentiment") if isinstance(inter.get("sentiment"), str) else None)
        resumen["guardadas" if nueva else "ya_estaban"] += 1
        if not sin_texto:
            publica_de.setdefault(key, _ultima_interaccion(p, iid))

    for persona in plan.personas:
        key = str(persona.get("key") or persona.get("username") or "")
        fuente_inter = publica_de.get(key)
        for tema in persona.get("temas") or []:
            if fuente_inter is None:
                resumen["temas_sin_fuente"] += 1
            else:
                com.agregar_tema(persona_id[key], str(tema), fuente_inter)

    def resolver_ref(ref) -> tuple[int, int] | None:
        """Referencia de vínculo -> (identidad_id, persona_id), o None."""
        if isinstance(ref, dict):
            red = _red(ref.get("platform") or ref.get("plataforma") or ref.get("red"))
            persona = None
            if ref.get("key"):
                persona = plan.por_key.get(str(ref["key"]))
            if persona is None and ref.get("id") is not None:
                persona = plan.por_plataforma_id.get((red, str(ref["id"])))
            if persona is None and (ref.get("username") or ref.get("usuario")):
                persona = plan.por_usuario.get(_norm(ref.get("username") or ref.get("usuario")))
            if persona is None:
                return None
            pid = asegurar_persona(persona)
            key = str(persona.get("key") or persona.get("username") or "")
            ids = identidad_de.setdefault(key, {})
            if red not in ids:
                idp = (persona.get("platform_ids") or {}).get(ref.get("platform") or ref.get("plataforma"))
                iid, pid = com.identidad(red, str(ref.get("id") or idp or persona.get("username")),
                                         persona.get("username"), persona_id=pid)
                ids[red] = iid
            return ids[red], pid
        texto = str(ref)
        persona = plan.por_key.get(texto) or plan.por_usuario.get(_norm(texto))
        if persona is None and ":" in texto:
            red, _, resto = texto.partition(":")
            persona = plan.por_plataforma_id.get((_red(red), resto)) or plan.por_usuario.get(_norm(resto))
        if persona is None:
            return None
        pid = asegurar_persona(persona)
        key = str(persona.get("key") or persona.get("username") or "")
        ids = identidad_de.get(key) or {}
        if not ids:
            return None
        return next(iter(ids.values())), pid

    for estado, entrada in plan.vinculos:
        refs = _refs_vinculo(entrada)
        a = resolver_ref(refs[0]) if refs else None
        b = resolver_ref(refs[1]) if refs else None
        if a is None or b is None or a[0] == b[0]:
            resumen["vinculos_saltados"] += 1
            continue
        com.vincular(a[0], b[0], estado, _EVIDENCIA_VINCULO,
                     "manager" if estado != "probable" else "muse")
    return resumen


def _ultima_interaccion(p: "NucleoPersonaje", identidad_id: int) -> int:
    return p.db.valor(
        "SELECT MAX(id) FROM interacciones WHERE identidad_id = ? AND visibilidad = 'publica' "
        "AND restringida = 0", (identidad_id,))
