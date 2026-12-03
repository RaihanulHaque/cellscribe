FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LIBRETHINKERAGENT_DB=/data/librethinkeragent.db

WORKDIR /app

RUN useradd --create-home --shell /usr/sbin/nologin librethinkeragent \
    && mkdir -p /data \
    && chown -R librethinkeragent:librethinkeragent /data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py store.py transcripts.py packager.py patches.py mailpack.py setup-pc.sh admin.html revoked.html requests.html conversation.html logs.html admin.css admin.js ./
COPY brand/logo.svg brand/logo_64.png ./
COPY brand ./brand
COPY extension ./extension
COPY thunderbird ./thunderbird

USER librethinkeragent

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=4).status==200 else 1)"

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
