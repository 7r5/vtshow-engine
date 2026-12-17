// =============================================================
//  Estudio · piezas compartidas por todas las escenas geek
//  - EstudioUI.fondo(el)            destellitos del escritorio
//  - EstudioUI.barraEstado(opts)    barra tipo tmux con redes que rotan
//  - EstudioUI.lineaEvento(ev)      una línea de bitácora para un evento
//  - EstudioUI.escuchaEventos(fn)   subs/raids/bits/follows que manda la página del show
//  - EstudioUI.reloj()              la hora en la zona del personaje (?tz=), no la de la máquina
// =============================================================
(function () {
  "use strict";
  var CFG = window.ESTUDIO_GEEK || {};
  var IC = window.EstudioIconos;
  var q = new URLSearchParams(location.search);

  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  // La hora de la zona del personaje: la máquina que dibuja el stream puede estar en UTC.
  function reloj() {
    var op = { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" };
    if (q.get("tz")) op.timeZone = q.get("tz");
    var p = {};
    new Intl.DateTimeFormat("en-GB", op).formatToParts(new Date()).forEach(function (x) { p[x.type] = x.value; });
    return { h: +p.hour, m: +p.minute, s: +p.second };
  }

  function fondo(el, n) {
    if (!el) return;
    var colores = ["rgba(243,238,228,.7)", "rgba(242,193,78,.8)", "rgba(141,203,238,.8)", "rgba(184,166,238,.7)"];
    for (var c = 0; c < (n || 18); c++) {
      var s = document.createElement("i");
      s.className = "chispa";
      s.style.left = (Math.random() * 1900) + "px";
      s.style.top = (200 + Math.random() * 880) + "px";
      s.style.color = colores[c % colores.length];
      s.style.animationDelay = (-Math.random() * 14) + "s";
      s.style.animationDuration = (11 + Math.random() * 8) + "s";
      el.appendChild(s);
    }
  }

  // opts: { estado: "en vivo", vivo: true, right: 56 }
  function barraEstado(opts) {
    opts = opts || {};
    var bar = document.createElement("div");
    bar.className = "statusbar";
    if (opts.right != null) bar.style.right = opts.right + "px";
    if (opts.left != null) bar.style.left = opts.left + "px";
    bar.innerHTML =
      '<div class="seg marca">' + IC.corazon("#ff9ebb", "#ffd3e0") + "estudio de ejemplo</div>" +
      '<div class="rota"></div>' +
      (opts.estado ? '<div class="seg">' + (opts.vivo ? '<span class="punto-vivo"></span>' : '<span class="t-dim">●</span>') + "<span>" + esc(opts.estado) + "</span></div>" : "") +
      '<div class="seg hora" style="color:var(--suave)">--:--</div>';
    document.body.appendChild(bar);

    var hora = bar.querySelector(".hora");
    function ponHora() { var d = reloj(); hora.textContent = String(d.h).padStart(2, "0") + ":" + String(d.m).padStart(2, "0"); }
    ponHora(); setInterval(ponHora, 10000);

    var rota = bar.querySelector(".rota");
    var grupos = (CFG.redes || []).map(function (g) {
      var d = document.createElement("div");
      d.className = "seg fuera";
      var h = '<span class="lbl t-' + g.quien + '">' + esc(g.etiqueta) + " ▸</span>";
      g.items.forEach(function (it) { h += '<span class="handle">' + IC[it.red]() + "<span>" + esc(it.valor) + "</span></span>"; });
      d.innerHTML = h; rota.appendChild(d); return d;
    });
    var gi = 0;
    if (grupos.length) {
      grupos[0].classList.remove("fuera");
      if (grupos.length > 1) setInterval(function () {
        var viejo = grupos[gi]; gi = (gi + 1) % grupos.length; var nuevo = grupos[gi];
        viejo.classList.add("antes");
        nuevo.classList.remove("antes"); nuevo.classList.add("fuera"); void nuevo.offsetWidth;
        nuevo.classList.remove("fuera");
        setTimeout(function () { viejo.classList.remove("antes"); viejo.classList.add("fuera"); }, 650);
      }, (CFG.redesSegundos || 8) * 1000);
    }
    return bar;
  }

  var TIPOS = {
    sub: ["sub", "t-oro", "★"], resub: ["resub", "t-oro", "★"], subgift: ["regalo", "t-rosa", "♡"],
    raid: ["raid", "t-nube", "»"], cheer: ["bits", "t-ok", "◆"], announcement: ["aviso", "t-dim", "!"],
    follow: ["follow", "t-pixela", "♡"]
  };
  function lineaEvento(ev) {
    var t = TIPOS[ev.type] || ["evento", "t-dim", "✧"];
    return '<div class="linea ev"><span class="' + t[1] + '">[' + t[0] + "]</span> " + esc(ev.text) +
      ' <span class="' + t[1] + '">' + t[2] + "</span></div>";
  }

  // Llama fn(ev) por cada sub/resub/regalo/raid/bits/follow. Los manda la página del show (que los recibe del
  // Conductor): aquí no se conecta nada a internet.
  function escuchaEventos(fn) {
    window.addEventListener("message", function (e) {
      var m = e.data;
      if (e.source !== window.parent || e.origin !== location.origin || !m || m.vtshow !== "escenario" || m.tipo !== "evento") return;
      if (m.evento) fn(m.evento);
    });
    if (q.get("demo")) { // solo para vistas previas
      [{ type: "follow", text: "pixelito_mx ahora sigue el canal" },
       { type: "sub", text: "kirby_dev se suscribió (3 meses)" },
       { type: "raid", text: "noodle.exe llegó con 24 personas" }].forEach(function (ev, i) {
        setTimeout(function () { fn(ev); }, 300 + i * 200);
      });
    }
  }


  // Comentario que se va tecleando (con cursor rosa) y rota cada `seg`.
  // Devuelve el html del renglón; el texto vive en el span .com
  function comentarios(lista, seg) {
    var ci = 0, escritos = 0, texto = (lista && lista[0]) || "";
    setInterval(function () {
      var els = document.querySelectorAll(".com");
      if (escritos < texto.length) escritos++;
      [].forEach.call(els, function (el) { el.textContent = texto.slice(0, escritos); });
    }, 45);
    if (lista && lista.length > 1) setInterval(function () { ci = (ci + 1) % lista.length; texto = lista[ci]; escritos = 0; }, (seg || 18) * 1000);
    return function () { return '<div><span class="t-com"># <span class="com">' + esc(texto.slice(0, escritos)) + '</span></span><span class="cursor"></span></div>'; };
  }

  // Bitácora tipo terminal: `items` = [{en, texto, fin}], se pinta según
  // la fracción de avance (0..1). Muestra el prompt, las 2 últimas hechas,
  // la que va en curso (con puntitos animados) y el comentario.
  function bitacora(logEl, prompt, items, renglonComentario) {
    var frames = ["  ", ". ", "..", " ."], sp = 0, ultimo = -1;
    function linea(item, hecho) {
      var pts = " " + ".".repeat(Math.max(3, 27 - item.texto.length)) + " ";
      return hecho
        ? '<div class="linea"><span class="t-ok">[ok]</span> ' + esc(item.texto) + '<span class="t-dim">' + pts + '</span><span class="t-rosa">' + esc(item.fin || "♡") + "</span></div>"
        : '<div class="linea"><span class="t-oro">[<span class="spin">' + frames[0] + "</span>]</span> " + esc(item.texto) + '<span class="t-dim">' + pts + "</span></div>";
    }
    setInterval(function () { sp++; var s = logEl.querySelector(".spin"); if (s) s.textContent = frames[Math.floor(sp / 2) % 4]; }, 250);
    return function (frac) {
      var hechos = items.filter(function (b) { return frac >= b.en; }).length;
      if (hechos === ultimo) return;
      ultimo = hechos;
      var html = prompt;
      for (var i = Math.max(0, hechos - 2); i < hechos; i++) html += linea(items[i], true);
      if (hechos < items.length) html += linea(items[hechos], false);
      logEl.innerHTML = html + renglonComentario();
    };
  }

  // Barra de segmentos que se llena (0..1) mezclando dos colores
  function segmentos(el, n, c1, c2) {
    function hex(h) { return [1, 3, 5].map(function (k) { return parseInt(h.slice(k, k + 2), 16); }); }
    var A = hex(c1), B = hex(c2);
    for (var k = 0; k < n; k++) el.appendChild(document.createElement("i"));
    return function (frac) {
      var llenos = Math.floor(frac * n + 1e-9);
      [].forEach.call(el.children, function (s, k) {
        var t = k / Math.max(1, n - 1);
        s.style.background = k < llenos ? "rgb(" + A.map(function (v, j) { return Math.round(v + (B[j] - v) * t); }).join(",") + ")" : "";
      });
    };
  }

  // Visor de splash arts: llena la ventana `el` con su barra de título y
  // las imágenes de CFG.splash, con fundido y zoom lento.
  function visor(el, carpeta) {
    if (!el) return;
    el.innerHTML =
      '<div class="win-bar"><div class="dots"><i></i><i></i><i></i></div>' +
      '<div class="win-title">visor <span class="t-rosa">♡</span> ' + esc(carpeta || "~/estudio/splash/") + '<b class="fname">—</b></div>' +
      '<div class="puntos"></div><div class="win-tag idx">1/1</div></div>' +
      '<div class="lienzo"><img class="slide" alt=""><img class="slide" alt=""></div>';
    var lista = CFG.splash || [];
    var imgs = el.querySelectorAll(".slide"), fname = el.querySelector(".fname"), idx = el.querySelector(".idx"), puntos = el.querySelector(".puntos");
    var dur = CFG.splashSegundos || 14, cur = -1, frente = 1;
    var inicio = Math.floor(Math.random() * Math.max(1, lista.length)); // cada escena arranca en una imagen distinta
    lista.forEach(function () { puntos.appendChild(document.createElement("i")); });
    function muestra(i) {
      var it = lista[i], img = imgs[1 - frente];
      img.style.setProperty("--dur", (dur + 2) + "s");
      img.className = "slide"; void img.offsetWidth;
      img.src = it.file;
      img.className = "slide on " + (i % 2 ? "zoom-b" : "zoom-a");
      imgs[frente].classList.remove("on");
      frente = 1 - frente; cur = i;
      fname.textContent = it.nombre || it.file.split("/").pop();
      idx.textContent = (i + 1) + "/" + lista.length;
      [].forEach.call(puntos.children, function (p, k) { p.classList.toggle("on", k === i); });
    }
    if (!lista.length) return;
    muestra(inicio);
    setInterval(function () { muestra((cur + 1) % lista.length); }, dur * 1000);
  }

  window.EstudioUI = { reloj: reloj, esc: esc, fondo: fondo, barraEstado: barraEstado, lineaEvento: lineaEvento, escuchaEventos: escuchaEventos, visor: visor, comentarios: comentarios, bitacora: bitacora, segmentos: segmentos, q: q };
})();
