# vtshow · pod de stream (hito 2): Xvfb + PulseAudio + Chromium en kiosco + FFmpeg, todo en un contenedor.
# Construir desde la raíz del repo:  docker build -f despliegue/pod/Dockerfile -t vtshow-pod .
# BASE permite tomar la misma imagen oficial de un espejo si Docker Hub falla (como en despliegue/Dockerfile).
ARG BASE=python:3.12-slim-bookworm
FROM ${BASE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    LANG=es_MX.UTF-8

# xvfb: la pantalla virtual · x11-utils: xdpyinfo, para saber que ya mide lo pedido
# pulseaudio(+utils): el sumidero de audio virtual · chromium: el kiosco · ffmpeg: captura, x264, AAC, ffprobe
# fonts-*: sin ellas el texto de la escena sale en cuadritos · tini: cierra bien las señales y recoge zombis
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      xvfb x11-utils pulseaudio pulseaudio-utils chromium ffmpeg \
      fonts-liberation fonts-noto-color-emoji tini procps ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Sin root: PulseAudio no arranca como root, y Chromium en kiosco tampoco tiene por qué.
RUN useradd --create-home --uid 1000 vtshow \
 && mkdir -p /run/vtshow /medicion /corte /tmp/.X11-unix \
 && chown vtshow:vtshow /run/vtshow /medicion /corte \
 && chmod 1777 /tmp/.X11-unix

WORKDIR /app
COPY pyproject.toml ./
COPY vtshow ./vtshow
RUN pip install --no-cache-dir .

USER vtshow
ENV HOME=/home/vtshow \
    VTSHOW_POD_EJECUCION=/run/vtshow

# Cada 60 s, no cada 30: cada llamada gasta ~0.5 s de CPU y esa CPU cuenta en la medición del pod.
HEALTHCHECK --interval=60s --timeout=10s --start-period=90s --retries=3 CMD ["vtshow", "pod", "salud"]

ENTRYPOINT ["tini", "--"]
CMD ["vtshow", "pod", "servir"]
