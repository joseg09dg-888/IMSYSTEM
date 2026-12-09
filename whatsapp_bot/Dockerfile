FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

# Forma shell a proposito: ${PORT} se expande en tiempo de ejecucion (Railway lo
# asigna por variable de entorno; si se deja fijo el contenedor nunca recibe trafico).
CMD uvicorn agent.main:app --host 0.0.0.0 --port ${PORT:-8000}
