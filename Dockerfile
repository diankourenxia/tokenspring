FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TOKENSPRING_DATA_DIR=/data

WORKDIR /app

COPY *.py *.html ./
COPY providers ./providers
COPY recipes ./recipes
COPY scripts ./scripts
COPY sdk ./sdk

RUN useradd --create-home --shell /bin/sh tokenspring \
    && mkdir -p /data \
    && chown -R tokenspring:tokenspring /app /data

USER tokenspring

EXPOSE 8789

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8789/health', timeout=3)" || exit 1

VOLUME ["/data"]

CMD ["python3", "serve.py", "--host", "0.0.0.0", "--port", "8789"]
