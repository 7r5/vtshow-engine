"""Salida a Twitch del pod (issue #96, que rehace el #46): un relé local con la clave fuera de FFmpeg.

FFmpeg nunca ve la clave de transmisión. Transmite a un relé que escucha en esta misma máquina
(`rtmp://127.0.0.1:<puerto>/app/<MARCADOR>`) y el relé:

- reescribe el flujo **a nivel de mensaje RTMP** (corrección de la review del PR #103): parsea los
  chunks del sentido FFmpeg→Twitch, reensambla cada mensaje y, en los comandos AMF que llevan el
  playpath (`releaseStream`, `FCPublish`, `publish` — y cualquier comando donde el marcador aparezca
  en una cadena), sustituye el marcador por la clave **recalculando el largo de la cadena AMF y el
  largo del mensaje**, y vuelve a trocear el mensaje. El intento anterior sustituía bytes crudos una
  sola vez: con una clave de otro largo el mensaje salía mal formado y los otros dos comandos
  llegaban a Twitch con el marcador;
- conecta con Twitch por `rtmps://` y, ya conectado, deja los sockets **bloqueantes, sin timeout**:
  la retención del filtro se espera con `select`, nunca con el timeout del socket, así que una
  congestión del lado de Twitch (un `sendall` que tarda) no tumba la sesión (la review del #103
  demostró que el timeout de 0,5 s aplicado al socket rompía la sesión a los 0,55 s, en silencio).
  Cada cierre de conexión registra su motivo;
- filtra también el sentido Twitch→FFmpeg con el mismo reescritor a nivel de mensaje, al revés
  (clave→marcador en las cadenas AMF, con los largos recalculados), para que un mensaje de error
  de Twitch que repita la clave no la deje escrita en `ffmpeg.log` ni llegue mal formado a FFmpeg;
- avisa **en cuanto** un comando con playpath pasa sin el marcador (o la ventana inicial se agota sin
  verlo), no al cerrar la conexión;
- solo deja salir mientras el Núcleo tenga una autorización de autonomía **vigente para ese
  personaje**: la consulta al arrancar y la repite en un hilo vigilante; si se revoca o vence a media
  transmisión, corta las conexiones y registra el motivo (sin la clave, nunca). La consulta distingue
  tres resultados: vigente, **no vigente confirmado** (el Núcleo contestó bien `vigente: false`:
  corta en esa misma revisión) y **sin confirmar** (fallo de red, de token o respuesta rara: una
  sola consulta así no corta nada, hacen falta `FALLOS_PARA_CORTAR` seguidas).

La clave se lee **una sola vez**, de su archivo de secretos, al arrancar el relé. No va en argumentos
(visible en `ps`), ni en el entorno, ni en registros, ni en errores: solo vive en la memoria del relé
y en el flujo ya sustituido camino a Twitch.
"""
from __future__ import annotations

import argparse
import select
import socket
import ssl
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .arranque import ErrorArranque

# Lo que FFmpeg pone en su URL en vez de la clave. No es un secreto: puede salir en `ps` y en registros.
MARCADOR = "PON-AQUI-LA-CLAVE"

# Si tras estos bytes del flujo de comandos el marcador aún no apareció, se avisa (temprano, en
# cuanto se cumple la condición): lo normal es que venga en los primeros comandos de la sesión.
VENTANA_SUSTITUCION = 64 * 1024

# Lo retenido que puede ser el principio de lo buscado se suelta si no llega nada nuevo en este
# tiempo: retener indefinidamente trababa el handshake de pregunta-respuesta (la falla de #89).
# La espera se hace con `select` sobre sockets bloqueantes: jamás es el timeout del socket.
RETENCION_MAX_S = 0.5

TIMEOUT_CONEXION_S = 15.0        # solo para conectar; jamás se hereda a la sesión ya abierta
REVISION_AUTORIZACION_S = 30.0   # cada cuánto pregunta el vigilante si la autorización sigue vigente
FALLOS_PARA_CORTAR = 3           # fallos seguidos de la consulta que hacen falta para cortar la salida

# Los comandos AMF donde FFmpeg pone el playpath (el marcador, en lugar de la clave).
COMANDOS_CON_PLAYPATH = ("releaseStream", "FCPublish", "publish")

_TAM_CHUNK_DEFECTO = 128         # el tamaño de chunk RTMP por defecto, y el que usa el relé al re-trocear
_TAM_CHUNK_MAX = 0xFFFFFF


def _registrar(texto: str) -> None:
    print(f"[rele-twitch] {texto}", file=sys.stderr, flush=True)


# ── AMF0: reescribir cadenas dentro de un mensaje de comando ───────

def _cadena_amf0(valor: bytes) -> bytes:
    """Una cadena AMF0 ya codificada, con el tipo que le toca según su largo (corta o larga)."""
    if len(valor) <= 0xFFFF:
        return b"\x02" + len(valor).to_bytes(2, "big") + valor
    return b"\x0c" + len(valor).to_bytes(4, "big") + valor


def _valor_amf0(datos: bytes, pos: int, buscar: bytes, reemplazar: bytes) -> tuple[bytes, int, int] | None:
    """Reescribe un valor AMF0 que empieza en `pos`: devuelve (bytes nuevos, posición siguiente,
    reemplazos) o None si el valor no se entiende (el llamador deja el mensaje tal cual)."""
    if pos >= len(datos):
        return None
    tipo = datos[pos]

    def trozo(fin: int) -> tuple[bytes, int, int] | None:
        return (datos[pos:fin], fin, 0) if fin <= len(datos) else None

    if tipo == 0x00:                                   # número (8 bytes)
        return trozo(pos + 9)
    if tipo == 0x01:                                   # booleano
        return trozo(pos + 2)
    if tipo in (0x05, 0x06):                           # null / undefined
        return trozo(pos + 1)
    if tipo == 0x07:                                   # referencia
        return trozo(pos + 3)
    if tipo == 0x0B:                                   # fecha (8 de valor + 2 de zona)
        return trozo(pos + 11)
    if tipo == 0x02:                                   # cadena corta
        if pos + 3 > len(datos):
            return None
        n = int.from_bytes(datos[pos + 1:pos + 3], "big")
        fin = pos + 3 + n
        if fin > len(datos):
            return None
        valor = datos[pos + 3:fin]
        if buscar not in valor:
            return datos[pos:fin], fin, 0
        return _cadena_amf0(valor.replace(buscar, reemplazar)), fin, valor.count(buscar)
    if tipo in (0x0C, 0x0F):                           # cadena larga / XML
        if pos + 5 > len(datos):
            return None
        n = int.from_bytes(datos[pos + 1:pos + 5], "big")
        fin = pos + 5 + n
        if fin > len(datos):
            return None
        valor = datos[pos + 5:fin]
        if buscar not in valor:
            return datos[pos:fin], fin, 0
        nuevo = valor.replace(buscar, reemplazar)
        return bytes([tipo]) + len(nuevo).to_bytes(4, "big") + nuevo, fin, valor.count(buscar)
    if tipo in (0x03, 0x08, 0x10):                     # objeto / arreglo ECMA / objeto con clase
        p = pos + 1
        salida = bytearray(datos[pos:p])
        if tipo == 0x08:                               # el ECMA lleva un contador de pares
            if p + 4 > len(datos):
                return None
            salida += datos[p:p + 4]
            p += 4
        if tipo == 0x10:                               # el objeto con clase lleva su nombre
            if p + 2 > len(datos):
                return None
            n = int.from_bytes(datos[p:p + 2], "big")
            if p + 2 + n > len(datos):
                return None
            salida += datos[p:p + 2 + n]
            p += 2 + n
        reemplazos = 0
        while True:
            if datos[p:p + 3] == b"\x00\x00\x09":       # fin del objeto
                salida += b"\x00\x00\x09"
                return bytes(salida), p + 3, reemplazos
            if p + 2 > len(datos):
                return None
            n = int.from_bytes(datos[p:p + 2], "big")
            if p + 2 + n > len(datos):
                return None
            salida += datos[p:p + 2 + n]               # la clave del par, tal cual
            p += 2 + n
            r = _valor_amf0(datos, p, buscar, reemplazar)
            if r is None:
                return None
            salida += r[0]
            p, reemplazos = r[1], reemplazos + r[2]
    if tipo == 0x0A:                                   # arreglo estricto
        if pos + 5 > len(datos):
            return None
        n = int.from_bytes(datos[pos + 1:pos + 5], "big")
        salida = bytearray(datos[pos:pos + 5])
        p, reemplazos = pos + 5, 0
        for _ in range(n):
            r = _valor_amf0(datos, p, buscar, reemplazar)
            if r is None:
                return None
            salida += r[0]
            p, reemplazos = r[1], reemplazos + r[2]
        return bytes(salida), p, reemplazos
    return None                                        # un tipo que no se entiende: no se toca


def reescribir_amf0(payload: bytes, buscar: bytes, reemplazar: bytes) -> tuple[bytes, int, str] | None:
    """Reescribe las cadenas de un mensaje de comando AMF0: devuelve (payload nuevo, reemplazos,
    nombre del comando) o None si el payload no se pudo parsear entero."""
    salida = bytearray()
    p, reemplazos, comando = 0, 0, ""
    primero = True
    while p < len(payload):
        r = _valor_amf0(payload, p, buscar, reemplazar)
        if r is None:
            return None
        if primero and payload[p] == 0x02 and p + 3 <= len(payload):
            n = int.from_bytes(payload[p + 1:p + 3], "big")
            comando = payload[p + 3:p + 3 + n].decode("utf-8", "replace")
        primero = False
        salida += r[0]
        p, reemplazos = r[1], reemplazos + r[2]
    return bytes(salida), reemplazos, comando


# ── RTMP: reescritura a nivel de mensaje (el sentido FFmpeg→Twitch) ──

class _EstadoMensaje:
    __slots__ = ("marca", "longitud", "tipo", "flujo", "con_ext", "parcial", "restante", "delta", "iniciado")

    def __init__(self):
        self.marca = 0
        self.longitud = 0
        self.tipo = 0
        self.flujo = 0
        self.con_ext = False
        self.parcial = bytearray()
        self.restante = 0
        self.delta = 0                   # el último delta visto en este csid (lo reusa un fmt 3 que abre mensaje)
        self.iniciado = False            # ya se aplicó una cabecera en este csid (hay marca anterior)


class ReescritorRtmp:
    """Un sentido del relé, a nivel de mensaje RTMP (la corrección de la review del #103).
    Lo usa FFmpeg→Twitch (marcador→clave) y también Twitch→FFmpeg (clave→marcador).

    Consume el handshake tal cual (C0+C1 y luego el C2, que son 1536 bytes crudos, no un chunk),
    luego parsea los chunks, reensambla cada mensaje y lo
    vuelve a trocear al emitirlo. En los mensajes de comando AMF (tipos 20 y 17) reescribe las
    cadenas con `reescribir_amf0`: el marcador se sustituye por la clave con los largos AMF y de
    mensaje recalculados, en **todos** los comandos que lo traigan. Los demás mensajes pasan con su
    payload intacto. Si un comando no se puede parsear, pasa tal cual y se registra: nunca se emite
    un mensaje a medias.

    `al_faltar_marcador` se llama una sola vez, en cuanto se sabe que el marcador no vino: cuando un
    comando con playpath se completa sin él, o cuando la ventana inicial se agota sin reemplazos.
    """

    def __init__(self, marcador: bytes, clave: bytes, *,
                 al_faltar_marcador: Callable[[], None] | None = None,
                 registrar: Callable[[str], None] | None = None):
        self.marcador = marcador
        self.clave = clave
        self.al_faltar_marcador = al_faltar_marcador
        self.registrar = registrar or (lambda texto: None)
        self.reemplazos = 0
        self.comandos: list[str] = []
        self.agotada = False             # la ventana inicial pasó sin ningún reemplazo
        self._avisado = False
        self._buf = bytearray()
        self._fase = 0                   # 0: esperando C0+C1 · 1: esperando el C2 · 2: chunks
        self._transparente = False       # el handshake llegó a trozos y se soltó: ya no se parsea
        self._vistos = 0
        self._tam_entrada = _TAM_CHUNK_DEFECTO
        self._estados: dict[int, _EstadoMensaje] = {}

    # la interfaz del filtro que usa la bomba
    def alimentar(self, datos: bytes) -> bytes:
        if self._transparente:
            return datos
        self._buf += datos
        salida = bytearray()
        if self._fase == 0:
            if len(self._buf) < 1537:    # C0 + C1 enteros, o no se emite nada del handshake
                return b""
            salida += self._buf[:1537]
            del self._buf[:1537]
            self._fase = 1
        if self._fase == 1:
            if len(self._buf) < 1536:    # el C2 entero (1536 bytes crudos), o a esperar
                return bytes(salida)
            salida += self._buf[:1536]
            del self._buf[:1536]
            self._fase = 2
        while True:
            paso = self._un_chunk()
            if paso is None:
                break
            salida += paso
        return bytes(salida)

    def soltar(self) -> bytes:
        """Si el handshake llegó a trozos y la espera venció, se suelta tal cual y el resto de la
        conexión pasa sin parsear (degradado, pero el handshake pregunta-respuesta nunca se traba,
        que era la falla de #89). A media mensaje no hay nada que soltar: el parser espera el resto
        del chunk, que es lo que el protocolo manda."""
        if self._fase < 2 and self._buf:
            resto = bytes(self._buf)
            self._buf.clear()
            self._fase = 2
            self._transparente = True
            return resto
        return b""

    # el parser de chunks
    def _un_chunk(self) -> bytes | None:
        """Consume un chunk del búfer y devuelve lo emitido (b"" si el mensaje sigue incompleto),
        o None si aún no hay un chunk entero que consumir."""
        buf = self._buf
        if not buf:
            return None
        b0 = buf[0]
        fmt, csid, pos = b0 >> 6, b0 & 0x3F, 1
        if csid == 0:
            if len(buf) < 2:
                return None
            csid, pos = 64 + buf[1], 2
        elif csid == 1:
            if len(buf) < 3:
                return None
            csid, pos = 64 + buf[1] + 256 * buf[2], 3
        estado = self._estados.setdefault(csid, _EstadoMensaje())
        mh = {0: 11, 1: 7, 2: 3, 3: 0}[fmt]
        if len(buf) < pos + mh:
            return None
        if fmt == 3:
            con_ext = estado.con_ext
        elif fmt == 2:
            con_ext = int.from_bytes(buf[pos:pos + 3], "big") == 0xFFFFFF
        else:
            con_ext = int.from_bytes(buf[pos:pos + 3], "big") == 0xFFFFFF
        total = pos + mh + (4 if con_ext else 0)
        if len(buf) < total:
            return None
        cab = bytes(buf[pos:pos + mh])
        ext = int.from_bytes(buf[pos + mh:total], "big") if con_ext else 0
        # Primero se calcula todo SIN tocar el estado: si el chunk llegó partido en dos `recv`,
        # la cabecera se volverá a parsear cuando llegue el resto, y aplicar el delta aquí lo
        # sumaría dos veces (la alta de la re-review del #103: un fmt 1 con delta 23 salía con 46
        # y el audio se separaba del video). El estado solo se toca con el chunk entero en el búfer.
        if fmt == 0:
            nueva_marca = ext if con_ext else int.from_bytes(cab[0:3], "big")
            nueva_longitud = int.from_bytes(cab[3:6], "big")
            nuevo_tipo = cab[6]
            nuevo_flujo = int.from_bytes(cab[7:11], "little")
            # El delta que deja un fmt 0 es su marca ABSOLUTA, no la diferencia contra la marca
            # anterior (así lo dicen la especificación de RTMP y el lector de ffmpeg, y lo cazó la
            # re-review de las 16:30 del #103): si el siguiente mensaje abre con fmt 3, suma esa
            # marca entera — un fmt 0 de 23 seguido de un fmt 3 da 46, no 23.
            nuevo_delta = nueva_marca
            abre = True
        elif fmt == 1:
            nuevo_delta = ext if con_ext else int.from_bytes(cab[0:3], "big")
            nueva_marca = estado.marca + nuevo_delta
            nueva_longitud = int.from_bytes(cab[3:6], "big")
            nuevo_tipo = cab[6]
            nuevo_flujo = estado.flujo
            abre = True
        elif fmt == 2:
            nuevo_delta = ext if con_ext else int.from_bytes(cab[0:3], "big")
            nueva_marca = estado.marca + nuevo_delta
            nueva_longitud = estado.longitud
            nuevo_tipo = estado.tipo
            nuevo_flujo = estado.flujo
            abre = True
        elif estado.restante == 0:                     # fmt 3 que abre mensaje nuevo
            # Sin cabecera: el mensaje repite tipo, tamaño y DELTA del anterior (ffmpeg los manda
            # así cuando se repiten). La marca avanza el último delta, no se queda en la anterior.
            nuevo_delta = estado.delta
            nueva_marca = estado.marca + nuevo_delta
            nueva_longitud = estado.longitud
            nuevo_tipo = estado.tipo
            nuevo_flujo = estado.flujo
            abre = True
        else:                                          # fmt 3, continuación del mensaje en curso
            nueva_marca, nueva_longitud = estado.marca, estado.longitud
            nuevo_tipo, nuevo_flujo, nuevo_delta = estado.tipo, estado.flujo, estado.delta
            abre = False
        restante = nueva_longitud if abre else estado.restante
        tomar = min(self._tam_entrada, restante)
        if len(buf) < total + tomar:
            return None                                # el chunk aún no llegó entero: a esperar, sin tocar el estado
        if abre:
            estado.marca = nueva_marca
            estado.longitud = nueva_longitud
            estado.tipo = nuevo_tipo
            estado.flujo = nuevo_flujo
            estado.delta = nuevo_delta
            estado.con_ext = con_ext
            estado.iniciado = True
            estado.parcial = bytearray()
            estado.restante = nueva_longitud
        estado.parcial += buf[total:total + tomar]
        estado.restante -= tomar
        del buf[:total + tomar]
        self._vistos += total + tomar
        if estado.restante > 0:
            return b""
        return self._emitir(csid, estado)

    def _emitir(self, csid: int, estado: _EstadoMensaje) -> bytes:
        payload = bytes(estado.parcial)
        estado.parcial = bytearray()
        tipo = estado.tipo
        if tipo == 1 and len(payload) >= 4:            # «Set Chunk Size» del cliente
            n = int.from_bytes(payload[:4], "big") & 0x7FFFFFFF
            if 1 <= n <= _TAM_CHUNK_MAX:
                self._tam_entrada = n                  # el del cliente manda al PARSEAR lo que entra…
            # …pero el relé siempre vuelve a trocear a _TAM_CHUNK_DEFECTO: reenviar el valor del
            # cliente tal cual haría que el otro lado parseara todo lo que sigue con otro tamaño
            # (la baja de la re-review del #103). Se reescribe al tamaño real de salida.
            payload = _TAM_CHUNK_DEFECTO.to_bytes(4, "big") + payload[4:]
        if tipo in (17, 20):                           # comando AMF0 (el 17 lleva un 0 delante)
            cuerpo, desplazamiento = (payload[1:], 1) if tipo == 17 and payload[:1] == b"\x00" else (payload, 0)
            r = reescribir_amf0(cuerpo, self.marcador, self.clave) if cuerpo else None
            if r is None:
                self.registrar("aviso: un mensaje de comando RTMP no se pudo parsear; pasa tal cual, "
                               "sin sustituir (si traía el marcador, Twitch lo recibirá)")
            else:
                nuevo, n, comando = r
                if comando:
                    self.comandos.append(comando)
                if n:
                    self.reemplazos += n
                    payload = payload[:desplazamiento] + nuevo
                elif comando in COMANDOS_CON_PLAYPATH:
                    self._avisar(f"el comando «{comando}» llegó sin el marcador")
        if not self.reemplazos and not self.agotada and self._vistos > VENTANA_SUSTITUCION:
            self.agotada = True
            self._avisar("la ventana inicial del flujo pasó sin ver el marcador")
        return self._trocear(csid, estado, payload)

    def _avisar(self, detalle: str) -> None:
        if self._avisado:
            return
        self._avisado = True
        if self.al_faltar_marcador is not None:
            self.al_faltar_marcador()
        else:
            self.registrar(f"aviso: {detalle}; la salida sigue sin sustituir "
                           "(¿FFmpeg trae el marcador en su destino?)")

    @staticmethod
    def _trocear(csid: int, estado: _EstadoMensaje, payload: bytes) -> bytes:
        """El mensaje, troceado de nuevo: cabecera completa (fmt 0) y continuaciones fmt 3 cada
        `_TAM_CHUNK_DEFECTO` bytes, con la marca extendida cuando toca."""
        ext = estado.marca >= 0xFFFFFF
        marca3 = 0xFFFFFF if ext else estado.marca
        if csid < 64:
            base = bytes([csid])
            cont = bytes([0xC0 | csid])
        elif csid < 320:
            base = bytes([0, csid - 64])
            cont = bytes([0xC0, csid - 64])
        else:
            v = csid - 64
            base = bytes([1, v & 0xFF, v >> 8])
            cont = bytes([0xC1, v & 0xFF, v >> 8])
        salida = bytearray(base)
        salida += marca3.to_bytes(3, "big")
        salida += len(payload).to_bytes(3, "big")
        salida.append(estado.tipo)
        salida += estado.flujo.to_bytes(4, "little")
        if ext:
            salida += estado.marca.to_bytes(4, "big")
        for i in range(0, max(len(payload), 1), _TAM_CHUNK_DEFECTO):
            if i:
                salida += cont
                if ext:
                    salida += estado.marca.to_bytes(4, "big")
            salida += payload[i:i + _TAM_CHUNK_DEFECTO]
        return bytes(salida)


# ── la clave y la autorización ──────────────────────────────────────

def leer_clave(ruta: str | Path) -> str:
    """La clave, leída una sola vez de su archivo de secretos. Nunca aparece en el error."""
    try:
        clave = Path(ruta).read_text("utf-8").strip()
    except OSError as e:
        raise ErrorArranque(f"twitch: no se pudo leer la clave de transmisión en {ruta} ({type(e).__name__}): "
                            "móntala como secreto (ver docs/pod-pc.md, «Salida a Twitch»)") from e
    if not clave:
        raise ErrorArranque(f"twitch: el archivo de la clave de transmisión está vacío: {ruta}")
    return clave


def autorizacion_desde_anfitrion(anfitrion, slug: str) -> Callable[[], bool]:
    """La consulta directa a la tabla `autorizaciones` del Núcleo (la misma que escriben
    `autorizar_autonomia` y `revocar_autonomia`): vigente = no revocada y cubriendo este instante,
    para ESTE personaje."""
    def vigente() -> bool:
        return anfitrion.autorizacion_actual(slug) is not None
    return vigente


class AutorizacionApi:
    """La misma consulta, pero por la API del Núcleo (así la hace el pod, que no tiene la base).

    Devuelve tres resultados, que el vigilante trata distinto (la media de la re-review de las
    16:30 del #103): True si el Núcleo contestó `vigente: true`; False si contestó bien
    `vigente: false` — una negativa **confirmada**, que corta en esa revisión — o si contestó
    `cortada: true` (la suspensión explícita del turno, #112: también confirmada); y None si **no
    se pudo consultar** (red, token ilegible o rechazado, respuesta rara): solo esos fallos
    cuentan hasta `FALLOS_PARA_CORTAR`. Sin autorización demostrada no se sale igual: en el
    arranque y al aceptar una conexión, None vale lo mismo que False. El token se lee de su
    archivo en cada consulta, como hace el Conductor con el suyo; la clave de transmisión jamás
    pasa por aquí. La ruta exige el alcance de solo lectura `autonomia` (el del cliente `pod`,
    o el que suma el token del Conductor): un token que solo pudiera leer esto no puede
    autorizarse a sí mismo.
    """

    def __init__(self, api_url: str, slug: str, token_archivo: str, *, timeout_s: float = 10.0,
                 registrar: Callable[[str], None] = _registrar):
        self.url = f"{api_url.rstrip('/')}/v1/personajes/{slug}/autonomia"
        self.slug = slug
        self.token_archivo = token_archivo
        self.timeout_s = timeout_s
        self.registrar = registrar
        self._ultimo_error = ""

    def __call__(self) -> bool | None:
        import httpx
        try:
            token = Path(self.token_archivo).read_text("utf-8").strip()
            r = httpx.get(self.url, headers={"Authorization": f"Bearer {token}"}, timeout=self.timeout_s, trust_env=False)
            r.raise_for_status()
            datos = r.json()
            if not isinstance(datos, dict) or "vigente" not in datos:
                raise ValueError("la respuesta de autonomía no trae «vigente»")
            if datos.get("cortada"):
                # La suspensión explícita del turno (#112): el manager cortó ESTE turno.
                # Es una negativa confirmada con nombre propio, no un «sin autorización»
                # ambiguo: corta en esta revisión aunque otra autorización cubriera el
                # instante (el hueco de la suspensión manda).
                return False
            return bool(datos["vigente"])
        except Exception as e:      # no se pudo consultar: None, distinto de una negativa confirmada
            detalle = f"{type(e).__name__}: {e}"
            if detalle != self._ultimo_error:
                self._ultimo_error = detalle
                self.registrar(f"no se pudo comprobar la autorización de {self.slug} ({detalle}): no se sale")
            return None


class AlarmasApi:
    """Levanta y resuelve alarmas del pod en el Núcleo (issue #100): `POST …/pod/alarmas` con
    clave, como las del Cerebro — una caída abierta no se duplica, y al recuperarse se resuelve
    con la misma clave. El token se lee de su archivo en cada aviso (el mismo archivo que usa
    `AutorizacionApi`: el alcance `pod_alarmas` viaja con él, ver `vtshow/api/auth.py`).
    Avisar es lo último que puede fallar en silencio: si la API no contesta, se registra y se
    sigue — la salida no se corta por no poder avisar de la otra."""

    def __init__(self, api_url: str, slug: str, token_archivo: str, *, timeout_s: float = 10.0,
                 registrar: Callable[[str], None] = _registrar):
        self.base = f"{api_url.rstrip('/')}/v1/personajes/{slug}/pod/alarmas"
        self.token_archivo = token_archivo
        self.timeout_s = timeout_s
        self.registrar = registrar

    def _post(self, ruta: str, cuerpo: dict) -> bool:
        import httpx
        try:
            token = Path(self.token_archivo).read_text("utf-8").strip()
            r = httpx.post(self.base + ruta, json=cuerpo,
                           headers={"Authorization": f"Bearer {token}"},
                           timeout=self.timeout_s, trust_env=False)
            r.raise_for_status()
            return True
        except Exception as e:
            self.registrar(f"no se pudo avisar al Núcleo ({type(e).__name__}): el aviso se pierde, la salida sigue")
            return False

    def levantar(self, clave: str, severidad: str, mensaje: str) -> bool:
        return self._post("", {"severidad": severidad, "mensaje": mensaje[:500], "clave": clave})

    def resolver(self, clave: str) -> bool:
        return self._post("/resolver", {"clave": clave})


# ── el relé ─────────────────────────────────────────────────────────

class Conexion:
    """Una sesión FFmpeg→relé→Twitch, con sus dos sentidos filtrados y sus hilos registrados."""

    def __init__(self, cliente: socket.socket, remoto: socket.socket, clave: bytes,
                 al_faltar_marcador: Callable[[], None] | None = None,
                 registrar: Callable[[str], None] | None = None):
        self.cliente = cliente
        self.remoto = remoto
        self.salida = ReescritorRtmp(MARCADOR.encode(), clave,
                                     al_faltar_marcador=al_faltar_marcador, registrar=registrar)
        # El sentido de vuelta usa el MISMO reescritor a nivel de mensaje, al revés (clave→marcador):
        # con bytes crudos, una clave repetida por Twitch en un `onStatus` salía con los largos AMF
        # del mensaje sin corregir y FFmpeg recibía un mensaje mal formado (la media condicional de
        # la re-review del #103). Sin callback de aviso: que la clave no venga de vuelta no es falta.
        self.entrada = ReescritorRtmp(clave, MARCADOR.encode())
        self.hilos: list[threading.Thread] = []
        self.timeout_remoto_al_conectar: float | None = remoto.gettimeout()   # None: sin timeout heredado
        self.cerrada = False
        self.motivo_cierre = ""
        self.cierre_por_remoto = False      # ¿el primer motivo vino del lado del destino (y no de la fuente o de un corte propio)?
        self._lock = threading.Lock()

    def cerrar(self, motivo: str = "", por_remoto: bool = False) -> None:
        with self._lock:
            if self.cerrada:
                return
            self.cerrada = True
            if motivo and not self.motivo_cierre:
                self.motivo_cierre = motivo
                self.cierre_por_remoto = por_remoto
        for s in (self.cliente, self.remoto):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass


class ReleTwitch:
    """Escucha en local, y por cada conexión de FFmpeg abre la suya a Twitch si hay autorización."""

    def __init__(self, *, puerto: int, destino: str, clave: str, autorizacion: Callable[[], bool],
                 personaje: str = "", host: str = "127.0.0.1",
                 registrar: Callable[[str], None] = _registrar,
                 revision_s: float = REVISION_AUTORIZACION_S, retencion_s: float = RETENCION_MAX_S,
                 timeout_conexion_s: float = TIMEOUT_CONEXION_S,
                 fallos_para_cortar: int = FALLOS_PARA_CORTAR,
                 conectar: Callable[[str, int, float], socket.socket] | None = None,
                 envolver: Callable[[socket.socket, str], socket.socket] | None = None,
                 nombre: str = "twitch",
                 al_perder_remoto: Callable[[str], None] | None = None,
                 al_recuperar_remoto: Callable[[], None] | None = None):
        partes = urlsplit(destino)
        if partes.scheme not in ("rtmp", "rtmps") or not partes.hostname:
            raise ErrorArranque(f"{nombre}: el destino tiene que ser rtmps://<host>[:puerto]/…, no «{destino.split('/')[0]}//…»")
        try:
            puerto_destino = partes.port or (443 if partes.scheme == "rtmps" else 1935)
        except ValueError:
            raise ErrorArranque(f"{nombre}: el puerto del destino no es un número válido") from None
        if not 1 <= puerto_destino <= 65535:
            raise ErrorArranque(f"{nombre}: el puerto del destino va de 1 a 65535, no {puerto_destino}")
        if not 1 <= puerto <= 65535:
            raise ErrorArranque(f"{nombre}: el puerto local del relé va de 1 a 65535, no {puerto}")
        # El nombre del servicio («twitch» o «youtube», issue #100): el mismo relé sirve a los dos
        # destinos, cada uno con su clave y su proceso. Los avisos de caída/recuperación del remoto
        # los usa el espejo de YouTube para levantar y resolver su alarma en el Núcleo; sin ellos
        # (Twitch) el comportamiento es el de siempre: registrar y seguir.
        self.nombre = nombre
        self.al_perder_remoto = al_perder_remoto
        self.al_recuperar_remoto = al_recuperar_remoto
        self._remoto_perdido = False
        self.puerto = puerto
        self.host = host
        self.destino_host = partes.hostname
        self.destino_puerto = puerto_destino
        self.con_tls = partes.scheme == "rtmps"
        self._clave = clave.encode()
        self.autorizacion = autorizacion
        self.personaje = personaje
        self.registrar = registrar
        self.revision_s = revision_s
        self.retencion_s = retencion_s
        self.timeout_conexion_s = timeout_conexion_s
        self.fallos_para_cortar = max(1, fallos_para_cortar)
        self._conectar = conectar or (lambda h, p, t: socket.create_connection((h, p), timeout=t))
        self._envolver = envolver or self._envolver_tls
        self._oidor: socket.socket | None = None
        self._parar = threading.Event()
        self._lock = threading.Lock()
        self.conexiones: list[Conexion] = []
        self.hilos: list[threading.Thread] = []
        self.motivo_corte = ""           # por qué se cortó la salida (revocación, vencimiento…), sin secretos

    # arranque y cierre
    def iniciar(self) -> None:
        oidor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        oidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            oidor.bind((self.host, self.puerto))
        except OSError as e:
            oidor.close()
            raise ErrorArranque(f"{self.nombre}: el puerto local del relé ({self.puerto}) está ocupado o no se "
                                f"puede abrir ({type(e).__name__})") from e
        oidor.listen(4)
        oidor.settimeout(0.25)
        self._oidor = oidor
        for destino, nombre in ((self._aceptar, "aceptar"), (self._vigilar, "vigilante")):
            h = threading.Thread(target=destino, name=f"rele-twitch-{nombre}", daemon=True)
            h.start()
            self.hilos.append(h)
        self.registrar(f"escuchando en {self.host}:{self.puerto} para {self.personaje or 'el personaje'}; "
                       f"el destino es {self.destino_host}:{self.destino_puerto} (sin la clave)")

    def detener(self) -> None:
        self._parar.set()
        if self._oidor is not None:
            try:
                self._oidor.close()
            except OSError:
                pass
            self._oidor = None
        with self._lock:
            vivas = list(self.conexiones)
        for c in vivas:
            c.cerrar("el relé se detuvo")
        self._purgar_hilos()
        for h in list(self.hilos):
            h.join(timeout=2)

    def vivo(self) -> bool:
        return self._oidor is not None and not self._parar.is_set()

    def _purgar_hilos(self) -> None:
        """Los hilos de conexiones ya cerradas salen de la lista: sin esto, `hilos` crecía con cada
        conexión de la sesión (la baja de la review del #103)."""
        with self._lock:
            self.hilos[:] = [h for h in self.hilos if h.is_alive()]

    # conexiones
    def _envolver_tls(self, s: socket.socket, host: str) -> socket.socket:
        return ssl.create_default_context().wrap_socket(s, server_hostname=host)

    def _abrir_remoto(self) -> socket.socket:
        s = self._conectar(self.destino_host, self.destino_puerto, self.timeout_conexion_s)
        if self.con_tls:
            s = self._envolver(s, self.destino_host)
        # Ya conectado: la sesión no hereda el timeout de conexión (la falla de #89). Un silencio
        # largo de Twitch es normal y no debe cortar nada; keepalive detecta la muerte de verdad.
        s.settimeout(None)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        return s

    def _aceptar(self) -> None:
        while not self._parar.is_set():
            try:
                cliente, _ = self._oidor.accept()
            except socket.timeout:
                self._purgar_hilos()
                continue
            except OSError:
                break                    # el oidor se cerró al detener
            h = threading.Thread(target=self._atender, args=(cliente,), name="rele-twitch-conexion", daemon=True)
            h.start()
            with self._lock:
                self.hilos.append(h)

    def _atender(self, cliente: socket.socket) -> None:
        if not self.autorizacion():
            self.motivo_corte = "sin autorización de autonomía vigente para este personaje"
            self.registrar(f"conexión rechazada: {self.motivo_corte}")
            cliente.close()
            return
        try:
            remoto = self._abrir_remoto()
        except OSError as e:
            self.registrar(f"no se pudo conectar con el destino ({type(e).__name__}): la conexión se cierra")
            self._avisar_perdida(f"no se pudo conectar con el destino ({type(e).__name__})")
            cliente.close()
            return
        self._avisar_recuperacion()
        conexion = Conexion(cliente, remoto, self._clave,
                            al_faltar_marcador=lambda: self.registrar(
                                "aviso: un comando con playpath llegó sin el marcador, o la ventana "
                                "inicial pasó sin verlo; la salida sigue sin sustituir "
                                "(¿FFmpeg trae el marcador en su destino?)"),
                            registrar=self.registrar)
        with self._lock:
            self.conexiones.append(conexion)
        try:
            for origen, destino_sock, filtro in ((cliente, remoto, conexion.salida),
                                                 (remoto, cliente, conexion.entrada)):
                h = threading.Thread(target=self._bombear, args=(conexion, origen, destino_sock, filtro),
                                     name="rele-twitch-bomba", daemon=True)
                h.start()
                conexion.hilos.append(h)
            for h in conexion.hilos:
                h.join()
        finally:
            conexion.cerrar()
            with self._lock:
                if conexion in self.conexiones:
                    self.conexiones.remove(conexion)
            if conexion.motivo_cierre:
                self.registrar(f"conexión cerrada: {conexion.motivo_cierre}")
                # Solo la caída del DESTINO es una caída de la salida: que la fuente termine (fin del stream,
                # FFmpeg reiniciado) o que el vigilante corte por la autorización no levanta la alarma.
                if conexion.cierre_por_remoto and not self._parar.is_set():
                    self._avisar_perdida(conexion.motivo_cierre)

    # avisos de caída y recuperación del remoto (el espejo de YouTube, issue #100)
    def _avisar_perdida(self, motivo: str) -> None:
        """Una sola vez por caída: el llamador de turno (p. ej. la alarma `salida_youtube`) no
        quiere un aviso por cada reintento, sino el paso a «caído» y el paso a «recuperado»."""
        with self._lock:
            if self._remoto_perdido:
                return
            self._remoto_perdido = True
        if self.al_perder_remoto is not None:
            try:
                self.al_perder_remoto(motivo)
            except Exception as e:      # avisar jamás tumba el relé
                self.registrar(f"el aviso de caída del destino falló ({type(e).__name__})")

    def _avisar_recuperacion(self) -> None:
        with self._lock:
            if not self._remoto_perdido:
                return
            self._remoto_perdido = False
        if self.al_recuperar_remoto is not None:
            try:
                self.al_recuperar_remoto()
            except Exception as e:      # avisar jamás tumba el relé
                self.registrar(f"el aviso de recuperación del destino falló ({type(e).__name__})")

    def _bombear(self, conexion: Conexion, origen: socket.socket, destino: socket.socket,
                 filtro) -> None:
        """Mueve bytes en un sentido, filtrados. Los sockets son **bloqueantes**: la espera de la
        retención se hace con `select`, así el timeout de 0,5 s nunca se aplica a `sendall` y una
        congestión del destino no tumba la sesión (la alta de la review del #103). Lo retenido por
        el filtro se suelta si no llega nada nuevo en `retencion_s`: el handshake RTMP es
        pregunta-respuesta y no puede esperar al siguiente trozo para recibir lo que ya mandó.
        Todo cierre deja su motivo en la conexión, que `_atender` registra."""
        motivo = ""
        por_remoto = False       # el fallo fue del lado del destino: su lectura, o escribirle a él
        try:
            origen.settimeout(None)
            destino.settimeout(None)
            while not conexion.cerrada:
                try:
                    listos, _, _ = select.select([origen], [], [], self.retencion_s)
                except (OSError, ValueError):
                    break                # el socket se cerró bajo la select: la conexión ya terminó
                if not listos:
                    resto = filtro.soltar()
                    if resto:
                        try:
                            destino.sendall(resto)
                        except OSError as e:
                            motivo = f"el destino dejó de aceptar datos al soltar lo retenido ({type(e).__name__})"
                            por_remoto = destino is conexion.remoto
                            break
                    continue
                try:
                    datos = origen.recv(65536)
                except OSError as e:
                    motivo = f"error de lectura ({type(e).__name__})"
                    por_remoto = origen is conexion.remoto
                    break
                if not datos:
                    resto = filtro.soltar()
                    if resto:
                        try:
                            destino.sendall(resto)
                        except OSError:
                            pass
                    motivo = motivo or "el otro lado cerró la conexión"
                    por_remoto = origen is conexion.remoto
                    break
                salida = filtro.alimentar(datos)
                if salida:
                    try:
                        destino.sendall(salida)
                    except OSError as e:
                        motivo = f"el destino dejó de aceptar datos ({type(e).__name__})"
                        por_remoto = destino is conexion.remoto
                        break
        except (OSError, ValueError) as e:
            motivo = motivo or f"error en la bomba ({type(e).__name__})"
        finally:
            conexion.cerrar(motivo, por_remoto)

    def _vigilar(self) -> None:
        """Si la autorización se revoca o vence a media transmisión, la salida se corta y queda el
        motivo. Una **negativa confirmada** (la consulta contestó «no vigente») corta en esa misma
        revisión: esperar a juntar fallos dejaba la salida viva 60–90 s tras una revocación (la
        media de la re-review de las 16:30 del #103, y #112 da por hecho el corte inmediato).
        Solo los fallos **sin confirmar** (None: red, token, respuesta rara) cuentan: hacen falta
        `fallos_para_cortar` seguidos, y un «vigente» reinicia la cuenta. Un callable que solo
        devuelve True/False (la tabla directa, un lambda) confirma con su False."""
        fallos = 0
        while not self._parar.wait(self.revision_s):
            with self._lock:
                vivas = list(self.conexiones)
            if not vivas:
                fallos = 0
                continue
            resultado = self.autorizacion()
            if resultado:
                fallos = 0
                continue
            if resultado is not None:               # False confirmado: corta ya, sin juntar fallos
                self.motivo_corte = "la autorización de autonomía se revocó o venció durante la transmisión"
                self.registrar(f"cortando la salida: {self.motivo_corte}")
                for c in vivas:
                    c.cerrar(self.motivo_corte)
                continue
            fallos += 1
            if fallos < self.fallos_para_cortar:
                self.registrar(f"la autorización no se pudo confirmar ({fallos} de "
                               f"{self.fallos_para_cortar} fallos para cortar): la salida sigue")
                continue
            self.motivo_corte = "la autorización de autonomía se revocó o venció durante la transmisión"
            self.registrar(f"cortando la salida: {self.motivo_corte}")
            for c in vivas:
                c.cerrar(self.motivo_corte)


# ── el proceso del relé (lo lanza el supervisor del pod) ────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vtshow.pod.twitch", description="Relé local de la salida a Twitch del pod")
    ap.add_argument("--puerto", type=int, required=True)
    ap.add_argument("--destino", required=True, help="rtmps://<host>[:puerto]/… (sin la clave)")
    ap.add_argument("--clave-archivo", required=True, help="el archivo de secretos con la clave (solo su ruta)")
    ap.add_argument("--api", required=True, help="la URL privada de la API del Núcleo")
    ap.add_argument("--personaje", required=True)
    ap.add_argument("--token-archivo", required=True, help="el archivo con el token para la API (solo su ruta)")
    ap.add_argument("--revision-s", type=float, default=REVISION_AUTORIZACION_S)
    a = ap.parse_args(argv)
    try:
        clave = leer_clave(a.clave_archivo)                       # una sola lectura en todo el proceso
        rele = ReleTwitch(puerto=a.puerto, destino=a.destino, clave=clave,
                          autorizacion=AutorizacionApi(a.api, a.personaje, a.token_archivo),
                          personaje=a.personaje, revision_s=a.revision_s)
        if not rele.autorizacion():
            _registrar("no hay autorización de autonomía vigente para este personaje: el relé no arranca")
            return 2
        rele.iniciar()
    except ErrorArranque as e:
        _registrar(f"no arrancó: {e.detalle or e}")
        return 2
    try:
        while rele.vivo():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        rele.detener()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
