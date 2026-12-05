# Qwen4-35B-A3B on the Spark: rollout results (2026-12-04)

Qwen4-35B-A3B replaced Qwen3.6-35B-A3B on qwen-flash. It is much more accurate and about 2.5x slower per stream on the GB10 with the current vLLM build. The Qwen3.6 numbers below were measured the same day on the production pod, before the swap.

## Throughput

Same prompts and harness as the 2026-10-30 runs: temperature 0, seed 42, thinking off, 512 output tokens, warmup excluded.

| Workload | Qwen3.6 NVFP4, MTP3 | Qwen4 NVFP4, MTP3 |
| --- | ---: | ---: |
| Single request, decode tok/s | 92–121 | 35–44 |
| 4 concurrent, aggregate tok/s | 217 | 119 |
| 8 concurrent, aggregate tok/s | (4 slots max) | 188 |
| ~35K-token prompt, first TTFT | n/a | 7.1 s (0.3 s once cached) |

MTP accepts about 2.4 tokens per step, so speculation works. The base step rate is the limit. Things tried that did not help:

| Variant | Single decode tok/s |
| --- | ---: |
| PLE table on disk (engram `disk_offload`), FlashInfer CUTLASS experts | 35–44 |
| PLE table in pinned host RAM (`cpu_offload`), 0.56 budget | 28–35 |
| PLE table in device memory, 0.56 budget | 37–47 |
| PLE on disk + Marlin experts (shipped) | 34–46 |

vLLM logs that GB10 has no native FP4 MMA in this build, so FP4 experts run weight-only through Marlin. The hybrid GDN/QSA layers and hyper-connections add per-step work that Qwen3.6 did not have. Faster sm_121 kernels upstream should close some of the gap; re-run `bench.py` after image bumps.

## Correctness

The same eight strict JSON checks as the October benchmark (`quality.py`):

| Strict checks passed | Qwen3.6 | Qwen4 |
| --- | ---: | ---: |
| Thinking off | 2/8 | 0/8 (5/8 if the last JSON object in the reply is taken) |
| Thinking on | 5/8 (8192-token cap) | 8/8 (2048-token cap) |

Qwen4 with thinking on used 141–322 tokens per case and answered in 3–8 s. With thinking off it ignores "JSON only" and explains first, so clients that need machine-readable output should use `response_format` (`json_object` and `json_schema` both enforce valid JSON here) or leave thinking on.

API checks (`check_api.py`) passed on both the new name and the old alias: JSON arithmetic, an automatic tool call with exact arguments, recall from a 12K-token inventory, and image input (a solid-color PNG).

## Configuration

- Checkpoint: `local-inference-lab/Qwen4-35B-A3B-NVFP4` at `2dcbb0bfb2aa3144d979d588ed01c97732aa5bee` (ModelOpt mixed precision; 23.4 GiB GPU weights + 19.1 GiB FP8 PLE table). Its Python files (`processing_qwen4.py`, `tokenization_qwen4.py`, `qwen4_detector.py`, `encoding_qwen4.py`) and tokenizer files are byte-identical to `Qwen/Qwen4-35B-A3B` at `849378c8`; only the config, quant config, index and README differ.
- Image: `vllm/vllm-openai:qwen4-arm64-cu132` (vLLM `0.1.dev26393+gf247de72b`, torch 2.14, CUDA 13.2), mirrored to `registry.internal.white.fm/vllm-openai:qwen4-arm64-cu132@sha256:d835af2c…`.
- Flags follow the vLLM DGX Spark recipe: FP8 KV cache (NVFP4 KV is unsupported on SM121), FP8 indexer cache, MTP 3 with `index_share_for_mtp_iteration`, qwen4 tool and reasoning parsers, Rust frontend. Additions: `--engram-config {"disk_offload":true}`, `--moe-backend marlin`, 0.4 GPU budget, 262144 context, 8 sequences.
- KV cache: 1.37M tokens at the 0.4 budget (5.2 full 262K contexts).
- Memory: host MemAvailable was 37 GiB with the new pod serving, the same as with Qwen3.6.

## Staging note

Node-10's internet egress ran at about 1 MB/s (and Docker Hub reset the pull), so the checkpoint was relayed over the LAN from the Mac mini and checked against every LFS sha256. The image was copied registry-to-registry with `crane`. The init container skips the hub when `.complete` exists in the checkpoint directory.
