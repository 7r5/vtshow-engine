// La página del show: pone las capas de la escena pedida, cambia con su transición, toca la música y reporta lo
// que de verdad se ve y suena. En /escena/<id> muestra una escena fija (para verla), sin órdenes ni reportes.
//
// Habla con vtshow/escenas/servidor.py:
//   GET  /escenario.json
//   GET  /v1/ordenes?desde=N   long-poll (escena, musica, volumen, detener_musica, efecto, medio, detener_medio, chat, evento)
//   POST /v1/estado            cada ~250 ms; el Conductor lo lee
// El avatar es su propia página, incrustada a pantalla completa: aquí solo se le dice el encuadre de cada escena,
// y ella manda la letra que va cantando.

import * as M from "./motor.js";

const q = new URLSearchParams(location.search);
const FIJA = location.pathname.startsWith("/escena/") ? location.pathname.split("/")[2] : null;
const ARRANQUE_TRANSICION_MS = 1500; // si el video de la transición no arranca en esto, se corta directo
const LETRA_POR_DEFECTO = { x: 460, y: 880, escala: [1, 1], ancho: 1000, alto: 170, tam: 52 };
const HISTORIA_CHAT = 22;
const LETRA_TAM_MIN = 0.4; // una línea que no cabe se encoge hasta esta fracción de `tam`

const $ = (id) => document.getElementById(id);
const dormir = (ms) => new Promise((r) => setTimeout(r, ms));

const raiz = $("escenario");
const errores = [];
let timeouts = 0; // fetches propios que cumplieron su tope: salen en la foto (ver `foto`), no se tragan en silencio
const efectos = [];
const medios = new Map(); // clave → {el, estado}
const terminadas = []; // claves de música de receta que ya se apagaron
let cfg = null;
let s = null; // cómo cabe el lienzo en la pantalla
let listo = false;
let actual = null; // la escena que se ve
let capas = []; // los elementos de la escena que se ve
let enCurso = null; // {nombre, capas, temporizador}
let fondo = null; // {lista, i, audio}
let musica = null; // {clave, archivo, audio, base, desde, hacia, inicio, ms}
const persistentes = new Map(); // clave → {el, cola}
let avatar = null; // {el, origen, listo}
let letraCapa = LETRA_POR_DEFECTO;
let fuenteLetra = null; // {archivo, estado: "cargando" | "lista" | "error"} — la tipografía del personaje

function error(texto) {
  errores.push(String(texto).slice(0, 300));
  errores.splice(0, errores.length - 20);
  console.error(texto);
}

/** play() se rechaza con AbortError cuando la propia página lo interrumpe (pause(), otro src o load()): es lo que pasa al
 *  cambiar de escena con la pista aún cargando, no un fallo. Lo demás (NotAllowedError, no soportado…) sí se reporta. */
const sinInterrupcion = (reporta) => (e) => { if (e?.name !== "AbortError") reporta(e); };

function aplicar(el, estilos) {
  Object.assign(el.style, estilos);
}

function escenaPorNombre(nombre) {
  return cfg.escenas.find((e) => e.nombre === nombre) ?? null;
}

// ── las páginas incrustadas ───────────────────────────────────────

function marco(url, ancho, alto) {
  const el = document.createElement("iframe");
  el.className = "capa oculta";
  el.setAttribute("allow", "autoplay");
  el.setAttribute("scrolling", "no");
  const dato = { el, cola: [], cargada: false };
  el.addEventListener("load", () => {
    dato.cargada = true;
    for (const m of dato.cola.splice(0)) el.contentWindow.postMessage(m, location.origin);
  });
  const u = new URL(url, location.href);
  if (cfg.zona_horaria) u.searchParams.set("tz", cfg.zona_horaria);
  el.src = u.pathname + u.search;
  el.style.width = `${ancho}px`;
  el.style.height = `${alto}px`;
  raiz.appendChild(el);
  return dato;
}

/** Manda algo a una página incrustada (si aún carga, se guarda para cuando termine). */
function enviar(dato, mensaje) {
  if (dato.cargada) dato.el.contentWindow.postMessage(mensaje, location.origin);
  else if (dato.cola.length < 100) dato.cola.push(mensaje);
}

function persistente(clave, url, ancho, alto) {
  if (!persistentes.has(clave)) persistentes.set(clave, marco(url, ancho, alto));
  return persistentes.get(clave);
}

function crearPersistentes() {
  for (const e of cfg.escenas) {
    for (const c of e.capas) {
      if (c.tipo === "pagina" && c.persistente) persistente(`pagina:${c.url}`, c.url, c.ancho, c.alto);
      if (c.tipo === "chat") persistente("chat", cfg.chat.url, cfg.chat.ancho, cfg.chat.alto);
    }
  }
}

function crearAvatar() {
  if (!cfg.avatar || FIJA) return;
  const el = document.createElement("iframe");
  el.id = "avatar";
  el.className = "capa oculta";
  el.setAttribute("allow", "autoplay");
  el.setAttribute("scrolling", "no");
  const u = new URL(cfg.avatar.url, location.href);
  u.searchParams.set("incrustado", "1");
  u.searchParams.set("escala_max", String(cfg.avatar.escala_maxima * s.k));
  if (q.has("pruebas")) u.searchParams.set("pruebas", "1");
  el.src = u.href;
  avatar = { el, origen: u.origin, listo: false, encuadre: null };
  raiz.appendChild(el);
}

window.addEventListener("message", (ev) => {
  if (!avatar || ev.source !== avatar.el.contentWindow || ev.origin !== avatar.origen) return;
  const m = ev.data;
  if (m?.vtshow !== "avatar") return;
  if (m.tipo === "listo") {
    avatar.listo = true;
    encuadrar();
  } else if (m.tipo === "letra") mostrarLetra(m.actual, m.siguiente);
});

function encuadrar() {
  if (avatar?.listo && avatar.encuadre) {
    avatar.el.contentWindow.postMessage({ vtshow: "escenario", tipo: "encuadre", encuadre: avatar.encuadre }, avatar.origen);
  }
}

// ── la letra ──────────────────────────────────────────────────────

/** La tipografía del personaje para la letra del karaoke: se declara en escenario.yaml (`fuente_letra`), vive en
 *  el arte (registrada en el manifiesto con su SHA-256, verificada antes de servir) y llega por /arte/. Sin ella
 *  la letra sale con la del sistema. Si no carga, se reporta con el nombre del archivo y el show sigue: una
 *  fuente no tumba el stream, pero tampoco pasa en silencio. */
async function cargarFuenteLetra() {
  const f = cfg.fuente_letra;
  if (!f) return;
  fuenteLetra = { archivo: f.archivo, estado: "cargando" };
  try {
    const cara = new FontFace(f.familia, `url("${f.url}")`);
    await cara.load();
    document.fonts.add(cara);
    $("letra").style.fontFamily = `"${f.familia}", "Segoe UI", "Trebuchet MS", system-ui, sans-serif`;
    fuenteLetra = { archivo: f.archivo, estado: "lista" };
    ajustarLetra(); // otra tipografía, otro ancho
  } catch (e) {
    fuenteLetra = { archivo: f.archivo, estado: "error" };
    error(`la fuente de la letra «${f.archivo}» no cargó (${e?.message ?? e})`);
  }
  reportar(true);
}

function mostrarLetra(texto, siguiente) {
  const caja = $("letra");
  caja.hidden = !texto && !siguiente;
  caja.querySelector(".actual").textContent = texto ?? "";
  caja.querySelector(".siguiente").textContent = siguiente ?? "";
  ajustarLetra();
}

/** El tamaño más grande (hasta el de la capa) con el que la línea actual y la que sigue caben en la caja. */
function ajustarLetra() {
  const caja = $("letra");
  if (caja.hidden) return;
  const actual = caja.querySelector(".actual");
  const siguiente = caja.querySelector(".siguiente");
  const alto = () => actual.offsetHeight + (siguiente.offsetHeight ? siguiente.offsetHeight + parseFloat(getComputedStyle(caja).rowGap) : 0);
  let tam = letraCapa.tam;
  actual.style.fontSize = `${tam}px`;
  while (tam > letraCapa.tam * LETRA_TAM_MIN && alto() > caja.clientHeight) actual.style.fontSize = `${--tam}px`;
}

function colocarLetra(capa, z) {
  letraCapa = capa;
  const caja = $("letra");
  aplicar(caja, {
    ...M.estilo(capa, [capa.ancho, capa.alto], s), fontSize: `${capa.tam}px`, zIndex: String(z),
  });
  ajustarLetra();
}

// ── las capas de una escena ───────────────────────────────────────

function conCroma(capa) {
  const lienzo = document.createElement("canvas");
  lienzo.width = capa.ancho;
  lienzo.height = capa.alto;
  const img = new Image();
  img.onload = () => {
    const g = lienzo.getContext("2d", { willReadFrequently: true });
    g.drawImage(img, 0, 0);
    const datos = g.getImageData(0, 0, lienzo.width, lienzo.height);
    M.quitarColor(datos.data, capa.croma);
    g.putImageData(datos, 0, 0);
    lienzo.dataset.lista = "1";
  };
  img.onerror = () => error(`no cargó ${capa.url}`);
  img.src = capa.url;
  return lienzo;
}

/** Crea (sin mostrar) los elementos de una escena. Las capas que persisten se reutilizan. */
function preparar(escena) {
  return escena.capas.map((capa, i) => {
    const z = 10 + i * 10;
    const pieza = { capa, z, el: null, propia: false };
    if (capa.tipo === "imagen" || capa.tipo === "video") {
      let el;
      if (capa.tipo === "video") {
        el = document.createElement("video");
        el.loop = true;
        el.muted = !capa.sonido || Boolean(FIJA);
        el.volume = capa.volumen;
        el.playsInline = true;
        el.preload = "auto";
        el.onerror = () => error(`no cargó ${capa.url}`);
        el.src = capa.url;
      } else if (capa.croma) el = conCroma(capa);
      else {
        el = new Image();
        el.onerror = () => error(`no cargó ${capa.url}`);
        el.src = capa.url;
      }
      el.className = `capa esperando${capa.mezcla === "suma" ? " suma" : ""}`;
      el.dataset.nombre = capa.nombre || capa.archivo;
      aplicar(el, { ...M.estilo(capa, [capa.ancho, capa.alto], s), zIndex: String(z) });
      raiz.appendChild(el);
      pieza.el = el;
      pieza.propia = true;
    } else if (capa.tipo === "pagina" && !capa.persistente) {
      const dato = marco(capa.url, capa.ancho, capa.alto);
      dato.el.className = "capa esperando";
      dato.el.dataset.nombre = capa.nombre || capa.archivo;
      aplicar(dato.el, { ...M.estilo(capa, [capa.ancho, capa.alto], s), zIndex: String(z) });
      pieza.el = dato.el;
      pieza.dato = dato;
      pieza.propia = true;
    }
    return pieza;
  });
}

function quitar(piezas) {
  for (const p of piezas) {
    if (!p.propia) continue;
    if (p.el.tagName === "VIDEO") { p.el.pause(); p.el.removeAttribute("src"); p.el.load(); }
    p.el.remove();
  }
}

/** El corte: se quita la escena anterior y se ve la nueva. */
function cortar(escena, nuevas) {
  quitar(capas);
  capas = nuevas;
  const visibles = new Set();
  let hayAvatar = false;
  let letra = null;
  for (const p of nuevas) {
    const { capa, z } = p;
    if (p.propia) {
      p.el.classList.remove("esperando");
      if (p.el.tagName === "VIDEO") p.el.play().catch(sinInterrupcion((e) => error(`video ${capa.archivo}: ${e.message}`)));
    } else if (capa.tipo === "chat" || (capa.tipo === "pagina" && capa.persistente)) {
      const clave = capa.tipo === "chat" ? "chat" : `pagina:${capa.url}`;
      const dato = persistentes.get(clave);
      const [ancho, alto] = capa.tipo === "chat" ? [cfg.chat.ancho, cfg.chat.alto] : [capa.ancho, capa.alto];
      aplicar(dato.el, { ...M.estilo(capa, [ancho, alto], s), zIndex: String(z) });
      dato.el.classList.remove("oculta");
      dato.el.dataset.nombre = clave;
      visibles.add(clave);
      p.el = dato.el;
    } else if (capa.tipo === "avatar") {
      hayAvatar = true;
      if (avatar) {
        avatar.el.style.zIndex = String(z);
        avatar.encuadre = M.encuadreAvatar(capa, s);
        encuadrar();
      }
    } else if (capa.tipo === "letra") letra = { capa, z };
  }
  for (const [clave, dato] of persistentes) if (!visibles.has(clave)) dato.el.classList.add("oculta");
  // el avatar no se descarga nunca (su voz se oye en cualquier escena): donde no sale, se queda detrás
  if (avatar) avatar.el.classList.toggle("oculta", !hayAvatar);
  colocarLetra(letra?.capa ?? LETRA_POR_DEFECTO, letra?.z ?? 80000);
  ponerFondo(escena.musica);
  actual = escena.nombre;
  reportar(true);
}

function terminarTransicion() {
  $("transicion")?.remove();
}

/** Cambia a la escena pedida, con la transición si hay (la primera vez se pone directo). */
function cambiar(nombre) {
  const escena = escenaPorNombre(nombre);
  if (!escena) return error(`«${nombre}» no es una escena`);
  if (enCurso ? enCurso.nombre === nombre : actual === nombre) return;
  if (enCurso) {
    clearTimeout(enCurso.temporizador);
    quitar(enCurso.capas);
    enCurso = null;
    terminarTransicion();
    if (actual === nombre) return reportar(true);
  }
  const nuevas = preparar(escena);
  if (!cfg.transicion || actual === null) return cortar(escena, nuevas);

  const turno = { nombre, capas: nuevas, temporizador: null };
  enCurso = turno;
  const cortarYa = () => {
    if (enCurso !== turno) return;
    clearTimeout(turno.temporizador);
    enCurso = null;
    cortar(escena, nuevas);
  };
  const video = document.createElement("video");
  video.id = "transicion";
  video.playsInline = true;
  video.volume = cfg.transicion.volumen;
  video.muted = Boolean(FIJA);
  video.addEventListener("playing", () => {
    if (enCurso !== turno) return;
    clearTimeout(turno.temporizador);
    turno.temporizador = setTimeout(cortarYa, cfg.transicion.corte_ms);
  }, { once: true });
  const fallo = (e) => {
    error(`transición: ${e?.message ?? "no se pudo reproducir"}`);
    video.remove();
    cortarYa();
  };
  video.addEventListener("error", () => fallo());
  video.addEventListener("ended", () => { cortarYa(); video.remove(); });
  turno.temporizador = setTimeout(cortarYa, ARRANQUE_TRANSICION_MS);
  video.src = cfg.transicion.url;
  raiz.appendChild(video);
  video.play().catch(sinInterrupcion(fallo));   // el video quitado de la página a media transición no es un fallo
  reportar(true);
}

// ── sonido ────────────────────────────────────────────────────────

/** La música de la escena (una lista): si la nueva escena pide la misma, sigue sin cortarse. */
function ponerFondo(nombre) {
  if (FIJA || (fondo?.lista ?? null) === (nombre ?? null)) return;
  if (fondo) { fondo.audio.pause(); fondo = null; }
  const lista = nombre ? cfg.musica[nombre] : null;
  if (!lista) return;
  const audio = new Audio();
  const propio = { lista: nombre, i: -1, audio, fallos: 0 };
  fondo = propio;
  audio.volume = lista.volumen;
  const sigue = () => {
    if (fondo !== propio) return;
    propio.i = M.siguientePista(lista.pistas.length, propio.i, lista.azar);
    audio.src = lista.pistas[propio.i];
    audio.play().catch(sinInterrupcion((e) => error(`música ${nombre}: ${e.message}`)));
  };
  audio.addEventListener("ended", sigue);
  audio.addEventListener("playing", () => { propio.fallos = 0; });
  audio.addEventListener("error", () => {
    error(`música ${nombre}: no cargó ${audio.src}`);
    if (++propio.fallos < lista.pistas.length) sigue();
  });
  sigue();
}

function apagarMusica() {
  if (!musica) return;
  clearInterval(musica.reloj);
  musica.audio.pause();
  terminadas.push(musica.clave);
  terminadas.splice(0, terminadas.length - 50);
  musica = null;
}

function iniciarMusica({ clave, archivo, nivel }) {
  if (musica?.clave === clave) return;
  apagarMusica();
  const medio = cfg.medios[archivo];
  if (!medio) return error(`«${archivo}» no está en medios`);
  const audio = new Audio(medio.url);
  audio.loop = true;
  audio.volume = nivel * medio.volumen;
  musica = { clave, archivo, audio, base: medio.volumen, reloj: null };
  audio.addEventListener("error", () => { error(`música ${archivo}: no cargó`); if (musica?.audio === audio) apagarMusica(); });
  audio.play().catch(sinInterrupcion((e) => { error(`música ${archivo}: ${e.message}`); if (musica?.audio === audio) apagarMusica(); }));
}

function volumen({ nivel, ms }) {
  const m = musica;
  if (!m || !m.base) return;
  clearInterval(m.reloj);
  const desde = m.audio.volume / m.base;
  const inicio = performance.now();
  const paso = () => {
    const v = M.rampa(desde, nivel, inicio, ms, performance.now());
    m.audio.volume = Math.min(1, Math.max(0, v * m.base));
    if (performance.now() - inicio >= ms) clearInterval(m.reloj);
  };
  m.reloj = setInterval(paso, 40);
  paso();
}

function lanzarEfecto({ clave, nombre }) {
  if (efectos.includes(clave)) return;
  const medio = cfg.medios[nombre];
  if (!medio) return error(`«${nombre}» no está en medios`);
  const audio = new Audio(medio.url);
  audio.volume = medio.volumen;
  audio.addEventListener("playing", () => { efectos.push(clave); efectos.splice(0, efectos.length - 50); reportar(true); }, { once: true });
  audio.play().catch((e) => error(`efecto ${nombre}: ${e.message}`));
}

function detenerMedios() {
  for (const [clave, m] of medios) {
    if (m.estado === "terminado") continue;
    m.el.pause();
    m.el.remove();
    medios.delete(clave);
  }
}

function reproducirMedio({ clave, archivo }) {
  if (medios.has(clave)) return;
  const medio = cfg.medios[archivo];
  if (!medio) return error(`«${archivo}» no está en medios`);
  const el = M.esVideo(medio.url) ? document.createElement("video") : new Audio();
  el.className = "medio";
  el.volume = medio.volumen;
  el.playsInline = true;
  const m = { el, estado: "cargando" };
  medios.set(clave, m);
  el.addEventListener("playing", () => { m.estado = "reproduciendo"; reportar(true); });
  el.addEventListener("ended", () => { m.estado = "terminado"; el.remove(); reportar(true); });
  const fallo = (e) => { error(`medio ${archivo}: ${e?.message ?? "no cargó"}`); medios.delete(clave); el.remove(); };
  el.addEventListener("error", () => fallo());
  el.src = medio.url;
  if (el.tagName === "VIDEO") raiz.appendChild(el);
  el.play().catch(sinInterrupcion(fallo));
}

// ── órdenes ───────────────────────────────────────────────────────

function manejar(o) {
  switch (o.tipo) {
    case "escena": cambiar(o.nombre); break;
    case "musica": iniciarMusica(o); break;
    case "volumen": volumen(o); break;
    case "detener_musica": apagarMusica(); break;
    case "efecto": lanzarEfecto(o); break;
    case "medio": reproducirMedio(o); break;
    case "detener_medio": detenerMedios(); break;
    case "chat": {
      const dato = persistentes.get("chat");
      if (dato) enviar(dato, { vtshow: "escenario", tipo: "chat", mensaje: o.datos });
      break;
    }
    case "evento": {
      const paginas = [...persistentes.entries()].filter(([k]) => k !== "chat").map(([, d]) => d);
      for (const dato of [...paginas, ...capas.filter((p) => p.dato).map((p) => p.dato)]) {
        enviar(dato, { vtshow: "escenario", tipo: "evento", evento: o.datos });
      }
      break;
    }
    default: error(`orden desconocida «${o.tipo}»`);
  }
  reportar(true);
}

/** Un `fetch` con tiempo máximo: si la petición nunca se resuelve, se aborta y el llamador se entera.
 * Sin esto, un solo reporte colgado dejaba `enVuelo` en `true` para siempre y la página no volvía a
 * reportar (medición del 17 dic: dejó de reportar a los ~57 min, #65), y un cuelgue en el bucle de
 * órdenes dejaba de recibir órdenes. */
async function fetchConTope(url, topeMs, opciones = {}) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), topeMs);
  try {
    return await fetch(url, { ...opciones, signal: ctl.signal });
  } catch (e) {
    if (e?.name === "AbortError") timeouts++;
    throw e;
  } finally {
    clearTimeout(t);
  }
}

/** Como `fetchConTope`, pero el tope cubre también leer el cuerpo: el timer se limpia después
 * del `.json()`, no al llegar los headers — un cuerpo atorado colgaba el bucle de órdenes igual
 * que una petición que nunca se resuelve. */
async function fetchJSONConTope(url, topeMs, opciones = {}) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), topeMs);
  try {
    const r = await fetch(url, { ...opciones, signal: ctl.signal });
    return await r.json();
  } catch (e) {
    if (e?.name === "AbortError") timeouts++;
    throw e;
  } finally {
    clearTimeout(t);
  }
}

async function bucleOrdenes() {
  let seq = null;
  for (;;) {
    try {
      if (seq === null) {
        seq = (await fetchJSONConTope("/v1/ordenes", 2000)).seq; // al abrir (o recargar) no se repite lo viejo
        const { escena_pedida } = await fetchJSONConTope("/escenario.json", 2000); // …pero la escena sí es la última pedida
        cambiar(escena_pedida);
      }
      const r = await fetchJSONConTope(`/v1/ordenes?desde=${seq}&espera=20`, 25000);
      for (const o of r.ordenes) {
        seq = Math.max(seq, o.seq);
        try { manejar(o); } catch (e) { error(`orden ${o.tipo}: ${e.message}`); }
      }
      seq = Math.max(seq, r.seq);
    } catch (e) {
      await dormir(1000);
    }
  }
}

// ── lo que se reporta ─────────────────────────────────────────────

function foto() {
  return {
    version: 1, t_ms: Date.now(), listo,
    escena: actual, transicion: Boolean(enCurso),
    musica: musica ? { clave: musica.clave, archivo: musica.archivo, sonando: !musica.audio.paused && musica.audio.readyState > 2,
      volumen: +(musica.audio.volume / musica.base).toFixed(3) } : null,
    musicas_terminadas: terminadas,
    fondo: fondo ? { lista: fondo.lista, pista: fondo.i, sonando: !fondo.audio.paused, volumen: +fondo.audio.volume.toFixed(3) } : null,
    medios: Object.fromEntries([...medios].map(([k, m]) => [k, m.estado])),
    efectos,
    pagina: { ancho: s?.ancho, alto: s?.alto, avatar_listo: Boolean(avatar?.listo), errores, timeouts, fuente_letra: fuenteLetra },
  };
}

let enVuelo = false;
let ultimo = -Infinity; // aún no hay reporte: el primer «ya» no se frena, por rápido que haya cargado la página
async function reportar(ya = false) {
  if (FIJA || !listo) return;
  const t = performance.now();
  if (enVuelo || (ya && t - ultimo < 40)) return;
  enVuelo = true;
  ultimo = t;
  try {
    await fetchConTope("/v1/estado", 2000, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(foto()) });
  } catch { /* sin servidor: se reporta cuando vuelva */ } finally { enVuelo = false; }
}

// ── la marca para medir el desfase (contrato del pod) ─────────────

/** Cada 2 s, un destello de 64×64 y un pitido de 1 kHz de 60 ms a la vez (ver docs/pod-pc.md). */
function marcarDesfase() {
  const destello = $("destello");
  destello.hidden = false;
  const ctx = new AudioContext({ latencyHint: "interactive" });
  ctx.resume().catch(() => {});
  let proximo = null;
  let programado = null;
  let hasta = 0;
  const cuadro = (ahora) => {
    requestAnimationFrame(cuadro);
    if (ctx.state !== "running") return;
    proximo ??= ctx.currentTime + 0.5;
    if (programado === null && ctx.currentTime >= proximo - 0.25) {
      const o = ctx.createOscillator(), a = ctx.createGain();
      o.frequency.value = 1000;
      a.gain.setValueAtTime(0, proximo);
      a.gain.linearRampToValueAtTime(0.5, proximo + 0.002);
      a.gain.setValueAtTime(0.5, proximo + 0.058);
      a.gain.linearRampToValueAtTime(0, proximo + 0.06);
      o.connect(a); a.connect(ctx.destination); o.start(proximo); o.stop(proximo + 0.07);
      programado = proximo;
      proximo += 2;
    }
    if (programado !== null) {
      const ts = ctx.getOutputTimestamp();
      const reloj = ts.contextTime > 0 ? ts.performanceTime - ts.contextTime * 1000 : ahora - ctx.currentTime * 1000;
      if (ahora >= reloj + programado * 1000) { hasta = ahora + 100; programado = null; }
    }
    destello.style.background = ahora < hasta ? "#fff" : "#000";
  };
  requestAnimationFrame(cuadro);
}

// ── arranque ──────────────────────────────────────────────────────

async function arrancar() {
  window.addEventListener("error", (e) => error(`error: ${e.message}`));
  window.addEventListener("unhandledrejection", (e) => error(`promesa rechazada: ${e.reason?.message ?? e.reason}`));
  const r = await fetch("/escenario.json");
  if (!r.ok) throw new Error(`escenario.json: HTTP ${r.status}`);
  cfg = await r.json();
  s = M.salida(cfg.lienzo, window.innerWidth, window.innerHeight);
  window.addEventListener("resize", () => location.reload());
  crearPersistentes();
  crearAvatar();
  cargarFuenteLetra();
  listo = true;
  if (FIJA) {
    const escena = cfg.escenas.find((e) => e.id === FIJA);
    cortar(escena, preparar(escena));
    return;
  }
  cambiar(cfg.escena_pedida);
  if (q.has("medir")) marcarDesfase();
  setInterval(reportar, 250);
  bucleOrdenes();
}

window.vtshow = { version: 1, nombre: "escenas", get listo() { return listo; }, get escena() { return actual; } };
if (q.has("pruebas")) window.escenasPrueba = { foto, cambiar, capas: () => capas };

arrancar().catch((e) => error(`no arrancó: ${e.message}`));
