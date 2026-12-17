// Las cuentas de la página de escenas, sin navegador: dónde va cada cosa, el encuadre del avatar, quitar un
// fondo de color, la siguiente pista y las rampas de volumen. Se prueba con Node (pruebas/escenas/).

/** Cómo se mete el lienzo de diseño en la pantalla: cabe entero y centrado. */
export function salida(lienzo, ancho, alto) {
  const k = Math.min(ancho / lienzo.ancho, alto / lienzo.alto);
  return { k, ox: (ancho - lienzo.ancho * k) / 2, oy: (alto - lienzo.alto * k) / 2, ancho, alto };
}

/** La geometría de una capa en el lienzo de diseño, como un elemento de OBS. `natural`: [ancho, alto] de su contenido. */
export function geometria(capa, natural) {
  const [nw, nh] = natural;
  if (capa.caja) {
    const [x, y, w, h] = capa.caja;
    const s = Math.min(w / nw, h / nh);
    return { x: x + (w - nw * s) / 2, y: y + (h - nh * s) / 2, sx: s, sy: s, rot: 0 };
  }
  const [sx, sy] = capa.escala ?? [1, 1];
  return { x: capa.x ?? 0, y: capa.y ?? 0, sx, sy, rot: capa.rot ?? 0 };
}

/** El estilo CSS (origen arriba a la izquierda) de una capa ya en pantalla. */
export function estilo(capa, natural, s) {
  const g = geometria(capa, natural);
  return {
    left: `${s.ox + g.x * s.k}px`, top: `${s.oy + g.y * s.k}px`, width: `${natural[0]}px`, height: `${natural[1]}px`,
    transform: `rotate(${g.rot}deg) scale(${g.sx * s.k}, ${g.sy * s.k})`,
  };
}

/** Dónde queda en pantalla el punto (u, v) del contenido de una capa. */
export function punto(capa, natural, s, u, v) {
  const g = geometria(capa, natural);
  const a = (g.rot * Math.PI) / 180;
  const px = u * g.sx, py = v * g.sy;
  return [s.ox + (g.x + px * Math.cos(a) - py * Math.sin(a)) * s.k, s.oy + (g.y + px * Math.sin(a) + py * Math.cos(a)) * s.k];
}

/** El encuadre que se le pide a la página del avatar (que ocupa toda la pantalla): pantalla = centro + (x, y) + modelo × escala. */
export function encuadreAvatar(capa, s) {
  return { escala: capa.escala * s.k, x: s.ox + capa.x * s.k - s.ancho / 2, y: s.oy + capa.y * s.k - s.alto / 2 };
}

/**
 * Quita el color de `croma` de unos pixeles RGBA, en su lugar. Las mismas cuentas que el filtro «Chroma Key» de
 * OBS: distancia en el plano de color (Cb, Cr), máscara con exponente 1.5 y desaturado del reflejo.
 */
export function quitarColor(pixeles, croma) {
  const uv = (r, g, b) => [-0.100644 * r - 0.338572 * g + 0.439216 * b + 0.501961, 0.439216 * r - 0.398942 * g - 0.040274 * b + 0.501961];
  const n = parseInt(croma.color.slice(1), 16);
  const [ku, kv] = uv(((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255);
  const tope = (v) => Math.min(1, Math.max(0, v));
  for (let i = 0; i < pixeles.length; i += 4) {
    const r = pixeles[i] / 255, g = pixeles[i + 1] / 255, b = pixeles[i + 2] / 255;
    const [u, v] = uv(r, g, b);
    const base = Math.hypot(u - ku, v - kv) - croma.similitud;
    const mascara = tope(base / croma.suavidad) ** 1.5;
    const reflejo = tope(base / croma.derrame) ** 1.5;
    const gris = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    pixeles[i] = (gris * (1 - reflejo) + r * reflejo) * 255;
    pixeles[i + 1] = (gris * (1 - reflejo) + g * reflejo) * 255;
    pixeles[i + 2] = (gris * (1 - reflejo) + b * reflejo) * 255;
    pixeles[i + 3] = pixeles[i + 3] * mascara;
  }
  return pixeles;
}

/** La pista que sigue: en orden, o al azar sin repetir la que acaba de sonar. `actual` -1 = la primera. */
export function siguientePista(total, actual, azar, rnd = Math.random) {
  if (total <= 1) return 0;
  if (!azar) return (actual + 1) % total;
  if (actual < 0) return Math.min(total - 1, Math.floor(rnd() * total));
  const i = Math.min(total - 2, Math.floor(rnd() * (total - 1)));
  return i >= actual ? i + 1 : i;
}

/** El volumen en el momento `ahora` de una rampa de `desde` a `hacia` que empezó en `inicio` y dura `ms`. */
export function rampa(desde, hacia, inicio, ms, ahora) {
  const p = ms > 0 ? Math.min(1, Math.max(0, (ahora - inicio) / ms)) : 1;
  return p >= 1 ? hacia : desde + (hacia - desde) * p;
}

export const esVideo = (url) => /\.(webm|mp4)(\?|$)/i.test(url);
