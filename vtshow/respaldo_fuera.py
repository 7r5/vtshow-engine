"""La copia de los respaldos FUERA del pool (issue #127).

`respaldar` deja 72 respaldos por base en la misma máquina que los datos: si el disco o el pool se pierde, se pierden
las bases y sus respaldos juntos. Esto copia el respaldo más reciente de cada base a otro destino (un disco externo,
otro equipo montado, lo que decida el manager: aquí es solo una carpeta), comprueba que la copia es idéntica
(SHA-256) y sana (`integrity_check`), conserva N días y deja en el destino un archivo de estado con la fecha, los bytes
y el hash de cada copia. `revisar` dice si la última copia COMPLETA tiene más de 26 h; es lo que mira el healthcheck.

No cifra: si el destino es una nube o un equipo ajeno, el cifrado va en el destino (ver docs/despliegue-nas.md).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from pathlib import Path

from .reloj import HORA, Reloj
from .respaldo import RespaldoInvalido, _integridad

ESTADO = "copia-fuera.json"
MAXIMO_H_DEFECTO = 26                  # 24 h de ciclo + 2 de holgura
CONSERVAR_DIAS_DEFECTO = 14
SIEMPRE_CONSERVAR = 3                  # aunque sean viejas, las 3 copias más nuevas de cada base nunca se borran
_MARCA = re.compile(r"-(\d{8}T\d{12}Z)\.db$")


def _sha256(ruta: Path) -> str:
    h = hashlib.sha256()
    with ruta.open("rb") as f:
        for bloque in iter(lambda: f.read(1 << 20), b""):
            h.update(bloque)
    return h.hexdigest()


def _epoch_ms(nombre: str) -> int | None:
    """La hora del respaldo, de la marca UTC de su nombre (`<base>-20261221T180500123456Z.db`)."""
    from datetime import datetime, timezone
    m = _MARCA.search(nombre)
    if not m:
        return None
    return int(datetime.strptime(m.group(1)[:-1], "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc).timestamp() * 1000)


def _escribir_estado(destino: Path, estado: dict) -> None:
    temporal = destino / (ESTADO + ".tmp")
    temporal.write_text(json.dumps(estado, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporal, destino / ESTADO)


def _copiar_una(origen: Path, carpeta_destino: Path) -> dict:
    """La copia de un respaldo, verificada. Si ya estaba (misma marca y mismo hash) no se vuelve a copiar."""
    _integridad(origen)                                           # no se copia un respaldo dañado
    carpeta_destino.mkdir(parents=True, exist_ok=True)
    final = carpeta_destino / origen.name
    hash_origen = _sha256(origen)
    if not (final.is_file() and _sha256(final) == hash_origen):
        temporal = final.with_name(final.name + ".tmp")
        shutil.copyfile(origen, temporal)
        with temporal.open("rb") as f:
            os.fsync(f.fileno())
        if _sha256(temporal) != hash_origen:
            temporal.unlink(missing_ok=True)
            raise RespaldoInvalido(f"la copia de {origen.name} no quedó idéntica al origen")
        _integridad(temporal, inmutable=False)
        os.replace(temporal, final)
    return {"archivo": final.name, "bytes": final.stat().st_size, "sha256": hash_origen}


def _podar(carpeta: Path, ahora_ms: int, conservar_dias: int) -> int:
    copias = sorted(carpeta.glob("*.db"), reverse=True)           # la marca UTC ordena por fecha
    borradas = 0
    for vieja in copias[SIEMPRE_CONSERVAR:]:
        hora = _epoch_ms(vieja.name)
        if hora is not None and ahora_ms - hora > conservar_dias * 24 * HORA:
            vieja.unlink()
            borradas += 1
    return borradas


def copiar_fuera(respaldos: Path | str, destino: Path | str, reloj: Reloj, *,
                 conservar_dias: int = CONSERVAR_DIAS_DEFECTO) -> dict:
    """Copia el respaldo más reciente de cada base (`<respaldos>/<base>/*.db`) a `<destino>/<base>/` y deja el estado.

    `ultima_copia_ms` solo avanza si TODAS las bases se copiaron bien: con una que falle, la edad sigue creciendo y la
    alarma de `revisar` sale. Nunca toca `respaldos`."""
    respaldos, destino = Path(respaldos), Path(destino)
    destino.mkdir(parents=True, exist_ok=True)
    ahora = reloj.ahora()
    bases: list[dict] = []
    errores: list[str] = []
    carpetas = sorted(c for c in respaldos.iterdir() if c.is_dir()) if respaldos.is_dir() else []
    if not carpetas:
        errores.append(f"no hay respaldos que copiar en {respaldos}")
    for carpeta in carpetas:
        dbs = sorted(carpeta.glob("*.db"))
        if not dbs:
            errores.append(f"{carpeta.name}: la carpeta no tiene ningún respaldo")
            continue
        try:
            copia = _copiar_una(dbs[-1], destino / carpeta.name)
            copia.update(base=carpeta.name, copiado_ms=ahora, podadas=_podar(destino / carpeta.name, ahora, conservar_dias))
            bases.append(copia)
        except (RespaldoInvalido, OSError, sqlite3.DatabaseError) as e:
            errores.append(f"{carpeta.name}: {type(e).__name__}: {e}")
    previo = _leer(destino)
    completa = bool(bases) and not errores
    estado = {"version": 1, "intento_ms": ahora, "errores": errores, "bases": bases, "conservar_dias": conservar_dias,
              "ultima_copia_ms": ahora if completa else (previo or {}).get("ultima_copia_ms")}
    _escribir_estado(destino, estado)
    return estado


def _leer(destino: Path) -> dict | None:
    try:
        datos = json.loads((Path(destino) / ESTADO).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return datos if isinstance(datos, dict) else None


def revisar(destino: Path | str, reloj: Reloj, *, maximo_h: float = MAXIMO_H_DEFECTO) -> tuple[bool, str]:
    """(¿al día?, qué decir). La edad es la de la última copia COMPLETA, no la del último intento."""
    estado = _leer(Path(destino))
    if estado is None or estado.get("ultima_copia_ms") is None:
        return False, f"nunca se completó una copia fuera del pool en {destino} (no hay {ESTADO} con una copia completa)"
    horas = (reloj.ahora() - int(estado["ultima_copia_ms"])) / HORA
    resumen = ", ".join(f"{b['base']} {b['bytes']} B" for b in estado.get("bases", []))
    if horas > maximo_h:
        return False, f"la última copia completa fuera del pool tiene {horas:.1f} h (tope {maximo_h:g} h); últimos errores: {estado.get('errores') or 'ninguno'}"
    return True, f"copia fuera del pool al día: hace {horas:.1f} h ({resumen})"
