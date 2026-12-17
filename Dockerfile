FROM python:3.11-slim-bookworm

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY alyvion ./alyvion
COPY templates ./templates
COPY static ./static

ENV ALYVION_TLS=0 \
    ALYVION_WEB_HOST=0.0.0.0 \
    ALYVION_WEB_PORT=5080 \
    ALYVION_GRPC_PORT=5050 \
    ALYVION_DATA_DIR=/data \
    PYTHONUNBUFFERED=1

EXPOSE 5080 5050
CMD ["python", "-m", "alyvion"]
