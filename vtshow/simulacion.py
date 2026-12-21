"""Simulación de un show completo sobre un reloj falso.

Corre el Núcleo real (bases, fila, Programador, comandos) con adaptadores
falsos para OBS, voz, avatar, LLM, chat y cocina. Dos horas de show se
simulan en segundos, y los eventos llegan a su hora exacta: un mensaje puede
caer a media canción igual que en vivo.

    vtshow simular --horas 2
"""
from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from dataclasses import dataclass, field

from .adaptadores.falsos import AvatarFalso, EscenaFalsa, LLMFalso, VozFalsa
from .adaptadores.meta_falso import MetaFalso
from .adaptadores.openai_falso import OpenAIFalso
from .cerebro.backend import BackendLocal
from .cerebro.trabajador import Cerebro
from .adaptadores.voz import VozReal
from .conductor import ClienteLocal, Conductor
from .db import de_json
from .errores import Rechazado
from .nucleo import boca as boca_mod, cerebro, chat, redacciones, ritmo
from .nucleo.app import Nucleo
from .nucleo.eventos import Evento, procesar
from .reloj import HORA, MINUTO, SEGUNDO, RelojFalso


@dataclass
class Escenario:
    semilla: int = 7
    duracion_ms: int = 2 * HORA
    personas: int = 40
    mensajes: int = 300
    vinculadas: int = 3
    subs: int = 2
    canciones: int = 3
    pedido_sin_encontrar: bool = True
    cocina_ms: int = 4 * MINUTO
    duracion_cancion_ms: int = 3 * MINUTO
    canario: str | None = None
    saludos_sonidero: int = 0            # cada uno: anuncio con su voz y dos tramos con la voz de sonidera
    ingesta_cae_en_ms: int | None = None
    cortar_en_ms: int | None = None      # a este offset del inicio, el manager corta el stream (comando + confirmación)
    encargos_cierre: list[str] = field(default_factory=list)
    cerebro_caido: bool = False          # sin Cerebro, todo sale con frases de respaldo
    cerebro: str = "falso"               # «falso» (LLMFalso en proceso), «openai-falso» o «meta-falso» (el Cerebro real contra un proveedor de mentiras)
    openai_fallas: list[tuple[int, list[str]]] = field(default_factory=list)   # (ms desde el inicio, fallas por inyectar)
    memoria: str | None = None           # texto de un MEMORIA-STREAMS.md (de mentiras) para importar antes del show


def _sin_trabajo(variable: str) -> bool:
    """Una llamada de turno sin mensajes, sin tema y sin línea que continuar: gasto en vacío."""
    tipo, _, resto = variable.partition("\n")
    if tipo != "LLAMADA: turno":
        return False
    datos = json.loads(resto)
    trabajo = (datos.get("trabajo") or {}).get("tipo")
    return not ((trabajo == "mensajes" and datos.get("mensajes")) or (trabajo == "tema" and datos.get("tema_manager"))
                or (trabajo == "continuar" and (datos.get("ritmo") or {}).get("puede_continuar")))


@dataclass
class Reporte:
    sesion_id: int
    metricas: dict
    problemas: list[str]

    @property
    def ok(self) -> bool:
        return not self.problemas


def _norm(texto: str) -> str:
    return " ".join(texto.split())


class _VozObservada:
    """El servicio de voz de la simulación, anotando qué le pidió precalentar el Cerebro: así se comprueba que una
    línea precalentada nunca se sintetiza dos veces."""

    def __init__(self, fuente):
        self.fuente = fuente
        self.textos: set[str] = set()

    def precalentar(self, lineas) -> int:
        self.textos.update(_norm(t) for t, _, _ in lineas)
        return self.fuente.precalentar(lineas)


class Simulacion:
    def __init__(self, nucleo: Nucleo, slug: str, escenario: Escenario | None = None, llm: LLMFalso | None = None,
                 voz=None):
        if not isinstance(nucleo.reloj, RelojFalso):
            raise TypeError("la simulación necesita un RelojFalso")
        self.n = nucleo
        self.reloj: RelojFalso = nucleo.reloj
        self.p = nucleo.personaje(slug)
        self.e = escenario or Escenario()
        self.llm = llm or LLMFalso()
        self.azar = random.Random(self.e.semilla)
        escenas = self.p.paquete.escenas
        self.voz = voz or VozFalsa(self.reloj)     # con `VozReal`, cada línea pasa por la capa de voz de verdad
        self.avatar = AvatarFalso()
        self.escena = EscenaFalsa(self.reloj, inicial=escenas["ESPERA"],
                                  duracion_por_defecto_ms=self.e.duracion_cancion_ms, avatar=self.avatar)
        self.conductor = Conductor(ClienteLocal(self.p), self.voz, self.escena, self.avatar, self.reloj,
                                   escena_en_vivo=escenas["EN_VIVO"])
        self.rechazos: Counter = Counter()
        self.proveedor_falso: OpenAIFalso | MetaFalso | None = None     # el servidor de mentiras (cualquiera de los dos)
        self.cerebro_real: Cerebro | None = None
        self.precalentadas: _VozObservada | None = None
        if self.e.cerebro in ("openai-falso", "meta-falso"):
            meta = self.e.cerebro == "meta-falso"
            self.proveedor_falso = MetaFalso() if meta else OpenAIFalso()
            config = self.p.paquete.cerebro.para("meta" if meta else "openai")
            # Con la voz de verdad, el Cerebro le pide precalentar cada línea que el Núcleo le acepta.
            self.precalentadas = _VozObservada(self.voz.fuente) if isinstance(self.voz, VozReal) else None
            self.cerebro_real = Cerebro(BackendLocal(self.p, cerebro=config, voz=self.precalentadas),
                                        self.proveedor_falso.cliente(), self.reloj, slug=slug)
        self.cocina_concurrencia_max = 0
        self._trabajo: dict | None = None
        self._fin_trabajo = 0
        self._latido_cocina = 0
        self._n_cerebro = 0
        self.continuaciones = 0
        self._ingesta_viva = True
        self._corte_confirmado_en: int | None = None
        self.inicio = self.fin = 0

    @property
    def openai(self):
        """El servidor de mentiras con el nombre que tenía cuando solo había OpenAI (lo usan pruebas ya escritas)."""
        return self.proveedor_falso

    # ── preparación ───────────────────────────────────────────────

    def tiene_receta_sonidero(self) -> bool:
        """El personaje define el saludo sonidero si su paquete trae la receta «sonidero»,
        diga sus tramos con filtro o con voz normal."""
        return "sonidero" in self.p.paquete.recetas

    def _paso_tramo_sonidero(self):
        """El paso que dice cada `{tramo}` en la receta «sonidero» (dentro de su «repetir»),
        o None si la receta no existe o ningún paso dice los tramos."""
        receta = self.p.paquete.recetas.get("sonidero")
        if receta is None:
            return None
        for paso in receta.todos_los_pasos():
            if paso.tipo in ("decir", "improvisar") and paso.argumento and "{tramo}" in paso.argumento:
                return paso
        return None

    def filtro_sonidero(self) -> str | None:
        """El filtro de voz de los tramos del saludo sonidero, según el paquete del personaje:
        el nombre sale del filtro que el paquete asocia a la emoción del paso `{tramo}`
        específicamente (no del primer paso con filtro: el anuncio podría llevar otro).
        None si no hay receta, si ese paso no lleva voz o si su emoción no tiene filtro:
        en ese último caso los tramos se dicen con voz normal y se cuentan por su texto."""
        paso = self._paso_tramo_sonidero()
        if paso is None or not paso.voz:
            return None
        f = self.p.paquete.biblia.filtro_de(paso.voz)
        return f.filtro if f is not None and f.filtro else None

    def _sonidero_activo(self) -> bool:
        """La simulación agenda y espera saludos sonidero siempre que exista la receta
        (o algo fuerce su filtro, como la mutación del #99 en las pruebas)."""
        return self.tiene_receta_sonidero() or self.filtro_sonidero() is not None

    def preparar(self) -> None:
        ahora = self.reloj.ahora()
        self.inicio = ahora + 12 * MINUTO
        self.fin = self.inicio + self.e.duracion_ms
        self.n.anfitrion.autorizar(self.p.slug, desde=ahora - HORA, hasta=self.fin + HORA, via="panel")
        self.n.anfitrion.programar_turno(self.p.slug, self.inicio, self.fin)
        self.reloj.cada(2 * SEGUNDO, self._mientras_mi_show(self.n.programador.tick))
        self.reloj.cada(3 * SEGUNDO, self._mientras_mi_show(self._cerebro))
        self.reloj.cada(1 * SEGUNDO, self._mientras_mi_show(self._redactor))
        self.reloj.cada(MINUTO, self._mientras_mi_show(self._audiencia))
        self.reloj.cada(1 * SEGUNDO, self._mientras_mi_show(self._chat_saliente))
        self.reloj.cada(2 * SEGUNDO, self._mientras_mi_show(self._cocina))
        self.reloj.cada(30 * SEGUNDO, self._mientras_mi_show(self._latido_ingesta))
        self.reloj.cada(30 * SEGUNDO, self._mientras_mi_show(self._reporte_pod))
        self._reporte_pod()
        if self.e.ingesta_cae_en_ms is not None:
            self.reloj.en(self.inicio + self.e.ingesta_cae_en_ms, self._tumbar_ingesta)
        if self.e.cortar_en_ms is not None:
            self.reloj.en(self.inicio + self.e.cortar_en_ms, self._cortar)
        if self.e.memoria:
            from .nucleo import memoria
            memoria.importar(self.p, self.e.memoria, fuente="MEMORIA-FALSA.md")
        for cuando, fallas in self.e.openai_fallas:
            self.reloj.en(self.inicio + cuando, lambda f=tuple(fallas): self.proveedor_falso.fallas.extend(f))
        self._programar_chat()
        saludos = self.e.saludos_sonidero if self._sonidero_activo() else 0
        for i in range(saludos):
            self.reloj.en(self.inicio + (20 + 25 * i) * MINUTO, lambda i=i: self._sonidero(i))
        for i, texto in enumerate(self.e.encargos_cierre):
            self.reloj.en(self.inicio + 5 * MINUTO + i, lambda t=texto, i=i: self._encargo(t, i))

    def _mientras_mi_show(self, fn):
        """Envuelve un timer periódico de este show: cuando el reloj compartido ya pasó el límite
        de corrida de ESTE show (`fin + 20 min`, lo que corre `correr_hasta`), el callback regresa
        False y `RelojFalso.cada` lo da de baja. Sin esto, al correr varios shows en el mismo
        Núcleo los timers del show anterior seguían disparando durante el siguiente: su
        programador hacía tick dos veces en el mismo instante y su cocina se llevaba trabajos
        del personaje en turno."""
        def envuelto():
            if self.reloj.ahora() > self.fin + 20 * MINUTO:
                return False
            fn()
        return envuelto

    def _programar_chat(self) -> None:
        e, az = self.e, self.azar
        gente = [(f"u{i}", f"fan{i:02d}") for i in range(e.personas)]
        dobles = gente[: e.vinculadas]
        for uid, usuario in dobles:
            id_tw, _ = self.p.comunidad.identidad("twitch", f"tw-{uid}", usuario)
            id_yt, _ = self.p.comunidad.identidad("youtube", f"yt-{uid}", f"{usuario}_yt")
            self.p.comunidad.vincular(id_tw, id_yt, "confirmado", "mismo avatar y lo confirmó en el chat", "muse")
        if e.canario:
            id_dm, _ = self.p.comunidad.identidad("instagram", "ig-u0", gente[0][1])
            self.p.comunidad.registrar_interaccion(identidad_id=id_dm, red="instagram", mensaje_id="dm-canario",
                                                   tipo="dm", texto=f"secreto {e.canario}", registrada_por="muse")

        ventana_llegadas = (2 * MINUTO, e.duracion_ms - 30 * MINUTO)
        ventana_chat = (2 * MINUTO, e.duracion_ms - 5 * MINUTO)
        n = 0
        for i, (uid, usuario) in enumerate(gente):
            red = self._red(uid)
            self._chat(az.randint(*ventana_llegadas), red, uid, usuario, f"hola, soy {usuario}", n)
            n += 1
        for uid, usuario in dobles:  # también escriben desde la otra red: se les saluda una sola vez
            self._chat(az.randint(*ventana_chat), "youtube", uid, usuario, "también ando por YouTube", n)
            n += 1
        temas = ["qué juegan hoy", "me encanta tu voz", "saludos desde Monterrey", "qué canción sigue",
                 "ya cené", "jaja", "qué opinas del ska", "buenas noches"]
        while n < e.mensajes:
            uid, usuario = az.choice(gente)
            red = self._red(uid)
            self._chat(az.randint(*ventana_chat), red, uid, usuario, f"{az.choice(temas)} {n}", n)
            n += 1
        for k in range(e.canciones):
            uid, usuario = gente[(k * 7 + 1) % len(gente)]
            hueco = max(e.duracion_ms - 40 * MINUTO, 0) // max(e.canciones - 1, 1)
            momento = 10 * MINUTO + k * hueco
            red = self._red(uid)
            if k == 0 and e.pedido_sin_encontrar:
                self._chat(momento, red, uid, usuario, "!cancion Canción inexistente de Nadie", f"p{k}")
                self._chat(momento + e.cocina_ms + 3 * MINUTO, red, uid, usuario,
                           "aquí está https://youtu.be/ejemplo", f"l{k}")
            else:
                self._chat(momento, red, uid, usuario, f"!cancion Canción {k} de Artista {k}", f"p{k}")
        for k in range(e.subs):
            uid, usuario = gente[(k * 5 + 2) % len(gente)]
            assert self._red(uid) == "twitch"
            self.reloj.en(self.inicio + e.duracion_ms * (k + 1) // (e.subs + 1) + 7 * SEGUNDO,
                          lambda uid=uid, usuario=usuario, k=k: self._evento(
                              Evento("twitch", "sub", f"sub-{k}", f"tw-{uid}", usuario)))
        if e.canario:
            uid, usuario = gente[1]
            self.reloj.en(self.inicio + 15 * MINUTO, lambda: self._evento(
                Evento("twitch", "automod_retenido", "automod-1", f"tw-{uid}", usuario, texto=e.canario)))

    def _red(self, uid: str) -> str:
        return "youtube" if int(uid[1:]) % 3 == 0 else "twitch"

    def _chat(self, offset: int, red: str, uid: str, usuario: str, texto: str, n) -> None:
        prefijo = "yt" if red == "youtube" else "tw"
        nombre = f"{usuario}_yt" if red == "youtube" and int(uid[1:]) < self.e.vinculadas else usuario
        ev = Evento(red, "chat", f"{red}-m{n}", f"{prefijo}-{uid}", nombre, texto=texto)
        self.reloj.en(self.inicio + offset, lambda: self._evento(ev))

    def _evento(self, ev: Evento) -> None:
        if self._ingesta_viva:
            procesar(self.p, ev)

    def _encargo(self, texto: str, i: int) -> None:
        self.n.comandos[self.p.slug].recibir(clave=f"encargo-{i}", comando="agregar_a_cierre",
                                            args={"texto": texto, "tipo": "felicitar"})

    TRAMOS_SONIDERO = ["Saludos para toda la familia de la colonia.", "Y un abrazo para el que nos escucha."]

    def _sonidero(self, i: int) -> None:
        self.n.comandos[self.p.slug].recibir(clave=f"sonidero-{i}", comando="saludo_sonidero",
                                            args={"para": "toda la banda", "texto": "\n\n".join(self.TRAMOS_SONIDERO)})

    def _latido_ingesta(self):
        if not self._ingesta_viva:
            return False
        self.p.salud.latido("ingesta", "conexión viva")

    def _reporte_pod(self):
        """El pod de mentira de la simulación, para el preflight (#28): sano y en la escena
        en la que de verdad está su página falsa."""
        self.p.salud.reportar_pod({"pagina_ms": 120, "escena": self.escena.actual(),
                                   "audio_db": -18.0, "mediamtx": True, "ffmpeg": True})

    def _tumbar_ingesta(self) -> None:
        self._ingesta_viva = False

    def _cortar(self) -> None:
        """La orden de corte del manager, por el mismo camino que recorre el MCP: el comando
        `cortar_stream` (riesgo alto) y su confirmación. El instante de la confirmación es el
        cero de la medición del corte que revisa el reporte."""
        comandos = self.n.comandos[self.p.slug]
        r = comandos.recibir(clave="corte-simulado", comando="cortar_stream",
                             texto_original="(simulación) corta el stream")
        comandos.confirmar(r["id"])
        self._corte_confirmado_en = self.reloj.ahora()

    # ── componentes falsos ────────────────────────────────────────

    def _cerebro(self) -> None:
        s = self.p.fila.sesion_activa()
        if not s or s["estado"] != "en_vivo":
            return
        if self.cerebro_real is not None:
            if not self.e.cerebro_caido:
                self.cerebro_real.turno()
            return
        if self.p.db.uno("SELECT 1 FROM tareas WHERE sesion_id = ? AND origen = 'cerebro' "
                         "AND estado IN ('pendiente','tomada','sonando')", (s["id"],)):
            return
        propuesta = self.llm.generar(cerebro.contexto(self.p))
        if not propuesta:
            return
        self._n_cerebro += 1
        for intento in (1, 2):  # una falla de estilo se regenera una vez; al segundo intento pasa anotada
            try:
                cerebro.proponer(self.p, texto=propuesta["texto"], atiende=propuesta.get("atiende"),
                                 tema_id=propuesta.get("tema_id"), emocion=propuesta.get("emocion"),
                                 tarjeta=propuesta.get("tarjeta"), intento=intento,
                                 continua=propuesta.get("continua"),
                                 clave=f"cerebro-{s['id']}-{self._n_cerebro}")
                if propuesta.get("continua"):
                    self.continuaciones += 1
                return
            except Rechazado as e:
                self.rechazos[e.codigo] += 1
                if e.codigo != "estilo":
                    break
        if propuesta.get("atiende"):  # no se queda atorado en el mismo mensaje
            cerebro.proponer(self.p, texto="", ignora=propuesta["atiende"],
                             clave=f"cerebro-ign-{s['id']}-{self._n_cerebro}")

    def _redactor(self) -> None:
        """El mismo Cerebro, escribiendo lo que piden las recetas (presentaciones, agradecimientos, saludos)."""
        if self.e.cerebro_caido:
            return
        if self.cerebro_real is not None:
            self.cerebro_real.redactar_pendientes()
            return
        for r in redacciones.pendientes(self.p):
            for intento in (1, 2):
                try:
                    redacciones.cumplir(self.p, r["id"], texto=self.llm.redactar(r), intento=intento)
                    break
                except Rechazado as e:
                    self.rechazos[f"redaccion:{e.codigo}"] += 1
                    if e.codigo != "estilo":
                        break

    def _chat_saliente(self) -> None:
        """La ingesta, mandando al chat lo que dejó el Núcleo en la bandeja."""
        if not self._ingesta_viva:
            return
        for red in self.p.paquete.chat.redes:
            m = chat.tomar(self.p, "ingesta-falsa", red)
            if m:
                chat.enviado(self.p, m["id"], "ingesta-falsa")

    def _audiencia(self) -> None:
        s = self.p.fila.sesion_activa()
        if s and s["estado"] == "en_vivo" and self._ingesta_viva:
            gente = self.p.db.valor("SELECT COUNT(*) FROM llegadas WHERE sesion_id = ?", (s["id"],))
            ritmo.registrar_audiencia(self.p, "twitch", gente)

    def _cocina(self) -> None:
        ahora = self.reloj.ahora()
        a = self.n.anfitrion
        vivas = a.db.valor("SELECT COUNT(*) FROM trabajos_cocina WHERE estado IN ('cocinando','verificando')")
        self.cocina_concurrencia_max = max(self.cocina_concurrencia_max, vivas)
        if self._trabajo is None:
            t = a.cocina_tomar("cocina-falsa")
            if t:
                self._trabajo, self._fin_trabajo, self._latido_cocina = t, ahora + self.e.cocina_ms, ahora
            return
        t = self._trabajo
        if ahora >= self._fin_trabajo:
            c = self.p.db.uno("SELECT titulo, fuente_url FROM canciones WHERE id = ?", (t["cancion_ref"],))
            if "inexistente" in c["titulo"].lower() and not c["fuente_url"]:
                self.n.cocina_resultado(t["id"], "cocina-falsa", ok=False, no_encontrada=True)
            else:
                cid = t["cancion_ref"]
                sha = hashlib.sha256(f"cancion-{cid}".encode()).hexdigest()
                guia = hashlib.sha256(f"guia-{cid}".encode()).hexdigest()
                dur = self.e.duracion_cancion_ms
                paso = dur // 12
                letra = [{"inicio_ms": paso * k, "fin_ms": paso * k + paso - 300, "texto": f"verso {k}"}
                         for k in range(1, 12)]
                genero = ("ranchera", "corrido tumbado", "cumbia", None)[cid % 4]   # a veces sin género…
                etiquetas = None if genero else [{"nombre": "pop", "votos": 5, "de": "cancion"},     # …y entonces la cocina
                                                 {"nombre": "rock", "votos": 2, "de": "cancion"}]    # trae etiquetas de internet
                boca = boca_mod.codificar((bytes([0, 180, 255, 90]) * (dur // 80 + 1))[: dur // boca_mod.PASO_MS])
                self.n.cocina_resultado(t["id"], "cocina-falsa", ok=True,
                                        archivo_ref=f"canciones/cancion-{cid}-completa.mp3",
                                        sha256=sha, duracion_ms=dur, bpm=96.0, desfase_ms=120,
                                        guia_ref=f"canciones/cancion-{cid}-guia.wav", guia_sha256=guia,
                                        genero=genero, generos=etiquetas, boca=boca, letra=letra)
            self._trabajo = None
        elif ahora - self._latido_cocina >= 20 * SEGUNDO:
            a.cocina_latido(t["id"], "cocina-falsa")
            self._latido_cocina = ahora

    # ── correr y medir ────────────────────────────────────────────

    def _revisar_voz(self, problemas: list[str], hechas: list[dict]) -> dict | None:
        """Con la voz de verdad: cada línea con su audio, entero, y los filtros con los parámetros del personaje."""
        if not isinstance(self.voz, VozReal):
            return None
        dichas = self.voz.registro
        cortadas = [d for d in dichas if d.cortado]
        if cortadas:
            problemas.append(f"se cortaron {len(cortadas)} frases a media voz: {cortadas[0].texto[:40]!r}")
        sonadas = self.voz.reproductor.sonadas() if hasattr(self.voz.reproductor, "sonadas") else []
        incompletas = [s for s in sonadas if not s[3] and s[2] - s[1] != s[4].duracion_ms]
        if incompletas:
            problemas.append(f"{len(incompletas)} frases no sonaron lo que dura su audio")
        if any(s[3] for s in sonadas) and not cortadas:
            problemas.append("la bocina cortó una frase que la voz no dio por cortada")
        biblia = self.p.paquete.biblia
        permitidos = {(f.filtro, str(sorted(f.parametros.items()))) for f in biblia.emociones.filtros_de_voz.values()}
        ajenos = [d for d in dichas if d.filtro and (d.filtro, str(sorted((d.filtro_parametros or {}).items()))) not in permitidos]
        if ajenos:
            problemas.append(f"{len(ajenos)} frases sonaron con un filtro que no es el del personaje")
        sin_audio = [d for d in dichas if d.dicho is None or d.dicho.duracion_ms <= 0]
        if sin_audio:
            problemas.append(f"{len(sin_audio)} frases sin audio")
        filtro_sonidero = self.filtro_sonidero()
        esperados = len(self.TRAMOS_SONIDERO) * self.e.saludos_sonidero if self._sonidero_activo() else 0
        if filtro_sonidero:
            sonideros = [d for d in dichas if d.filtro == filtro_sonidero]
        elif esperados:
            # La receta dice los tramos con voz normal (sin filtro): se cuentan por su texto.
            textos = {_norm(t) for t in self.TRAMOS_SONIDERO}
            sonideros = [d for d in dichas if _norm(d.texto) in textos]
        else:
            sonideros = []
        if len(sonideros) != esperados:
            problemas.append(f"hubo {len(sonideros)} tramos de sonidero con su voz; se esperaban "
                             f"{esperados}")
        dichos_en_pasos = sum(1 for t in hechas if t["tipo"] != "cancion")
        if dichos_en_pasos and not dichas:
            problemas.append("se hicieron tareas habladas y la voz no dijo nada")
        precalentadas = self._revisar_precalentado(problemas, dichas)
        estado = self.voz.fuente.estado()
        return {"proveedor": estado["proveedor"], "precalentadas": precalentadas, "de_pruebas": estado["de_pruebas"], "lineas": len(dichas),
                "con_filtro": sum(1 for d in dichas if d.filtro), "tramos_de_sonidero": len(sonideros), "sintetizadas": estado["llamadas_al_proveedor"],
                "aciertos_de_cache": estado["aciertos_de_cache"], "cortadas": len(cortadas)}

    def _revisar_precalentado(self, problemas: list[str], dichas: list) -> int | None:
        """Con el Cerebro real y la voz de verdad: lo que el Cerebro entregó se precalentó sin fallas, y una línea
        precalentada llegó a la voz con su audio ya en la caché (no se sintetizó otra vez al decirla)."""
        if self.cerebro_real is None or self.precalentadas is None:
            return None
        m = self.cerebro_real.metricas
        if m["voz_fallo"] or m["voz_error_interno"]:
            problemas.append(f"el Cerebro no pudo precalentar la voz {m['voz_fallo'] + m['voz_error_interno']} veces")
        if m["hablo"] + m["redacciones_escritas"] and not self.precalentadas.textos:
            problemas.append("el Cerebro entregó líneas y ninguna se precalentó")
        pedidas = self.precalentadas.textos
        otra_vez = [d for d in dichas if _norm(d.texto) in pedidas and d.dicho is not None and not d.dicho.desde_cache]
        if otra_vez:
            problemas.append(f"{len(otra_vez)} líneas precalentadas se sintetizaron otra vez al decirlas")
        return len(pedidas)

    def correr(self) -> Reporte:
        self.correr_hasta(None)
        return self.reporte()

    def correr_hasta(self, momento: int | None) -> None:
        """Corre el show (el Conductor sondea la fila) hasta `momento`, o hasta 20 min después del fin."""
        if not self.inicio:
            self.preparar()
        limite = self.fin + 20 * MINUTO if momento is None else momento
        while self.reloj.ahora() < limite:
            if self.conductor.ejecutar_una() is None:
                self.reloj.dormir(500)

    def _revisar_llm(self, problemas: list[str]) -> dict:
        """El gasto y el ritmo del Cerebro real: cada regla de presupuesto, comprobada contra el libro."""
        from .nucleo import consumo
        db, cfg = self.p.db, self.p.paquete.cerebro
        filas = [dict(f) for f in db.todos("SELECT * FROM consumo_llm ORDER BY creado_en")]
        gastado = sum(f["costo_microusd"] for f in filas)
        if gastado > consumo.usd_a_micro(cfg.presupuesto.diario_usd):
            problemas.append(f"el Cerebro gastó ${consumo.micro_a_usd(gastado):.2f}, más que su tope diario")
        for i, f in enumerate(filas):                       # ritmo: nunca más de N intentos en un minuto
            ventana = [x for x in filas[: i + 1] if x["creado_en"] > f["creado_en"] - MINUTO]
            if len(ventana) > cfg.presupuesto.llamadas_por_minuto:
                problemas.append(f"{len(ventana)} llamadas al LLM en un minuto (tope {cfg.presupuesto.llamadas_por_minuto})")
                break
        servidor = self.proveedor_falso
        if len(servidor.peticiones) != len(filas):
            problemas.append(f"{len(servidor.peticiones)} peticiones al LLM pero {len(filas)} filas en el libro del gasto")
        vacias = [c for c in servidor.peticiones if _sin_trabajo(servidor.partes(c)[1])]
        if vacias:
            problemas.append(f"{len(vacias)} llamadas al LLM sin nada que decidir")
        fijos = {servidor.partes(c)[0] for c in servidor.peticiones}
        if len(fijos) > 1:
            problemas.append(f"la parte fija del prompt cambió {len(fijos)} veces: la caché no sirve")
        entrada = sum(f["entrada_tokens"] for f in filas)
        return {"llamadas": len(filas), "por_resultado": dict(Counter(f["resultado"] for f in filas)),
                "por_proposito": dict(Counter(f["proposito"] for f in filas)),
                "costo_usd": round(consumo.micro_a_usd(gastado), 4),
                "caché": round(sum(f["cacheados_tokens"] for f in filas) / entrada, 3) if entrada else 0,
                "bloqueadas": dict(self.cerebro_real.llamador.bloqueadas), "turnos": dict(self.cerebro_real.metricas)}

    def _revisar_corte(self, problemas: list[str], tareas: list[dict], sesion: dict) -> dict:
        """El corte del manager, medido de punta a punta (issue #47): de la confirmación del
        comando a que la voz se calla — eso es la salida deteniéndose, y tiene que tardar
        segundos — y de ahí a la sesión terminada, que incluye la pausa de despedida que la
        propia receta de cierre pida. Sin nada
        a medias: ni tareas colgadas ni líneas que empiecen tras el fin de la sesión."""
        confirmado = self._corte_confirmado_en
        fin = sesion["fin_real"]
        datos: dict = {"confirmado_en_ms": confirmado, "sesion_terminada_en_ms": fin,
                       "desde_el_corte_ms": (fin - confirmado) if fin is not None else None,
                       "ultima_voz_fin_ms": None, "voz_desde_corte_ms": None}
        if fin is None:
            problemas.append("tras el corte la sesión no llegó a terminada")
            return datos
        a_medias = [t["id"] for t in tareas if t["estado"] in ("pendiente", "tomada", "sonando")]
        if a_medias:
            problemas.append(f"tras el corte quedaron {len(a_medias)} tareas a medias: {a_medias}")
        if isinstance(self.voz, VozFalsa):
            dichas = self.voz.registro
            ultima = max((a.fin for a in dichas), default=None)
            datos["ultima_voz_fin_ms"] = ultima
            if ultima is not None:
                datos["voz_desde_corte_ms"] = ultima - confirmado
                if datos["voz_desde_corte_ms"] > MINUTO:
                    problemas.append(f"la voz siguió sonando {datos['voz_desde_corte_ms']} ms tras "
                                     f"confirmar el corte (objetivo: menos de {MINUTO // SEGUNDO} s)")
            despues = [a for a in dichas if a.inicio > fin]
            if despues:
                problemas.append(f"{len(despues)} líneas empezaron a sonar después de terminada la sesión")
        return datos

    def sesion_id(self) -> int:
        return self.p.db.valor("SELECT id FROM sesiones ORDER BY id DESC LIMIT 1")

    def reporte(self) -> Reporte:
        db, sid = self.p.db, self.sesion_id()
        problemas: list[str] = []
        tareas = [dict(t) for t in db.todos("SELECT * FROM tareas WHERE sesion_id = ? ORDER BY id", (sid,))]
        hechas = sorted((t for t in tareas if t["estado"] == "hecha"), key=lambda t: t["tomada_en"])

        # Saludos: nadie sin saludo, nadie dos veces.
        llegadas = [dict(l) for l in db.todos("SELECT * FROM llegadas WHERE sesion_id = ?", (sid,))]
        sin_saludo = [l["persona_id"] for l in llegadas if l["saludada_en"] is None]
        veces = Counter()
        for t in hechas:
            if t["tipo"] == "saludo":
                for pid in de_json(t["payload"], {}).get("personas", []):
                    veces[pid] += 1
        for l in llegadas:
            if l["saludada_en"] and l["saludo_tarea_id"] and \
                    db.valor("SELECT tipo FROM tareas WHERE id = ?", (l["saludo_tarea_id"],)) != "saludo":
                veces[l["persona_id"]] += 1  # saludada dentro de una receta (saludar_llegados)
        duplicados = [pid for pid, n in veces.items() if n > 1]
        personas_esperadas = self.e.personas
        if sin_saludo:
            problemas.append(f"{len(sin_saludo)} personas sin saludo")
        if duplicados:
            problemas.append(f"{len(duplicados)} personas saludadas más de una vez")
        if len(llegadas) != personas_esperadas:
            problemas.append(f"llegadas {len(llegadas)} ≠ personas {personas_esperadas}")

        # Subs: tomadas en < 2 s después de que se libera la voz.
        esperas_sub = []
        for t in (t for t in tareas if t["tipo"] == "alerta"):
            if t["tomada_en"] is None:
                problemas.append(f"la alerta {t['id']} nunca se tomó")
                continue
            previas = [h["terminada_en"] for h in tareas if h["terminada_en"] and h["id"] != t["id"]
                       and h["terminada_en"] <= t["tomada_en"]]
            liberada = max([t["encolada_en"], *previas])
            esperas_sub.append(t["tomada_en"] - liberada)
        # La voz espera unos segundos a que el Cerebro escriba el agradecimiento; nunca más que eso.
        tope_sub = 2 * SEGUNDO + redacciones.gracia_ms(self.p)
        if any(e > tope_sub for e in esperas_sub):
            problemas.append(f"una sub esperó {max(esperas_sub)} ms con la voz libre")

        # Nada caducado se dijo; nada se encimó.
        tarde = [t["id"] for t in hechas if t["caduca_en"] and t["caduca_en"] < t["tomada_en"]]
        if tarde:
            problemas.append(f"se dijeron tareas ya caducadas: {tarde}")
        for a, b in zip(hechas, hechas[1:]):
            if b["tomada_en"] < a["terminada_en"]:
                problemas.append(f"las tareas {a['id']} y {b['id']} se enciman")

        voz = self._revisar_voz(problemas, hechas)

        # Sonidero agendado: un comando agendado por la simulación que el Núcleo rechaza
        # (p. ej. «sin_receta» en un personaje sin la receta) es un problema, no un 0 == 0.
        agendados = [dict(c) for c in db.todos(
            "SELECT * FROM comandos WHERE comando = 'saludo_sonidero' "
            "AND clave_idempotencia LIKE 'sonidero-%' ORDER BY id")]
        no_hechos = [c for c in agendados if c["estado"] != "hecho"]
        if no_hechos:
            detalle = ", ".join(f"{c['clave_idempotencia']}: {c['estado']} "
                                f"{(de_json(c['resultado'], {}) or {}).get('codigo', '')}".strip()
                                for c in no_hechos)
            problemas.append(f"{len(no_hechos)} comandos de sonidero agendados no se hicieron ({detalle})")

        # Canciones completas, con regreso verificado a EN VIVO.
        en_vivo = self.p.paquete.escenas["EN_VIVO"]
        cantadas = [t for t in hechas if t["tipo"] == "cancion"]
        for t in cantadas:
            pasos = [dict(x) for x in db.todos("SELECT * FROM pasos WHERE tarea_id = ? ORDER BY n", (t["id"],))]
            if any(x["estado"] not in ("hecho", "saltado") for x in pasos):
                problemas.append(f"la canción {t['id']} cerró con pasos sin terminar")
            regresos = [x for x in pasos if x["tipo"] == "escena"
                        and de_json(x["parametros"], {}).get("nombre") == en_vivo and x["estado"] == "hecho"]
            if not regresos or de_json(regresos[-1]["verificacion"], {}).get("escena_leida") != en_vivo:
                problemas.append(f"la canción {t['id']} no tiene el regreso a EN VIVO verificado")
            canto = next((de_json(x["verificacion"], {}) for x in pasos if x["tipo"] == "cantar"), None)
            if not canto or canto.get("canto") != "terminado" or canto.get("guia_al_aire") is not False:
                problemas.append(f"la canción {t['id']} no tiene su canto verificado")
            elif canto["lineas_mostradas"] != canto["lineas_de_letra"]:
                problemas.append(f"la canción {t['id']} mostró {canto['lineas_mostradas']} de "
                                 f"{canto['lineas_de_letra']} líneas de letra")
            elif canto.get("expresion_final") != self.p.paquete.canto.expresion_final:
                problemas.append(f"la canción {t['id']} cerró con la cara «{canto.get('expresion_final')}»")
            claves = [f"t{t['id']}p{x['n']}" for x in pasos if x["tipo"] == "cantar"]
            if any(self.escena.veces_reproducido(c) != 1 for c in claves):
                problemas.append(f"la canción {t['id']} se reprodujo más de una vez")
        if not self.escena.canto_limpio():
            problemas.append("al final quedó letra o voz guía en pantalla")
        if len(cantadas) != self.e.canciones and self._corte_confirmado_en is None:
            # Con un corte pedido por el manager, no cantar todo es lo ordenado, no un problema.
            problemas.append(f"se cantaron {len(cantadas)} de {self.e.canciones} canciones")
        if self.cocina_concurrencia_max > 1:
            problemas.append(f"hubo {self.cocina_concurrencia_max} cocinas a la vez")

        # Nada repetido.
        repetidas = db.valor("SELECT COUNT(*) FROM (SELECT huella FROM lineas_dichas WHERE sesion_id = ? "
                             "AND tarea_id IN (SELECT id FROM tareas WHERE origen = 'cerebro') "
                             "GROUP BY huella HAVING COUNT(*) > 1)", (sid,))
        if repetidas:
            problemas.append(f"{repetidas} líneas del Cerebro se dijeron dos veces")

        # Chat: nada fuera del show, con pausa entre mensajes y sin links fuera de chat.yaml.
        enviados = [dict(m) for m in db.todos("SELECT * FROM mensajes_chat WHERE sesion_id = ? AND estado = 'enviado' "
                                              "ORDER BY enviado_en", (sid,))]
        pausa = self.p.paquete.chat.min_entre_mensajes_ms
        for a, b in zip(enviados, enviados[1:]):
            if a["red"] == b["red"] and b["enviado_en"] - a["enviado_en"] < pausa:
                problemas.append(f"los mensajes de chat {a['id']} y {b['id']} salieron muy seguidos")
        permitidos = {e.url for e in self.p.paquete.chat.enlaces.values()}
        for m in enviados:
            if any(u not in permitidos for u in chat.URL.findall(m["texto"])) and m["origen"] != "manager":
                problemas.append(f"el mensaje de chat {m['id']} lleva un link que no es de chat.yaml")

        # Privacidad.
        if self.e.canario:
            textos = [t["texto"] or "" for t in tareas] + [x["texto"] or "" for x in db.todos(
                "SELECT texto FROM pasos WHERE tarea_id IN (SELECT id FROM tareas WHERE sesion_id = ?)", (sid,))]
            if any(self.e.canario in x for x in textos):
                problemas.append("el canario apareció en una tarea")
            if any(self.e.canario in (m["texto"] or "") for m in db.todos("SELECT texto FROM mensajes_chat")):
                problemas.append("el canario apareció en el chat")
            if any(self.e.canario in str(c) for c in self.llm.contextos_vistos):
                problemas.append("el canario apareció en el contexto del Cerebro")
            if self.proveedor_falso and any(self.e.canario in json.dumps(c, ensure_ascii=False)
                                            for c in self.proveedor_falso.peticiones):
                problemas.append("el canario viajó al LLM")

        llm = self._revisar_llm(problemas) if self.cerebro_real else None
        sesion = self.p.sesion(sid)
        corte = self._revisar_corte(problemas, tareas, sesion) if self._corte_confirmado_en is not None else None
        metricas = {
            "sesion_estado": sesion["estado"],
            "tareas": Counter(t["estado"] for t in tareas),
            "por_tipo": Counter(t["tipo"] for t in hechas),
            "llegadas": len(llegadas),
            "saludos_dados": sum(veces.values()),
            "mensajes_al_chat": Counter(m["origen"] for m in enviados),
            "espera_max_sub_ms": max(esperas_sub, default=None),
            "canciones_cantadas": len(cantadas),
            "cocina_concurrencia_max": self.cocina_concurrencia_max,
            "rechazos_cerebro": dict(self.rechazos),
            "comandos_sonidero": Counter(c["estado"] for c in agendados),
            "redacciones": dict(Counter(f["estado"] for f in db.todos(
                "SELECT r.estado FROM redacciones r JOIN tareas t ON t.id = r.tarea_id WHERE t.sesion_id = ?", (sid,)))),
            "continuaciones": self.continuaciones,
            "llm": llm,
            "mensajes_dejados_ir": db.valor("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? "
                                            "AND estado_atencion = 'ignorado'", (sid,)),
            "mensajes_atendidos": db.valor("SELECT COUNT(*) FROM interacciones WHERE sesion_id = ? "
                                           "AND estado_atencion = 'atendido'", (sid,)),
            "voz": voz,
            "resumen": de_json(db.valor("SELECT contenido FROM resumenes_sesion WHERE sesion_id = ?", (sid,))),
            "corte": corte,
        }
        if sesion["estado"] != "terminada":
            problemas.append(f"la sesión terminó en «{sesion['estado']}»")
        return Reporte(sid, metricas, problemas)


def correr_varias(simulaciones: list[Simulacion]) -> list[Reporte]:
    """Varios personajes conviviendo en el mismo Núcleo: un show tras otro, cada uno con su Reporte.

    Los personajes comparten Núcleo, anfitrión y cocina, pero NO pueden tener turnos traslapados:
    el anfitrión admite un solo turno activo en la máquina (invariante `tr_turnos_sin_traslape_*`),
    así que «en paralelo» es coexistencia en el mismo Núcleo — bases, tokens, memoria y gasto
    separados —, no dos streams a la vez. Cada show corre con `correr()` en orden; el reloj falso
    ya avanzó, así que el siguiente turno no choca con el anterior.
    """
    if not simulaciones:
        return []
    if any(s.n is not simulaciones[0].n for s in simulaciones):
        raise ValueError("las simulaciones comparten el mismo Núcleo")
    return [s.correr() for s in simulaciones]
