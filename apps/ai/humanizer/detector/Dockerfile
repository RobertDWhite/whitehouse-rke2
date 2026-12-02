FROM pytorch/pytorch:2.14.1-cuda13.0-cudnn9-runtime
ENV PIP_NO_CACHE_DIR=1 PIP_BREAK_SYSTEM_PACKAGES=1 HF_HOME=/models HF_HUB_DISABLE_TELEMETRY=1 PYTHONUNBUFFERED=1
RUN pip install "transformers==5.25.0" "fastapi==0.165.0" "uvicorn==0.55.0" sentencepiece protobuf
# Bake the weights in: node-50 has no persistent storage and pods should not
# depend on the HF Hub at start.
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
