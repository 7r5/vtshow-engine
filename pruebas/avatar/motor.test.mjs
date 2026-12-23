// Pruebas del motor del avatar (lógica pura, tiempos exactos): node --test pruebas/avatar/*.test.mjs
// Cada regla tiene su prueba, y pruebas/test_avatar_mutaciones.py la rompe a propósito para ver que se entera.
import test from "node:test";
import assert from "node:assert/strict";
import { M, CONFIG, capasDePrueba, modeloDePrueba, planDePrueba } from "./ayuda.mjs";

const cerca = (a, b, tol = 1e-9, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg ?? ""} ${a} ≠ ${b} (±${tol})`);

// ── el modelo ─────────────────────────────────────────────────────

test("un modelo válido se arma con sus estados, en el orden del avatar", () => {
  const m = modeloDePrueba();
  assert.deepEqual(m.nombres, ["feliz", "bailando", "charro"]);
  assert.equal(m.base, "feliz");
  assert.deepEqual(m.avisos, []);
});

test("un modelo a medias no se dibuja: estado faltante, repetido, base ajena", () => {
  assert.throws(() => M.crearModelo(capasDePrueba(), { estados: ["feliz", "no-existe"], base: "feliz" }), /no tiene los estados/);
  const repetido = capasDePrueba();
  repetido.estados.push(structuredClone(repetido.estados[0]));
  assert.throws(() => M.crearModelo(repetido, CONFIG), /repite/);
  assert.throws(() => M.crearModelo(capasDePrueba(), { estados: ["feliz"], base: "bailando" }), /base/);
  assert.throws(() => M.crearModelo({ formato: 2, estados: [] }, CONFIG), /formato/);
});

test("una misma imagen con medidas distintas según el estado se rechaza", () => {
  const c = capasDePrueba();
  c.estados[2].capas[0].imagen = "capas/feliz-cuerpo.png"; // la usa «charro» con otro tamaño
  c.estados[2].capas[0].tamano = [99, 200];
  assert.throws(() => M.crearModelo(c, CONFIG), /medidas distintas/);
});

test("las capas que apuntan fuera de capas/ o a algo que no es PNG se rechazan", () => {
  for (const mala of ["../secreto.png", "/etc/passwd.png", "capas/../x.png", "capas/x.jpg", "http://otro.com/x.png"]) {
    const c = capasDePrueba();
    c.estados[0].capas[0].imagen = mala;
    assert.throws(() => M.crearModelo(c, CONFIG), /imagen/, mala);
  }
});

test("un estado que no se ve con la boca cerrada, o sin movimiento declarado, no se acepta", () => {
  const c = capasDePrueba();
  c.estados[2].capas[0].se_ve = "hablando";
  assert.throws(() => M.crearModelo(c, CONFIG), /boca cerrada/);
  const d = capasDePrueba();
  delete d.estados[0].movimiento.hablando;
  assert.throws(() => M.crearModelo(d, CONFIG), /movimiento/);
});

test("un movimiento que no tiene fórmula propia no se ignora: sale como aviso", () => {
  const c = capasDePrueba();
  c.estados[0].movimiento.callada.tipo = "Squish";
  assert.match(M.crearModelo(c, CONFIG).avisos.join("|"), /feliz.*Squish/);
});

// ── capas, cuadros y movimiento ───────────────────────────────────

test("con la boca cerrada se ven «siempre» y «callada»; abierta, «siempre» y «hablando»", () => {
  const e = modeloDePrueba().estados.get("feliz");
  assert.deepEqual(M.capasVisibles(e, false).map((c) => c.nombre), ["feliz-cuerpo", "feliz-cerrada"]);
  assert.deepEqual(M.capasVisibles(e, true).map((c) => c.nombre), ["feliz-cuerpo", "feliz-abierta"]);
});

test("la hoja de sprites avanza por fps y da la vuelta", () => {
  const c = modeloDePrueba().estados.get("bailando").capas[0]; // 4 cuadros a 2 fps
  assert.deepEqual([0, 499, 500, 1000, 1500, 2000, 2500].map((ms) => M.cuadroDe(c, ms)), [0, 0, 1, 2, 3, 0, 1]);
  assert.equal(M.cuadroDe(c, -50), 0, "antes de entrar al estado: el primero");
  assert.equal(M.cuadroDe({ cuadros: 1, fps: 9 }, 12345), 0);
});

test("el movimiento del modelo es un seno por eje, en Hz, y distinto con la boca abierta", () => {
  const e = modeloDePrueba().estados.get("feliz");
  const a = M.movimientoDelModelo(e, false, 500); // xf 0.5 Hz → seno(π/2) = 1 ; yf 0.6 Hz
  cerca(a.x, 10, 1e-9); cerca(a.y, 9 * Math.sin(2 * Math.PI * 0.6 * 0.5), 1e-9);
  const b = M.movimientoDelModelo(e, true, 250); // 1 Hz → seno(π/2)
  cerca(b.x, 4, 1e-9); cerca(b.y, 3, 1e-9);
  assert.deepEqual(M.movimientoDelModelo(modeloDePrueba().estados.get("bailando"), false, 777), { x: 0, y: 0 }, "None: quieto");
});

test("«Float» es un vaivén lento y suave, no un seno a la frecuencia del modelo", () => {
  const capas = capasDePrueba();
  capas.estados[2].movimiento.callada = { tipo: "Float", x_amp: 7, x_frec: 0, y_amp: 80, y_frec: 10 };
  const m = M.crearModelo(capas, CONFIG);
  assert.deepEqual(m.avisos, [], "«Float» ya tiene fórmula");
  const e = m.estados.get("charro");
  const flotar = { amplitud_px: 16, periodo_ms: 4000 };
  const y = (ms, f = flotar) => M.movimientoDelModelo(e, false, ms, f).y;
  cerca(y(1000), 16); cerca(y(2000), 0); cerca(y(3000), -16);
  for (let t = 0; t < 8000; t += 33) assert.ok(Math.abs(y(t + 33) - y(t)) < 1, `salta en ${t} ms`);
  assert.equal(M.movimientoDelModelo(e, false, 1000, flotar).x, 0, "un eje sin frecuencia no se mueve");
  cerca(y(1000, { amplitud_px: 200, periodo_ms: 4000 }), 80, 1e-9, "nunca más que lo que trae el modelo");
  cerca(M.movimientoDelModelo(e, false, 1000).y, 16, 1e-9, "sin configuración, los defaults");
  const p = M.pose({ estado: e, msEnEstado: 500, bocaAbierta: false, ahoraMs: 0, respiracion: { amplitud_px: 0, periodo_ms: 1000 }, flotar: { amplitud_px: 8, periodo_ms: 2000 } });
  cerca(p.componentes.modelo.y, 8, 1e-9, "la pose usa lo que dice el paquete");
});

test("«Float» hacia el otro lado y en los dos ejes", () => {
  const capas = capasDePrueba();
  capas.estados[2].movimiento.callada = { tipo: "float", x_amp: 5, x_frec: 2, y_amp: -30, y_frec: 2 };
  const m = M.movimientoDelModelo(M.crearModelo(capas, CONFIG).estados.get("charro"), false, 1000, { amplitud_px: 16, periodo_ms: 4000 });
  cerca(m.x, 5); cerca(m.y, -16);
});

test("la respiración es un seno del periodo dado", () => {
  const r = { amplitud_px: 4, periodo_ms: 4000 };
  cerca(M.respiracion(1000, r), 4); cerca(M.respiracion(0, r), 0); cerca(M.respiracion(3000, r), -4);
  assert.equal(M.respiracion(1234, { amplitud_px: 0, periodo_ms: 4000 }), 0);
});

// ── balanceo al ritmo ─────────────────────────────────────────────

const BAL = { bpm: 120, desfase_ms: 100, perfiles: {} }; // un tiempo = 500 ms
const PERFIL = { amplitud_px: 10, rebote_px: 4, golpes_por_tiempo: 1 };

test("el balanceo va al BPM: en cada tiempo fuerte pasa por el centro y toca el piso", () => {
  for (const k of [4, 5, 9, 20]) {
    const t = BAL.desfase_ms + k * 500; // los primeros 2 tiempos son la rampa de entrada
    const b = M.balanceo(t, BAL, PERFIL);
    cerca(b.x, 0, 1e-9, `x en el tiempo ${k}`); cerca(b.y, 0, 1e-9, `y en el tiempo ${k}`);
  }
  const medio = M.balanceo(100 + 4 * 500 + 125, BAL, PERFIL); // un cuarto de tiempo: máximo a la derecha
  cerca(medio.x, 10, 1e-9); assert.ok(medio.y < 0, "sube entre un tiempo y otro");
  const arriba = M.balanceo(100 + 4 * 500 + 250, BAL, PERFIL); // a medio tiempo: lo más alto
  cerca(arriba.y, -4, 1e-9); cerca(arriba.x, 0, 1e-9);
});

test("golpes_por_tiempo: 2 vaivenes por tiempo van al doble de rápido y 0.5 a la mitad", () => {
  const cruces = (golpes) => {
    let n = 0, previo = M.balanceo(2000, BAL, { ...PERFIL, golpes_por_tiempo: golpes }).x;
    for (let t = 2001; t <= 4000; t++) { // 2 s = 4 tiempos
      const x = M.balanceo(t, BAL, { ...PERFIL, golpes_por_tiempo: golpes }).x;
      if (previo < 0 && x >= 0) n++;
      previo = x;
    }
    return n;
  };
  assert.equal(cruces(1), 4); assert.equal(cruces(2), 8); assert.equal(cruces(0.5), 2);
});

test("la amplitud y el rebote del perfil se respetan, y sin BPM no hay balanceo", () => {
  let maxX = 0, maxY = 0;
  for (let t = 3000; t < 6000; t++) { const b = M.balanceo(t, BAL, { amplitud_px: 16, rebote_px: 6, golpes_por_tiempo: 1 }); maxX = Math.max(maxX, Math.abs(b.x)); maxY = Math.max(maxY, Math.abs(b.y)); }
  cerca(maxX, 16, 0.01); cerca(maxY, 6, 0.01);
  assert.deepEqual(M.balanceo(5000, null, PERFIL), { x: 0, y: 0, fase: 0, rampa: 0 });
  assert.equal(M.balanceo(5000, { bpm: 0, desfase_ms: 0 }, PERFIL).x, 0);
});

test("el balanceo entra y sale con rampa de dos tiempos: ni salto al empezar ni al terminar", () => {
  cerca(M.balanceo(0, BAL, PERFIL, 60000).rampa, 0);
  cerca(M.balanceo(500, BAL, PERFIL, 60000).rampa, 0.5, 1e-9);
  cerca(M.balanceo(1000, BAL, PERFIL, 60000).rampa, 1);
  cerca(M.balanceo(59500, BAL, PERFIL, 60000).rampa, 0.5, 1e-9);
  cerca(M.balanceo(60000, BAL, PERFIL, 60000).rampa, 0);
  assert.equal(M.balanceo(-300, BAL, PERFIL, 60000).rampa, 0, "antes de empezar la canción");
});

test("el perfil de una cara: el suyo, el por_defecto del plan o el de reserva", () => {
  const bal = { perfiles: { a: { amplitud_px: 1 }, por_defecto: { amplitud_px: 2 } } };
  assert.equal(M.perfilDe(bal, "a", { amplitud_px: 9 }).amplitud_px, 1);
  assert.equal(M.perfilDe(bal, "b", { amplitud_px: 9 }).amplitud_px, 2);
  assert.equal(M.perfilDe({ perfiles: {} }, "b", { amplitud_px: 9 }).amplitud_px, 9);
  assert.equal(M.perfilDe({ perfiles: {} }, "b", { amplitud_px: 9 }).golpes_por_tiempo, 1, "el de reserva va a un vaivén por tiempo si no dice más");
});

test("un perfil roto no hace desaparecer al avatar: nunca sale NaN", () => {
  for (const perfil of [{ amplitud_px: 9 }, { amplitud_px: 9, golpes_por_tiempo: 0 }, { golpes_por_tiempo: 1 }, { amplitud_px: NaN, rebote_px: 1, golpes_por_tiempo: 1 }]) {
    const b = M.balanceo(5000, BAL, perfil, 60000);
    assert.ok(Number.isFinite(b.x) && Number.isFinite(b.y), JSON.stringify(perfil));
  }
  const p = M.balanceo(5000, BAL, M.perfilDe({ perfiles: {} }, "sin-perfil", { amplitud_px: 12, rebote_px: 4 }), 60000);
  assert.ok(Number.isFinite(p.x) && p.x !== 0, "la reserva sí se balancea");
});

// ── caras y letra ─────────────────────────────────────────────────

const CARAS = [0, 14000, 28000, 42000].map((d, i) => ({ desde_ms: d, expresion: ["a", "b", "c", "d"][i] }));

test("la cara cambia justo en cada desde_ms (cada 14 s) y no antes", () => {
  assert.equal(M.caraEn(CARAS, 0), "a");
  assert.equal(M.caraEn(CARAS, 13999), "a");
  assert.equal(M.caraEn(CARAS, 14000), "b");
  assert.equal(M.caraEn(CARAS, 41999), "c");
  assert.equal(M.caraEn(CARAS, 999999), "d");
  assert.equal(M.caraEn(CARAS, -1), null, "antes de empezar no hay cara");
  assert.equal(M.proximoCambio(CARAS, 14000).desde_ms, 28000);
  assert.equal(M.proximoCambio(CARAS, 42000), null);
});

const LETRA = [{ n: 1, inicio_ms: 1000, fin_ms: 3000, texto: "uno" }, { n: 2, inicio_ms: 5000, fin_ms: 9000, texto: "dos" }, { n: 3, inicio_ms: 9500, fin_ms: 12000, texto: "tres" }];

test("la letra: línea actual, la siguiente, y nada entre líneas", () => {
  assert.equal(M.letraEn(LETRA, 500).actual, null);
  assert.equal(M.letraEn(LETRA, 500).siguiente.n, 1, "antes de empezar ya se ve la primera");
  const a = M.letraEn(LETRA, 2000);
  assert.equal(a.actual.n, 1); assert.equal(a.siguiente.n, 2);
  assert.equal(M.letraEn(LETRA, 3000).actual, null, "fin_ms es exclusivo");
  assert.equal(M.letraEn(LETRA, 4000).siguiente.n, 2);
  assert.equal(M.letraEn(LETRA, 9400).actual, null, "el hueco entre dos líneas");
  assert.equal(M.letraEn(LETRA, 11000).actual.n, 3);
  assert.equal(M.letraEn(LETRA, 11000).siguiente, null);
  assert.equal(M.letraEn(LETRA, 99999).actual, null);
});

// ── el plan ───────────────────────────────────────────────────────

test("un plan bien armado no tiene problemas", () => assert.deepEqual(M.validarPlan(planDePrueba(), modeloDePrueba()), []));

test("el plan se revisa antes de cantar: cada defecto se nombra", () => {
  const m = modeloDePrueba();
  const caso = (extra, esperado) => assert.match(M.validarPlan(planDePrueba(extra), m).join(" | "), esperado, JSON.stringify(extra).slice(0, 60));
  caso({ mezcla: "../secreto.mp3" }, /mezcla: ruta/);
  caso({ mezcla: "/etc/passwd.mp3" }, /mezcla: ruta/);
  caso({ mezcla: "http://otro.com/c.mp3" }, /mezcla: ruta/);
  caso({ mezcla: "canciones/c1.exe" }, /mezcla: ruta/);
  caso({ mezcla_sha256: "xyz" }, /mezcla_sha256/);
  caso({ guia: null }, /guia: ruta/);
  caso({ guia_sha256: null }, /guia_sha256/);
  caso({ duracion_ms: 0 }, /duracion_ms/);
  caso({ boca_por: "otra" }, /boca_por/);
  caso({ expresiones: [{ desde_ms: 0, expresion: "no-existe" }] }, /no es un estado/);
  caso({ expresiones: [{ desde_ms: 5, expresion: "charro" }] }, /empezar en 0/);
  caso({ expresiones: [{ desde_ms: 0, expresion: "charro" }, { desde_ms: 0, expresion: "feliz" }] }, /en orden/);
  caso({ expresion_final: "normal" }, /expresion_final/);
  caso({ letra: [{ n: 1, inicio_ms: 5000, fin_ms: 70000, texto: "x" }] }, /fuera de la canción/);
  caso({ letra: [{ n: 1, inicio_ms: 1000, fin_ms: 5000, texto: "x" }, { n: 2, inicio_ms: 4000, fin_ms: 6000, texto: "y" }] }, /antes de que termine/);
  caso({ letra: [{ n: 1, inicio_ms: 1000, fin_ms: 5000, texto: "  " }] }, /sin texto/);
  caso({ balanceo: { bpm: 0, perfiles: {} } }, /bpm/);
  caso({ balanceo: { bpm: 96, desfase_ms: 0, perfiles: {} } }, /no trae perfil/);
  assert.deepEqual(M.validarPlan(planDePrueba({ boca_por: "mezcla", guia: null, guia_sha256: null }), m), [], "sin guía la boca sigue la mezcla");
  assert.deepEqual(M.validarPlan(planDePrueba({ balanceo: null, letra: [] }), m), [], "sin BPM ni letra se canta igual");
});

// ── la boca ───────────────────────────────────────────────────────

const tono = (tasa, seg, amp) => Float32Array.from({ length: Math.round(tasa * seg) }, (_, i) => amp * Math.sin((2 * Math.PI * 220 * i) / tasa));

test("la envolvente es el RMS por ventana: un seno de amplitud A vale A/√2 y el silencio, 0", () => {
  const tasa = 8000;
  const señal = new Float32Array([...tono(tasa, 0.5, 0.5), ...new Float32Array(tasa * 0.5)]);
  const env = M.envolvente([señal], tasa, 10);
  assert.equal(env.length, 100);
  cerca(M.nivelEn(env, 10, 250), 0.5 / Math.SQRT2, 0.01);
  assert.equal(M.nivelEn(env, 10, 750), 0);
  assert.equal(M.nivelEn(env, 10, -5), 0, "antes del audio"); assert.equal(M.nivelEn(env, 10, 99999), 0, "después del audio");
  const dos = M.envolvente([tono(tasa, 0.1, 0.5), new Float32Array(tasa * 0.1)], tasa, 10);
  cerca(dos[3], 0.25 / Math.SQRT2, 0.01, "dos canales se mezclan");
});

test("la boca abre al cruzar el umbral y cierra por debajo de umbral − histéresis", () => {
  const b = new M.Boca({ umbral: 0.1, histeresis: 0.03, suavizado_ms: 0 });
  assert.equal(b.actualizar(0.05, 0), false);
  assert.equal(b.actualizar(0.1, 10), true, "abre justo en el umbral");
  assert.equal(b.actualizar(0.08, 20), true, "dentro de la histéresis sigue abierta");
  assert.equal(b.actualizar(0.069, 30), false, "cierra por debajo de umbral − histéresis");
  assert.equal(b.actualizar(0.09, 40), false, "y para volver a abrir hay que cruzar el umbral, no la histéresis");
});

test("la boca no parpadea: no cambia más seguido que el suavizado", () => {
  const b = new M.Boca({ umbral: 0.1, histeresis: 0.02, suavizado_ms: 60 });
  const abierta = [];
  [[0.2, 0], [0.0, 20], [0.2, 40], [0.0, 59], [0.0, 61], [0.2, 100], [0.2, 130]].forEach(([n, ms]) => abierta.push(b.actualizar(n, ms)));
  assert.deepEqual(abierta, [true, true, true, true, false, false, true], "abre en 0; cierra hasta que pasan 60 ms; vuelve a abrir tras otros 60");
});

test("si el tiempo retrocede (otra canción) la boca empieza de cero", () => {
  const b = new M.Boca({ umbral: 0.1, histeresis: 0.02, suavizado_ms: 500 });
  b.actualizar(0.5, 9000);
  assert.equal(b.actualizar(0, 10), false, "sin esperar los 500 ms de la canción anterior");
});

test("la voz guía mueve la boca con su adelanto: a t se lee la guía en t + adelanto", () => {
  const tasa = 8000;
  // silencio 1 s, voz 1 s, silencio 1 s
  const guia = new Float32Array([...new Float32Array(tasa), ...tono(tasa, 1, 0.5), ...new Float32Array(tasa)]);
  const env = M.envolvente([guia], tasa, 10);
  const boca = (t, adelanto) => M.nivelEn(env, 10, t + adelanto) > 0.1;
  assert.equal(boca(369, 630), false, "un ms antes: la guía todavía calla en 999");
  assert.equal(boca(370, 630), true, "la boca abre 630 ms antes de que la voz se oiga en la mezcla (1000 − 630)");
  assert.equal(boca(1369, 630), true);
  assert.equal(boca(1370, 630), false, "y cierra 630 ms antes de que termine (2000 − 630)");
  assert.equal(boca(1000, 0), true, "sin adelanto, la boca sigue a la guía tal cual");
  assert.equal(boca(370, 0), false);
});

// ── encuadre y pose ───────────────────────────────────────────────

test("el encuadre automático mete todo el modelo, centrado, sin deformarlo", () => {
  const lim = M.limitesDelModelo(modeloDePrueba());
  assert.deepEqual([lim.x0, lim.x1, lim.y0, lim.y1], [-60, 60, -150, 100], "sombrero arriba, cuerpo y boca abajo");
  const e = M.calcularEncuadre(lim, 1000, 1000, { margen: 0 });
  cerca(e.escala, Math.min(1000 / 120, 1000 / 250), 1e-9);
  cerca(e.ox + 0 * e.escala, 500, 1e-9); cerca(e.oy + ((lim.y0 + lim.y1) / 2) * e.escala, 500, 1e-9);
  const holgado = M.calcularEncuadre(M.limitesDelModelo(modeloDePrueba(), { x: 20, y: 30 }), 1000, 1000, { margen: 0 });
  assert.ok(holgado.escala < e.escala, "la holgura del movimiento deja lugar para que no se corte");
  assert.deepEqual(M.calcularEncuadre(lim, 800, 600, { fijo: { escala: 0.5, x: 10, y: -20 } }), { escala: 0.5, ox: 410, oy: 280 });
});

test("la holgura suma el movimiento del modelo, la respiración y el balanceo", () => {
  const h = M.holguraDelMovimiento(modeloDePrueba(), { respiracion: { amplitud_px: 4 }, balanceo: { amplitud_px: 12, rebote_px: 4 } }, [{ amplitud_px: 18, rebote_px: 8 }]);
  assert.deepEqual(h, { x: 10 + 18, y: 9 + 4 + 8 });
});

test("la pose compone el movimiento del modelo, la respiración y el balanceo, y ordena por z", () => {
  const m = modeloDePrueba();
  const resp = { amplitud_px: 4, periodo_ms: 4000 };
  const plan = planDePrueba();
  const canto = { cursorMs: 100 + 6 * 500 + 125, bal: { ...plan.balanceo, bpm: 120 }, perfil: plan.balanceo.perfiles.bailando, duracionMs: 60000 };
  const p = M.pose({ estado: m.estados.get("bailando"), msEnEstado: 1500, bocaAbierta: false, ahoraMs: 1000, respiracion: resp, canto });
  const b = M.balanceo(canto.cursorMs, canto.bal, canto.perfil, 60000);
  cerca(p.dx, b.x); cerca(p.dy, 4 + b.y);
  assert.deepEqual(p.capas.map((c) => c.nombre), ["bailando-hoja", "bailando-sombrero"]);
  assert.equal(p.capas[0].cuadro, 3); assert.equal(p.capas[0].cuadros, 4);
  cerca(p.capas[0].cx, 10 + b.x); cerca(p.capas[1].cy, -120 + 4 + b.y);
  const sin = M.pose({ estado: m.estados.get("feliz"), msEnEstado: 250, bocaAbierta: true, ahoraMs: 0, respiracion: resp });
  cerca(sin.dx, 4, 1e-9, "sin canción: solo el movimiento del modelo (boca abierta: 1 Hz → 4 px a 250 ms)"); cerca(sin.dy, 3, 1e-9);
});

// ── memoria de imágenes ───────────────────────────────────────────

function cache(presupuesto) {
  const cargadas = [], liberadas = [];
  const c = new M.CacheImagenes({ presupuesto, cargar: async (k) => { cargadas.push(k); return { imagen: { k }, costo: 10 }; }, liberar: (i) => liberadas.push(i.k) });
  return { c, cargadas, liberadas };
}

test("la caché libera lo que lleva más tiempo sin usarse y nunca lo fijado", async () => {
  const { c, liberadas } = cache(30);
  await c.asegurar(["a", "b", "c"]);
  c.fijar(["a"]);
  await c.asegurar(["d"]); // 40 > 30: sale la menos usada que no está fijada → b
  assert.deepEqual(liberadas, ["b"]);
  assert.ok(c.tiene("a") && c.tiene("c") && c.tiene("d") && !c.tiene("b"));
  c.obtener("c"); // c vuelve a ser reciente
  await c.asegurar(["e"]);
  assert.deepEqual(liberadas, ["b", "d"], "d era la menos reciente");
  assert.equal(c.usado, 30);
});

test("lo fijado que no cabe no se rompe: se queda y se avisa", async () => {
  const { c, liberadas } = cache(15);
  c.fijar(["a", "b"]);
  await c.asegurar(["a", "b"]);
  assert.equal(c.excedido, true); assert.deepEqual(liberadas, []);
  assert.ok(c.obtener("a") && c.obtener("b"));
});

test("la misma imagen pedida dos veces a la vez se carga una sola", async () => {
  const { c, cargadas } = cache(100);
  await Promise.all([c.asegurar(["a", "b"]), c.asegurar(["b", "a"])]);
  assert.deepEqual(cargadas.sort(), ["a", "b"]);
});

// ── bordes que apareció al romper el motor a propósito (pruebas/test_avatar_mutaciones.py) ──

test("cada defecto de una capa tiene su mensaje: sin capas, se_ve raro, cuadros, fps y tamaño", () => {
  const caso = (cambia, esperado) => {
    const c = capasDePrueba();
    cambia(c);
    assert.throws(() => M.crearModelo(c, CONFIG), esperado);
  };
  caso((c) => { c.estados[2].capas = []; }, /charro: no tiene capas/);
  caso((c) => { c.estados[2].capas[0].se_ve = "nunca"; }, /se_ve «nunca»/);
  for (const malo of [0, -1, 1.5, "2"]) caso((c) => { c.estados[2].capas[0].cuadros = malo; }, /cuadros inválidos/);
  for (const malo of [0, -3, NaN, "1"]) caso((c) => { c.estados[2].capas[0].fps = malo; }, /fps inválido/);
  for (const malo of [[0, 10], [10, -1], [10.5, 3], [10], "10x10"]) caso((c) => { c.estados[2].capas[0].tamano = malo; }, /tamaño inválido/);
  caso((c) => { c.estados[2].capas[0].centro = [0, NaN]; }, /centro inválido/);
  caso((c) => { c.estados[2].capas[0].z = 1.5; }, /z inválido/);
});

test("un movimiento «None» no se mueve aunque traiga amplitudes", () => {
  const c = capasDePrueba();
  c.estados[2].movimiento.callada = { tipo: "None", x_amp: 10, x_frec: 1, y_amp: 10, y_frec: 1 };
  const m = M.crearModelo(c, CONFIG);
  assert.deepEqual(M.movimientoDelModelo(m.estados.get("charro"), false, 250), { x: 0, y: 0 });
  assert.equal(m.avisos.length, 0, "«None» no es un movimiento desconocido");
});

test("la respiración con amplitud 0 es 0 aunque falte el periodo", () => {
  assert.equal(M.respiracion(500, { amplitud_px: 0 }), 0);
  assert.equal(M.respiracion(500, {}), 0);
});

test("el balanceo nunca pasa de su amplitud y su rebote nunca baja del piso", () => {
  const p = { amplitud_px: 10, rebote_px: 4, golpes_por_tiempo: 1 };
  for (let t = 0; t <= 60000; t += 7) {
    const b = M.balanceo(t, BAL, p, 60000);
    assert.ok(b.rampa >= 0 && b.rampa <= 1, `rampa ${b.rampa} en ${t}`);
    assert.ok(Math.abs(b.x) <= 10 + 1e-9, `x ${b.x} en ${t}`);
    assert.ok(b.y <= 1e-12 && b.y >= -4 - 1e-9, `y ${b.y} en ${t}: el rebote solo sube del piso, nunca lo cruza`);
  }
  cerca(M.balanceo(30000, BAL, p, 60000).rampa, 1, 1e-12, "a media canción la rampa vale 1, no más");
});

test("sin BPM válido o sin perfil no hay balanceo, ni error", () => {
  const cero = { x: 0, y: 0, fase: 0, rampa: 0 };
  for (const bpm of [0, -60, NaN, undefined, "120"]) assert.deepEqual(M.balanceo(5000, { bpm, desfase_ms: 0 }, PERFIL, 60000), cero, `bpm ${bpm}`);
  for (const perfil of [null, undefined]) assert.deepEqual(M.balanceo(5000, BAL, perfil, 60000), cero);
  assert.match(M.validarPlan(planDePrueba({ balanceo: { bpm: "120", desfase_ms: 0, perfiles: { por_defecto: PERFIL } } }), modeloDePrueba()).join("|"), /bpm/);
});

test("golpes_por_tiempo en 0 o negativo se toma como uno por tiempo", () => {
  for (const malo of [0, -1, -0.5]) {
    for (const t of [3000, 3123, 4567]) {
      assert.deepEqual(M.balanceo(t, BAL, { ...PERFIL, golpes_por_tiempo: malo }, 60000), M.balanceo(t, BAL, { ...PERFIL, golpes_por_tiempo: 1 }, 60000));
    }
  }
});

test("la línea de la letra no aparece ni un milisegundo antes", () => {
  const letra = [{ n: 1, inicio_ms: 1000, fin_ms: 2000, texto: "a" }, { n: 2, inicio_ms: 3000, fin_ms: 4000, texto: "b" }];
  assert.equal(M.letraEn(letra, 999).actual, null);
  assert.equal(M.letraEn(letra, 1000).actual.n, 1);
  assert.equal(M.letraEn(letra, 1999).actual.n, 1);
  assert.equal(M.letraEn(letra, 2000).actual, null);
  assert.equal(M.letraEn(letra, 999).siguiente.n, 1, "antes de la primera, la que viene es la primera");
});

test("el SHA-256 es de 64 hexadecimales en minúsculas: ni más cortos, ni largos, ni con otras letras", () => {
  const m = modeloDePrueba();
  for (const sha of ["abc123", "a".repeat(63), "a".repeat(65), "A".repeat(64), "g".repeat(64), `${"a".repeat(63)}\n`]) {
    assert.match(M.validarPlan(planDePrueba({ mezcla_sha256: sha }), m).join("|"), /mezcla_sha256/, sha.slice(0, 12));
    assert.match(M.validarPlan(planDePrueba({ guia_sha256: sha }), m).join("|"), /guia_sha256/, sha.slice(0, 12));
  }
});

test("el encuadre centra un modelo que no está centrado en el origen, con su holgura", () => {
  const m = modeloDePrueba();
  const lim = M.limitesDelModelo(m, { x: 5, y: 7 });
  assert.deepEqual([lim.x0, lim.x1, lim.y0, lim.y1], [-65, 65, -157, 107]);
  const c = capasDePrueba();
  c.estados[2].capas[0].centro = [200, 0]; // el cuerpo de «charro» queda corrido a la derecha
  const corrido = M.crearModelo(c, CONFIG);
  const l = M.limitesDelModelo(corrido);
  const e = M.calcularEncuadre(l, 1000, 1000, { margen: 0 });
  cerca(e.ox + ((l.x0 + l.x1) / 2) * e.escala, 500, 1e-9, "el centro del modelo cae al centro de la pantalla");
  assert.ok(e.ox !== 500, "el modelo corrido no se queda en el origen");
});

test("vaciar la caché suelta todo y deja la cuenta en cero", async () => {
  const { c, liberadas } = cache(100);
  await c.asegurar(["a", "b"]);
  c.vaciar();
  assert.deepEqual(liberadas.sort(), ["a", "b"]);
  assert.equal(c.usado, 0);
  assert.ok(!c.tiene("a") && !c.tiene("b") && c.obtener("a") === null);
});

// ── la boca por la envolvente de la cocina ────────────────────────

const b64 = (bytes) => Buffer.from(bytes).toString("base64");
const bocaDePrueba = (niveles = [0, 0, 128, 255, 255, 0], paso_ms = 20) => ({ paso_ms, niveles: b64(niveles) });
const planConEnvolvente = (extra = {}) => planDePrueba({
  boca_por: "envolvente", boca: bocaDePrueba(new Uint8Array(3000).fill(10)), guia: null, guia_sha256: null, ...extra, // 3000 × 20 ms = 60 s
});

test("la envolvente de la cocina se lee con el reloj de la mezcla: un byte por paso, 0 = cerrada y 255 = la voz más fuerte", () => {
  const b = M.decodificarBoca(bocaDePrueba());
  assert.deepEqual([...b.niveles], [0, 0, 128, 255, 255, 0]);
  assert.equal(b.paso_ms, 20);
  cerca(M.nivelDeEnvolvente(b, 0), 0); cerca(M.nivelDeEnvolvente(b, 39), 0);
  cerca(M.nivelDeEnvolvente(b, 40), 128 / 255); cerca(M.nivelDeEnvolvente(b, 59), 128 / 255);
  cerca(M.nivelDeEnvolvente(b, 60), 1); cerca(M.nivelDeEnvolvente(b, 99), 1);
  assert.equal(M.nivelDeEnvolvente(b, 100), 0, "después del último paso hay silencio");
  assert.equal(M.nivelDeEnvolvente(b, 120), 0); assert.equal(M.nivelDeEnvolvente(b, -5), 0, "antes de empezar la mezcla");
  const otro = M.decodificarBoca(bocaDePrueba([10, 20, 30], 50)); // el paso lo manda la envolvente, no es siempre 20 ms
  cerca(M.nivelDeEnvolvente(otro, 49), 10 / 255); cerca(M.nivelDeEnvolvente(otro, 50), 20 / 255); cerca(M.nivelDeEnvolvente(otro, 149), 30 / 255);
  assert.equal(M.nivelDeEnvolvente(otro, 150), 0);
});

test("una envolvente que no sirve se rechaza con su motivo", () => {
  const caso = (boca, esperado) => assert.throws(() => M.decodificarBoca(boca), (e) => e instanceof M.ErrorPlan && esperado.test(e.message), String(JSON.stringify(boca)).slice(0, 50));
  for (const paso of [9, 101, 0, -20, 20.5, "20", null, undefined]) caso({ paso_ms: paso, niveles: b64([1]) }, /paso_ms/);
  for (const niveles of ["", "abc", "AA=", "====", "!!!!", "AAAA AAAA", 5, null, undefined, "AAAA\n"]) caso({ paso_ms: 20, niveles }, /base64/);
  caso({ paso_ms: 20, niveles: b64(new Uint8Array(75001)) }, /75001 niveles/);
  for (const boca of [null, undefined, "x", 5]) caso(boca, /no es un objeto/);
  assert.equal(M.decodificarBoca({ paso_ms: 100, niveles: b64(new Uint8Array(75000)) }).niveles.length, 75000, "el tope es 75 000 y entra");
  assert.equal(M.decodificarBoca({ paso_ms: 10, niveles: b64([7]) }).niveles[0], 7, "10 y 100 ms son pasos válidos");
});

test("un plan con la envolvente no necesita guía: ni ruta ni SHA", () => {
  const m = modeloDePrueba();
  assert.deepEqual(M.validarPlan(planConEnvolvente(), m), []);
  assert.deepEqual(M.validarPlan(planConEnvolvente({ boca_adelanto_ms: -120 }), m), []);
  assert.deepEqual(M.validarPlan(planConEnvolvente({ guia: "../mala.wav", guia_sha256: "no" }), m), [], "la guía no se baja: no se revisa");
});

test("el plan con envolvente se revisa: falta, está rota, no cuadra con la mezcla o el ajuste fino se pasa", () => {
  const m = modeloDePrueba();
  const caso = (extra, esperado) => assert.match(M.validarPlan(planConEnvolvente(extra), m).join(" | "), esperado, JSON.stringify(extra).slice(0, 70));
  caso({ boca: null }, /no es un objeto/);
  caso({ boca: { paso_ms: 20, niveles: "###" } }, /base64/);
  caso({ boca: bocaDePrueba(new Uint8Array(1000)) }, /la envolvente dura 20000 ms y la mezcla 60000 ms/);
  caso({ boca: bocaDePrueba(new Uint8Array(3101)) }, /la envolvente dura 62020 ms/);
  assert.deepEqual(M.validarPlan(planConEnvolvente({ boca: bocaDePrueba(new Uint8Array(3099)) }), m), [], "dos segundos de diferencia se toleran");
  caso({ boca_adelanto_ms: 501 }, /boca_adelanto_ms/);
  caso({ boca_adelanto_ms: -501 }, /boca_adelanto_ms/);
  caso({ boca_adelanto_ms: "mucho" }, /boca_adelanto_ms/);
  caso({ boca_por: "radio" }, /envolvente/);
  assert.match(M.validarPlan(planDePrueba({ boca_por: "guia", guia: null }), m).join("|"), /guia: ruta/, "sin envolvente la guía sigue siendo de respaldo y se revisa");
});
