# speaches with a CUDA-enabled CTranslate2 for the GB10 (arm64, sm_121).
#
# Upstream's arm64 speaches image installs the PyPI ctranslate2 wheel, which is
# built without CUDA on aarch64 ("This CTranslate2 package was not compiled with
# CUDA support"). This image keeps upstream's speaches build and replaces only
# CTranslate2: the C++ library is compiled against the same CUDA 12.9 / cuDNN 9
# userspace the upstream image ships, and the Python binding is compiled
# against the image's own venv interpreter.
#
# Build (arm64 only; see README.md):
#   docker buildx build --platform linux/arm64 --push \
#     -t registry.internal.white.fm/speaches:0.8.3-cuda-ct2-4.9.4-sm121 images/speaches-cuda-arm64

ARG SPEACHES_IMAGE=ghcr.io/speaches-ai/speaches:0.8.3-cuda@sha256:9abc6968a883e77ead9286c38a6ccf3139dcad518b783deeebb7be2ced50e972
ARG CUDA_DEVEL_IMAGE=nvidia/cuda:13.5.1-cudnn-devel-ubuntu24.04@sha256:4911635169eb95f61de7336c29d8cef4990505b423491c45c0a6c3518d8c37ef
ARG CT2_VERSION=4.9.4
# GB10 is compute capability 12.1; CUDA 12.9 is the first toolkit that targets it.
ARG CUDA_ARCHS=121
# nvcc on the builder pod: keep parallelism modest so it fits the pod's memory.
ARG JOBS=6

# ---------------------------------------------------------------- libctranslate2
FROM ${CUDA_DEVEL_IMAGE} AS ct2
ARG CT2_VERSION
ARG CUDA_ARCHS
ARG JOBS
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      git cmake ninja-build g++ libopenblas-dev ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch v${CT2_VERSION} --recursive --shallow-submodules \
      https://github.com/OpenNMT/CTranslate2.git /src
WORKDIR /src/build
# CUDA_DYNAMIC_LOADING: cuBLAS is dlopen'ed at run time from the runtime image's
# CUDA libraries. Ruy (int8) and OpenBLAS (fp32) cover the CPU fallback.
RUN cmake -G Ninja .. \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX=/opt/ct2 \
      -DBUILD_CLI=OFF \
      -DWITH_MKL=OFF -DWITH_OPENBLAS=ON -DWITH_RUY=ON -DOPENMP_RUNTIME=COMP \
      -DWITH_CUDA=ON -DWITH_CUDNN=ON -DCUDA_DYNAMIC_LOADING=ON \
      -DCMAKE_CUDA_ARCHITECTURES="${CUDA_ARCHS}" \
      -DCMAKE_CUDA_FLAGS="-Xfatbin=-compress-all" \
 && ninja -j${JOBS} install

# ---------------------------------------------------------------- python binding
FROM ${SPEACHES_IMAGE} AS wheel
ARG CT2_VERSION
USER root
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends g++ git ca-certificates python3-dev \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ct2 /opt/ct2 /opt/ct2
RUN git clone --depth 1 --branch v${CT2_VERSION} https://github.com/OpenNMT/CTranslate2.git /src
WORKDIR /src/python
# Build with the same interpreter the speaches venv runs.
RUN PY="$(/home/ubuntu/speaches/.venv/bin/python -c 'import sys; print(sys.executable)')" \
 && uv venv --python "$PY" /tmp/build \
 && uv pip install --python /tmp/build/bin/python "pybind11>=2.10" setuptools wheel \
 && CTRANSLATE2_ROOT=/opt/ct2 /tmp/build/bin/python setup.py bdist_wheel -d /wheels

# ---------------------------------------------------------------- runtime
FROM ${SPEACHES_IMAGE}
USER root
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libopenblas0-pthread libgomp1 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ct2 /opt/ct2/lib/ /usr/local/lib/
RUN ldconfig
COPY --from=wheel /wheels /tmp/wheels
USER ubuntu
RUN uv pip install --no-cache --python /home/ubuntu/speaches/.venv/bin/python --no-deps --reinstall /tmp/wheels/ctranslate2-*.whl \
 && /home/ubuntu/speaches/.venv/bin/python -c "import ctranslate2; print('ctranslate2', ctranslate2.__version__)"
USER root
RUN rm -rf /tmp/wheels
USER ubuntu
