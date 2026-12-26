FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UNITOK_DATA=/state UNITOK_JOBS=/jobs
COPY deploy/python.lock /app/python.lock
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r python.lock
FROM base AS media
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libheif-examples && rm -rf /var/lib/apt/lists/*
COPY --chown=10010:10010 server/worker.py /app/worker.py
USER 10010:10010
CMD ["python","worker.py"]
FROM base AS app
COPY --chown=10010:10010 server/ /app/server/
COPY --chown=10010:10010 web/ /app/web/
COPY --chown=10010:10010 samples/ /app/samples/
USER 10010:10010
CMD ["python","-m","uvicorn","server.main:app","--host","127.0.0.1","--port","8080","--no-access-log"]
