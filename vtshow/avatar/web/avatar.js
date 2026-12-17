// La página del avatar: dibuja el modelo en un canvas, toca la canción, mueve la boca con la voz guía,
// muestra la letra karaoke y reporta lo que de verdad está pasando. Lo que decide qué se ve y cuándo
// vive en motor.js (puro y probado); aquí solo está lo que toca el navegador.
//
// Habla con el servidor del avatar (vtshow/avatar/servidor.py) por HTTP:
//   GET  /v1/ordenes?desde=N   long-poll de órdenes (expresion, cantar, detener, cerrar_canto, hablar, callar…)
//   POST /v1/estado            lo que se ve y suena de verdad, cada ~250 ms (el Conductor lo lee)
//
// La voz guía NUNCA se toca: se baja, se verifica, se decodifica solo para medir su volumen y se tira.
// Lo único que suena es la mezcla (y la voz de hablar), por el nodo de salida.

import * as M from "./motor.js";

const VERSION = 1;
const q = new URLSearchParams(location.search);
const PRUEBAS = q.has("pruebas");
// Incrustado en la página de escenas: ella dice el encuadre de cada escena y pinta la letra.
const INCRUSTADO = q.has("incrustado") && window.parent !== window;
const ESCALA_MAXIMA = Number(q.get("escala_max")) || null; // la mayor que pedirá la escena: las imágenes se bajan una sola vez
const VENTANA_MS = 10; // resolución de la envolvente de la voz
const ADELANTO_ARRANQUE_S = 0.25; // la mezcla se agenda un poco adelante para que su reloj sea exacto

const $ = (id) => document.getElementById(id);
const dormir = (ms) => new Promise((r) => setTimeout(r, ms));
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");

async function json(url, opciones) {
  const r = await fetch(url, opciones);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.json();
}

class Pagina {
  constructor() {
    this.lienzo = $("lienzo");
    this.g = this.lienzo.getContext("2d");
    this.dom = { actual: document.querySelector("#letra .actual"), base: document.querySelector("#letra .base"),
      lleno: document.querySelector("#letra .lleno"), siguiente: document.querySelector("#letra .siguiente"), depurar: $("depurar") };
    this.errores = [];
    this.avisos = [];
    this.listo = false;
    this.estado = null; // el estado que se está dibujando
    this.entroEn = 0;
    this.solicitado = null; // el último estado pedido (una carga lenta no pisa a una orden más nueva)
    this.boca = null;
    this.canto = null;
    this.cantadas = new Set(); // claves que YA empezaron a sonar: una canción nunca vuelve a empezar
    this.cargas = new Map(); // clave → promesa de {mezcla, env}
    this.voz = null;
    this.audioRoles = new Set(); // quién está conectado a la salida (la guía jamás)
    this.intervalos = [];
    this.ultimoFrame = null;
    this.ultimaPose = null;
    this.bucle = true;
    this.ultimoReporte = 0;
    this.bocaForzada = null;
    this.cursorMuestras = null;
    this.encuadreEscena = null; // el que pide la página de escenas (manda sobre el de avatar.yaml)
    this.letraEnviada = "";
  }

  ahora() {
    return performance.now();
  }

  // ── arranque ────────────────────────────────────────────────────

  async arrancar() {
    window.addEventListener("error", (e) => this.error(`error: ${e.message}`));
    window.addEventListener("unhandledrejection", (e) => this.error(`promesa rechazada: ${e.reason?.message ?? e.reason}`));
    const [config, capas] = await Promise.all([json("/config.json"), json("/arte/avatar_capas.json")]);
    this.config = config;
    this.modelo = M.crearModelo(capas, { estados: config.estados, base: config.base });
    this.avisos.push(...this.modelo.avisos);
    // Dos bocas: la de la voz (RMS absoluto, `umbral`) y la de la envolvente de la cocina (0–1 relativo a la voz más fuerte).
    const { umbral_envolvente, histeresis_envolvente, ...absoluta } = config.boca;
    this.bocaVoz = new M.Boca(absoluta);
    this.bocaEnvolvente = new M.Boca({ umbral: umbral_envolvente, histeresis: histeresis_envolvente, suavizado_ms: absoluta.suavizado_ms });
    this.boca = this.bocaVoz;
    this.infoImagen = new Map();
    for (const e of this.modelo.estados.values()) {
      for (const c of e.capas) this.infoImagen.set(c.imagen, { w: c.tamano[0] * c.cuadros, h: c.tamano[1], cuadros: c.cuadros });
    }
    this.cache = new M.CacheImagenes({
      presupuesto: config.memoria.presupuesto_mb * 1024 * 1024,
      cargar: (ruta) => this.cargarImagen(ruta),
      liberar: (bmp) => bmp.close?.(),
    });
    this.ajustar();
    window.addEventListener("resize", () => this.ajustar(true));
    if (INCRUSTADO) this.escucharEscena();
    this.audio = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: "interactive" });
    this.salida = this.audio.createGain();
    this.salida.connect(this.audio.destination);
    this.audio.resume().catch(() => {});
    await this.cambiarEstado(this.modelo.base);
    this.listo = true;
    if (PRUEBAS) this.exponerPruebas();
    requestAnimationFrame((t) => this.cuadro(t));
    setInterval(() => this.reportar(), config.reportar_ms);
    this.calentar();
    this.bucleOrdenes();
    if (INCRUSTADO) window.parent.postMessage({ vtshow: "avatar", tipo: "listo" }, "*");
  }

  /** Solo la página que la incrusta puede moverle el encuadre. La letra la pinta ella: aquí se oculta. */
  escucharEscena() {
    document.querySelector("#letra").style.visibility = "hidden";
    window.addEventListener("message", (ev) => {
      const m = ev.data;
      if (ev.source !== window.parent || m?.vtshow !== "escenario" || m.tipo !== "encuadre") return;
      const e = m.encuadre;
      if (!e || ![e.escala, e.x, e.y].every(Number.isFinite) || e.escala <= 0) return;
      this.encuadreEscena = { escala: e.escala, x: e.x, y: e.y };
      this.encuadre = M.calcularEncuadre(this.limites, this.dim.ancho, this.dim.alto, { fijo: this.encuadreEscena });
    });
  }

  error(texto) {
    this.errores.push(String(texto).slice(0, 300));
    this.errores = this.errores.slice(-20);
    console.error(texto);
  }

  /** Mide el lienzo y calcula el encuadre. Si cambió el tamaño, las imágenes se vuelven a bajar a la nueva escala. */
  ajustar(cambio = false) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const ancho = Math.max(1, window.innerWidth);
    const alto = Math.max(1, window.innerHeight);
    this.lienzo.width = Math.round(ancho * dpr);
    this.lienzo.height = Math.round(alto * dpr);
    this.g.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.g.imageSmoothingQuality = "high";
    const holgura = M.holguraDelMovimiento(this.modelo, this.config, [this.config.balanceo_maximo]); // fija: el avatar no cambia de tamaño entre canciones
    this.limites = M.limitesDelModelo(this.modelo, this.config.encuadre ? undefined : holgura);
    this.encuadre = M.calcularEncuadre(this.limites, ancho, alto, { fijo: this.encuadreEscena ?? this.config.encuadre });
    this.dim = { ancho, alto, dpr };
    this.escalaFisica = ((INCRUSTADO && ESCALA_MAXIMA) || this.encuadre.escala) * dpr;
    if (cambio) {
      this.cache.vaciar();
      if (this.estado) this.cambiarEstado(this.estado.nombre).catch((e) => this.error(e.message));
    }
  }

  // ── imágenes ────────────────────────────────────────────────────

  async cargarImagen(ruta) {
    const info = this.infoImagen.get(ruta);
    const r = await fetch(`/arte/${ruta}`);
    if (!r.ok) throw new Error(`capa ${ruta}: HTTP ${r.status}`);
    const blob = await r.blob();
    const ihdr = new DataView(await blob.slice(0, 32).arrayBuffer());
    if (ihdr.getUint32(0) !== 0x89504e47) throw new Error(`capa ${ruta}: no es un PNG`);
    const natural = [ihdr.getUint32(16), ihdr.getUint32(20)];
    if (natural[0] !== info.w || natural[1] !== info.h) {
      throw new Error(`capa ${ruta}: mide ${natural.join("×")} y el modelo dice ${info.w}×${info.h}`);
    }
    const k = Math.min(1, this.escalaFisica);
    let opciones = {};
    if (k < 1) {
      const fw = Math.max(1, Math.round((info.w / info.cuadros) * k));
      opciones = { resizeWidth: fw * info.cuadros, resizeHeight: Math.max(1, Math.round(info.h * k)), resizeQuality: "high" };
    }
    const imagen = await createImageBitmap(blob, opciones);
    return { imagen, costo: imagen.width * imagen.height * 4 };
  }

  rutasDeEstados(nombres) {
    return [...new Set(nombres.flatMap((n) => M.rutasDe(this.modelo.estados.get(n))))];
  }

  fijarCache() {
    const nombres = new Set([this.modelo.base, this.estado?.nombre, this.solicitado]);
    const plan = this.canto?.plan;
    if (plan && this.canto.fase !== "cortado") {
      const desde = this.cursorMs() ?? 0;
      const vigente = plan.expresiones.filter((e) => e.desde_ms <= desde).length;
      plan.expresiones.slice(Math.max(0, vigente - 1), vigente + 2).forEach((e) => nombres.add(e.expresion));
    }
    nombres.delete(undefined);
    nombres.delete(null);
    this.cache.fijar(this.rutasDeEstados([...nombres]));
  }

  /** Pone un estado a la vista cuando sus imágenes están listas (la cara anterior se queda mientras tanto). */
  async cambiarEstado(nombre) {
    const e = this.modelo.estados.get(nombre);
    if (!e) throw new Error(`«${nombre}» no es un estado del avatar`);
    this.solicitado = nombre;
    this.fijarCache();
    await this.cache.asegurar(M.rutasDe(e));
    if (this.solicitado !== nombre) return false; // llegó una orden más nueva
    if (this.estado?.nombre !== nombre) {
      this.estado = e;
      this.entroEn = this.ahora();
    }
    this.fijarCache();
    return true;
  }

  /** En segundo plano, deja listos los demás estados mientras quepan: la primera vez que se pide uno no se espera. */
  async calentar() {
    for (const n of this.modelo.nombres) {
      if (this.cache.usado > this.cache.presupuesto * 0.6) break;
      try { await this.cache.asegurar(M.rutasDe(this.modelo.estados.get(n))); } catch (e) { this.error(e.message); }
    }
  }

  // ── órdenes ─────────────────────────────────────────────────────

  async bucleOrdenes() {
    let seq = null;
    for (;;) {
      try {
        if (seq === null) seq = (await json("/v1/ordenes")).seq; // al abrir (o recargar) no se repite lo viejo
        const r = await json(`/v1/ordenes?desde=${seq}&espera=20`);
        for (const o of r.ordenes) {
          seq = Math.max(seq, o.seq);
          this.manejar(o).catch((e) => this.error(`orden ${o.tipo}: ${e.message}`));
        }
        seq = Math.max(seq, r.seq);
      } catch (e) {
        await dormir(1000);
      }
    }
  }

  async manejar(o) {
    switch (o.tipo) {
      case "expresion": await this.cambiarEstado(o.nombre); break;
      case "precargar": await this.precargar(o.clave, o.plan); break;
      case "cantar": await this.cantar(o.clave, o.plan); break;
      case "detener": this.detener(); break;
      case "cerrar_canto": await this.cerrarCanto(o.expresion_final ?? null); break;
      case "hablar": await this.hablar(o.clave, o.ref, o.sha256); break;
      case "callar": this.callar(); break;
      default: throw new Error(`orden desconocida «${o.tipo}»`);
    }
    this.reportar(true);
  }

  // ── audio ───────────────────────────────────────────────────────

  async bajarAudio(ref, sha256) {
    if (!crypto?.subtle) throw new Error("sin crypto.subtle (la página no está en localhost ni en https): no se puede verificar el SHA-256");
    const r = await fetch(`/audio/${ref}`);
    if (!r.ok) throw new Error(`audio ${ref}: HTTP ${r.status}`);
    const bytes = await r.arrayBuffer();
    const real = hex(await crypto.subtle.digest("SHA-256", bytes));
    if (real !== sha256) throw new Error(`audio ${ref}: el SHA-256 no coincide con el entregado (${real.slice(0, 12)}…)`);
    return this.audio.decodeAudioData(bytes);
  }

  /**
   * Baja y verifica la mezcla. La boca sale de la envolvente que mide la cocina y viene en el plan (la guía ni se baja);
   * solo si el plan no la trae se baja la guía (o se usa la mezcla) y de ella solo se queda la envolvente de su volumen.
   */
  cargarCancion(clave, plan) {
    if (!this.cargas.has(clave)) {
      const p = (async () => {
        const [mezcla, guia] = await Promise.all([
          this.bajarAudio(plan.mezcla, plan.mezcla_sha256),
          plan.boca_por === "guia" ? this.bajarAudio(plan.guia, plan.guia_sha256) : null,
        ]);
        if (Math.abs(mezcla.duration * 1000 - plan.duracion_ms) > 1000) {
          throw new Error(`la mezcla dura ${Math.round(mezcla.duration * 1000)} ms y el plan dice ${plan.duracion_ms}`);
        }
        if (plan.boca_por === "envolvente") return { mezcla, env: null, boca: M.decodificarBoca(plan.boca) };
        const fuente = guia ?? mezcla;
        const env = M.envolvente(Array.from({ length: fuente.numberOfChannels }, (_, i) => fuente.getChannelData(i)), fuente.sampleRate, VENTANA_MS);
        return { mezcla, env, boca: null };
      })();
      p.catch(() => this.cargas.delete(clave)); // una carga fallida se puede reintentar
      this.cargas.set(clave, p);
    }
    return this.cargas.get(clave);
  }

  async precargar(clave, plan) {
    const problemas = M.validarPlan(plan, this.modelo);
    if (problemas.length) throw new Error(`plan inválido: ${problemas.join("; ")}`);
    await this.cargarCancion(clave, plan);
    await this.cache.asegurar(this.rutasDeEstados(plan.expresiones.slice(0, 2).map((e) => e.expresion)));
  }

  /** Sin permiso de Chromium, resume() se queda esperando para siempre: se espera poco y se dice que no hay audio. */
  async audioListo() {
    if (this.audio.state !== "running") await Promise.race([this.audio.resume().catch(() => {}), dormir(1500)]);
    return this.audio.state === "running";
  }

  conectarAlAire(nodo, rol) {
    nodo.connect(this.salida);
    this.audioRoles.add(rol);
    nodo.addEventListener("ended", () => this.audioRoles.delete(rol), { once: true });
  }

  // ── canto ───────────────────────────────────────────────────────

  async cantar(clave, plan) {
    if (this.cantadas.has(clave) || this.canto?.clave === clave) return; // una canción nunca vuelve a empezar
    if (this.canto && this.canto.fase !== "cortado" && this.canto.fase !== "terminado") {
      throw new Error(`ya suena «${this.canto.plan.titulo}»: no se canta otra encima`);
    }
    const problemas = M.validarPlan(plan, this.modelo);
    const canto = { clave, plan, fase: "cargando", t0: null, env: null, boca: null, nivelBoca: null, fuente: null, error: null,
      evidencia: { lineas: [], caras: [], boca: [], retraso_cara_max_ms: 0 }, lineaMostrada: null, deseada: null };
    this.canto = canto;
    this.cursorAnterior = null;
    this.boca.reiniciar();
    try {
      if (problemas.length) throw new Error(`plan inválido: ${problemas.join("; ")}`);
      const { mezcla, env, boca } = await this.cargarCancion(clave, plan);
      const primera = plan.expresiones[0]?.expresion ?? null;
      if (primera) await this.cambiarEstado(primera); // la primera cara ya está puesta cuando empieza a sonar
      if (this.canto !== canto || canto.fase === "cortado") return; // la cortaron mientras cargaba
      if (primera) {
        canto.deseada = primera;
        canto.evidencia.caras.push({ cara: primera, planeada_ms: 0, retraso_ms: 0 });
      }
      if (!(await this.audioListo())) throw new Error(`el audio está «${this.audio.state}»: Chromium necesita --autoplay-policy=no-user-gesture-required`);
      if (this.canto !== canto || canto.fase === "cortado") return;
      canto.env = env;
      canto.boca = boca;
      const fuente = this.audio.createBufferSource();
      fuente.buffer = mezcla;
      this.conectarAlAire(fuente, "mezcla");
      canto.t0 = this.audio.currentTime + ADELANTO_ARRANQUE_S;
      fuente.addEventListener("ended", () => { if (this.canto === canto && canto.fase === "reproduciendo") canto.fase = "terminado"; });
      fuente.start(canto.t0);
      canto.fuente = fuente;
      this.cantadas.add(clave); // desde aquí ya sonó: no vuelve a empezar
    } catch (e) {
      if (this.canto === canto) { canto.fase = "cortado"; canto.error = e.message; }
      throw e;
    }
  }

  /** El reloj de la canción: lo que lleva sonando la mezcla, restando lo que tarda en salir el audio. */
  cursorMs() {
    const c = this.canto;
    if (!c || c.t0 === null) return null;
    const latencia = this.audio.outputLatency || 0;
    return (this.audio.currentTime - latencia - c.t0) * 1000 + (this.config.sincronia.ajuste_ms || 0);
  }

  detener() {
    const c = this.canto;
    if (c?.fuente) { try { c.fuente.stop(); } catch { /* ya había terminado */ } }
    if (c && c.fase !== "terminado") c.fase = "cortado";
    this.callar();
  }

  async cerrarCanto(expresionFinal) {
    const c = this.canto;
    if (c?.fuente && c.fase === "reproduciendo") { try { c.fuente.stop(); } catch { /* ya había terminado */ } }
    if (c) this.ultimoCanto = { clave: c.clave, estado: c.fase === "cortado" ? "desconocido" : c.fase, error: c.error, evidencia: c.evidencia }; // para ver qué pasó en la última
    this.canto = null;
    this.cursorAnterior = null;
    this.mostrarLetra(null, 0, null);
    this.callar();
    this.boca.reiniciar();
    await this.cambiarEstado(expresionFinal ?? this.estado.nombre);
  }

  // ── voz (hablar) ────────────────────────────────────────────────

  async hablar(clave, ref, sha256) {
    this.callar();
    const voz = { clave, estado: "cargando", fuente: null, env: null, t0: null, error: null };
    this.voz = voz;
    try {
      const buffer = await this.bajarAudio(ref, sha256);
      if (this.voz !== voz) return;
      if (!(await this.audioListo())) throw new Error(`el audio está «${this.audio.state}»: Chromium necesita --autoplay-policy=no-user-gesture-required`);
      voz.env = M.envolvente(Array.from({ length: buffer.numberOfChannels }, (_, i) => buffer.getChannelData(i)), buffer.sampleRate, VENTANA_MS);
      const fuente = this.audio.createBufferSource();
      fuente.buffer = buffer;
      this.conectarAlAire(fuente, "voz");
      fuente.addEventListener("ended", () => { if (this.voz === voz && voz.estado === "sonando") voz.estado = "terminado"; });
      voz.t0 = this.audio.currentTime + 0.05;
      fuente.start(voz.t0);
      voz.fuente = fuente;
      voz.estado = "sonando";
    } catch (e) {
      if (this.voz === voz) { voz.estado = "desconocido"; voz.error = e.message; }
      throw e;
    }
  }

  callar() {
    const v = this.voz;
    if (v?.fuente && v.estado === "sonando") { try { v.fuente.stop(); } catch { /* ya había terminado */ } }
    if (v && v.estado === "sonando") v.estado = "desconocido";
  }

  // ── cada cuadro ─────────────────────────────────────────────────

  cuadro(t) {
    if (!this.bucle) return;
    const ahora = this.ahora();
    if (this.ultimoFrame !== null) this.intervalos.push({ t: ahora, d: ahora - this.ultimoFrame });
    this.ultimoFrame = ahora;
    while (this.intervalos.length && this.intervalos[0].t < ahora - 2000) this.intervalos.shift();
    try { this.dibujar(ahora); } catch (e) { this.error(`dibujar: ${e.message}`); }
    requestAnimationFrame((x) => this.cuadro(x));
  }

  /** Dibuja el instante `ahora` (y `cursor`, si hay canción). Las pruebas lo llaman con tiempos fijos. */
  dibujar(ahora, cursorForzado = null) {
    const c = this.canto;
    let cursor = null;
    let cantando = false;
    if (c && c.t0 !== null && c.fase !== "cortado") {
      cursor = cursorForzado ?? this.cursorMs();
      if (c.fase === "cargando" && cursor >= 0) c.fase = "reproduciendo";
      if (c.fase === "reproduciendo" && cursor >= c.plan.duracion_ms) c.fase = "terminado";
      if (c.fase === "terminado" && !c.cerradoLetra) { c.cerradoLetra = true; this.mostrarLetra(null, 0, null); }
      cantando = c.fase === "reproduciendo";
    }
    if (cantando) this.seguirCancion(c, cursor);

    // la boca: la envolvente de la cocina leída con el cursor de la mezcla (un solo reloj, sin segunda reproducción), o
    // —si el plan no la trae— la guía tocada aparte adelantada, o la mezcla; o la voz que habla
    const envolvente = cantando && c.boca !== null;
    const boca = envolvente ? this.bocaEnvolvente : this.bocaVoz;
    if (this.boca !== boca) { this.boca = boca; boca.reiniciar(); }
    let nivel = 0;
    if (envolvente) {
      nivel = M.nivelDeEnvolvente(c.boca, cursor + (c.plan.boca_adelanto_ms ?? 0));
      c.nivelBoca = Math.round(nivel * 255);
    } else if (cantando) {
      const adelanto = c.plan.boca_por === "guia" ? (c.plan.guia_adelanto_ms ?? 0) : (c.plan.boca_adelanto_ms ?? 0);
      nivel = M.nivelEn(c.env, VENTANA_MS, cursor + adelanto);
    } else if (this.voz?.estado === "sonando") nivel = M.nivelEn(this.voz.env, VENTANA_MS, (this.audio.currentTime - this.voz.t0) * 1000);
    const antes = this.boca.abierta;
    this.boca.actualizar(nivel, ahora);
    if (cantando && this.boca.abierta !== antes) { if (c.evidencia.boca.length < 500) c.evidencia.boca.push({ cursor_ms: Math.round(cursor), abierta: this.boca.abierta }); }
    if (this.bocaForzada !== null) this.boca.abierta = this.bocaForzada; // solo las pruebas (?pruebas=1) la usan

    const e = this.estado;
    if (!e) return;
    const bal = c?.plan.balanceo;
    const pose = M.pose({
      estado: e, msEnEstado: ahora - this.entroEn, bocaAbierta: this.boca.abierta, ahoraMs: ahora, respiracion: this.config.respiracion,
      canto: cantando && bal ? { cursorMs: cursor, bal, perfil: M.perfilDe(bal, e.nombre, this.config.balanceo), duracionMs: c.plan.duracion_ms } : null,
    });
    this.ultimaPose = pose;
    this.pintar(pose);
  }

  pintar(pose) {
    const { ancho, alto } = this.dim;
    const { escala, ox, oy } = this.encuadre;
    this.g.clearRect(0, 0, ancho, alto);
    this.faltantes = 0;
    for (const l of pose.capas) {
      const bmp = this.cache.obtener(l.ruta);
      if (!bmp) { this.faltantes++; continue; }
      const fw = bmp.width / l.cuadros;
      this.g.drawImage(bmp, l.cuadro * fw, 0, fw, bmp.height,
        ox + (l.cx - l.w / 2) * escala, oy + (l.cy - l.h / 2) * escala, l.w * escala, l.h * escala);
    }
  }

  /** Lo que depende del reloj de la canción: la cara que toca y la letra. */
  seguirCancion(c, cursor) {
    const cara = M.caraEn(c.plan.expresiones, cursor);
    if (cara && cara !== c.deseada) {
      c.deseada = cara;
      const planeada = [...c.plan.expresiones].reverse().find((e) => e.desde_ms <= cursor);
      this.cambiarEstado(cara).then((puesto) => {
        if (!puesto || this.canto !== c) return;
        const retraso = Math.max(0, (this.cursorMs() ?? cursor) - (planeada?.desde_ms ?? cursor));
        c.evidencia.caras.push({ cara, planeada_ms: planeada?.desde_ms ?? 0, retraso_ms: Math.round(retraso) });
        c.evidencia.retraso_cara_max_ms = Math.max(c.evidencia.retraso_cara_max_ms, Math.round(retraso));
      }).catch((e) => this.error(e.message));
    }
    const sig = M.proximoCambio(c.plan.expresiones, cursor);
    if (sig && sig.desde_ms - cursor < 4000 && !c.precargando?.has(sig.desde_ms)) {
      (c.precargando ??= new Set()).add(sig.desde_ms);
      this.fijarCache();
      this.cache.asegurar(this.rutasDeEstados([sig.expresion])).catch((e) => this.error(e.message));
    }
    const { actual, progreso, siguiente } = M.letraEn(c.plan.letra, cursor);
    this.mostrarLetra(actual, progreso, siguiente);
    if (actual && c.evidencia.lineas.at(-1) !== actual.n) c.evidencia.lineas.push(actual.n);
  }

  mostrarLetra(actual, progreso, siguiente) {
    const d = this.dom;
    const n = actual?.n ?? null;
    if (this.lineaTexto !== (actual?.texto ?? "")) {
      d.base.textContent = actual?.texto ?? "";
      d.lleno.textContent = actual?.texto ?? "";
      this.lineaTexto = actual?.texto ?? "";
    }
    const sig = siguiente?.texto ?? "";
    if (d.siguiente.textContent !== sig) d.siguiente.textContent = sig;
    if (n !== null) d.actual.style.setProperty("--p", String(Math.min(1, Math.max(0, progreso))));
    if (this.canto) this.canto.lineaMostrada = n;
    if (INCRUSTADO) this.enviarLetra(actual?.texto ?? "", n === null ? 0 : progreso, sig);
  }

  enviarLetra(texto, progreso, siguiente) {
    const p = Math.round(Math.min(1, Math.max(0, progreso)) * 200) / 200;
    const clave = `${texto}\u0000${siguiente}\u0000${p}`;
    if (clave === this.letraEnviada) return;
    this.letraEnviada = clave;
    window.parent.postMessage({ vtshow: "avatar", tipo: "letra", actual: texto, progreso: p, siguiente }, "*");
  }

  // ── lo que se reporta ───────────────────────────────────────────

  /** Lo que de verdad se ve y suena ahora. El Conductor lo lee como «estado real». */
  foto() {
    const c = this.canto;
    const cursor = c ? this.cursorMs() : null;
    const dibujando = c && c.t0 !== null && c.fase !== "cortado";
    const lleno = Boolean(this.dom.base.textContent || this.dom.siguiente.textContent);
    const pose = this.ultimaPose;
    const balanceando = Boolean(pose && (Math.abs(pose.componentes.balanceo.x) > 1e-6 || Math.abs(pose.componentes.balanceo.y) > 1e-6));
    let canto = null;
    if (c) {
      const estado = c.fase === "cortado" ? "desconocido" : c.fase;
      const tope = c.plan.duracion_ms;
      canto = {
        clave: c.clave, estado, error: c.error,
        cursor_ms: c.fase === "terminado" ? tope : dibujando ? Math.round(Math.min(Math.max(cursor, 0), tope)) : 0, // «terminado» por el audio puede llegar unos ms antes que el reloj
        linea: c.fase === "reproduciendo" ? c.lineaMostrada : null,
        expresion: this.estado?.nombre ?? null,
        guia_al_aire: this.audioRoles.has("guia"),
        boca_por: c.plan.boca_por,
        boca: c.boca !== null && c.fase === "reproduciendo" ? c.nivelBoca : null,
        deriva_ms: c.fase === "reproduciendo" ? Math.round(Math.max(0, ...this.intervalos.map((i) => i.d))) : 0,
        evidencia: c.evidencia,
      };
    }
    const mem = { usado_mb: +(this.cache.usado / 1048576).toFixed(1), imagenes: this.cache.items.size, excedido: this.cache.excedido };
    return {
      version: VERSION, t_ms: Date.now(), listo: this.listo,
      pagina: { audio: this.audio?.state ?? null, ancho: this.dim?.ancho, alto: this.dim?.alto, dpr: this.dim?.dpr, encuadre: this.encuadre ?? null, memoria: mem, avisos: this.avisos, errores: this.errores },
      avatar: { estado: this.estado?.nombre ?? null, solicitado: this.solicitado, boca_abierta: Boolean(this.boca?.abierta), faltan_imagenes: this.faltantes ?? 0 },
      canto,
      ultimo_canto: this.ultimoCanto ?? null,
      voz: this.voz ? { clave: this.voz.clave, estado: this.voz.estado, error: this.voz.error } : null,
      limpio: !c && !lleno && !balanceando && !(this.voz?.estado === "sonando"),
    };
  }

  async reportar(ya = false) {
    const t = this.ahora();
    if (this.enVuelo || (ya && t - this.ultimoReporte < 40)) return;
    this.enVuelo = true;
    this.ultimoReporte = t;
    try {
      await fetch("/v1/estado", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(this.foto()), keepalive: true });
    } catch { /* sin servidor: el avatar sigue; se reporta cuando vuelva */ } finally { this.enVuelo = false; }
    if (q.has("depurar")) { this.dom.depurar.hidden = false; this.dom.depurar.textContent = JSON.stringify(this.foto(), null, 1); }
  }

  // ── solo con ?pruebas=1 ─────────────────────────────────────────

  exponerPruebas() {
    window.avatarPrueba = {
      pagina: this,
      detenerBucle: () => { this.bucle = false; },
      dibujarEn: (ahora, cursor = null) => { this.dibujar(ahora, cursor); },
      /** El color (RGBA) del pixel del lienzo donde cae el punto del modelo (x, y). */
      pixelDelModelo: (x, y) => {
        const { escala, ox, oy } = this.encuadre;
        const d = this.dim.dpr;
        return [...this.g.getImageData(Math.round((ox + x * escala) * d), Math.round((oy + y * escala) * d), 1, 1).data];
      },
      pose: () => this.ultimaPose,
      foto: () => this.foto(),
    };
  }
}

const pagina = new Pagina();
pagina.arrancar().catch((e) => {
  pagina.error(`no arrancó: ${e.message}`);
  pagina.reportar();
  setInterval(() => pagina.reportar(), 1000);
});
if (PRUEBAS) window.avatarPrueba = { pagina };
