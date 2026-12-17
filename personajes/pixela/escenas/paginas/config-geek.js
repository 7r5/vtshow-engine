// =============================================================
//  Estudio · configuración de las escenas «terminal cute»
//  Aquí se cambian textos, redes, imágenes y tiempos sin tocar
//  el HTML. Las páginas de esta carpeta leen este objeto.
// =============================================================
window.ESTUDIO_GEEK = {
  // Cuenta regresiva: minutos por defecto (la URL manda: ?min=3, ?min=0&sec=45)
  countdownMinutes: 5,

  // YA COMENZAMOS — objetivo FIJO de reloj (orden del manager, 2026-11-29):
  // la pantalla siempre muestra los minutos que faltan para esta hora
  // local de HOY, no importa a qué hora se prenda. Al llegar, «¡ya casi!».
  // La URL ?min= sigue mandando para pruebas/demo (modo relativo viejo).
  horaInicio: "19:05",
  ventanaCuentaMinutos: 60, // ventana para barra/bitácora: 60 min antes = 0%

  // Splash arts del visor. Agrega más en la carpeta splash/ y ponlos aquí.
  // «nombre» es lo que se ve en la barra de título de la ventana.
  splash: [
    { file: "splash/01-concierto.webp", nombre: "concierto.png" }
  ],
  splashSegundos: 14, // cuánto dura cada imagen

  // Bitácora de la terminal: cada línea aparece cuando la cuenta
  // lleva ese porcentaje (0 = al inicio, 1 = al llegar a cero).
  bitacora: [
    { en: 0.00, texto: "cargando el cartucho de hoy", fin: "✧" },
    { en: 0.06, texto: "despertando a pixela", fin: "♡" },
    { en: 0.18, texto: "peinando a nube", fin: "♡" },
    { en: 0.36, texto: "calentando el chat", fin: "♡" },
    { en: 0.54, texto: "afinando el micro", fin: "♪" },
    { en: 0.72, texto: "escondiendo los bugs", fin: "shh" },
    { en: 0.88, texto: "poniendo música bonita", fin: "♪" },
    { en: 1.00, texto: "todo listo", fin: "٩(◕‿◕)۶" }
  ],

  // Comentarios que se van escribiendo abajo de la bitácora
  comentarios: [
    "¿desde dónde nos ven? escríbanlo en el chat",
    "hoy: platicamos con el chat y jugamos",
    "reglas: buena onda, sin spam, sin links raros",
    "ya estamos listas... creo",
    "si quieren apoyar: follow aquí y en instagram ♡"
  ],
  comentarioSegundos: 18,

  // ---------- BRB (volvemos.html) ----------
  brbSegundos: 180, // lo que tarda la batería en llenarse (la URL manda: ?seg=120)
  bitacoraBRB: [
    { en: 0.00, texto: "guardando la partida", fin: "✧" },
    { en: 0.15, texto: "yendo por agüita", fin: "♡" },
    { en: 0.40, texto: "estirando las piernas", fin: "♡" },
    { en: 0.65, texto: "regresando a la silla", fin: "♡" },
    { en: 0.90, texto: "acomodando el micro", fin: "♪" },
    { en: 1.00, texto: "lista para seguir", fin: "٩(◕‿◕)۶" }
  ],
  comentariosBRB: [
    "no se vayan, es una pausa cortita",
    "platiquen tantito en el chat ♡",
    "¿qué hacemos al volver? escríbanlo",
    "si alguien nuevo llegó: ¡bienvenidx!"
  ],

  // ---------- DIFICULTADES ----------
  pasosDificultades: [
    "reiniciando cables",
    "soplándole al cartucho",
    "buscando el bug",
    "llamando a nube para que ayude",
    "apagando y prendiendo",
    "revisando que no sea el wifi"
  ],

  // ---------- MODO GAMER ----------
  comentariosGamer: [
    "¿qué juego sigue? escríbanlo en el chat",
    "si me ven perder, no vieron nada",
    "los subs, raids y bits salen aquí ♡",
    "gg, aunque todavía no termine"
  ],

  // ---------- GRACIAS ----------
  comentariosGracias: [
    "gracias a todos los que pasaron por el chat ♡",
    "nos vemos en el próximo stream",
    "síguenos para enterarte cuándo volvemos"
  ],

  // Redes de la barra de estado (rotan por grupos)
  redes: [
    { quien: "pixela", etiqueta: "pixela", items: [
      { red: "twitch", valor: "pixela_canal" },
      { red: "youtube", valor: "@soypixela_canal" },
      { red: "instagram", valor: "@pixela.canal" } ] },
    { quien: "nube", etiqueta: "nube", items: [
      { red: "twitch", valor: "nubecanal" },
      { red: "youtube", valor: "@soy.nubecanal" },
      { red: "instagram", valor: "@soy.nube.canal" } ] },
    { quien: "oro", etiqueta: "canales", items: [
      { red: "youtube", valor: "Programa de ejemplo @BitABitPixelaYNube" },
      { red: "youtube", valor: "Canal de ejemplo @canal-ejemplo" } ] }
  ],
  redesSegundos: 8
};
