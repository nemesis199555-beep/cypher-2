FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend
RUN useradd --system --uid 10001 --create-home cypher \
    && mkdir -p /data \
    && chown -R cypher:cypher /app /data

# Railway mounts persistent volumes after image creation; the start command
# fixes the mounted directory ownership before dropping privileges to cypher.
EXPOSE 8000

CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
