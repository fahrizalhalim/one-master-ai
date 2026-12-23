FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libreoffice-writer ffmpeg poppler-utils tesseract-ocr tesseract-ocr-ind tesseract-ocr-eng p7zip-full \
       libreoffice-calc \
       libreoffice-impress \
       fonts-liberation \
       fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir -r requirements.txt

# E19: bake model embedding neural ke image agar runtime offline &
# aman di rootfs read_only (B8). Cache dibaca dari RAG_EMBEDDING_CACHE_DIR.
RUN python3 -c "from fastembed import TextEmbedding; TextEmbedding(model_name='sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', cache_dir='/app/models/fastembed')" \
    && chmod -R a+rX /app/models

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini

RUN mkdir -p storage \
    && useradd --create-home --uid 1001 appuser \
    && chown -R appuser:appuser /app

ENV HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    RAG_EMBEDDING_CACHE_DIR=/app/models/fastembed \
    HF_HUB_OFFLINE=1

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
