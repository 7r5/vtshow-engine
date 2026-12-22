"""La copia de los respaldos en la NUBE, cifrada de nuestro lado (issue #127, destino elegido: Google Drive).

`copiar_fuera` deja el respaldo más reciente de cada base, verificado, en una carpeta de paso (`<copia>/<base>/*.db`).
Esto la sube con `rclone` a un remoto CIFRADO («crypt») montado sobre el almacenamiento, y solo da la subida por buena
cuando `rclone cryptcheck` confirma que lo que hay allá es lo de acá. Las bases traen datos de fans: lo que llega a
la nube siempre va cifrado (contenido y nombres) con una clave que vive FUERA del NAS; Google nunca ve texto claro.

  * No hay claves aquí: viven en `rclone.conf` (0600, fuera del repo) que escribe `vtshow nube-configurar`.
  * La retención de la nube es la misma de la carpeta de paso (N días, siempre las 3 más nuevas de cada base) y se
    borra solo después de una subida verificada: si la carpeta de paso se vacía, la nube NO se vacía con ella.
  * El estado (`copia-nube.json`, en la carpeta de paso) guarda de qué momento es la copia que ya está verificada en
    la nube. La alarma (`revisar`) es la EDAD de esa copia: si la carpeta de paso no se renueva, o la subida falla,
    o `cryptcheck` no cuadra, la edad crece y sale.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from .reloj import HORA, Reloj
from .respaldo_fuera import CONSERVAR_DIAS_DEFECTO, MAXIMO_H_DEFECTO, SIEMPRE_CONSERVAR, _epoch_ms, _leer

ESTADO = "copia-nube.json"
PATRON = "*/*.db"                      # <base>/<archivo>.db: solo los respaldos, nunca el estado ni los temporales
TOPE_S = 3600                          # una subida de menos de 10 MB que tarda más de una hora ya falló

Ejecutar = Callable[[list[str]], tuple[int, str]]


class NubeError(RuntimeError):
    """Algo de la nube falló. El mensaje nunca lleva claves ni el token: solo qué paso y la última línea de rclone."""


def ejecutor(rclone: str = "rclone", *, entorno: dict | None = None) -> Ejecutar:
    """El ejecutor real: `rclone` con los argumentos que se le den. (código, salida). Si salió bien, la salida es SOLO
    stdout (rclone avisa por stderr cosas que no son la respuesta, y `lsjson` se tiene que poder leer como JSON); si
    falló, trae también stderr, que es donde dice por qué."""
    def correr(argumentos: list[str]) -> tuple[int, str]:
        try:
            r = subprocess.run([rclone, *argumentos], capture_output=True, text=True, timeout=TOPE_S,
                               env={**os.environ, **(entorno or {})})
        except FileNotFoundError:
            raise NubeError(f"no está `{rclone}` en este equipo (la imagen del servicio copia-nube lo trae)") from None
        except subprocess.TimeoutExpired:
            raise NubeError(f"`rclone {argumentos[0]}` tardó más de {TOPE_S // 60} min") from None
        return r.returncode, (r.stdout or "") + ("" if r.returncode == 0 else (r.stderr or ""))
    return correr


def _ultima_linea(salida: str) -> str:
    lineas = [l.strip() for l in salida.splitlines() if l.strip()]
    return (lineas[-1] if lineas else "sin mensaje")[:300]


def _paso(ejecutar: Ejecutar, que: str, argumentos: list[str]) -> str:
    codigo, salida = ejecutar(argumentos)
    if codigo != 0:
        raise NubeError(f"{que}: rclone salió con {codigo}: {_ultima_linea(salida)}")
    return salida


def _raiz(remoto: str) -> str:
    """`nube:` o `nube:carpeta` → con la barra final para pegarle una ruta."""
    return remoto if remoto.endswith((":", "/")) else remoto + "/"


def _escribir_estado(carpeta: Path, estado: dict) -> None:
    carpeta.mkdir(parents=True, exist_ok=True)
    temporal = carpeta / (ESTADO + ".tmp")
    temporal.write_text(json.dumps(estado, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporal, carpeta / ESTADO)


def leer_estado(copia: Path | str) -> dict | None:
    try:
        datos = json.loads((Path(copia) / ESTADO).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return datos if isinstance(datos, dict) else None


def _podar_nube(ejecutar: Ejecutar, remoto: str, ahora_ms: int, conservar_dias: int) -> int:
    """Borra de la nube lo que ya pasó la retención, igual que la carpeta de paso: por base, siempre quedan las 3 más
    nuevas. Solo se llama después de una subida verificada."""
    listado = json.loads(_paso(ejecutar, "listar la nube", ["lsjson", "-R", "--files-only", remoto]) or "[]")
    por_base: dict[str, list[str]] = {}
    for item in listado:
        ruta = item.get("Path", "")
        if "/" in ruta and ruta.endswith(".db"):
            por_base.setdefault(ruta.rsplit("/", 1)[0], []).append(ruta)
    borradas = 0
    for rutas in por_base.values():
        for vieja in sorted(rutas, reverse=True)[SIEMPRE_CONSERVAR:]:
            hora = _epoch_ms(vieja.rsplit("/", 1)[1])
            if hora is not None and ahora_ms - hora > conservar_dias * 24 * HORA:
                _paso(ejecutar, "borrar una copia vieja de la nube", ["deletefile", _raiz(remoto) + vieja])
                borradas += 1
    return borradas


def subir(copia: Path | str, remoto: str, reloj: Reloj, *, ejecutar: Ejecutar | None = None,
          conservar_dias: int = CONSERVAR_DIAS_DEFECTO, estado_en: Path | str | None = None) -> dict:
    """Sube lo de la carpeta de paso al remoto cifrado y lo verifica. Deja `copia-nube.json`.

    `copia_ms` (de qué momento es lo verificado en la nube) solo avanza si la subida Y el `cryptcheck` salieron bien.
    Si la carpeta de paso no tiene una copia completa, no sube nada. Si ya está subida la última, no hace nada.
    `estado_en`: dónde se guarda `copia-nube.json` (por defecto la carpeta de paso; en el compose es un volumen aparte
    porque la carpeta de paso se monta de solo lectura)."""
    copia = Path(copia)
    estado_en = Path(estado_en) if estado_en else copia
    ejecutar = ejecutar or ejecutor()
    ahora = reloj.ahora()
    previo = leer_estado(estado_en) or {}
    paso = _leer(copia) or {}
    objetivo = paso.get("ultima_copia_ms")
    if objetivo is not None and previo.get("copia_ms") == objetivo and not previo.get("errores"):
        return {**previo, "sin_cambios": True}            # ya está subida y verificada la última: nada que hacer
    errores: list[str] = []
    estado = {"version": 1, "intento_ms": ahora, "errores": errores, "conservar_dias": conservar_dias,
              "remoto": remoto.split(":", 1)[0] + ":", "borradas": 0,
              "copia_ms": previo.get("copia_ms"), "subida_ms": previo.get("subida_ms"), "subidas": previo.get("subidas", [])}
    if objetivo is None:
        errores.append(f"la carpeta de paso {copia} no tiene una copia completa que subir (¿corre copia-fuera?)")
    else:
        try:
            filtro = ["--include", PATRON]
            _paso(ejecutar, "subir", ["copy", str(copia), remoto, *filtro, "--immutable", "--transfers", "2", "--stats", "0"])
            _paso(ejecutar, "comprobar lo subido (cryptcheck)", ["cryptcheck", str(copia), remoto, *filtro, "--one-way"])
            estado.update(copia_ms=objetivo, subida_ms=ahora,
                          subidas=[{"archivo": f"{b['base']}/{b['archivo']}", "bytes": b["bytes"], "sha256": b["sha256"]}
                                   for b in paso.get("bases", [])])
            estado["borradas"] = _podar_nube(ejecutar, remoto, ahora, conservar_dias)
        except NubeError as e:
            errores.append(str(e))
        except ValueError as e:
            errores.append(f"la lista de la nube no se pudo leer: {e}")
    _escribir_estado(estado_en, estado)
    return estado


def revisar(estado_en: Path | str, reloj: Reloj, *, maximo_h: float = MAXIMO_H_DEFECTO) -> tuple[bool, str]:
    """(¿al día?, qué decir). La edad es la de la copia que YA está verificada en la nube, no la del último intento.
    `estado_en`: la carpeta donde `subir` guarda `copia-nube.json`."""
    estado = leer_estado(estado_en)
    if estado is None or estado.get("copia_ms") is None:
        return False, f"nunca se verificó una copia en la nube (no hay {ESTADO} con una subida verificada en {estado_en})"
    horas = (reloj.ahora() - int(estado["copia_ms"])) / HORA
    if horas > maximo_h:
        return False, (f"la última copia verificada en la nube tiene {horas:.1f} h (tope {maximo_h:g} h); "
                       f"últimos errores: {estado.get('errores') or 'ninguno'}")
    n = len(estado.get("subidas", []))
    return True, f"copia en la nube al día: hace {horas:.1f} h ({n} archivo(s) subidos en la última subida)"
