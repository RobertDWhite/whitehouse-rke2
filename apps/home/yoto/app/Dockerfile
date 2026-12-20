FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data
WORKDIR /app
COPY requirements.txt .
# Pick up Debian security fixes, install deps, then drop pip/setuptools (and
# their vendored libraries) from the runtime image.
RUN apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir -r requirements.txt \
 && pip uninstall -y pip setuptools wheel || true \
 && useradd -u 1000 -m app
COPY yoto_hub ./yoto_hub
USER 1000
EXPOSE 8080
CMD ["uvicorn", "yoto_hub.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
