# Spark inference

The `qwen-flash` service runs an **uncensored** Qwen4-35B-A3B on the DGX Spark (GB10, node-10): the `local-inference-lab/Qwen4-35B-A3B-NVFP4` checkpoint with OpenUncensored's directional-ablation edit re-applied from Qwen's BF16 weights. It was built locally and refuses 0/20 of the edgy test prompts where stock refused 9/20; see [benchmarks/2026-12-05-uncensored/RESULTS.md](benchmarks/2026-12-05-uncensored/RESULTS.md). The OpenAI-compatible API remains at `http://qwen-flash.qwen-flash.svc.cluster.local:8000/v1`, with LAN access through `http://10.99.5.128:8000/v1`. The served model identifier is **`qwen4-35b-a3b`** (also `qwen4-35b-a3b-uncensored`). The old identifier `qwen3.6-35b-a3b` is still served as an alias for clients configured outside Git (Riffado's summary provider row, anything hand-configured).

The deployment follows the [vLLM DGX Spark recipe](https://recipes.vllm.ai/Qwen/Qwen4-35B-A3B?hardware=dgx_spark_gb10): FP8 KV cache, FP8 sparse-attention indexer cache, three-token MTP speculative decoding, and the `qwen4` tool and reasoning parsers. MoE experts use Marlin (weight-only FP4; GB10 has no native FP4 MMA in this build). The context limit is 262144 tokens, with up to eight sequences and an 8192-token prefill batch. The model takes text, images and video.

## RTX 5090 copy and qwen-router (since 2026-12-17)

The same checkpoint also runs alone on the RTX 5090 on node-50 (`qwen-5090`, [21-deployment-5090.yaml](21-deployment-5090.yaml)). Interactive clients go through **`qwen-router`** (`http://qwen-router.qwen-flash.svc.cluster.local:8000/v1`, and the LAN IP `10.99.5.128`). It is nginx that sends each request to the 5090 and retries on the GB10 if the 5090 refuses or has no ready pod (node-50 off, restarting, loading). Both copies serve the same model names.

- Interactive, via qwen-router: Hermes (media), OpenCode, Tally's money assistant (first picker entry), Keystone vision, the humanizer, and LAN clients.
- Batch, on the GB10 `qwen-flash` Service directly: Graphiti, brain jobs, n8n, Riffado summaries, congress-trades, App Store reviews, SDR research, Tally's Amazon categorizer, home-videos.

The 5090 serves up to 131072 tokens (the GB10 copy keeps 262144). A longer request to qwen-router gets a 400 from the 5090 and is not retried, so OpenCode's limit is set to 131072. Its budget is 0.97 of the card: weights and non-torch memory take 24.1 GiB, activations 1.8 GiB and CUDA graphs 0.3 GiB, and the rest is KV cache. Nothing else may use the card. speaches (2.6 GiB) moved to CPU, and Immich ML, Ollama, the humanizer detector and nemotron-transcribe moved off as well. deep-live-cam, ComfyUI and InvokeAI are on-demand (replicas 0); starting one takes memory the 5090 server needs. To fit, the prefill batch is 4096 tokens, the encoder is profiled for two images and no video, and CUDA graphs are captured only for batch sizes up to 16.

The image is the official `vllm/vllm-openai:qwen4-x86_64-cu132`. It targets CUDA 13.2 while node-50's 580 driver is CUDA 13.0, and runs through CUDA minor-version compatibility. The checkpoint lives on node-50's local NVMe (`qwen-5090-models`). There is no hub copy of the uncensored build, so it was streamed from node-10's PVC pod-to-pod and checked file by file with `sha256sum`. To redo that, run a pod on each node with the PVC mounted, `nc -l -p 9000 | tar -x` on node-50, and `tar -c Qwen4-35B-A3B-NVFP4-uncensored-2dcbb0b | nc <dst-ip> 9000` on node-10. A temporary NetworkPolicy has to allow the port. Expect ~10 MB/s: the two nodes are on different subnets.

## Memory and startup

GPU weights are about 23 GiB. The 19 GiB PLE n-gram table stays in the checkpoint files (`--engram-config {"disk_offload":true}`) and is read through page cache each step, so it does not pin host memory. Since 2026-12-17 the KV cache is fixed at 4 GiB (`--kv-cache-memory-bytes`, ~275K tokens; one 262144-token context needs 3.44 GiB), so vLLM stays near 30 GiB whatever else runs on the Spark. nemotron-transcribe, ollama-5090 and humanizer-detector moved here from node-50 that day. A budget fraction alone did not work here: vLLM counts other processes' memory as its own "non-torch" usage on the GB10, so the KV it got from 0.3 ranged from 6 to 18.5 GiB, and 0.2 or 0.25 left too little to start. With 0.3 and nemotron-transcribe cold-starting, host memory fell under the watchdog's 8 GiB. Because CUDA and Linux share the same physical memory, the startup guard requires 48 GiB of available host memory, and a watchdog stops vLLM below 8 GiB. The host GPU clock cap remains at 2200 MHz.

The served checkpoint lives at `/hf/qwen4/Qwen4-35B-A3B-NVFP4-uncensored-2dcbb0b` on the local model PVC; the stock one stays at `/hf/qwen4/Qwen4-35B-A3B-NVFP4-2dcbb0b` (the unedited shards are hard links). There is no hub copy of the uncensored build, so the init container only checks for `.complete` and fails if it is missing; rebuild it with the scripts in `benchmarks/2026-12-05-uncensored`. Node-10's internet egress is slow, so for a rebuild it is faster to relay the files from another machine and verify them against the LFS sha256 values (see the benchmark notes). Startup takes about 2.5 minutes with warm compile caches under `/hf/qwen4/compile-cache`.

The image is the official `vllm/vllm-openai:qwen4-arm64-cu132`, mirrored by digest into `registry.internal.white.fm`.

## Performance

See [benchmarks/2026-12-04-qwen4/RESULTS.md](benchmarks/2026-12-04-qwen4/RESULTS.md). One request decodes at 35–44 tokens/sec; eight concurrent requests reach about 188 tokens/sec in aggregate. That is roughly 2.5x slower per stream than Qwen3.6, but Qwen4 passed 8/8 of the strict reasoning checks with thinking on (Qwen3.6: 5/8).

Thinking defaults on. Turn it off per request with `chat_template_kwargs: {"enable_thinking": false}` or `reasoning_effort: "none"`; effort levels are `xhigh`, `high` (default), `low`, `none`. With thinking off the model tends to wrap answers in prose, so use `response_format` (`json_object` or `json_schema`) when a client needs strict JSON. Qwen's recommended sampling: thinking `temperature=1.0, top_p=0.95, top_k=20`; non-thinking `temperature=0.7, top_p=0.8, top_k=20, presence_penalty=1.5`.

## Clients and rollback

Git-managed clients select `qwen4-35b-a3b`: OpenCode, App Store Reviews, Congress Trades, Tally, Home Videos, Hermes (media), n8n, SDR research, Humanizer, Graphiti, and the brain briefing/import jobs. Graphiti and brain moved here from `qwen3.8:27b` on the Mac mini.

Back to stock Qwen4: point the model path and `DIR` at `/hf/qwen4/Qwen4-35B-A3B-NVFP4-2dcbb0b` and restore the hub download in the init container.

Rollback to Qwen3.6: the Qwen3.6 checkpoint (`/hf/benchmark`) and its local image (`registry.internal.white.fm/qwen38-flash-dgx:v0.31-1139abf`, `imagePullPolicy: Never`) are still on node-10. Revert this directory's deployment from Git history; the client renames can stay if `qwen4-35b-a3b` is added as an alias to the old `--served-model-name`, or revert them in the same change. Graphiti and brain go back by pointing them at the Ollama router and `qwen3.8:27b`.

## In-house build (2026-12-17)

Both qwen-5090 and qwen-flash serve `/hf/qwen4/Qwen4-35B-A3B-NVFP4-inhouse-c93e56b8`, built in-cluster from the official `Qwen/Qwen4-35B-A3B` BF16 weights at `c93e56b88723044caa5fb44d752795e41f7a0cc8`, which include Qwen's Dec 8 MTP update. No third-party weights are involved:

- **Refusal directions:** measured on the official weights (rank 2, thinking off/on, layers 8–33, strength 1.5). They overlap OpenUncensored's published subspace by 0.93–0.96.
- **Quantization:** quantized tensor by tensor with NVIDIA ModelOpt 0.49 (`NVFP4QTensor`/`MXFP8QTensor`) into the same `modelopt_mixed` layout as before.
- **Checks:** every untouched tensor is byte-identical to Qwen's BF16, and the layout and quantization config match the previous checkpoint exactly.
- **Scores on the GB10:** refusals 0/20 (thinking off) and 2/20 (thinking on, thinking-cap hits); reasoning 7/8 counting the last JSON answer; API checks 4/4.

qwen-flash on node-10 serves the same folder. Rollback (on either deployment): point the model path and `DIR` back at `/hf/qwen4/Qwen4-35B-A3B-NVFP4-uncensored-2dcbb0b`; the old folder is still there.

RTX 5090 results (2026-12-17, FlashInfer native W4A4 experts):
- Decode: 244–334 tok/s single stream; 686 tok/s aggregate at 4 concurrent, 709 at 8.
- Refusals: 0/20 with thinking off. With thinking on, 3 prompts reached the 3,000-token cap; rerun with an 8,000-token cap, all three finished with full answers and no refusal text.
- Reasoning: 7/8 counting the last JSON answer.
- API checks: 4/4.
