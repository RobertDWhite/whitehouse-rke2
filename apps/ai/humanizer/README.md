# Humanizer

A self-hosted take on Scribbr's "AI humanizer" at <https://humanize.internal.white.fm> (internal only).

Paste text, pick a mode (Standard, Academic, Casual, Simple, Keep my voice) and a strength, and the page rewrites it so it reads as human-written. Changed words show in red (new wording) or purple (moved). Click any word to get context-aware alternatives or to rephrase its sentence. Undo, copy and Re-humanize are in the footer.

## Detector

Both panels show **AI %** from `humanizer-detector` (`detector/app.py`, `25-detector.yaml`). It's a logistic ensemble of three open trained classifiers, running on a time-sliced GPU slot on the DGX Spark (GB10, node-10; on the RTX 5090 on node-50 until 2026-12-17):

| model | base | notes |
|---|---|---|
| `fakespot-ai/roberta-base-ai-text-detection-v1` | RoBERTa-base | Mozilla |
| `desklib/ai-text-detector-v1.01` | DeBERTa-v3-large | trained on RAID |
| `ShantanuT01/vanguard-ai-text-detector` | ModernBERT-large | 2nd place, PAN-CLEF 2026 |

p = σ(0.296·logit(fakespot) + 0.165·logit(desklib) + 0.112·logit(vanguard) − 0.554). The intercept is shifted so that **p = 0.5 sits at a 3% false-positive rate** on human text.

Calibration and evaluation used 5-fold CV on 547 texts:
- pre-2020 human writing: HN comments, OpenAlex abstracts, RAID human news/books/abstracts
- RAID GPT-4/ChatGPT/GPT-3/Llama/Mistral/Cohere/MPT, with and without paraphrase attacks
- qwen and Claude-style text
- humanizer rewrites (adversarial augmentation)

Results:
- 96% of plain AI text caught, including 100% of GPT-4
- 96% of humanizer rewrites caught
- AUROC 0.995

The first version of this page used qwen-flash perplexity (logprobs). It caught 4 of 30 GPT-4 samples and 0 of 16 of its own rewrites, because the rewriter had been tuned against it.

Sentences are shaded by leave-one-out: how much the chunk's P(AI) drops when that sentence is removed.

## Rewriting

1. Text is split into chunks of about 280 words on paragraph boundaries, with up to 3 chunks processed in parallel.
2. For each chunk, qwen-flash (`/api/chat`, thinking off, temperature 1.1–1.4 with top_k; vLLM rejects `min_p` under speculative decoding) writes 2/3/4 full rewrites (light/medium/strong). The detector picks the lowest-scoring one.
3. Medium and strong then polish the chunk: they rewrite the sentences with the largest leave-one-out drop first, 3 alternatives each, and keep a change only if the chunk's P(AI) goes down. This stops below 25%, with 1 or 2 rounds.

In testing, best-of-4 plus one polish round took 12/12 GPT-4/ChatGPT/qwen texts from 0.99 to a median of 0.11, with none flagged. A held-out detector (vanguard) still caught those outputs, which is why vanguard is now part of the ensemble. Commercial detectors use their own models, so a low score here is strong evidence, not a guarantee.

## Layout

- `src/index.html` / `src/nginx.conf`: the page and nginx, generated into a ConfigMap. Editing either rolls the pod. nginx proxies only `POST /api/chat` (qwen-flash chat completions) and `POST /api/detect` (the detector).
- `detector/`: the FastAPI service and Dockerfile. Weights are baked into the image so the pod does not depend on the Hub at start. Since 0.2.0 the image is built on `python:3.12-slim` with PyTorch's cu130 wheels (the `pytorch/pytorch` base is amd64-only). Build it in-cluster on node-10 and push straight to the registry service; the image is about 9 GB:
  `docker buildx build --builder <k8s builder> --platform linux/arm64 --provenance=false --output "type=image,name=registry.registry.svc.cluster.local:5000/humanizer-detector:<ver>,push=true,registry.insecure=true" .`
  Then pin `newTag` and `digest` in `kustomization.yaml`. Get the digest with `curl -I` against `registry.internal.white.fm/v2/humanizer-detector/manifests/<ver>`.
- Text never leaves the cluster. The page keeps your last input in `localStorage`.
