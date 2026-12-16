// Simulación de una canción COMPLETA en el motor del avatar, cuadro a cuadro a 60 fps, con el plan que arma el Núcleo.
//
//   node pruebas/avatar/simulacion.mjs entrada.json   →  JSON {problemas: [...], resumen: {...}}
//
// entrada.json = {capas: avatar_capas.json, avatar: avatar.yaml ya leído, plan: el de canto.plan(), cada_expresion_s: el de canto.yaml}.
// No hay audio ni navegador: el reloj es el índice del cuadro. Es lo que la página hace cada cuadro
// (caraEn, letraEn, balanceo, boca, pose, caché de imágenes), sin Chromium, para ver la canción entera
// de 3-4 minutos en un segundo y comprobar lo que NO se ve en una prueba corta: que el reloj aguanta
// los minutos, que la cara cambia 17 veces sin repetirse, que la letra sale entera y en orden, que el
// balanceo va al BPM de cada tramo sin saltos, que el avatar nunca se sale del cuadro ni le falta una
// imagen, y que al final queda quieto para el cierre.
//
// `problemas` vacío = todo bien. Cada defecto se nombra con el instante en que pasa.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const aqui = path.dirname(fileURLToPath(import.meta.url));
const M = await import(pathToFileURL(process.env.VTSHOW_MOTOR ?? path.join(aqui, "..", "..", "vtshow", "avatar", "web", "motor.js")).href);

const { capas, avatar, plan, cada_expresion_s } = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const FPS = 60;
const DT = 1000 / FPS;
const VENTANA_MS = 10;
const ANCHO = 1080, ALTO = 1920; // una pantalla vertical: el peor caso para que el modelo quepa
const problemas = [];
const mal = (t, texto) => { if (problemas.length < 40) problemas.push(`${(t / 1000).toFixed(2)} s: ${texto}`); };

const modelo = M.crearModelo(capas, { estados: avatar.estados, base: avatar.base });
const bal = plan.balanceo;
const perfilesDelPlan = bal ? Object.values(bal.perfiles) : [];
const holgura = M.holguraDelMovimiento(modelo, avatar, perfilesDelPlan);
const encuadre = M.calcularEncuadre(M.limitesDelModelo(modelo, holgura), ANCHO, ALTO);
const plano = M.validarPlan(plan, modelo);
if (plano.length) mal(0, `el plan del Núcleo no pasa la revisión de la página: ${plano.join("; ")}`);

// ── la boca: la envolvente de la cocina (con el cursor de la mezcla) o, sin ella, la voz guía tocada aparte ──
// La voz de la prueba habla justo cuando dice la letra: la envolvente trae una ráfaga por línea, y la guía (que va
// adelantada en su propio archivo) también. Así, con cualquiera de las dos, la boca tiene que abrir con la línea.
const modoBoca = plan.boca_por ?? "guia";
const adelanto = plan.guia_adelanto_ms ?? 0;
let nivelDeBoca, desplazamiento = 0, umbralesBoca = avatar.boca;
if (modoBoca === "envolvente") {
  const envolvente = M.decodificarBoca(plan.boca);
  desplazamiento = plan.boca_adelanto_ms ?? 0; // el ajuste fino corre la boca: abre `desplazamiento` ms antes
  nivelDeBoca = (t) => M.nivelDeEnvolvente(envolvente, t + desplazamiento);
  umbralesBoca = { umbral: avatar.boca.umbral_envolvente, histeresis: avatar.boca.histeresis_envolvente, suavizado_ms: avatar.boca.suavizado_ms };
} else {
  const TASA = 8000;
  const pcm = new Float32Array(Math.ceil(((plan.duracion_ms + adelanto + 2000) / 1000) * TASA));
  for (const l of plan.letra) {
    for (let i = Math.floor(((l.inicio_ms + adelanto) / 1000) * TASA); i < Math.floor(((l.fin_ms + adelanto) / 1000) * TASA); i++) {
      pcm[i] = 0.5 * Math.sin((2 * Math.PI * 220 * i) / TASA);
    }
  }
  const env = M.envolvente([pcm], TASA, VENTANA_MS);
  nivelDeBoca = (t) => M.nivelEn(env, VENTANA_MS, t + adelanto);
}

// ── la caché de imágenes, con el presupuesto justo para lo que la página fija (base, cara y vecinas) ──
const costoDe = (ruta) => {
  for (const e of modelo.estados.values()) for (const c of e.capas) if (c.imagen === ruta) return c.tamano[0] * c.cuadros * c.tamano[1] * 4;
  return 0;
};
const rutasDeCaras = (nombres) => [...new Set(nombres.flatMap((n) => M.rutasDe(modelo.estados.get(n))))];
const fijasEn = (ms, actual) => {
  const vigente = plan.expresiones.filter((e) => e.desde_ms <= ms).length;
  const nombres = new Set([modelo.base, actual]);
  plan.expresiones.slice(Math.max(0, vigente - 1), vigente + 2).forEach((e) => nombres.add(e.expresion));
  return rutasDeCaras([...nombres]);
};
let peorFijado = 0;
for (const e of plan.expresiones) peorFijado = Math.max(peorFijado, fijasEn(e.desde_ms, e.expresion).reduce((s, r) => s + costoDe(r), 0));
const liberadas = [];
const cache = new M.CacheImagenes({ presupuesto: Math.ceil(peorFijado * 1.05), cargar: async (r) => ({ imagen: { r }, costo: costoDe(r) }), liberar: (i) => liberadas.push(i.r) });

// ── a correr la canción ──
const boca = new M.Boca(umbralesBoca);
const caras = [], lineas = [], progresos = new Map(), aperturas = [];
let cara = null, entroEn = 0, bocaAntes = false, previo = null, lineaAntes = null, precargadas = new Set();
const segmentos = []; // por cara: instante, cruces de x por cero, máximos
const total = plan.duracion_ms;
let frames = 0, peorDx = 0, peorDy = 0, saltoEnCambio = 0, sinImagen = 0;

cache.fijar(fijasEn(0, plan.expresiones[0].expresion));
await cache.asegurar(rutasDeCaras([modelo.base, plan.expresiones[0].expresion])); // la base se carga al abrir la página
for (let t = 0; t <= total + 1000; t = (++frames) * DT) {
  // la cara de este instante, con sus imágenes ya en memoria (la página las trae antes: si no, se queda la anterior)
  const quiere = M.caraEn(plan.expresiones, t) ?? plan.expresiones[0].expresion;
  const sig = M.proximoCambio(plan.expresiones, t);
  if (sig && sig.desde_ms - t < 4000 && !precargadas.has(sig.desde_ms)) {
    precargadas.add(sig.desde_ms);
    const fijas = fijasEn(t, cara ?? quiere);
    cache.fijar(fijas);
    const antes = liberadas.length;
    await cache.asegurar(rutasDeCaras([sig.expresion]));
    const sueltas = liberadas.slice(antes).filter((r) => fijas.includes(r));
    if (sueltas.length) mal(t, `la caché soltó lo que debía tener fijo: ${sueltas.slice(0, 3).join(", ")}`);
  }
  if (quiere !== cara) {
    if (!rutasDeCaras([quiere]).every((r) => cache.tiene(r))) mal(t, `la cara «${quiere}» llega sin sus imágenes en memoria: la precarga no alcanzó`);
    const fijas = fijasEn(t, quiere);
    cache.fijar(fijas);
    const antes = liberadas.length;
    await cache.asegurar(rutasDeCaras([quiere]));
    const sueltas = liberadas.slice(antes).filter((r) => fijas.includes(r));
    if (sueltas.length) mal(t, `la caché soltó lo que debía tener fijo: ${sueltas.slice(0, 3).join(", ")}`);
    caras.push({ cara: quiere, t });
    cara = quiere;
    entroEn = t;
    segmentos.push({ cara, desde: t, cruces: 0, maxX: 0, minY: 0, maxY: 0, previoX: null, rampaCompleta: true });
  }

  // la letra
  const { actual, progreso, siguiente } = M.letraEn(plan.letra, t);
  if ((actual?.n ?? null) !== lineaAntes) {
    if (actual) lineas.push({ n: actual.n, t });
    lineaAntes = actual?.n ?? null;
  }
  if (actual) {
    const ps = progresos.get(actual.n) ?? [];
    ps.push(progreso);
    progresos.set(actual.n, ps);
    const prox = plan.letra.find((l) => l.n > actual.n) ?? null;
    if ((siguiente?.n ?? null) !== (prox?.n ?? null)) mal(t, `la línea ${actual.n} dice que sigue la ${siguiente?.n}, y sigue la ${prox?.n}`);
  }

  // la boca: sigue a la guía, que va adelantada
  const abierta = boca.actualizar(nivelDeBoca(t), t);
  if (abierta !== bocaAntes) { aperturas.push({ abre: abierta, t }); bocaAntes = abierta; }

  // la pose: movimiento del modelo + respiración + balanceo
  const perfil = M.perfilDe(bal, cara, avatar.balanceo);
  const p = M.pose({ estado: modelo.estados.get(cara), msEnEstado: t - entroEn, bocaAbierta: abierta, ahoraMs: t, respiracion: avatar.respiracion,
    canto: { cursorMs: t, bal, perfil, duracionMs: total } });
  if (![p.dx, p.dy, p.componentes.balanceo.x, p.componentes.balanceo.y].every(Number.isFinite)) mal(t, "la pose trae un valor que no es número");
  peorDx = Math.max(peorDx, Math.abs(p.dx));
  peorDy = Math.max(peorDy, Math.abs(p.dy));
  if (Math.abs(p.dx) > holgura.x + 1e-6 || Math.abs(p.dy) > holgura.y + 1e-6) mal(t, `el avatar se movió ${p.dx.toFixed(1)}, ${p.dy.toFixed(1)} px: más de la holgura reservada ${holgura.x}, ${holgura.y}`);
  for (const c of p.capas) {
    if (!cache.tiene(c.ruta)) { sinImagen++; mal(t, `se dibuja «${c.nombre}» sin su imagen en memoria`); }
    const x0 = encuadre.ox + (c.cx - c.w / 2) * encuadre.escala, x1 = encuadre.ox + (c.cx + c.w / 2) * encuadre.escala;
    const y0 = encuadre.oy + (c.cy - c.h / 2) * encuadre.escala, y1 = encuadre.oy + (c.cy + c.h / 2) * encuadre.escala;
    if (x0 < -0.5 || y0 < -0.5 || x1 > ANCHO + 0.5 || y1 > ALTO + 0.5) { mal(t, `la capa «${c.nombre}» se sale de la pantalla (${x0.toFixed(0)},${y0.toFixed(0)})-(${x1.toFixed(0)},${y1.toFixed(0)})`); break; }
  }

  // balanceo: suavidad dentro de la cara, ritmo y límites del perfil de ESTA cara
  const b = p.componentes.balanceo;
  const seg = segmentos.at(-1);
  if (bal && perfil) {
    const tiempo = 60000 / bal.bpm;
    const periodo = tiempo / (perfil.golpes_por_tiempo > 0 ? perfil.golpes_por_tiempo : 1);
    if (Math.abs(b.x) > perfil.amplitud_px + 1e-6) mal(t, `el balanceo (${b.x.toFixed(2)} px) pasa de la amplitud ${perfil.amplitud_px} de «${cara}»`);
    if (b.y > 1e-9 || b.y < -perfil.rebote_px - 1e-6) mal(t, `el rebote (${b.y.toFixed(2)} px) sale de [-${perfil.rebote_px}, 0] en «${cara}»`);
    seg.maxX = Math.max(seg.maxX, Math.abs(b.x));
    seg.minY = Math.min(seg.minY, b.y);
    if (t - seg.desde > 2 * DT) { // dentro de la cara: sin saltos (la velocidad máxima del seno más la de la rampa)
      const paso = Math.abs(b.x - previo.x);
      const tope = perfil.amplitud_px * (2 * Math.PI * DT / periodo + DT / (2 * tiempo)) * 1.05 + 1e-9;
      if (paso > tope) mal(t, `el balanceo saltó ${paso.toFixed(2)} px en un cuadro (tope ${tope.toFixed(2)}) dentro de «${cara}»`);
      if (previo.x < 0 && b.x >= 0 && b.rampa > 0) seg.cruces++;
    } else if (previo && t - seg.desde <= 2 * DT) {
      saltoEnCambio = Math.max(saltoEnCambio, Math.abs(b.x - previo.x));
    }
    if (b.rampa < 1) seg.rampaCompleta = false;
    seg.periodo = periodo;
    seg.perfil = perfil;
  }
  previo = { x: b.x };
}

// ── lo que tenía que pasar, de principio a fin ──

// caras: justo las del plan, en su momento, una vez cada una, sin repetirse seguidas ni cambiar antes de 14 s
if (caras.length !== plan.expresiones.length) mal(total, `cambió de cara ${caras.length} veces y el plan tiene ${plan.expresiones.length}`);
caras.forEach((c, i) => {
  const e = plan.expresiones[i];
  if (!e) return;
  if (c.cara !== e.expresion) mal(c.t, `la cara ${i + 1} es «${c.cara}» y el plan dice «${e.expresion}»`);
  const retraso = c.t - e.desde_ms;
  if (retraso < 0 || retraso > DT + 1e-6) mal(c.t, `la cara «${c.cara}» cambió con ${retraso.toFixed(1)} ms de diferencia (más de un cuadro)`);
  if (i > 0 && c.cara === caras[i - 1].cara) mal(c.t, `la misma cara «${c.cara}» dos veces seguidas`);
  if (i > 0 && c.t - caras[i - 1].t < (cada_expresion_s ?? 14) * 1000 - DT) mal(c.t, `cambió de cara ${((c.t - caras[i - 1].t) / 1000).toFixed(1)} s después de la anterior`);
});

// letra: cada línea una vez, en orden, entera
if (lineas.length !== plan.letra.length || lineas.some((l, i) => l.n !== plan.letra[i].n)) {
  mal(total, `la letra salió «${lineas.map((l) => l.n).join(",")}» y el plan dice «${plan.letra.map((l) => l.n).join(",")}»`);
}
for (const l of lineas) {
  const e = plan.letra.find((x) => x.n === l.n);
  if (e && (l.t < e.inicio_ms || l.t - e.inicio_ms > DT + 1e-6)) mal(l.t, `la línea ${l.n} apareció ${(l.t - e.inicio_ms).toFixed(1)} ms después de su inicio`);
  const ps = progresos.get(l.n) ?? [];
  if (ps.some((x, i) => i > 0 && x < ps[i - 1])) mal(l.t, `el karaoke de la línea ${l.n} retrocede`);
  if (ps.length && (ps[0] > 0.05 || ps.at(-1) < 0.95)) mal(l.t, `el karaoke de la línea ${l.n} no recorre toda la línea (${ps[0].toFixed(2)} → ${ps.at(-1).toFixed(2)})`);
}

// boca: una apertura por línea (la guía habla cuando la letra), a tiempo; cerrada al final
const abre = aperturas.filter((a) => a.abre), cierra = aperturas.filter((a) => !a.abre);
if (abre.length !== plan.letra.length || cierra.length !== plan.letra.length) {
  mal(total, `la boca abrió ${abre.length} veces y cerró ${cierra.length}; la letra tiene ${plan.letra.length} líneas`);
}
plan.letra.forEach((l, i) => {
  const tol = 3 * DT + VENTANA_MS;
  if (abre[i] && Math.abs(abre[i].t - (l.inicio_ms - desplazamiento)) > tol) mal(abre[i].t, `la boca abrió en ${abre[i].t.toFixed(0)} ms y la línea ${l.n} empieza en ${l.inicio_ms - desplazamiento} ms`);
  if (cierra[i] && Math.abs(cierra[i].t - (l.fin_ms - desplazamiento)) > tol) mal(cierra[i].t, `la boca cerró en ${cierra[i].t.toFixed(0)} ms y la línea ${l.n} termina en ${l.fin_ms - desplazamiento} ms`);
});
if (bocaAntes) mal(total, "la canción terminó con la boca abierta");

// balanceo: al BPM de cada tramo (cruces por cero = tramo / periodo), y quieto al principio y al final
if (bal) {
  segmentos.forEach((s, i) => {
    const hasta = i + 1 < segmentos.length ? segmentos[i + 1].desde : total;
    if (!s.periodo) return;
    const esperados = (hasta - s.desde) / s.periodo;
    const tolera = s.rampaCompleta ? 1.01 : 2.01; // los tramos con rampa (primero y último) pierden un par de vaivenes
    if (Math.abs(s.cruces - esperados) > tolera) mal(s.desde, `«${s.cara}»: ${s.cruces} vaivenes en ${((hasta - s.desde) / 1000).toFixed(1)} s; a ${bal.bpm} BPM × ${s.perfil.golpes_por_tiempo} tocaban ${esperados.toFixed(1)}`);
    if (s.rampaCompleta && s.maxX < s.perfil.amplitud_px * 0.98) mal(s.desde, `«${s.cara}»: el balanceo no llegó a su amplitud (${s.maxX.toFixed(2)} de ${s.perfil.amplitud_px})`);
  });
}
const alFinal = M.balanceo(total, bal, M.perfilDe(bal, cara, avatar.balanceo), total);
const alPrincipio = M.balanceo(0, bal, M.perfilDe(bal, plan.expresiones[0].expresion, avatar.balanceo), total);
if (Math.abs(alFinal.x) > 1e-9 || Math.abs(alFinal.y) > 1e-9) mal(total, `al terminar el avatar no queda quieto (${alFinal.x}, ${alFinal.y}) para el cierre`);
if (Math.abs(alPrincipio.x) > 1e-9 || Math.abs(alPrincipio.y) > 1e-9) mal(0, "al empezar el avatar no sale quieto");

// memoria: el cierre (la cara feliz) tiene que estar ya en memoria; nunca pasó del presupuesto ni soltó lo fijado
const cierre = plan.expresion_final ?? modelo.base;
if (!rutasDeCaras([cierre]).every((r) => cache.tiene(r))) mal(total, `la cara del cierre «${cierre}» ya no está en memoria cuando termina la canción`);
if (cache.excedido) mal(total, "lo fijado solo pasó el presupuesto de memoria");
if (cache.usado > cache.presupuesto) mal(total, `la caché usa ${cache.usado} bytes y el presupuesto es ${cache.presupuesto}`);

console.log(JSON.stringify({
  problemas,
  resumen: {
    cuadros: frames, duracion_ms: total, caras: caras.map((c) => c.cara), cambios_de_cara_ms: caras.map((c) => Math.round(c.t)),
    lineas: lineas.map((l) => l.n), boca_por: modoBoca, aperturas_de_boca: abre.length, sin_imagen: sinImagen,
    holgura, peor_desplazamiento: { x: peorDx, y: peorDy }, salto_al_cambiar_de_cara_px: saltoEnCambio,
    cache: { presupuesto: cache.presupuesto, usado: cache.usado, liberadas: liberadas.length, peor_fijado: peorFijado,
      todas_las_caras: rutasDeCaras([modelo.base, ...plan.expresiones.map((e) => e.expresion)]).reduce((s, r) => s + costoDe(r), 0) }, escala: encuadre.escala,
    vaivenes: segmentos.map((s) => ({ cara: s.cara, cruces: s.cruces })),
  },
}));
