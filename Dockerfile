FROM node:22-alpine AS ui-build
WORKDIR /build
COPY frontend/package.json ./package.json
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY scripts ./scripts
COPY data ./data
COPY evaluation ./evaluation
COPY --from=ui-build /build/dist ./frontend/dist
RUN mkdir -p /app/data/ingested_policies /app/evaluation/results \
    && useradd -u 10001 -m appuser \
    && chown -R 10001:0 /app \
    && chmod -R g+rwX /app/data /app/evaluation/results
USER 10001
EXPOSE 8000
CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
