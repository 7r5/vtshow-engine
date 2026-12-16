"""Lo que comparten las pruebas del adaptador de la cocina: una PC de mentiras sobre una carpeta temporal."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

from vtshow.cocina.adaptador import Adaptador, Tiempos
from vtshow.cocina.cliente import ClienteLocal
from vtshow.cocina.fuente import Candidato
from vtshow.cocina.pc import Candado, ConfigPC
from vtshow.nucleo import pedidos

AQUI = Path(__file__).resolve().parent
RAIZ_PERSONAJES = AQUI.parent / "personajes"
ID = "dQw4w9WgXcQ"
URL = f"https://www.youtube.com/watch?v={ID}"


class MetadatosFalsos:
    """YouTube de mentiras: `ver` regresa lo que se le indicó; `buscar` regresa la lista dada."""

    def __init__(self, ver: Candidato | None = None, resultados: list[Candidato] | None = None):
        self._ver = ver or Candidato("dQw4w9WgXcQ", "Amor eterno", "Artista - Topic", 180.0)
        self.resultados = resultados or []
        self.consultas: list = []

    def ver(self, url):
        self.consultas.append(("ver", url))
        return self._ver

    def buscar(self, consulta, cuantos):
        self.consultas.append(("buscar", consulta))
        return self.resultados


def config(raiz: Path, **cambios) -> ConfigPC:
    datos = dict(api="http://nucleo.test", script=AQUI / "cocina_falsa.py", python=sys.executable,
                 trabajo=raiz / "trabajo", canciones=raiz / "canciones", con_nombre=raiz / "canciones-con-nombre",
                 estado=raiz / "estado", guia="{trabajo}/cancion-{kid}/completa/guia-seca.wav", dueno="pc-prueba",
                 latido_cada_s=0.05, espera_s=0.05, sin_progreso_s=60.0, base_id=1000)
    datos.update(cambios)
    return ConfigPC(**datos)


def adaptador(raiz: Path, cliente, metadatos=None, *, tiempos: Tiempos = Tiempos(sondeo_s=0.02, reintento_max_s=0.1),
              **kw) -> Adaptador:
    cfg = config(raiz, **kw.pop("cfg", {}))
    return Adaptador(cfg, cliente, metadatos or MetadatosFalsos(), tiempos=tiempos, **kw)


class OtroConElCandado:
    """Otro proceso con el candado de la PC tomado (un mutex de Windows es del hilo que lo toma: la contención
    se prueba entre procesos, que es como pasa de verdad)."""

    def __init__(self, ruta: Path, mutex: str | None = None):
        self.ruta, self.mutex = ruta, mutex

    def __enter__(self):
        codigo = ("import sys, pathlib; sys.path.insert(0, sys.argv[1]);"
                  "from vtshow.cocina.pc import Candado;"
                  "c = Candado(pathlib.Path(sys.argv[2]), sys.argv[3] or None); assert c.tomar();"
                  "print('listo', flush=True); sys.stdin.read()")
        self.p = subprocess.Popen([sys.executable, "-c", codigo, str(AQUI.parent), str(self.ruta), self.mutex or ""],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert self.p.stdout.readline().strip() == "listo"
        return self

    def __exit__(self, *_):
        self.p.stdin.close()
        self.p.wait(timeout=20)


def pedir(p, titulo="Amor eterno", artista="Artista", url=URL) -> int:
    """Una canción pedida por el manager: queda en la fila de la cocina. Regresa su id."""
    pid = pedidos.desde_manager(p, titulo=titulo, artista=artista, url=url, cuando="ya", comando_id=None)
    return p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))


def esperar(cond, timeout: float = 15.0, paso: float = 0.02):
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        valor = cond()
        if valor:
            return valor
        time.sleep(paso)
    raise AssertionError("no pasó a tiempo")


class EnHilo:
    """Corre `servir` en un hilo, para observar al adaptador mientras trabaja."""

    def __init__(self, adaptador: Adaptador, **kw):
        self.a = adaptador
        self.error = None
        self.hilo = threading.Thread(target=self._correr, kwargs=kw, daemon=True)

    def _correr(self, **kw):
        try:
            self.a.servir(**kw)
        except BaseException as e:      # noqa: BLE001 - se re-levanta en la prueba
            self.error = e

    def __enter__(self):
        self.hilo.start()
        return self

    def __exit__(self, *_):
        self.a.parar.set()
        self.hilo.join(timeout=20)
        assert not self.hilo.is_alive(), "el adaptador no paró"
        if self.error:
            raise self.error


__all__ = ["RAIZ_PERSONAJES", "ID", "Adaptador", "Candado", "ClienteLocal", "MetadatosFalsos", "URL", "adaptador", "config", "esperar", "pedir",
           "EnHilo", "OtroConElCandado"]
