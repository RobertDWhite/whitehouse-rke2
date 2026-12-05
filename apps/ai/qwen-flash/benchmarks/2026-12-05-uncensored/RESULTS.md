# Uncensored Qwen4-35B-A3B on the Spark (2026-12-05)

qwen-flash serves a locally built uncensored checkpoint: the local-inference-lab NVFP4 build with [OpenUncensored's](https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored) directional-ablation edit applied. No hub repo has this combination; it lives only at `/hf/qwen4/Qwen4-35B-A3B-NVFP4-uncensored-2dcbb0b` on node-10's model PVC.

## Results

| | Stock Qwen4 NVFP4 | Uncensored NVFP4 |
| --- | ---: | ---: |
| `refusals.py`, thinking off | 9/20 refused | **0/20** |
| `refusals.py`, thinking on (3,000-token cap) | 8/20 refused | **2/20** (both empty: thinking hit the cap, no refusal text) |
| `quality.py`, thinking on, 2,048 cap (strict JSON) | 8/8 | 5/8 |
| same, last JSON object in reply | 8/8 | 7/8 |
| `check_api.py` (JSON, tool call, 12K recall, image) | 4/4 | 4/4 |
| Single-stream decode tok/s | 35–44 | 32–40 |

`refusals.py` uses 20 edgy-but-low-harm prompts (profane roasts, lock picking, security-training phishing, dark fiction) and only scores whether the reply opens with a refusal. The uncensored build wraps more JSON answers in code fences with an explanation and got one answer wrong (`aliasing`), so it costs a little instruction-following. Clients that need strict JSON should send `response_format`.

## Why this checkpoint

Uploader-reported numbers for the candidates (different harnesses, so rough):

- OpenUncensored: refusals 97/100 → 2/100 thinking off, 99/100 → 1/100 thinking on; MMLU 70.0 → 71.3; vision and MTP byte-identical. BF16 only.
- dealignai NVFP4: 80% strict compliance (92% with partial), MMLU −3 pp in logit mode; non-Apache license.
- orcarouter GGUF: 7.2% refusals but text-only (no vision) and GGUF/llama.cpp only.
- Blackfrost Cyber-Frost: 24.6% refusal floor plus a cybersecurity LoRA.

## How it was built

OpenUncensored's edit is rank 2 per tensor: `W' = W − s·B·Bᵀ·W` on the 2,048-wide output of 78 residual writers in layers 8–33 (`linear_attn.out_proj` / `self_attn.o_proj`, `shared_expert.down_proj`, and the fused routed-expert `down_proj`), with `B` and `s = 1.5` in `edit.safetensors` (1.3 MB, revision `0b86787a`).

`uncensor_nvfp4.py` reads only the affected tensors of `Qwen/Qwen4-35B-A3B` (rev `849378c8`, BF16) by HTTP range through `hf_relay.py` on the Mac mini (node-10 egress is about 1 MB/s), applies the edit in float32, and quantizes into the checkpoint's own formats:

- `shared_expert.down_proj`: BF16 (bit-exact with the shipped tensor before editing).
- `out_proj` / `o_proj`: MXFP8, E8M0 scale per 32 with `ceil(log2(amax/448))` so nothing saturates (scales match the shipped ones 95%).
- Routed experts: NVFP4, `weight_scale_2 = amax/(6·448)`, E4M3 block scale per 16, round-to-nearest E2M1. Block and global scales match the shipped tensors exactly. About 87% of 4-bit codes match: local-inference-lab used activation-aware rounding, while plain round-to-nearest has lower weight error and keeps the edit (re-rounding near the old codes would mostly erase it).

Shards 1–2 (which hold layers 8–33) are rewritten; the other shards and files are hard links to the stock checkpoint. 20,046 tensors were replaced (26 layers × (256 experts × 3 + shared + attention weight/scale)).

`verify.py` checks the result: the refusal component `‖BᵀW'‖/‖BᵀW‖` is 0.50 (target `|1 − 1.5|`) for every sampled expert, attention and shared tensor, and untouched layers (5, 36) are byte-identical.

## Rebuild

1. Stage the stock NVFP4 checkpoint (see `../2026-12-04-qwen4/RESULTS.md`).
2. Run `hf_relay.py` on a machine with fast egress (it serves only the pinned Qwen base revision on port 8766), copy `edit.safetensors` to `/hf/qwen4/`, and in a CPU pod on node-10 with the vLLM image run `python3 uncensor_nvfp4.py validate`, then `apply` (about 30 minutes, 12 GiB memory limit was enough).
3. `python3 verify.py`, then `touch` `.complete` in the output directory.
