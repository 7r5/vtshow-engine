// Lo común de las pruebas del avatar: el motor (o su versión mutada, con VTSHOW_MOTOR) y un modelo de prueba.
import { pathToFileURL } from "node:url";
import path from "node:path";
import { fileURLToPath } from "node:url";

const aqui = path.dirname(fileURLToPath(import.meta.url));
export const RUTA_MOTOR = process.env.VTSHOW_MOTOR ?? path.join(aqui, "..", "..", "vtshow", "avatar", "web", "motor.js");
export const M = await import(pathToFileURL(RUTA_MOTOR).href);

const mov = (tipo = "Wobble", xa = 10, xf = 0.5, ya = 9, yf = 0.6) => ({ tipo, x_amp: xa, x_frec: xf, y_amp: ya, y_frec: yf });
const capa = (nombre, se_ve, z, extra = {}) => ({
  imagen: `capas/${nombre}.png`, nombre, centro: [0, 0], tamano: [100, 200], z, se_ve, cuadros: 1, fps: 1, ...extra,
});

/** Un modelo chico con la forma de avatar_capas.json: feliz (boca cerrada/abierta) y bailando (hoja de 4 cuadros + sombrero). */
export function capasDePrueba() {
  return {
    formato: 1, version_remix: "x", boca: { sensibilidad: 3, volumen_limite: 0.4, retardo: 1 },
    estados: [
      { indice: 0, nombre: "feliz", animada: false, movimiento: { callada: mov(), hablando: mov("Wobble", 4, 1, 3, 1) },
        capas: [capa("feliz-cuerpo", "siempre", 0), capa("feliz-cerrada", "callada", 1, { centro: [0, 50], tamano: [40, 20] }),
          capa("feliz-abierta", "hablando", 1, { centro: [0, 50], tamano: [40, 40] })] },
      { indice: 1, nombre: "bailando", animada: true, movimiento: { callada: mov("None", 0, 0, 0, 0), hablando: mov("None", 0, 0, 0, 0) },
        capas: [capa("bailando-hoja", "siempre", 0, { cuadros: 4, fps: 2, tamano: [50, 200], centro: [10, -5] }),
          capa("bailando-sombrero", "siempre", 3, { centro: [0, -120], tamano: [120, 60] })] },
      { indice: 2, nombre: "charro", animada: false, movimiento: { callada: mov("Wobble", 0, 0, 0, 0), hablando: mov("Wobble", 0, 0, 0, 0) },
        capas: [capa("charro-cuerpo", "siempre", 0)] },
    ],
    imagenes_sin_uso: [], avisos: [],
  };
}

export const CONFIG = { estados: ["feliz", "bailando", "charro"], base: "feliz" };
export const modeloDePrueba = () => M.crearModelo(capasDePrueba(), CONFIG);

export function planDePrueba(extra = {}) {
  const sha = "a".repeat(64);
  return {
    cancion_id: 1, titulo: "Prueba", mezcla: "canciones/c1.mp3", mezcla_sha256: sha,
    guia: "canciones/c1-guia.wav", guia_sha256: sha, guia_adelanto_ms: 630, boca_por: "guia", duracion_ms: 60000,
    letra: [{ n: 1, inicio_ms: 2000, fin_ms: 6000, texto: "uno" }, { n: 2, inicio_ms: 8000, fin_ms: 12000, texto: "dos" }],
    expresiones: [{ desde_ms: 0, expresion: "bailando" }, { desde_ms: 14000, expresion: "charro" }, { desde_ms: 28000, expresion: "bailando" }],
    balanceo: { bpm: 96, desfase_ms: 120, perfiles: { bailando: { amplitud_px: 10, rebote_px: 4, golpes_por_tiempo: 1 },
      charro: { amplitud_px: 16, rebote_px: 6, golpes_por_tiempo: 2 } } },
    genero: "ranchera", fin_sostenido_ms: 2000, deriva_maxima_ms: 80, expresion_final: "feliz", ...extra,
  };
}
