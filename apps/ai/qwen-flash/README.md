# Spark inference

The `qwen-flash` service runs Qwen4-35B-A3B (NVFP4, `local-inference-lab/Qwen4-35B-A3B-NVFP4`) on the DGX Spark (GB10, node-10). The OpenAI-compatible API remains at `http://qwen-flash.qwen-flash.svc.cluster.local:8000/v1`, with LAN access through `http://10.99.5.128:8000/v1`. The served model identifier is **`qwen4-35b-a3b`**. The old identifier `qwen3.6-35b-a3b` is still served as an alias for clients configured outside Git (Riffado's summary provider row, anything hand-configured).

The deployment follows the [vLLM DGX Spark recipe](https://recipes.vllm.ai/Qwen/Qwen4-35B-A3B?hardware=dgx_spark_gb10): FP8 KV cache, FP8 sparse-attention indexer cache, three-token MTP speculative decoding, and the `qwen4` tool and reasoning parsers. MoE experts use Marlin (weight-only FP4; GB10 has no native FP4 MMA in this build). The context limit is 262144 tokens, with up to eight sequences and an 8192-token prefill batch. The model takes text, images and video.

## Memory and startup

GPU weights are about 23 GiB. The 19 GiB PLE n-gram table stays in the checkpoint files (`--engram-config {"disk_offload":true}`) and is read through page cache each step, so it does not pin host memory. vLLM uses a 0.4 GPU memory budget, which leaves room for about 1.37M KV tokens. Because CUDA and Linux share the same physical memory, the startup guard requires 64 GiB of available host memory, and a watchdog stops vLLM below 8 GiB. The host GPU clock cap remains at 2200 MHz. Host MemAvailable sits around 37 GiB with the pod serving.

The checkpoint lives at `/hf/qwen4/Qwen4-35B-A3B-NVFP4-2dcbb0b` on the local model PVC. The init container skips the download when `.complete` exists there; otherwise it fetches the pinned revision. Node-10's internet egress is slow, so for a rebuild it is faster to relay the files from another machine and verify them against the LFS sha256 values (see the benchmark notes). Startup takes about 2.5 minutes with warm compile caches under `/hf/qwen4/compile-cache`.

The image is the official `vllm/vllm-openai:qwen4-arm64-cu132`, mirrored by digest into `registry.internal.white.fm`.

## Performance

See [benchmarks/2026-12-04-qwen4/RESULTS.md](benchmarks/2026-12-04-qwen4/RESULTS.md). One request decodes at 35–44 tokens/sec; eight concurrent requests reach about 188 tokens/sec in aggregate. That is roughly 2.5x slower per stream than Qwen3.6, but Qwen4 passed 8/8 of the strict reasoning checks with thinking on (Qwen3.6: 5/8).

Thinking defaults on. Turn it off per request with `chat_template_kwargs: {"enable_thinking": false}` or `reasoning_effort: "none"`; effort levels are `xhigh`, `high` (default), `low`, `none`. With thinking off the model tends to wrap answers in prose, so use `response_format` (`json_object` or `json_schema`) when a client needs strict JSON. Qwen's recommended sampling: thinking `temperature=1.0, top_p=0.95, top_k=20`; non-thinking `temperature=0.7, top_p=0.8, top_k=20, presence_penalty=1.5`.

## Clients and rollback

Git-managed clients select `qwen4-35b-a3b`: OpenCode, App Store Reviews, Congress Trades, Tally, Home Videos, Hermes (media), n8n, SDR research, Humanizer, Graphiti, and the brain briefing/import jobs. Graphiti and brain moved here from `qwen3.8:27b` on the Mac mini.

Rollback: the Qwen3.6 checkpoint (`/hf/benchmark`) and its local image (`registry.internal.white.fm/qwen38-flash-dgx:v0.31-1139abf`, `imagePullPolicy: Never`) are still on node-10. Revert this directory's deployment from Git history; the client renames can stay if `qwen4-35b-a3b` is added as an alias to the old `--served-model-name`, or revert them in the same change. Graphiti and brain go back by pointing them at the Ollama router and `qwen3.8:27b`.
