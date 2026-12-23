"""El ciclo de la cocina en la PC: tomar → latir → cocinar → verificar → reportar.

Una cocina a la vez. Si la cocina deja de avanzar, el adaptador deja de latir, el Núcleo la marca
«atorada» y se queda así hasta que el manager decida (`destrabar_cocina`): ni se mata, ni se reintenta,
ni hay un timeout silencioso. Si el Núcleo dice que el trabajo ya no es nuestro, se detiene la cocina.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..errores import ErrorVtshow, InvarianteRota, NoAutenticado, NoEncontrado, SinPermiso
from . import bpm as bpm_mod
from . import alinear_voz, entrega, envolvente, fuente, genero, intro, letra, letra_internet, letra_oida, partir
from .cliente import ClienteCocina, ErrorRed
from .pc import Candado, ConfigPC, Diario, DiarioDanado, Proceso, Pulso, cocinas_vivas, lanzar, leer_cola, ultimo_json
from .sinventana import sin_ventana

log = logging.getLogger("vtshow.cocina")
BPM_MIN, BPM_MAX = 40, 250          # lo que acepta la base


def _con_lo_oido(c: letra_oida.Contraste | None) -> str:
    """Lo que dijo la segunda señal (lo que Whisper sí oyó) para el aviso de la letra de internet; nada si no habló."""
    if c is None or c.veredicto == letra_oida.SIN_DATOS:
        return ""
    if c.veredicto == letra_oida.CONFIRMA:
        return f"; lo que Whisper oyó la confirma (coincide {c.coincidencia:.0%} de {c.palabras} palabras)"
    return f"; lo que Whisper oyó ni la confirma ni la contradice (coincide {c.coincidencia:.0%} de {c.palabras} palabras)"


def _aviso_de_letra(hallada: letra_internet.Encontrada, alineada: letra_internet.Alineada) -> str:
    """Qué letra se puso y cómo se le dieron los tiempos; sin texto de la letra."""
    otra = ""
    if not hallada.misma_edicion:
        otra = f"; es de otra versión ({hallada.artista or 'sin artista'}, {round(hallada.duracion_s)} s): revísala"
    if alineada.modo == letra_internet.FORZADA:
        return (f"letra de internet ({hallada.fuente}): {len(alineada.lineas)} líneas, alineadas con la voz "
                f"original{otra}")
    if alineada.modo == letra_internet.TEXTO:
        e = alineada.emparejado
        return (f"letra de internet ({hallada.fuente}): {len(alineada.lineas)} líneas, con los tiempos puestos según lo "
                f"que Whisper oyó ({e.apoyadas} de {e.palabras} palabras){otra}")
    return (f"letra de internet ({hallada.fuente}): {len(alineada.lineas)} líneas alineadas con la voz "
            f"(desfase {alineada.desfase_s:+.2f} s){_con_lo_oido(alineada.contraste)}{otra}")


@dataclass(frozen=True)
class Tiempos:
    sondeo_s: float = 0.5           # cada cuánto se mira si la cocina terminó
    reintento_max_s: float = 30.0   # espera máxima entre reintentos de red


MAX_FUENTES = 2                     # la primera y una más: cada intento es una cocina entera


class FuenteRechazada(Exception):
    """Lo cocinado trae algo que no es la canción (#173): no se entrega."""


class NucleoDesactualizado(Exception):
    """El Núcleo respondió «tomar» sin el bloque `cancion`: es de una versión anterior a este adaptador. Cerrar el
    trabajo como fallido (y seguir tomando) quemaría los pedidos uno por uno por algo que no es de ellos."""


@dataclass(frozen=True)
class Trabajo:
    id: int
    personaje: str
    cancion_ref: int
    kid: int
    titulo: str
    artista: str | None
    fuente_url: str | None
    genero: str | None = None       # si ya tiene, lo puso el manager: no se busca otro


class Latidor(threading.Thread):
    """Late mientras la cocina avanza. Corre aparte: ni la búsqueda ni los hashes pueden hacerle perder el trabajo."""

    def __init__(self, cliente: ClienteCocina, trabajo_id: int, dueno: str, cada_s: float):
        super().__init__(daemon=True, name=f"latidor-{trabajo_id}")
        self.cliente, self.trabajo_id, self.dueno, self.cada_s = cliente, trabajo_id, dueno, cada_s
        self.progreso: Callable[[], bool] = lambda: True
        self.fase: str | None = None
        self.perdido = threading.Event()          # el Núcleo dijo que el trabajo ya no es nuestro
        self.sin_avance = False                   # la cocina no avanza: se deja de latir
        self._alto = threading.Event()

    def run(self) -> None:
        primero = True
        while primero or not self._alto.wait(self.cada_s):
            primero = False
            try:
                if not self.progreso():
                    if not self.sin_avance:
                        log.error("trabajo %s: la cocina no avanza; dejo de latir (el Núcleo la marcará atorada "
                                  "y decide el manager)", self.trabajo_id)
                    self.sin_avance = True
                    # Sin latir (latir la «revive»), solo se pregunta si el manager ya decidió: si descartó o
                    # regresó el trabajo, esta cocina ya no es de nadie y se detiene.
                    t = self.cliente.ver(self.trabajo_id)
                    if t.get("estado") not in ("cocinando", "verificando", "atorada") or t.get("lease_dueno") != self.dueno:
                        self.perdido.set()
                        return
                    continue
                self.sin_avance = False
                if not self.cliente.latido(self.trabajo_id, self.dueno, self.fase).get("continuar"):
                    self.perdido.set()
                    return
            except NoEncontrado:
                self.perdido.set()
                return
            except ErrorRed as e:
                log.warning("trabajo %s: sin red para latir (%s)", self.trabajo_id, e)
            except (NoAutenticado, SinPermiso) as e:
                log.error("trabajo %s: la API rechazó mi token (%s); sigo cocinando, el manager decide", self.trabajo_id, e)
            except Exception:                              # el latidor nunca se muere en silencio
                log.exception("trabajo %s: error al latir", self.trabajo_id)

    def parar(self) -> None:
        self._alto.set()
        if self.is_alive():
            self.join(timeout=5)


class Adaptador:
    def __init__(self, cfg: ConfigPC, cliente: ClienteCocina, metadatos: fuente.Metadatos, *,
                 tiempos: Tiempos = Tiempos(), candado: Candado | None = None,
                 duracion: Callable[[Path], float | None] | None = None,
                 procesos_vivos: Callable | None = None, generos: genero.Generos | None = None,
                 diario: Diario | None = None, letras: letra_internet.Letras | None = None,
                 letras_activas: Callable[[], bool] | None = None,
                 alineador: Callable[[Path, list[str]], list] | None = None):
        self.cfg, self.cliente, self.metadatos, self.t = cfg, cliente, metadatos, tiempos
        self.generos, self.letras, self.letras_activas = generos, letras, letras_activas
        self.alineador = alineador or (alinear_voz.Alineador(cfg.alineador_python, cfg.alineador_modelo)
                                       if cfg.alineador_python else None)
        self.candado = candado or Candado(cfg.estado / "cocina.lock", cfg.mutex)
        self.diario = diario or Diario(cfg.estado / "trabajo-en-curso.json")
        self.duracion = duracion or self._ffprobe
        self.procesos_vivos = procesos_vivos or self._cocinas_vivas
        self._fin_propio = 0.0                        # hora (epoch) en que esta instancia terminó su último trabajo
        self.parar = threading.Event()
        self.sigue: Callable[[], bool] = lambda: True     # ¿sigo sirviendo? (el vigilante, si lo hay: `vigilante.py`)
        self.actual: Latidor | None = None            # el latidor del trabajo en curso (para diagnóstico y pruebas)
        self._dicho: dict[str, float] = {}

    # ── bucle ──────────────────────────────────────────────────────

    def _aviso(self, clave: str, mensaje: str, *args, cada_s: float = 300.0) -> None:
        """Un aviso que se repetiría cada ciclo se dice una vez cada `cada_s`."""
        ahora = time.monotonic()
        if ahora - self._dicho.get(clave, -cada_s) >= cada_s:
            self._dicho[clave] = ahora
            log.warning(mensaje, *args)

    def servir(self, una_vez: bool = False) -> int:
        """Corre hasta `parar` (o hasta que `sigue` diga que no). `una_vez`: sale después del primer trabajo cocinado. Regresa los trabajos cocinados."""
        cocinados, espera = 0, self.cfg.espera_s
        while not self.parar.is_set() and self.sigue():
            try:
                hizo = self.ciclo()
                espera = self.cfg.espera_s
            except (NoAutenticado, SinPermiso) as e:
                raise SystemExit(f"la API rechazó el token de la cocina: {e}") from e
            except DiarioDanado:
                raise
            except NucleoDesactualizado as e:
                raise SystemExit(
                    f"el Núcleo es de una versión anterior a este adaptador: al tomar el trabajo {e} no mandó los datos "
                    "de la canción. No lo cierro como fallido ni sigo tomando pedidos. Actualiza el Núcleo "
                    "(docs/despliegue-nas.md); el trabajo quedará atorado y se repone con «destrabar_cocina» (reintentar)") from e
            except ErrorRed as e:
                hizo, espera = False, min(max(espera * 2, self.cfg.espera_s), 60.0)
                log.warning("sin red hacia la API (%s); reintento en %.0f s", e, espera)
            except Exception:                              # un error mío no tumba al servicio; el trabajo queda
                hizo, espera = False, min(max(espera * 2, self.cfg.espera_s), 60.0)   # en el diario o se atora
                log.exception("error inesperado en el ciclo; reintento en %.0f s", espera)
            cocinados += hizo
            if hizo and una_vez:
                break
            if not hizo:
                self.parar.wait(espera)
        return cocinados

    def _cocinas_vivas(self, patrones) -> list:
        """Las cocinas vivas, y también la sospecha de una que no se puede mirar (otra sesión o nivel de permisos):
        solo cuenta lo que cambió en la carpeta de trabajo después de que esta instancia terminó lo suyo."""
        return cocinas_vivas(patrones, carpetas=[self.cfg.trabajo], ventana_s=self.cfg.sin_progreso_s,
                             desde=self._fin_propio)

    def ciclo(self) -> bool:
        """Un intento: retoma el trabajo en curso o toma uno nuevo. True si cocinó algo."""
        previo = self.diario.leer()
        if not self.candado.tomar():
            self._aviso("candado", "hay otra cocina viva en esta PC (candado): no tomo nada")
            return False
        corrio = False
        try:
            if previo:
                corrio = True
                return self._retomar(previo)
            try:
                ajenas = self.procesos_vivos(self.cfg.procesos_de_cocina)
            except Exception as e:                         # si no se puede verificar, no se lanza
                self._aviso("sonda", "no pude verificar si hay una cocina viva (%s): no tomo nada", e)
                return False
            if ajenas:
                self._aviso("ajena", "ya hay una cocina viva en la PC (%s): no tomo nada", ajenas[0])
                return False
            t = self.cliente.tomar(self.cfg.dueno)
            if not t:
                return False
            corrio = True
            self._cocinar(self._trabajo(t))
            return True
        finally:
            if corrio:
                self._fin_propio = time.time()
            self.candado.soltar()

    def _trabajo(self, t: dict) -> Trabajo:
        if "cancion" not in t:                              # no «sin datos»: el Núcleo ni sabe pedirlos
            raise NucleoDesactualizado(t.get("id"))
        c = t["cancion"] or {}
        return Trabajo(t["id"], t["personaje_slug"], t["cancion_ref"], self.cfg.kid(t["id"]),
                       c.get("titulo") or "", c.get("artista"), c.get("fuente_url"),
                       (c.get("genero") or None))

    # ── un trabajo ─────────────────────────────────────────────────

    def _cocinar(self, tr: Trabajo) -> None:
        log.info("trabajo %s: «%s» (canción %s de %s), cocina n.º %s", tr.id, tr.titulo, tr.cancion_ref, tr.personaje, tr.kid)
        lat = self.actual = Latidor(self.cliente, tr.id, self.cfg.dueno, self.cfg.latido_cada_s)
        lat.start()
        try:
            if not tr.titulo:
                return self._cerrar(tr, lat, ok=False, error="el Núcleo no tiene los datos de la canción")
            self._con_fuente(tr, lat, [])
        finally:
            lat.parar()

    def _con_fuente(self, tr: Trabajo, lat: Latidor, descartadas: list[str]) -> None:
        """Elige el video (sin los `descartadas`), lo cocina y sigue la cocina hasta cerrar el trabajo."""
        referencia = self._referencia(tr)
        try:
            video = fuente.resolver(tr.titulo, tr.artista, tr.fuente_url, self.metadatos,
                                    duraciones=referencia.duraciones if referencia else (),
                                    evitar=frozenset(descartadas))
        except fuente.NoEncontrada as e:
            log.info("trabajo %s: no encontrada (%s)", tr.id, e)
            return self._cerrar(tr, lat, ok=False, no_encontrada=True, error=str(e))
        except fuente.FuenteNoDisponible as e:
            return self._cerrar(tr, lat, ok=False, error=f"no pude consultar YouTube: {e}"[:500])
        log.info("trabajo %s: fuente %s «%s» (%s)", tr.id, video.url, video.titulo, video.canal)
        if not (self.cfg.script.is_file() and Path(self.cfg.python).exists()):
            return self._cerrar(tr, lat, ok=False, error="la cocina no está donde dice la configuración")
        self._preparar_carpeta(tr.kid, video.id)
        salida = self.cfg.estado / f"salida-{tr.kid}-{int(time.time())}.log"
        proc = lanzar(self.cfg, tr.kid, video.url, salida)
        self.diario.guardar({"trabajo_id": tr.id, "personaje": tr.personaje, "cancion_ref": tr.cancion_ref,
                             "kid": tr.kid, "titulo": tr.titulo, "artista": tr.artista, "fuente": video.url,
                             "descartadas": descartadas,
                             "pid": proc.pid, "inicio": proc.inicio, "salida": str(salida)})
        self._vigilar(tr, lat, proc, salida)

    def _referencia(self, tr: Trabajo) -> letra_internet.Referencia | None:
        """Las grabaciones conocidas de la canción. Si no se pueden saber, se sigue sin ellas."""
        if self.letras is None or not tr.artista or (self.letras_activas is not None and not self.letras_activas()):
            return None
        try:
            return self.letras.referencia(tr.titulo, tr.artista)
        except letra_internet.LetraNoDisponible as e:
            log.warning("trabajo %s: no pude saber cuánto dura la canción: %s", tr.id, e)
        except Exception:                                       # un servicio externo jamás tumba la cocina
            log.exception("trabajo %s: falló la consulta de las grabaciones", tr.id)
        return None

    def _otra_fuente(self, tr: Trabajo, lat: Latidor, motivo: str) -> None:
        d = self.diario.leer() or {}
        descartadas = [*(d.get("descartadas") or []), fuente.id_de_url(d.get("fuente") or "") or ""]
        log.warning("trabajo %s: la fuente no sirve (%s)", tr.id, motivo)
        if len(descartadas) >= MAX_FUENTES:
            return self._cerrar(tr, lat, ok=False, no_encontrada=True,
                                error=f"ninguna fuente sirvió ({motivo}): manda el link del audio"[:500])
        # Lo de la fuente mala se aparta: que nada de eso se entregue si la siguiente cocina no lo vuelve a escribir.
        for nombre in (f"cancion-{tr.kid}-completa.mp3", f"cancion-{tr.kid}-letra.json"):
            viejo = self.cfg.canciones / nombre
            if viejo.exists():
                entrega.reemplazar(viejo, viejo.with_name(f"{nombre}.descartada"))
        lat.fase, lat.progreso = None, lambda: True
        self._con_fuente(tr, lat, descartadas)

    def _preparar_carpeta(self, kid: int, video_id: str) -> None:
        """La cocina reutiliza `cancion-<n>/audio.m4a` y sus pedazos si la carpeta ya existe. Solo vale si es del
        MISMO video (reintento del mismo trabajo); si es de otro (una base reiniciada o restaurada vuelve a numerar
        trabajos desde 1), se aparta: cocinar el audio de otra canción es peor que volver a bajarlo."""
        carpeta = self.cfg.trabajo / f"cancion-{kid}"
        marca = carpeta / "vtshow-fuente.txt"
        if carpeta.exists() and not (marca.is_file() and marca.read_text(encoding="utf-8").strip() == video_id):
            apartada = carpeta.with_name(f"{carpeta.name}.apartada-{int(time.time())}")
            log.warning("la carpeta %s no es de este video: la aparto en %s", carpeta.name, apartada.name)
            carpeta.rename(apartada)
        carpeta.mkdir(parents=True, exist_ok=True)
        marca.write_text(video_id, encoding="utf-8")

    def _retomar(self, d: dict) -> bool:
        """El adaptador se reinició con un trabajo en curso: se vuelve a latir y se sigue donde iba."""
        tr = Trabajo(d["trabajo_id"], d["personaje"], d["cancion_ref"], d["kid"], d.get("titulo") or "",
                     d.get("artista"), d.get("fuente"))
        proc = Proceso(d["pid"], d["inicio"])
        try:
            sigue = self.cliente.latido(tr.id, self.cfg.dueno).get("continuar")
        except NoEncontrado:
            sigue = False
        if not sigue:
            log.warning("trabajo %s: el Núcleo ya no lo tiene como mío; %s", tr.id,
                        "detengo la cocina" if proc.viva() else "la cocina ya había terminado")
            if proc.viva():
                proc.matar()
            self.diario.borrar()
            return True
        log.info("trabajo %s: retomado (cocina %s)", tr.id, "viva" if proc.viva() else "ya terminada")
        lat = self.actual = Latidor(self.cliente, tr.id, self.cfg.dueno, self.cfg.latido_cada_s)
        lat.start()
        try:
            self._vigilar(tr, lat, proc, Path(d["salida"]))
        finally:
            lat.parar()
        return True

    def _vigilar(self, tr: Trabajo, lat: Latidor, proc: Proceso, salida: Path) -> None:
        pulso = Pulso(proc, salida, [self.cfg.trabajo / f"cancion-{tr.kid}"], self.cfg.sin_progreso_s)
        lat.progreso = pulso.avanza
        while proc.viva():
            if lat.perdido.is_set():
                log.warning("trabajo %s: ya no es mío; detengo la cocina", tr.id)
                proc.matar()
                self.diario.borrar()
                return
            time.sleep(self.t.sondeo_s)
        lat.progreso = lambda: True                         # lo que sigue lo hace el adaptador, que sí está vivo
        if lat.perdido.is_set():
            self.diario.borrar()
            return
        res = ultimo_json(leer_cola(salida), "ok")
        if not res:
            cola = " ".join(leer_cola(salida, 600).split())[-300:]
            return self._cerrar(tr, lat, ok=False, error=f"la cocina terminó sin resultado: {cola}"[:500])
        if res.get("ok") is not True:
            return self._cerrar(tr, lat, ok=False, error=f"la cocina falló: {res.get('error') or 'sin detalle'}"[:500])
        lat.fase = "verificando"
        try:
            datos = self._verificar(tr, res)
        except FuenteRechazada as e:
            return self._otra_fuente(tr, lat, str(e))
        except entrega.EntregaRota as e:
            return self._cerrar(tr, lat, ok=False, error=f"entrega no verificada: {e}"[:500])
        except Exception as e:           # un error mío al entregar: se dice (falla con su causa), no se reintenta en bucle
            log.exception("trabajo %s: falló la entrega", tr.id)
            return self._cerrar(tr, lat, ok=False,
                                error=f"falló la entrega ({e.__class__.__name__}: {e}); lo cocinado queda en disco"[:500])
        self._cerrar(tr, lat, ok=True, **datos)

    # ── la entrega ─────────────────────────────────────────────────

    def _verificar(self, tr: Trabajo, res: dict) -> dict:
        """Todo lo que la API necesita, ya verificado en el disco de la PC. Levanta EntregaRota."""
        kid, avisos = tr.kid, []
        sistema = self.cfg.canciones / f"cancion-{kid}-completa.mp3"
        dicho = res.get("mp3")
        try:
            if not isinstance(dicho, str) or not sistema.exists() or not Path(dicho).samefile(sistema):
                raise entrega.EntregaRota(f"la cocina dejó la mezcla en {dicho!r} y la configuración espera {sistema}")
        except OSError as e:
            raise entrega.EntregaRota(f"no pude revisar la mezcla: {e}") from e
        self._revisar_fuente(tr, res, sistema, avisos)
        previa = res.get("copia_nombre")
        mezcla = entrega.entregar_mezcla(
            sistema, self.cfg.con_nombre, kid, tr.titulo,
            copia_previa=Path(previa) if isinstance(previa, str) else None,
            origen=self.cfg.trabajo / f"cancion-{kid}" / f"cancion-{kid}-completa.mp3")
        dur_s = res.get("duracion_s")
        if isinstance(dur_s, bool) or not isinstance(dur_s, (int, float)) or not dur_s > 0:
            dur_s = self.duracion(sistema)
        if not dur_s or dur_s <= 0:
            raise entrega.EntregaRota("no sé cuánto dura la mezcla")
        duracion_ms = round(dur_s * 1000)

        datos: dict = {"archivo_ref": f"canciones/{sistema.name}", "sha256": mezcla.sha256, "duracion_ms": duracion_ms}
        guia = self.cfg.ruta_guia(kid)
        if guia.is_file():
            destino = self.cfg.canciones / f"cancion-{kid}-guia.wav"
            datos.update(guia_ref=f"canciones/{destino.name}", guia_sha256=entrega.entregar_guia(guia, destino))
            try:      # la boca sobre el reloj de la mezcla: una medición al cocinar, no una segunda reproducción
                datos["boca"] = envolvente.desde_wav(destino, duracion_ms)
            except envolvente.EnvolventeIlegible as e:
                avisos.append(f"sin envolvente de boca ({e}): la boca seguirá la voz guía tocada aparte")
            except Exception as e:                      # un fallo inesperado midiendo NO echa a perder 20 min de cocina
                log.exception("trabajo %s: falló la medición de la boca", tr.id)
                avisos.append(f"sin envolvente de boca (falló la medición: {e.__class__.__name__}): "
                              "la boca seguirá la voz guía tocada aparte")
        else:
            avisos.append("sin voz guía: la boca seguirá la mezcla")

        bpm = res.get("bpm")
        if isinstance(bpm, (int, float)) and not isinstance(bpm, bool) and BPM_MIN <= bpm <= BPM_MAX:
            ev = bpm_mod.evaluar(float(bpm), datos.get("boca"))
            datos["bpm"] = ev.bpm
            if ev.aviso:
                avisos.append(ev.aviso)
        else:
            avisos.append("sin BPM utilizable" + (f" (la cocina midió {bpm!r})" if bpm is not None else "")
                          + ": no habrá balanceo")
        desfase = res.get("desfase_ms")
        if isinstance(desfase, int) and not isinstance(desfase, bool) and desfase >= 0:
            datos["desfase_ms"] = desfase
        if isinstance(res.get("genero"), str) and res["genero"].strip():
            datos["genero"] = res["genero"].strip()[:40]
        elif not tr.genero:
            self._averiguar_genero(tr, datos, avisos)

        try:
            transcrita = json.loads((self.cfg.canciones / f"cancion-{kid}-letra.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            transcrita = None
        # Con la letra de internet encendida, en pantalla va esa o ninguna: la transcripción se equivoca demasiado para
        # mostrarla y solo sirve para comprobar y colocar la de internet. Apagada, vale la de la cocina.
        if self.letras is not None and (self.letras_activas is None or self.letras_activas()):
            crudo = self._letra_de_internet(tr, datos, duracion_ms, avisos, letra_oida.oidas_de(transcrita))
            if crudo is None:
                avisos.append("sin letra en pantalla: ninguna de internet se pudo comprobar para esta canción")
        else:
            crudo = transcrita
            if crudo is None:
                avisos.append("sin letra: la cocina no dejó su transcripción")
        if crudo is not None:
            lineas, av = letra.a_milisegundos(partir.en_pedazos(crudo), duracion_ms)
            avisos += av
            if lineas:
                datos["letra"] = lineas
        if isinstance(res.get("copia_nombre_error"), str) and res["copia_nombre_error"]:
            avisos.append("la cocina no pudo hacer su copia con nombre; la hizo el adaptador")
        if avisos:
            datos["avisos"] = [a[:300] for a in avisos[:10]]
        return datos

    def _revisar_fuente(self, tr: Trabajo, res: dict, sistema: Path, avisos: list[str]) -> None:
        """Antes de entregar nada: la mezcla no puede traer al principio algo que no es la canción (#173)."""
        descartadas = (self.diario.leer() or {}).get("descartadas") or []
        if descartadas:
            avisos.append(f"se cocinó de la fuente {len(descartadas) + 1}: la anterior traía algo que no era la canción")
        referencia = self._referencia(tr)
        if referencia is None:
            return
        dur_s = res.get("duracion_s")
        if isinstance(dur_s, bool) or not isinstance(dur_s, (int, float)) or not dur_s > 0:
            dur_s = self.duracion(sistema)
        if not dur_s:
            return
        try:
            transcrita = json.loads((self.cfg.canciones / f"cancion-{tr.kid}-letra.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        try:
            motivo = intro.sobra_al_principio(referencia, float(dur_s), letra_oida.oidas_de(transcrita))
        except Exception:                                       # la revisión es una ayuda: su falla no tira la cocina
            log.exception("trabajo %s: falló la revisión de la fuente", tr.id)
            return
        if motivo:
            raise FuenteRechazada(motivo)

    def _letra_de_internet(self, tr: Trabajo, datos: dict, duracion_ms: int, avisos: list[str],
                           oidas: list[letra_oida.Oida] | None = None) -> dict | None:
        """La letra de internet con los tiempos de ESTA canción: el texto de internet manda; la voz y lo que Whisper
        oyó (`oidas`) lo colocan y evitan una letra ajena o corrida (ver `letra_internet.evaluar`). Regresa
        `{"lineas": [...]}` en segundos como la cocina, o None: entonces la canción sale sin letra. Que falle o no
        encuentre NUNCA estorba la entrega."""
        if not datos.get("boca"):
            avisos.append("letra de internet sin buscar: sin envolvente de la voz no hay con qué validarla")
            return None
        forzar = None
        if self.alineador is not None:
            def forzar(textos, voz=self.cfg.ruta_voz_original(tr.kid)):
                return self.alineador(voz, textos)
        try:
            elegida = letra_internet.elegir(self.letras.candidatas(tr.titulo, tr.artista, duracion_ms / 1000.0),
                                            datos["boca"], duracion_ms, oidas, forzar)
            if elegida is None:
                log.info("trabajo %s: no hay letra sincronizada en internet", tr.id)
                return None
        except letra_internet.LetraNoDisponible as e:
            log.warning("trabajo %s: no pude buscar la letra: %s", tr.id, e)
            avisos.append(f"letra de internet: {e}"[:200])
            return None
        except letra_internet.LetraRechazada as e:
            log.warning("trabajo %s: la letra de internet no encaja: %s", tr.id, e)
            avisos.append(f"letra de internet descartada: {e}"[:200])
            return None
        except Exception as e:                                  # un servicio externo jamás tumba la entrega
            log.exception("trabajo %s: falló la búsqueda de la letra", tr.id)
            avisos.append(f"letra de internet: falló la búsqueda ({e.__class__.__name__})")
            return None
        avisos.append(_aviso_de_letra(*elegida))
        if elegida[1].aviso:
            avisos.append(f"letra de internet: {elegida[1].aviso}"[:200])
        return {"idioma": None, "lineas": elegida[1].lineas}

    def _averiguar_genero(self, tr: Trabajo, datos: dict, avisos: list[str]) -> None:
        """Las etiquetas de género de internet. Que falle o no encuentre NUNCA estorba la entrega: queda un aviso y el
        manager lo pone con `genero_cancion`. Quien elige el género (y si tiene rotación propia) es el Núcleo."""
        if self.generos is None:
            return
        if not tr.artista:
            avisos.append("género sin averiguar: la canción no trae artista con el cual buscarla")
            return
        try:
            etiquetas = self.generos.buscar(tr.titulo, tr.artista)
        except genero.GenerosNoDisponible as e:
            log.warning("trabajo %s: no pude averiguar el género: %s", tr.id, e)
            avisos.append(f"género sin averiguar: {e}"[:200])
            return
        except Exception as e:                                  # un servicio externo jamás tumba la entrega
            log.exception("trabajo %s: falló la búsqueda del género", tr.id)
            avisos.append(f"género sin averiguar: falló la búsqueda ({e.__class__.__name__})")
            return
        if etiquetas:
            datos["generos"] = etiquetas
        else:
            avisos.append("género sin averiguar: no encontré esta canción con certeza en MusicBrainz")

    def _cerrar(self, tr: Trabajo, lat: Latidor, *, ok: bool, no_encontrada: bool = False,
                error: str | None = None, **datos) -> None:
        """Reporta el resultado, con reintentos mientras el trabajo siga siendo nuestro."""
        if not ok and not no_encontrada:
            log.error("trabajo %s falló: %s", tr.id, error)
        espera = 1.0
        while True:
            if lat.perdido.is_set():
                break
            try:
                self.cliente.latido(tr.id, self.cfg.dueno, "verificando" if ok else None)   # sale de «atorada» si lo estaba
                self.cliente.resultado(tr.id, self.cfg.dueno, ok=ok, no_encontrada=no_encontrada, error=error, **datos)
                if ok:
                    log.info("trabajo %s ENTREGADA: canción %s, sha256 %s…, %s ms, guía %s, letra %s líneas, bpm %s",
                             tr.id, tr.cancion_ref, datos["sha256"][:12], datos["duracion_ms"],
                             "sí" if datos.get("guia_ref") else "no", len(datos.get("letra") or []), datos.get("bpm"))
                break
            except ErrorRed as e:
                log.warning("trabajo %s: no pude reportar (%s); reintento en %.0f s", tr.id, e, espera)
                time.sleep(espera)
                espera = min(espera * 2, self.t.reintento_max_s)
            except (NoAutenticado, SinPermiso):
                raise                                       # el diario queda: con otro token se entrega al reiniciar
            except InvarianteRota as e:
                if e.codigo == "trabajo_no_en_curso":
                    log.warning("trabajo %s: el Núcleo ya lo cerró o no es mío (%s)", tr.id, e)
                    break
                if not ok:
                    log.error("trabajo %s: el Núcleo rechazó el reporte de falla (%s)", tr.id, e)
                    break
                log.error("trabajo %s: el Núcleo rechazó la entrega (%s); la reporto como falla", tr.id, e)
                ok, datos, error = False, {}, f"el Núcleo rechazó la entrega: {e.codigo}"
            except ErrorVtshow as e:
                log.error("trabajo %s: la API rechazó el reporte (%s)", tr.id, e)
                break
        self.diario.borrar()

    # ── utilidades ─────────────────────────────────────────────────

    def _ffprobe(self, ruta: Path) -> float | None:
        if not self.cfg.ffprobe:
            return None
        import subprocess
        try:
            r = subprocess.run([self.cfg.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(ruta)],
                               capture_output=True, text=True, timeout=60, **sin_ventana())
            return float(json.loads(r.stdout)["format"]["duration"])
        except Exception:
            return None
