FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/.hf_cache \
    BLOOM_MODEL_ID=Jrine/blooms \
    BLOOM_MODEL_DIR=/models/jrine-blooms \
    BLOOM_MODEL_PRELOAD=true \
    BLOOM_DEVICE=cpu

WORKDIR /app

# Minimal system libraries for Pillow/PyMuPDF/psycopg/dlib/socat/build tooling
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    pkg-config \
    libopenblas-dev \
    liblapack-dev \
    libx11-dev \
    libgtk-3-dev \
    libgl1 \
    libglib2.0-0 \
    socat \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-only PyTorch first to keep image size compact and deterministic
COPY backend/requirements-ml.txt /tmp/requirements-ml.txt
RUN pip install --upgrade pip && \
    pip install --index-url https://download.pytorch.org/whl/cpu "torch>=2.2,<3.0" && \
    pip install "transformers>=4.45,<5.0" "safetensors>=0.4" "huggingface-hub>=0.25"

# Install core backend dependencies
COPY backend/requirements.txt /tmp/requirements.txt
RUN grep -viE "^(torch|transformers|safetensors|huggingface-hub)" /tmp/requirements.txt > /tmp/requirements-core.txt && \
    pip install -r /tmp/requirements-core.txt && \
    python -c "import face_recognition, dlib, fastapi, uvicorn, psycopg; print('Backend dependencies verified')"

# Copy backend source & download script (model weights live in persistent volume /models)
COPY backend /app/backend
COPY backend/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN mkdir -p /models/jrine-blooms /app/backend/storage /app/backend/storage_dev && \
    sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && \
    chmod +x /app/backend/scripts/download_bloom_model.py /usr/local/bin/docker-entrypoint.sh

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/model/health || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
# Download model only if missing in persistent volume, then start FastAPI
CMD ["sh", "-c", "python /app/backend/scripts/download_bloom_model.py && uvicorn app.main:app --app-dir /app/backend --host 0.0.0.0 --port 8000"]
