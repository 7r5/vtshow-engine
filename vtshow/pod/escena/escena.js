// Página de escena mínima del pod (hito 2): fondo, una figura que respira y un audio de prueba en bucle.
//
// No es el avatar: el avatar web (hito 3) la reemplaza apuntando VTSHOW_POD_ESCENA_URL a su página. Esta sirve
// para medir si el pod aguanta y para probar el contrato (ver docs/pod-pc.md):
//   · la página suena sola (el pod lanza Chromium con --autoplay-policy=no-user-gesture-required);
//   · `window.vtshow` dice si está lista;
//   · cada `pulso_s` segundos, un destello en la esquina superior izquierda y un pitido suceden a la vez: con
//     eso el medidor calcula el desfase entre audio y video del stream (vtshow/pod/desfase.py).
//
// Parámetros en la URL (todos opcionales):
//   capas=10        cuántas capas dibuja por cuadro (la carga que imita al avatar con sus capas)
//   tam=640         lado, en píxeles, de cada capa
//   fps=30          cuadros por segundo que dibuja
//   respiracion_px=4  periodo_ms=3800     lo mismo que `respiracion` de avatar.yaml
//   pulso_s=2       cada cuántos segundos el destello y el pitido (0 = sin marcador)
//   latencia_ms=0   adelanta o atrasa el destello respecto al pitido, para calibrar
//   audio=no        sin sonido
(() => {
  "use strict";
  const q = new URLSearchParams(location.search);
  const num = (clave, defecto) => (q.has(clave) && Number.isFinite(Number(q.get(clave))) ? Number(q.get(clave)) : defecto);
  const cfg = {
    capas: Math.max(1, Math.round(num("capas", 10))),
    tam: Math.max(64, num("tam", 640)),
    fps: Math.min(60, Math.max(1, num("fps", 30))),
    respiracion_px: num("respiracion_px", 4),
    periodo_ms: Math.max(500, num("periodo_ms", 3800)),
    pulso_s: Math.max(0, num("pulso_s", 2)),
    latencia_ms: num("latencia_ms", 0),
    audio: q.get("audio") !== "no",
  };
  const lienzo = document.getElementById("escena");
  const g = lienzo.getContext("2d", { alpha: false });
  const W = lienzo.width, H = lienzo.height;

  // Las capas se pintan una sola vez en lienzos aparte; cada cuadro solo las coloca (como un modelo de PNGTuber).
  function capa(dibujar, ancho = cfg.tam, alto = cfg.tam) {
    const c = document.createElement("canvas");
    c.width = ancho; c.height = alto;
    dibujar(c.getContext("2d"), ancho, alto);
    return c;
  }
  const circulo = (x, color, cx, cy, r) => { x.fillStyle = color; x.beginPath(); x.arc(cx, cy, r, 0, 2 * Math.PI); x.fill(); };
  const t = cfg.tam;
  const figura = [
    { img: capa((x, w, h) => { x.fillStyle = "#7b4fd6"; x.beginPath(); x.roundRect(w * .18, h * .55, w * .64, h * .45, w * .12); x.fill(); }), dx: 0, dy: 40, k: 1.0 },   // cuerpo
    { img: capa((x, w, h) => circulo(x, "#3b2a5e", w / 2, h * .42, w * .30)), dx: 0, dy: 0, k: 0.8 },                                                                // pelo de atrás
    { img: capa((x, w, h) => circulo(x, "#ffd9c2", w / 2, h * .42, w * .24)), dx: 0, dy: 0, k: 1.0 },                                                                // cara
    { img: capa((x, w, h) => { circulo(x, "#222", w * .42, h * .42, w * .025); circulo(x, "#222", w * .58, h * .42, w * .025); }), dx: 0, dy: 0, k: 1.1, parpadea: true }, // ojos
    { img: capa((x, w, h) => { x.strokeStyle = "#c2556b"; x.lineWidth = w * .012; x.beginPath(); x.arc(w / 2, h * .48, w * .05, 0.15 * Math.PI, 0.85 * Math.PI); x.stroke(); }), dx: 0, dy: 0, k: 1.1 }, // boca cerrada
    { img: capa((x, w, h) => { x.fillStyle = "#5d3d99"; x.beginPath(); x.ellipse(w / 2, h * .2, w * .27, h * .12, 0, Math.PI, 2 * Math.PI); x.fill(); }), dx: 0, dy: 0, k: 1.05 }, // fleco
  ];
  // El resto de las capas es relleno translúcido: sube la carga al nivel de un modelo con muchas capas.
  const relleno = [];
  for (let i = figura.length; i < cfg.capas; i++) {
    relleno.push({
      img: capa((x, w, h) => {
        const grad = x.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, w / 2);
        grad.addColorStop(0, `hsla(${(i * 47) % 360},70%,70%,0.10)`); grad.addColorStop(1, "hsla(0,0%,0%,0)");
        x.fillStyle = grad; x.fillRect(0, 0, w, h);
      }),
      dx: ((i * 37) % 200) - 100, dy: ((i * 53) % 120) - 60, k: 0.5 + (i % 5) * 0.2,
    });
  }
  const fondo = capa((x, w, h) => {
    const grad = x.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "#1d1b3a"); grad.addColorStop(1, "#0b0b16");
    x.fillStyle = grad; x.fillRect(0, 0, w, h);
    x.fillStyle = "rgba(255,255,255,.06)";
    for (let i = 0; i < 60; i++) { x.fillRect((i * 211) % w, (i * 97) % h, 3, 3); }      // «estrellas» fijas
  }, W, H);

  // ── audio: un colchón suave en bucle y un pitido cada `pulso_s` ──
  let ctx = null, proximoPitido = null, estadoAudio = "sin audio";
  function iniciarAudio() {
    if (!cfg.audio) return;
    const AC = window.AudioContext || window.webkitAudioContext;
    ctx = new AC({ latencyHint: "interactive" });
    const salida = ctx.createGain(); salida.gain.value = 1; salida.connect(ctx.destination);
    const colchon = ctx.createGain(); colchon.gain.value = 0.05; colchon.connect(salida);
    const lfo = ctx.createOscillator(); lfo.frequency.value = 0.25;
    const lfoGanancia = ctx.createGain(); lfoGanancia.gain.value = 0.02; lfo.connect(lfoGanancia); lfoGanancia.connect(colchon.gain); lfo.start();
    for (const f of [110, 164.81, 220, 277.18]) {                     // un acorde de La menor con novena, sin melodía
      const o = ctx.createOscillator(); o.type = "triangle"; o.frequency.value = f; o.connect(colchon); o.start();
    }
    window.__pitido = (cuando) => {                                     // pitido de 60 ms: la marca de audio
      const o = ctx.createOscillator(), a = ctx.createGain();
      o.frequency.value = 1000; a.gain.setValueAtTime(0, cuando);
      a.gain.linearRampToValueAtTime(0.5, cuando + 0.002); a.gain.setValueAtTime(0.5, cuando + 0.058); a.gain.linearRampToValueAtTime(0, cuando + 0.060);
      o.connect(a); a.connect(salida); o.start(cuando); o.stop(cuando + 0.07);
    };
    const reanudar = () => { if (ctx.state === "suspended") ctx.resume(); };
    ["pointerdown", "keydown"].forEach((e) => addEventListener(e, reanudar));
    reanudar();
  }
  try { iniciarAudio(); } catch (e) { estadoAudio = "error: " + e.message; }

  // ── cuadro a cuadro ──
  const inicio = performance.now();
  let ultimo = 0, cuadros = 0, destelloHasta = 0, pitidoProgramado = null;
  const pad = (n, l = 2) => String(n).padStart(l, "0");

  function programarPitido() {
    if (!ctx || !cfg.pulso_s || ctx.state !== "running") return;
    if (proximoPitido === null) proximoPitido = ctx.currentTime + 0.5;
    // Se programa con 250 ms de anticipación; el destello sale cuando ese pitido llega a la salida.
    if (pitidoProgramado === null && ctx.currentTime >= proximoPitido - 0.25) {
      window.__pitido(proximoPitido);
      pitidoProgramado = proximoPitido;
      proximoPitido += cfg.pulso_s;
    }
  }
  function destelloSiToca(ahora) {
    if (pitidoProgramado === null) return;
    const ts = ctx.getOutputTimestamp ? ctx.getOutputTimestamp() : { contextTime: 0, performanceTime: 0 };
    const desfaseReloj = ts.contextTime > 0 ? ts.performanceTime - ts.contextTime * 1000 : ahora - ctx.currentTime * 1000;
    const suena = desfaseReloj + pitidoProgramado * 1000 + cfg.latencia_ms;         // cuándo suena, en reloj de la página
    if (ahora >= suena) { destelloHasta = ahora + 100; pitidoProgramado = null; }
  }

  function dibujar(ahora) {
    requestAnimationFrame(dibujar);
    if (ahora - ultimo < 1000 / cfg.fps - 2) return;
    ultimo = ahora; cuadros++;
    programarPitido(); destelloSiToca(ahora);

    g.drawImage(fondo, 0, 0);
    const fase = Math.sin(2 * Math.PI * (ahora - inicio) / cfg.periodo_ms);        // la respiración
    const sube = fase * cfg.respiracion_px;
    const escala = 1 + 0.004 * fase;
    const parpadeo = ((ahora - inicio) % 4200) < 120;
    for (const c of [...relleno, ...figura]) {
      const w = c.img.width * escala, h = c.img.height * escala;
      if (c.parpadea && parpadeo) continue;
      g.drawImage(c.img, W / 2 - w / 2 + c.dx, H / 2 - h / 2 + c.dy + sube * c.k - 10, w, h);
    }
    // marcador de video: un cuadro blanco de 64×64 arriba a la izquierda mientras dura el destello
    g.fillStyle = ahora < destelloHasta ? "#fff" : "#000"; g.fillRect(0, 0, 64, 64);
    // el reloj: en cada captura se ve si la escena avanza o se congeló
    const d = new Date();
    g.fillStyle = "#ffffffcc"; g.font = "28px monospace"; g.textBaseline = "top";
    g.fillText(`${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}  cuadro ${cuadros}`, 84, 16);
    g.font = "20px monospace"; g.fillStyle = "#ffffff88";
    g.fillText(`vtshow · escena de prueba · ${cfg.capas} capas de ${cfg.tam}px · audio ${ctx ? ctx.state : estadoAudio}`, 84, 52);
  }
  requestAnimationFrame(dibujar);

  // El contrato con el pod: el medidor y el supervisor pueden preguntar si esto ya está.
  window.vtshow = {
    version: 1, nombre: "escena-de-prueba",
    get listo() { return cuadros > 0; },
    get audio() { return ctx ? ctx.state : estadoAudio; },
    get cuadros() { return cuadros; },
    config: cfg,
  };
})();
