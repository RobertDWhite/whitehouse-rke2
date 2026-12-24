# pytorch/pytorch is amd64-only; PyTorch's cu130 wheels exist for amd64 and
# arm64, so this base builds for node-10 (GB10, aarch64) as well as node-50.
FROM python:3.15-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
ENV PIP_NO_CACHE_DIR=1 PIP_RETRIES=10 PIP_DEFAULT_TIMEOUT=300 PIP_BREAK_SYSTEM_PACKAGES=1 HF_HOME=/models HF_HUB_DISABLE_TELEMETRY=1 PYTHONUNBUFFERED=1
RUN pip install "torch==2.14.1" --index-url https://download.pytorch.org/whl/cu130 \
 && pip install "transformers==5.25.0" "fastapi==0.165.0" "uvicorn==0.55.0" sentencepiece protobuf
# Bake the weights in so pods do not depend on the HF Hub at start.
RUN python -c "from huggingface_hub import snapshot_download as s; \
[s(m, allow_patterns=['*.json','*.safetensors','*.model','*.txt']) for m in \
['fakespot-ai/roberta-base-ai-text-detection-v1','desklib/ai-text-detector-v1.01','ShantanuT01/vanguard-ai-text-detector']]" \
 && chmod -R a+rX /models
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
WORKDIR /app
COPY app.py .
USER 1000
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
