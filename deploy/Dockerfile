# CHA-BAGAN OPS AI - one image for the API instances and the worker.
FROM node:20-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends git curl && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 chabagan
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ backend/
COPY config/ config/
COPY fixtures/ fixtures/
COPY VERSION .
COPY --from=ui /ui/dist frontend/dist
RUN mkdir -p var && chown -R chabagan var
USER chabagan
EXPOSE 8001
HEALTHCHECK --interval=10s --timeout=3s CMD curl -fs http://127.0.0.1:${PORT:-8001}/healthz || exit 1
CMD ["sh", "-c", "uvicorn backend.api.main:app --host 0.0.0.0 --port ${PORT:-8001}"]
