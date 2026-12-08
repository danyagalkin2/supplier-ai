FROM node:22-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build
FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng poppler-utils unar && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend backend
COPY evaluation evaluation
COPY scripts scripts
COPY demo/manifest.json demo/manifest.json
COPY alembic.ini .
COPY --from=ui /ui/dist frontend/dist
CMD ["sh","-ec","python -m scripts.admin --init && python -m scripts.prepare_data && python -m scripts.bootstrap demo && python -m scripts.bootstrap benchmark && python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8765"]
