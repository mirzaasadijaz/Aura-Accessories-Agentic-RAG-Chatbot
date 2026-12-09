FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    CHROMA_DIR=/app/storage/chroma_db \
    MEMORY_DB_PATH=/app/storage/chat_memory.db

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Download Chroma's ONNX embedding model at build time so the container starts offline.
RUN python -c "from chromadb.utils.embedding_functions import DefaultEmbeddingFunction as E; E()(['warm up'])"

COPY aura ./aura
COPY data ./data
COPY static ./static
COPY scripts ./scripts
COPY main.py .

RUN useradd --create-home --uid 1000 aura \
    && mkdir -p /app/storage \
    && cp -r /root/.cache /home/aura/.cache \
    && chown -R aura:aura /app /home/aura/.cache
USER aura

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/health', timeout=4)"

# One worker: rate limits, sessions and the token budget are in-process memory.
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
