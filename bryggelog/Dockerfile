FROM python:3.13-alpine

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    PORT=8099 \
    ALLOWED_CLIENT=172.30.32.2

WORKDIR /app
COPY app/ /app/

CMD ["python3", "/app/server.py"]
