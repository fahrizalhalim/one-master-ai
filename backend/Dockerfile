FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libreoffice-writer ffmpeg poppler-utils tesseract-ocr tesseract-ocr-ind tesseract-ocr-eng \
       libreoffice-calc \
       libreoffice-impress \
       fonts-liberation \
       fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p storage \
    && useradd --create-home --uid 1001 appuser \
    && chown -R appuser:appuser /app

ENV HOME=/home/appuser

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
