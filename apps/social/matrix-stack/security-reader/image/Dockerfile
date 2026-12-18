FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# Pull current Debian security updates on top of the base.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
# --only-binary: every dependency ships cp314 manylinux wheels; no compiler in the image.
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt

COPY reader.py inbox.py ./
RUN printf '#!/bin/sh\nexec python /app/inbox.py "$@"\n' > /usr/local/bin/security-inbox \
 && chmod 755 /usr/local/bin/security-inbox

USER 10000:10000
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python", "/app/reader.py"]
