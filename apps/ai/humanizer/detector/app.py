"""AI-text detector: an ensemble of three open classifiers.

POST /detect {"texts": [...]} -> {"results": [{"p", "fakespot", "desklib", "vanguard"}]}

p is a calibrated P(AI). 0.5 is the 3%-false-positive point on the
calibration set (pre-2020 human writing vs. GPT-4/ChatGPT/Llama/Mistral/
Cohere/Qwen/Claude-style output plus humanizer rewrites).
"""
import math
import os
import threading

import torch
import torch.nn as nn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from transformers import (AutoConfig, AutoModel, AutoModelForSequenceClassification,
                          AutoTokenizer, PreTrainedModel)

DEV = "cuda" if torch.cuda.is_available() else "cpu"
DTYPE = torch.float16 if DEV == "cuda" else torch.float32
FAKESPOT = "fakespot-ai/roberta-base-ai-text-detection-v1"
DESKLIB = "desklib/ai-text-detector-v1.01"
VANGUARD = "ShantanuT01/vanguard-ai-text-detector"

# Logistic ensemble on per-model logits (fit with 5-fold CV, adversarially
# augmented with humanizer outputs). Intercept shifted so p=0.5 sits at 3% FPR.
W_FK, W_DK, W_VG, BIAS = 0.296, 0.165, 0.112, -0.554


class Desklib(PreTrainedModel):
    """desklib's custom head: mean-pooled DeBERTa-v3-large + linear."""
    config_class = AutoConfig

    def __init__(self, config):
        super().__init__(config)
        self.model = AutoModel.from_config(config)
        self.classifier = nn.Linear(config.hidden_size, 1)
        self.post_init()

    def forward(self, input_ids, attention_mask=None, **_):
        h = self.model(input_ids, attention_mask=attention_mask)[0]
        m = attention_mask.unsqueeze(-1).to(h.dtype)
        return self.classifier((h * m).sum(1) / m.sum(1).clamp(min=1e-9))


def load():
    ft = AutoTokenizer.from_pretrained(FAKESPOT)
    fm = AutoModelForSequenceClassification.from_pretrained(FAKESPOT, dtype=DTYPE).to(DEV).eval()
    dt = AutoTokenizer.from_pretrained(DESKLIB)
    dm = Desklib.from_pretrained(DESKLIB, dtype=DTYPE).to(DEV).eval()
    vt = AutoTokenizer.from_pretrained(VANGUARD)
    vm = AutoModelForSequenceClassification.from_pretrained(VANGUARD, dtype=DTYPE).to(DEV).eval()
    return ft, fm, dt, dm, vt, vm


FT, FM, DT, DM, VT, VM = load()
LOCK = threading.Lock()
BATCH = int(os.environ.get("BATCH", "16"))


def logit(p):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


@torch.inference_mode()
def score(texts):
    out = []
    for i in range(0, len(texts), BATCH):
        b = texts[i:i + BATCH]
        e = FT(b, truncation=True, max_length=512, padding=True, return_tensors="pt").to(DEV)
        pf = torch.softmax(FM(**e).logits.float(), -1)[:, 1].tolist()
        e = DT(b, truncation=True, max_length=768, padding=True, return_tensors="pt").to(DEV)
        e.pop("token_type_ids", None)
        pd = torch.sigmoid(DM(**e).float())[:, 0].tolist()
        e = VT(b, truncation=True, max_length=1024, padding=True, return_tensors="pt").to(DEV)
        pv = torch.sigmoid(VM(**e).logits.float())[:, 0].tolist()
        for f, d, v in zip(pf, pd, pv):
            z = W_FK * logit(f) + W_DK * logit(d) + W_VG * logit(v) + BIAS
            out.append({"p": 1 / (1 + math.exp(-z)), "fakespot": f, "desklib": d, "vanguard": v})
    return out


class Req(BaseModel):
    texts: list[str] = Field(..., min_length=1, max_length=64)


app = FastAPI()


@app.get("/healthz")
def healthz():
    return {"ok": True, "device": DEV}


@app.post("/detect")
def detect(req: Req):
    if any(len(t) > 20000 for t in req.texts):
        raise HTTPException(413, "text too long (20k chars max per item)")
    with LOCK:
        return {"results": score([t if t.strip() else "." for t in req.texts])}
