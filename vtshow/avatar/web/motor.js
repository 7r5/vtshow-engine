// Motor del avatar web: lo que decide QUÉ se ve y CUÁNDO, sin DOM, sin audio y
// sin reloj propio. Todo recibe el tiempo como argumento, así que el mismo código
// que corre en la página se prueba en Node con tiempos exactos (pruebas/avatar/).
//
// Genérico: no conoce a ningún personaje. Todo sale de avatar_capas.json (el modelo
// extraído con `vtshow arte extraer`), de la configuración del avatar y del plan
// de la canción que arma el Núcleo (vtshow/nucleo/canto.py).
//
// Unidades: el modelo está en píxeles de modelo (los de PNGTuber Remix, con el
// origen en el centro y el eje Y hacia abajo); `encuadre` los lleva a pantalla.
// Los tiempos van en milisegundos.

export class ErrorModelo extends Error {}
export class ErrorPlan extends Error {}

const SE_VE = new Set(["siempre", "callada", "hablando"]);
const SIN_MOVIMIENTO = new Set(["none", "null", "idle", "ninguno", "static", ""]);
const CON_FORMULA = new Set(["wobble", "float"]);
// «Float» no se dibuja con la frecuencia del modelo: como un seno a esa frecuencia el avatar tiembla (#21).
const FLOTAR = { amplitud_px: 16, periodo_ms: 4000 }; // los mismos defaults que `flotar` en avatar.yaml

// ── el modelo ─────────────────────────────────────────────────────

const finito = (x) => typeof x === "number" && Number.isFinite(x);

function validarCapa(estado, c) {
  const donde = `${estado}: capa «${c?.nombre}»`;
  if (typeof c.imagen !== "string" || !/^capas\/[A-Za-z0-9._-]+\.png$/.test(c.imagen)) {
    throw new ErrorModelo(`${donde}: imagen «${c.imagen}» no es capas/<archivo>.png`);
  }
  if (!Array.isArray(c.centro) || c.centro.length !== 2 || !c.centro.every(finito)) throw new ErrorModelo(`${donde}: centro inválido`);
  if (!Array.isArray(c.tamano) || c.tamano.length !== 2 || !c.tamano.every((n) => Number.isInteger(n) && n > 0)) {
    throw new ErrorModelo(`${donde}: tamaño inválido`);
  }
  if (!Number.isInteger(c.z)) throw new ErrorModelo(`${donde}: z inválido`);
  if (!SE_VE.has(c.se_ve)) throw new ErrorModelo(`${donde}: se_ve «${c.se_ve}» desconocido`);
  if (!Number.isInteger(c.cuadros) || c.cuadros < 1) throw new ErrorModelo(`${donde}: cuadros inválidos`);
  if (!finito(c.fps) || c.fps <= 0) throw new ErrorModelo(`${donde}: fps inválido`);
}

function validarMovimiento(estado, donde, m) {
  if (!m || typeof m.tipo !== "string" || !["x_amp", "x_frec", "y_amp", "y_frec"].every((k) => finito(m[k]))) {
    throw new ErrorModelo(`${estado}: movimiento «${donde}» inválido`);
  }
}

/** Revisa avatar_capas.json contra la configuración y arma el modelo. Un modelo a medias no se dibuja. */
export function crearModelo(capas, { estados, base }) {
  if (!capas || capas.formato !== 1) throw new ErrorModelo(`avatar_capas.json: formato ${capas?.formato} (se esperaba 1)`);
  const delModelo = new Map();
  for (const e of capas.estados ?? []) {
    if (delModelo.has(e.nombre)) throw new ErrorModelo(`el modelo repite el estado «${e.nombre}»`);
    if (!Array.isArray(e.capas) || e.capas.length === 0) throw new ErrorModelo(`${e.nombre}: no tiene capas`);
    e.capas.forEach((c) => validarCapa(e.nombre, c));
    validarMovimiento(e.nombre, "callada", e.movimiento?.callada);
    validarMovimiento(e.nombre, "hablando", e.movimiento?.hablando);
    if (!e.capas.some((c) => c.se_ve !== "hablando")) throw new ErrorModelo(`${e.nombre}: no se ve nada con la boca cerrada`);
    delModelo.set(e.nombre, e);
  }
  const medidas = new Map(); // una misma imagen mide lo mismo en todos los estados que la usan
  for (const e of delModelo.values()) {
    for (const c of e.capas) {
      const m = `${c.tamano[0] * c.cuadros}x${c.tamano[1]}`;
      if (medidas.has(c.imagen) && medidas.get(c.imagen) !== m) throw new ErrorModelo(`${c.imagen}: se usa con medidas distintas (${medidas.get(c.imagen)} y ${m})`);
      medidas.set(c.imagen, m);
    }
  }
  const faltan = estados.filter((n) => !delModelo.has(n));
  if (faltan.length) throw new ErrorModelo(`el modelo no tiene los estados: ${faltan.join(", ")}`);
  if (!estados.includes(base)) throw new ErrorModelo(`la base «${base}» no es un estado del avatar`);
  const usables = new Map(estados.map((n) => [n, delModelo.get(n)]));
  const avisos = [];
  for (const e of usables.values()) {
    for (const cual of ["callada", "hablando"]) {
      const m = e.movimiento[cual];
      const t = m.tipo.toLowerCase();
      const mueve = m.x_amp !== 0 || m.y_amp !== 0;
      if (mueve && !SIN_MOVIMIENTO.has(t) && !CON_FORMULA.has(t)) {
        avisos.push(`${e.nombre}: movimiento «${m.tipo}» (${cual}) sin fórmula propia: se dibuja como Wobble`);
      }
    }
  }
  return { estados: usables, nombres: [...usables.keys()], base, avisos, boca: capas.boca ?? {} };
}

/** Las rutas de imagen que necesita un estado (sin repetir). */
export function rutasDe(estado) {
  return [...new Set(estado.capas.map((c) => c.imagen))];
}

/** Qué capas se ven según la boca. Como en el modelo: «callada» solo con la boca cerrada, «hablando» solo abierta. */
export function capasVisibles(estado, bocaAbierta) {
  return estado.capas.filter((c) => c.se_ve === "siempre" || (bocaAbierta ? c.se_ve === "hablando" : c.se_ve === "callada"));
}

/** El cuadro de una capa animada (hoja de sprites) a `ms` de haber entrado al estado. */
export function cuadroDe(capa, ms) {
  if (capa.cuadros <= 1) return 0;
  return Math.floor(Math.max(ms, 0) / 1000 * capa.fps) % capa.cuadros;
}

// ── movimiento ────────────────────────────────────────────────────

/**
 * El movimiento propio del modelo para el estado, con la boca cerrada o abierta. «Wobble»: un seno por eje,
 * frecuencias en Hz. «Float»: un vaivén lento (`flotar`, del avatar.yaml); del modelo solo se toma qué ejes se
 * mueven, hacia qué lado y, como máximo, cuánto.
 */
export function movimientoDelModelo(estado, bocaAbierta, ms, flotar = FLOTAR) {
  const m = estado.movimiento[bocaAbierta ? "hablando" : "callada"];
  const tipo = m.tipo.toLowerCase();
  if (SIN_MOVIMIENTO.has(tipo)) return { x: 0, y: 0 };
  const s = Math.max(ms, 0) / 1000;
  if (tipo === "float") {
    const onda = Math.sin((2 * Math.PI * s * 1000) / flotar.periodo_ms);
    const eje = (amp, frec) => (frec ? Math.sign(amp) * Math.min(Math.abs(amp), flotar.amplitud_px) * onda : 0);
    return { x: eje(m.x_amp, m.x_frec), y: eje(m.y_amp, m.y_frec) };
  }
  return { x: m.x_amp * Math.sin(2 * Math.PI * m.x_frec * s), y: m.y_amp * Math.sin(2 * Math.PI * m.y_frec * s) };
}

/** Respiración: un vaivén vertical lento que se agrega encima de todo. */
export function respiracion(ms, { amplitud_px, periodo_ms }) {
  if (!amplitud_px) return 0;
  return amplitud_px * Math.sin((2 * Math.PI * ms) / periodo_ms);
}

/**
 * Balanceo al ritmo de la canción. `cursorMs` es el reloj del audio (0 = inicio de la mezcla).
 * El perfil dice cuántos vaivenes (ir y volver de lado a lado) hay por tiempo del compás:
 * 1 = uno por tiempo, 2 = dos, 0.5 = uno cada dos. La fase sale del primer tiempo fuerte
 * (`desfase_ms`): ahí el cuerpo pasa por el centro yendo a la derecha y toca «el piso» (el rebote
 * es el punto más bajo). Entra y sale con rampa de dos tiempos para no pegar un salto.
 */
export function balanceo(cursorMs, bal, perfil, duracionMs) {
  if (!bal || !perfil || !(finito(bal.bpm) && bal.bpm > 0)) return { x: 0, y: 0, fase: 0, rampa: 0 };
  const tiempo = 60000 / bal.bpm;
  const periodo = tiempo / (perfil.golpes_por_tiempo > 0 ? perfil.golpes_por_tiempo : 1);
  const fase = (cursorMs - (bal.desfase_ms ?? 0)) / periodo;
  const entra = cursorMs / (2 * tiempo);
  const sale = duracionMs === undefined ? 1 : (duracionMs - cursorMs) / (2 * tiempo);
  const rampa = Math.min(1, Math.max(0, Math.min(entra, sale)));
  const x = rampa * (perfil.amplitud_px ?? 0) * Math.sin(2 * Math.PI * fase);
  const y = -rampa * (perfil.rebote_px ?? 0) * Math.abs(Math.sin(Math.PI * fase));
  if (!Number.isFinite(x) || !Number.isFinite(y)) return { x: 0, y: 0, fase: 0, rampa: 0 }; // un perfil roto no hace desaparecer al avatar
  return { x, y, fase, rampa };
}

/** El perfil de una cara: el del plan, el «por_defecto» del plan o el de reserva del avatar (que va a un vaivén por tiempo si no dice más). */
export function perfilDe(bal, cara, reserva) {
  return bal?.perfiles?.[cara] ?? bal?.perfiles?.por_defecto ?? (reserva ? { golpes_por_tiempo: 1, ...reserva } : reserva);
}

// ── la canción ────────────────────────────────────────────────────

/** La cara que toca a `ms`: la última cuyo `desde_ms` ya pasó. */
export function caraEn(expresiones, ms) {
  let cara = null;
  for (const e of expresiones) {
    if (e.desde_ms <= ms) cara = e.expresion;
    else break;
  }
  return cara;
}

/** Cuándo cambia la cara después de `ms` (null si ya no cambia). */
export function proximoCambio(expresiones, ms) {
  return expresiones.find((e) => e.desde_ms > ms) ?? null;
}

/** La línea de la letra en pantalla a `ms` y la que sigue. Entre líneas: actual null. */
export function letraEn(letra, ms) {
  let actual = null;
  let siguiente = null;
  for (const l of letra) {
    if (l.inicio_ms <= ms && ms < l.fin_ms) actual = l;
    else if (l.inicio_ms > ms) {
      siguiente = l;
      break;
    }
  }
  if (!actual) return { actual: null, siguiente };
  const sig = letra.find((l) => l.n > actual.n) ?? null;
  return { actual, siguiente: sig };
}

// La boca que mide la cocina (vtshow/nucleo/boca.py): un byte por paso de la canción, 0 = cerrada, 255 = la voz más fuerte.
const BOCA_PASO_MS = [10, 100];
const BOCA_MAX_NIVELES = 75000;
const BOCA_TOLERANCIA_MS = 2000; // cuánto puede diferir lo que dura la envolvente de lo que dura la mezcla
const BASE64 = /^(?:[A-Za-z0-9+/]{4})+$|^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)$/;

/** Los niveles de la envolvente de la boca {paso_ms, niveles: base64}, o ErrorPlan. */
export function decodificarBoca(boca) {
  if (!boca || typeof boca !== "object") throw new ErrorPlan("boca: no es un objeto");
  const paso = boca.paso_ms;
  if (!Number.isInteger(paso) || paso < BOCA_PASO_MS[0] || paso > BOCA_PASO_MS[1]) throw new ErrorPlan(`boca: paso_ms fuera de ${BOCA_PASO_MS[0]}–${BOCA_PASO_MS[1]}`);
  if (typeof boca.niveles !== "string" || !BASE64.test(boca.niveles)) throw new ErrorPlan("boca: los niveles no son base64");
  const crudo = atob(boca.niveles);
  if (crudo.length > BOCA_MAX_NIVELES) throw new ErrorPlan(`boca: ${crudo.length} niveles`);
  return { paso_ms: paso, niveles: Uint8Array.from(crudo, (c) => c.charCodeAt(0)) };
}

/** El nivel (0–1) de la envolvente a `ms` de la mezcla: es el MISMO reloj que el audio, no hay segunda reproducción. 0 fuera de la señal. */
export function nivelDeEnvolvente(boca, ms) {
  const i = Math.floor(ms / boca.paso_ms);
  return i >= 0 && i < boca.niveles.length ? boca.niveles[i] / 255 : 0;
}

/** De dónde sale la boca de una canción: «envolvente» (la que mide la cocina), «guia» (tocada aparte) o «mezcla». */
export const FUENTES_DE_BOCA = ["envolvente", "guia", "mezcla"];

const RUTA_AUDIO = /^(?!.*\.\.)(?![/\\])[A-Za-z0-9._\-/]+\.(mp3|wav|ogg|flac|m4a)$/;
const SHA = /^[0-9a-f]{64}$/;

/** Revisa el plan de una canción contra el modelo. Regresa los problemas; vacío = se puede cantar. */
export function validarPlan(plan, modelo) {
  const p = [];
  if (!plan || typeof plan !== "object") return ["el plan no es un objeto"];
  if (!RUTA_AUDIO.test(plan.mezcla ?? "")) p.push("mezcla: ruta inválida");
  if (!SHA.test(plan.mezcla_sha256 ?? "")) p.push("mezcla_sha256: falta o no es un SHA-256");
  if (!Number.isInteger(plan.duracion_ms) || plan.duracion_ms <= 0) p.push("duracion_ms inválida");
  if (!FUENTES_DE_BOCA.includes(plan.boca_por)) p.push("boca_por debe ser «envolvente», «guia» o «mezcla»");
  if (plan.boca_por === "guia") {
    if (!RUTA_AUDIO.test(plan.guia ?? "")) p.push("guia: ruta inválida");
    if (!SHA.test(plan.guia_sha256 ?? "")) p.push("guia_sha256: falta o no es un SHA-256");
  }
  if (plan.boca_por === "envolvente") { // la guía no se baja ni se toca: solo se lee la envolvente que ya viene en el plan
    try {
      const b = decodificarBoca(plan.boca);
      const dura = b.niveles.length * b.paso_ms;
      if (Number.isInteger(plan.duracion_ms) && Math.abs(dura - plan.duracion_ms) > BOCA_TOLERANCIA_MS) p.push(`boca: la envolvente dura ${dura} ms y la mezcla ${plan.duracion_ms} ms`);
    } catch (e) {
      if (!(e instanceof ErrorPlan)) throw e;
      p.push(e.message);
    }
  }
  if (!finito(plan.guia_adelanto_ms ?? 0)) p.push("guia_adelanto_ms inválido");
  if (!(finito(plan.boca_adelanto_ms ?? 0) && Math.abs(plan.boca_adelanto_ms ?? 0) <= 500)) p.push("boca_adelanto_ms inválido (±500 ms)");
  const letra = plan.letra ?? [];
  letra.forEach((l, i) => {
    if (!(l.inicio_ms >= 0 && l.fin_ms > l.inicio_ms && l.fin_ms <= plan.duracion_ms)) p.push(`letra ${l.n}: tiempos fuera de la canción`);
    if (i > 0 && l.inicio_ms < letra[i - 1].fin_ms) p.push(`letra ${l.n}: empieza antes de que termine la anterior`);
    if (typeof l.texto !== "string" || !l.texto.trim()) p.push(`letra ${l.n}: sin texto`);
  });
  const caras = plan.expresiones ?? [];
  caras.forEach((e, i) => {
    if (!modelo.estados.has(e.expresion)) p.push(`expresión «${e.expresion}» no es un estado del avatar`);
    if (i > 0 && !(e.desde_ms > caras[i - 1].desde_ms)) p.push("las expresiones no van en orden");
  });
  if (caras.length && caras[0].desde_ms !== 0) p.push("la primera expresión tiene que empezar en 0");
  if (!modelo.estados.has(plan.expresion_final ?? modelo.base)) p.push(`expresion_final «${plan.expresion_final}» no es un estado del avatar`);
  const bal = plan.balanceo;
  if (bal) {
    if (!(finito(bal.bpm) && bal.bpm > 0)) p.push("balanceo: bpm inválido");
    for (const c of new Set(caras.map((e) => e.expresion))) {
      if (!perfilDe(bal, c, null)) p.push(`balanceo: la cara «${c}» no trae perfil`);
    }
  }
  return p;
}

// ── la boca ───────────────────────────────────────────────────────

/** RMS por ventana de `ventanaMs`, mezclando los canales. Es la «voz» que mueve la boca. */
export function envolvente(canales, tasa, ventanaMs = 10) {
  const largo = canales[0].length;
  const n = Math.max(1, Math.round((tasa * ventanaMs) / 1000));
  const salida = new Float32Array(Math.ceil(largo / n));
  for (let w = 0; w < salida.length; w++) {
    const ini = w * n;
    const fin = Math.min(largo, ini + n);
    let suma = 0;
    for (let i = ini; i < fin; i++) {
      let m = 0;
      for (const c of canales) m += c[i];
      m /= canales.length;
      suma += m * m;
    }
    salida[w] = Math.sqrt(suma / (fin - ini));
  }
  return salida;
}

/** El nivel de la envolvente a `ms` (0 fuera de la señal). */
export function nivelEn(env, ventanaMs, ms) {
  const i = Math.floor(ms / ventanaMs);
  return i >= 0 && i < env.length ? env[i] : 0;
}

/** La boca: abre al cruzar el umbral y cierra por debajo de umbral − histéresis; no cambia más seguido que `suavizado_ms`. */
export class Boca {
  constructor({ umbral, histeresis, suavizado_ms }) {
    Object.assign(this, { umbral, histeresis, suavizado_ms });
    this.reiniciar();
  }

  reiniciar() {
    this.abierta = false;
    this.ultimoCambio = -Infinity;
    this.ultimoMs = -Infinity;
  }

  actualizar(nivel, ms) {
    if (ms < this.ultimoMs) this.reiniciar(); // el tiempo retrocedió: otra canción u otro audio
    this.ultimoMs = ms;
    const quiere = this.abierta ? nivel >= this.umbral - this.histeresis : nivel >= this.umbral;
    if (quiere !== this.abierta && ms - this.ultimoCambio >= this.suavizado_ms) {
      this.abierta = quiere;
      this.ultimoCambio = ms;
    }
    return this.abierta;
  }
}

// ── encuadre y pose ───────────────────────────────────────────────

/** El rectángulo que ocupan todas las capas de todos los estados, más la holgura del movimiento. */
export function limitesDelModelo(modelo, holgura = { x: 0, y: 0 }) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const e of modelo.estados.values()) {
    for (const c of e.capas) {
      x0 = Math.min(x0, c.centro[0] - c.tamano[0] / 2);
      x1 = Math.max(x1, c.centro[0] + c.tamano[0] / 2);
      y0 = Math.min(y0, c.centro[1] - c.tamano[1] / 2);
      y1 = Math.max(y1, c.centro[1] + c.tamano[1] / 2);
    }
  }
  return { x0: x0 - holgura.x, y0: y0 - holgura.y, x1: x1 + holgura.x, y1: y1 + holgura.y };
}

/** Cuánto se puede salir el avatar de su sitio: lo máximo de su propio movimiento, la respiración y el balanceo. */
export function holguraDelMovimiento(modelo, config, perfiles = []) {
  let x = 0, y = 0;
  for (const e of modelo.estados.values()) {
    for (const m of Object.values(e.movimiento)) {
      x = Math.max(x, Math.abs(m.x_amp));
      y = Math.max(y, Math.abs(m.y_amp));
    }
  }
  const b = [config.balanceo, ...perfiles].filter(Boolean);
  return {
    x: x + Math.max(0, ...b.map((p) => p.amplitud_px ?? 0)),
    y: y + (config.respiracion?.amplitud_px ?? 0) + Math.max(0, ...b.map((p) => p.rebote_px ?? 0)),
  };
}

/** Pantalla = origen + modelo × escala. Sin `fijo`, el modelo entero cabe centrado con `margen` (fracción) alrededor. */
export function calcularEncuadre(limites, ancho, alto, { margen = 0.03, fijo = null } = {}) {
  if (fijo) return { escala: fijo.escala, ox: ancho / 2 + (fijo.x ?? 0), oy: alto / 2 + (fijo.y ?? 0) };
  const bw = limites.x1 - limites.x0;
  const bh = limites.y1 - limites.y0;
  const escala = Math.min((ancho * (1 - 2 * margen)) / bw, (alto * (1 - 2 * margen)) / bh);
  return { escala, ox: ancho / 2 - ((limites.x0 + limites.x1) / 2) * escala, oy: alto / 2 - ((limites.y0 + limites.y1) / 2) * escala };
}

/**
 * Todo lo que se dibuja en un instante: las capas (con su cuadro y su centro ya desplazado) y de dónde salió
 * el desplazamiento. `canto`, si hay canción sonando: {cursorMs, bal, perfil, duracionMs}.
 */
export function pose({ estado, msEnEstado, bocaAbierta, ahoraMs, respiracion: resp, flotar, canto = null }) {
  const m = movimientoDelModelo(estado, bocaAbierta, msEnEstado, flotar);
  const r = respiracion(ahoraMs, resp);
  const b = canto ? balanceo(canto.cursorMs, canto.bal, canto.perfil, canto.duracionMs) : { x: 0, y: 0, fase: 0, rampa: 0 };
  const dx = m.x + b.x;
  const dy = m.y + r + b.y;
  return {
    dx, dy,
    componentes: { modelo: m, respiracion: r, balanceo: b },
    capas: capasVisibles(estado, bocaAbierta).map((c) => ({
      ruta: c.imagen, nombre: c.nombre, cuadro: cuadroDe(c, msEnEstado), cuadros: c.cuadros,
      cx: c.centro[0] + dx, cy: c.centro[1] + dy, w: c.tamano[0], h: c.tamano[1], z: c.z,
    })),
  };
}

// ── memoria de imágenes ───────────────────────────────────────────

/**
 * Imágenes decodificadas con un presupuesto de bytes: lo que no está fijado y lleva más tiempo sin usarse
 * se libera cuando el total lo pasa. `cargar(clave)` regresa {imagen, costo}; `liberar(imagen)` la suelta.
 */
export class CacheImagenes {
  constructor({ cargar, liberar = () => {}, presupuesto }) {
    this.cargar = cargar;
    this.liberar = liberar;
    this.presupuesto = presupuesto;
    this.items = new Map(); // clave → {imagen, costo, uso}
    this.pendientes = new Map();
    this.fijadas = new Set();
    this.n = 0;
    this.usado = 0;
    this.excedido = false;
  }

  fijar(claves) {
    this.fijadas = new Set(claves);
  }

  /** Carga lo que falta (en paralelo) y marca todo como usado ahora. */
  async asegurar(claves) {
    await Promise.all(claves.map((k) => this._uno(k)));
    for (const k of claves) this.obtener(k);
    this._recortar();
  }

  obtener(clave) {
    const it = this.items.get(clave);
    if (!it) return null;
    it.uso = ++this.n;
    return it.imagen;
  }

  tiene(clave) {
    return this.items.has(clave);
  }

  _uno(clave) {
    if (this.items.has(clave)) return Promise.resolve();
    if (!this.pendientes.has(clave)) {
      const p = this.cargar(clave).then(({ imagen, costo }) => {
        this.items.set(clave, { imagen, costo, uso: ++this.n });
        this.usado += costo;
      }).finally(() => this.pendientes.delete(clave));
      this.pendientes.set(clave, p);
    }
    return this.pendientes.get(clave);
  }

  _recortar() {
    this.excedido = false;
    while (this.usado > this.presupuesto) {
      let viejo = null;
      for (const [k, it] of this.items) if (!this.fijadas.has(k) && (!viejo || it.uso < viejo[1].uso)) viejo = [k, it];
      if (!viejo) {
        this.excedido = true; // lo fijado solo ya pasa el presupuesto: se avisa, no se rompe lo que está en pantalla
        return;
      }
      this.items.delete(viejo[0]);
      this.usado -= viejo[1].costo;
      this.liberar(viejo[1].imagen);
    }
  }

  vaciar() {
    for (const it of this.items.values()) this.liberar(it.imagen);
    this.items.clear();
    this.usado = 0;
  }
}
