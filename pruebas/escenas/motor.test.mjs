// Las cuentas de las escenas (vtshow/escenas/web/motor.js): node --test pruebas/escenas/*.test.mjs
// Cada regla tiene su prueba, y pruebas/test_escenas_mutaciones.py la rompe a propósito para ver que se entera.
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const aqui = path.dirname(fileURLToPath(import.meta.url));
const ruta = process.env.VTSHOW_MOTOR_ESCENAS ?? path.join(aqui, "..", "..", "vtshow", "escenas", "web", "motor.js");
const M = await import(pathToFileURL(ruta).href);

const cerca = (a, b, tol = 1e-6, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg ?? ""} ${a} ≠ ${b} (±${tol})`);
const LIENZO = { ancho: 1920, alto: 1080 };
const HD = M.salida(LIENZO, 1280, 720);
const ALTA = M.salida(LIENZO, 1280, 1000); // sobra alto: se centra

test("el lienzo de diseño cabe entero en la pantalla, centrado", () => {
  cerca(HD.k, 2 / 3);
  assert.deepEqual([HD.ox, HD.oy], [0, 0]);
  cerca(ALTA.k, 2 / 3);
  cerca(ALTA.oy, 140);
  const angosta = M.salida(LIENZO, 960, 1080);
  cerca(angosta.k, 0.5);
  cerca(angosta.oy, 270);
  const ancha = M.salida(LIENZO, 3000, 540);
  cerca(ancha.k, 0.5);
  cerca(ancha.ox, 1020);
});

test("una caja mete el contenido entero y centrado, como OBS", () => {
  const g = M.geometria({ caja: [10, 20, 400, 400] }, [100, 200]);
  assert.deepEqual(g, { x: 110, y: 20, sx: 2, sy: 2, rot: 0 });
  const ancha = M.geometria({ caja: [0, 0, 400, 400] }, [200, 100]);
  assert.deepEqual(ancha, { x: 0, y: 100, sx: 2, sy: 2, rot: 0 });
});

test("sin caja: posición, escala por eje y giro (y sus valores si faltan)", () => {
  assert.deepEqual(M.geometria({}, [10, 10]), { x: 0, y: 0, sx: 1, sy: 1, rot: 0 });
  assert.deepEqual(M.geometria({ x: 5, y: 6, escala: [-0.5, 2], rot: 8 }, [10, 10]), { x: 5, y: 6, sx: -0.5, sy: 2, rot: 8 });
});

test("el estilo lleva la posición y la escala a la pantalla", () => {
  const e = M.estilo({ x: 300, y: 600, escala: [1.5, 3], rot: -6 }, [100, 200], ALTA);
  assert.equal(e.left, "200px");
  assert.equal(e.top, "540px");
  assert.equal(e.width, "100px");
  assert.equal(e.height, "200px");
  assert.equal(e.transform, `rotate(-6deg) scale(${1.5 * ALTA.k}, ${3 * ALTA.k})`);
});

test("dónde queda un punto: gira alrededor de la esquina y la escala negativa lo lleva a la izquierda", () => {
  const [x, y] = M.punto({ x: 300, y: 300, rot: 90 }, [100, 100], HD, 90, 30);
  cerca(x, 180);
  cerca(y, 260);
  const [x2, y2] = M.punto({ x: 300, y: 300, escala: [-1, 1] }, [100, 100], HD, 90, 30);
  cerca(x2, 140);
  cerca(y2, 220);
});

test("el encuadre del avatar cae donde dice la escena (pantalla = centro + desplazamiento + modelo × escala)", () => {
  const capa = { x: 664, y: 1042, escala: 0.9 };
  for (const s of [HD, ALTA]) {
    const f = M.encuadreAvatar(capa, s);
    cerca(f.escala, 0.9 * s.k);
    cerca(s.ancho / 2 + f.x, s.ox + 664 * s.k);
    cerca(s.alto / 2 + f.y, s.oy + 1042 * s.k);
  }
});

const CROMA = { color: "#00ff00", similitud: 0.4, suavidad: 0.06, derrame: 0.1 };
const pixel = (r, g, b, a = 255) => M.quitarColor(new Uint8ClampedArray([r, g, b, a]), CROMA);

test("el color de fondo se vuelve transparente y los demás se quedan igual", () => {
  assert.equal(pixel(0, 255, 0)[3], 0);
  assert.equal(pixel(30, 220, 40)[3], 0, "un verde parecido también");
  for (const c of [[255, 255, 255], [220, 40, 60], [240, 200, 180], [30, 30, 90]]) {
    assert.deepEqual([...pixel(...c)], [...c, 255]);
  }
  assert.equal(pixel(255, 255, 255, 128)[3], 128, "lo que ya era medio transparente sigue igual");
});

test("el borde queda a medias y sin el reflejo verde", () => {
  const [r, g, b, a] = pixel(105, 150, 105);
  assert.ok(a > 70 && a < 100, `alfa ${a}`);
  assert.ok(g < 140, `verde ${g}`);
  assert.ok(r > 118 && b > 118, `rojo ${r}, azul ${b}`);
  assert.ok(pixel(105, 150, 105, 100)[3] < 45, "la transparencia se multiplica, no se reemplaza");
});

test("la siguiente pista: en orden da la vuelta; al azar nunca repite la que acaba de sonar", () => {
  assert.deepEqual([-1, 0, 1, 2].map((i) => M.siguientePista(3, i, false)), [0, 1, 2, 0]);
  assert.equal(M.siguientePista(1, 0, true), 0);
  assert.equal(M.siguientePista(4, -1, true, () => 0.99), 3);
  assert.deepEqual([0, 0.5, 0.999].map((n) => M.siguientePista(4, 1, true, () => n)), [0, 2, 3]);
});

test("la rampa de volumen va de un nivel al otro en su tiempo", () => {
  assert.equal(M.rampa(1, 0, 1000, 200, 1000), 1);
  cerca(M.rampa(1, 0, 1000, 200, 1100), 0.5);
  assert.equal(M.rampa(1, 0, 1000, 200, 1200), 0);
  assert.equal(M.rampa(1, 0.3, 1000, 200, 9000), 0.3);
  assert.equal(M.rampa(0.2, 0.8, 1000, 0, 1000), 0.8);
  assert.equal(M.rampa(0.2, 0.8, 1000, 200, 900), 0.2, "antes de empezar no se pasa hacia atrás");
});

test("solo los videos se ponen en pantalla", () => {
  assert.ok(M.esVideo("/arte/videos/a.webm") && M.esVideo("/arte/a.MP4?x=1"));
  assert.ok(!M.esVideo("/arte/sonidos/a.mp3") && !M.esVideo("/arte/a.webmx"));
});
