# vtshow · Núcleo v2
# Construir desde la raíz del repo:  docker build -f despliegue/Dockerfile -t vtshow-nucleo .
# BASE permite tomar la misma imagen oficial de un espejo si Docker Hub falla.
ARG BASE=python:3.12-slim
FROM ${BASE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VTSHOW_DATOS=/datos \
    VTSHOW_PERSONAJES=/app/personajes

RUN useradd --create-home --uid 1000 vtshow
# ffmpeg: la voz de ElevenLabs llega en MP3 (`mp3_44100_128`, #22) y el Núcleo lo decodifica a PCM.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app

COPY pyproject.toml ./
COPY vtshow ./vtshow
RUN pip install --no-cache-dir . \
 && python -c "import sqlite3, sys; v = tuple(map(int, sqlite3.sqlite_version.split('.'))); sys.exit(0 if v >= (3, 38) else 'SQLite >= 3.38 requerido')"
COPY personajes ./personajes

USER vtshow
EXPOSE 8770
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8770/v1/salud', timeout=4).status == 200 else 1)"

CMD ["vtshow", "servir", "--puerto", "8770"]
