# Stage 1: build Vite + React frontend
FROM node:24-slim AS frontend-builder

WORKDIR /src/web
RUN corepack enable

COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY web/ ./
RUN pnpm build

# Stage 2: Python runtime hosting FastAPI + SQLite + built SPA
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    DATABASE_URL=sqlite:////data/inventory.db \
    STATIC_DIR=/app/web/dist \
    TZ=Asia/Shanghai

WORKDIR /app/api

COPY api/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY api/ /app/api/
COPY --from=frontend-builder /src/web/dist /app/web/dist
COPY deploy/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh && mkdir -p /data

EXPOSE 8102

ENTRYPOINT ["/app/entrypoint.sh"]
