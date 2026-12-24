# Deep-Live-Cam (https://github.com/hacksider/Deep-Live-Cam) as a browser desktop.
#
# The app is a PySide6 GUI, so the container runs a virtual X display (Xvfb +
# fluxbox) and exposes it through noVNC. filebrowser sits next to it for moving
# source/target media in and results out. nginx is the single HTTP entrypoint:
#   /         -> noVNC (websockify on 127.0.0.1:6080, x11vnc on 127.0.0.1:5900)
#   /files/   -> filebrowser (127.0.0.1:8081)
# Everything listens on loopback except nginx :8080; Authentik gates the route.
#
# CUDA: node-50 runs driver 580 (CUDA 13.0). onnxruntime-gpu 1.30 and the cu132
# torch wheels rely on CUDA minor-version compatibility on that driver.
FROM nvidia/cuda:13.5.1-cudnn-runtime-ubuntu24.04@sha256:a655819abc3a2bc27eeecc98cab0afb8f0bcca70bdf4a2fdad47d91430d740dc

ARG DLC_COMMIT=813910c33ee3a16b4065544c95369ad75c16e24f
ARG FILEBROWSER_VERSION=v2.63.23

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    QT_X11_NO_MITSHM=1 \
    DISPLAY=:1 \
    DLC_SCREEN=1920x1080x24

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip python3-dev build-essential git ca-certificates curl ffmpeg \
      xvfb x11-utils x11vnc fluxbox novnc websockify nginx supervisor xterm \
      fonts-dejavu-core libgl1 libegl1 libglib2.0-0 libfontconfig1 libdbus-1-3 \
      libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 \
      libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 \
      libxcb-xfixes0 libxcb-xkb1 libxrender1 libxi6 libsm6 libice6 \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL "https://github.com/filebrowser/filebrowser/releases/download/${FILEBROWSER_VERSION}/linux-amd64-filebrowser.tar.gz" \
      | tar -xz -C /usr/local/bin filebrowser \
    && filebrowser version

RUN git clone https://github.com/hacksider/Deep-Live-Cam.git /app \
    && git -C /app checkout "${DLC_COMMIT}" \
    && rm -rf /app/.git

RUN python3 -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

# requirements.txt lists both opencv-python and opencv-python-headless; the GUI is
# Qt (PySide6), so keep the headless build only to avoid two cv2 packages fighting
# over the same import and pulling a second Qt.
RUN sed -i '/^opencv-python==/d' /app/requirements.txt \
    && pip install -r /app/requirements.txt -r /app/requirements-cuda.txt \
    && python -c "import onnxruntime as o; print(o.__version__, o.get_available_providers())" \
    && python -c "import cv2, PySide6, insightface; print('imports ok')"

RUN (userdel -r ubuntu 2>/dev/null || true) \
    && useradd -m -u 1000 -s /bin/bash dlc \
    && mkdir -p /data /var/lib/nginx /var/log/nginx /run/nginx \
    && chown -R dlc:dlc /data /var/lib/nginx /var/log/nginx /run/nginx /app

COPY --chmod=0644 nginx.conf /etc/nginx/nginx.conf
COPY --chmod=0644 supervisord.conf /etc/supervisor/supervisord.conf
COPY --chmod=0755 entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --chmod=0755 run-dlc.sh /usr/local/bin/run-dlc.sh

USER 1000
WORKDIR /app
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
