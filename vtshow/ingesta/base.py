"""La base compartida de los adaptadores de ingesta (Twitch, YouTube).

Lo que no depende de la red: el registro de mensajes ya vistos (no entregar
dos veces), el registro de enviados en disco (publicar a lo más una vez), el
limitador de ritmo de salida y el error de «la llamada salió sin respuesta».
Cada adaptador los usa con sus propios números; ninguno duplica esta lógica.
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .secretos import ErrorTwitch

VISTOS_MAX = 5000


class EnvioInseguro(ErrorTwitch):
    """La llamada a Helix no tuvo respuesta (tiempo agotado, red caída): el mensaje pudo salir o no."""

def _ms_de_iso(texto: str | None) -> int | None:
    if not texto:
        return None
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)

class RegistroVistos:
    """Los `mensaje_id` ya entregados al Núcleo en esta vida del proceso (acotado)."""

    def __init__(self, maximo: int = VISTOS_MAX):
        self.maximo = maximo
        self._vistos: OrderedDict[str, None] = OrderedDict()
        self._candado = threading.Lock()

    def registrar(self, mensaje_id: str) -> bool:
        """True si es nuevo (hay que entregarlo); False si ya se entregó."""
        with self._candado:
            if mensaje_id in self._vistos:
                return False
            self._vistos[mensaje_id] = None
            while len(self._vistos) > self.maximo:
                self._vistos.popitem(last=False)
            return True

    def olvidar(self, mensaje_id: str) -> None:
        """La entrega falló (red): no era visto; que la reentrega de Twitch lo traiga de nuevo."""
        with self._candado:
            self._vistos.pop(mensaje_id, None)

class RegistroEnviados:
    """Los ids de `mensajes_chat` ya publicados en la red, en disco: publicar es a lo más una vez.

    Se marca ANTES de avisar `enviado` al Núcleo. Si el proceso muere entre
    publicar y avisar, el lease del Núcleo vence y el mensaje vuelve a
    `tomar`: el adaptador ve el registro, no republica, y avisa `enviado`.

    Los ids «en vuelo» (intentados sin respuesta segura) viven en el MISMO
    archivo JSON, con escritura atómica, y se guardan ANTES de llamar a
    Helix: si el proceso se reinicia tras perder la respuesta, o cae entre
    `mandar_chat` y `marcar`, el registro nuevo sobre el mismo archivo sigue
    viendo el id en vuelo y no lo republica. El formato en disco es
    `{"enviados": [...], "en_vuelo": [...]}`; se sigue leyendo el formato
    viejo (una lista suelta de ids enviados) para no perder el registro de
    un despliegue anterior.
    """

    def __init__(self, ruta: Path):
        self.ruta = Path(ruta)
        self._ids: set[int] = set()
        self._en_vuelo: set[int] = set()
        self._candado = threading.Lock()
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            datos = None
        try:
            if isinstance(datos, dict):
                self._ids = {int(x) for x in datos.get("enviados") or []}
                self._en_vuelo = {int(x) for x in datos.get("en_vuelo") or []} - self._ids
            elif isinstance(datos, list):
                self._ids = {int(x) for x in datos}
        except (ValueError, TypeError):
            self._ids, self._en_vuelo = set(), set()

    def _guardar(self) -> None:
        """Escribe ambos conjuntos al JSON, atómico (tmp + replace). Se llama con el candado tomado."""
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enviados": sorted(self._ids),
                                   "en_vuelo": sorted(self._en_vuelo)}), encoding="utf-8")
        tmp.replace(self.ruta)

    def ya(self, mensaje_id: int) -> bool:
        with self._candado:
            return mensaje_id in self._ids

    def en_vuelo(self, mensaje_id: int) -> bool:
        """¿Ya se intentó publicar este id y la respuesta se perdió? Pudo salir: no se reenvía."""
        with self._candado:
            return mensaje_id in self._en_vuelo

    def marcar_en_vuelo(self, mensaje_id: int) -> None:
        """Se marca Y SE GUARDA EN DISCO antes de llamar a Helix: si la respuesta se
        pierde y el proceso se reinicia, el id ya consta como intentado en el archivo."""
        with self._candado:
            self._en_vuelo.add(mensaje_id)
            self._guardar()

    def olvidar_en_vuelo(self, mensaje_id: int) -> None:
        """Twitch rechazó el mensaje con respuesta clara (no salió): un reintento sí puede reenviar.
        El olvido también se guarda: si no, tras un reinicio el id seguiría en vuelo en disco."""
        with self._candado:
            self._en_vuelo.discard(mensaje_id)
            self._guardar()

    def marcar(self, mensaje_id: int) -> None:
        with self._candado:
            self._ids.add(mensaje_id)
            self._en_vuelo.discard(mensaje_id)
            self._guardar()

class LimitadorRitmo:
    """Hace cumplir el ritmo de una red: a lo más `maximo` envíos por ventana, ni uno más."""

    def __init__(self, maximo: int, ventana_s: float,
                 reloj: Callable[[], float] = time.monotonic, dormir: Callable[[float], None] = time.sleep):
        self.maximo, self.ventana_s = maximo, ventana_s
        self._reloj, self._dormir = reloj, dormir
        self._envios: deque[float] = deque()
        self._candado = threading.Lock()

    def esperar(self) -> None:
        """Bloquea hasta que mandar un mensaje más no pase el ritmo; registra el envío."""
        with self._candado:
            while True:
                ahora = self._reloj()
                while self._envios and ahora - self._envios[0] >= self.ventana_s:
                    self._envios.popleft()
                if len(self._envios) < self.maximo:
                    self._envios.append(ahora)
                    return
                self._dormir(max(0.0, self.ventana_s - (ahora - self._envios[0])))
