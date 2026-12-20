# Riffado (Plaud transcription companion)

Self-hosted companion for the Plaud Note recorder: syncs recordings from
Plaud's cloud, transcribes them through an OpenAI-compatible API and stores
audio + transcripts on infrastructure we control. Upstream:
https://github.com/riffado/riffado (AGPL-3.0).

## Layout

| Piece | Where | Why |
| --- | --- | --- |
| `riffado` (Next.js app) | Deployment, `riffado.internal.white.fm` | The app itself. |
| `riffado-postgres` | StatefulSet on Longhorn | Postgres 16. Longhorn, not NFS: Postgres on NFS is a corruption risk. |
| `riffado-postgres-logical-backup` | CronJob 05:40 daily | `pg_dump` to the Synology so the DB is recoverable even if Longhorn is not. 14-day retention. |
| `speaches` | Deployment, GPU on rke2-node-10 (GB10) | faster-whisper behind an OpenAI-compatible `/v1/audio/transcriptions`. Loads `large-v3-turbo` in fp16 and keeps it resident. Also serves clean-audio-mcp. |
| `nemotron-transcribe` | Deployment, GPU on rke2-node-10 (GB10) | NVIDIA Nemotron 3.5 Transcribe (NVFP4) on an on-demand vLLM, with speaker labels. See below. |
| `summary-llm` | Deployment (nginx) | Summary proxy in front of `qwen-flash` on the GB10. See below. |
| Audio + backups | NFS `10.100.1.20:/volume1/Personal`, subPaths `Riffado/audio`, `Riffado/db-backups` | Permanent storage on the NAS, same share Gramps uses. |

Summaries use `qwen4-35b-a3b` on the GB10 through `summary-llm`.

## Why speaches uses a custom image on the GB10

The RTX 5090 on node-50 is dedicated to qwen-5090, so Whisper runs on the
GB10 (node-10, compute capability 12.1). Upstream's arm64 speaches image ships
a CPU-only CTranslate2 ("This CTranslate2 package was not compiled with CUDA
support"), so `images/speaches-cuda-arm64` rebuilds CTranslate2 4.9.4 with
CUDA 12.9 and cuDNN 9 for `sm_121` and swaps it into upstream's image. Build it
on the in-cluster arm64 BuildKit pod (node-10, `dedicated=llm` toleration):
see that directory's README. When Renovate bumps speaches, rebuild the image
on the new upstream digest before moving the tag.

From 2026-12-17 to 2026-12-20 speaches ran in int8 on node-50's CPU, about
4-5x slower than on a GPU.

## First run

1. Open https://riffado.internal.white.fm/register and create the one account,
   then set `DISABLE_REGISTRATION: "true"` in `20-deployment.yaml`.
2. Settings -> AI providers -> Add provider (Custom):
   - Transcription: base URL `http://speaches.riffado.svc.cluster.local:8000/v1`,
     model `deepdml/faster-whisper-large-v3-turbo-ct2`, any non-empty API key.
   - Summaries (Custom): base URL `http://summary-llm.riffado.svc.cluster.local:8000/v1`,
     model `qwen4-35b-a3b`, any non-empty API key.
3. Connect Plaud with the email OTP flow (Google/Apple sign-in accounts need the
   Connector extension instead, see upstream docs).

Secrets (`11-secret.sops.yaml`): `POSTGRES_PASSWORD`, `DATABASE_URL`,
`BETTER_AUTH_SECRET`, `ENCRYPTION_KEY`. Losing `ENCRYPTION_KEY` loses every
stored token/API key/transcript, so it is in the SOPS file and nowhere else.

## Summaries (Qwen4 on the GB10)

Summaries ran on `qwen3.8:27b` through `ollama-router`, which sends that model
to the Mac mini first. On 2026-11-15 the Mac's runner hung, and with no copy on
ollama-5090 every summary waited out the router's timeout. They now use
`qwen-flash` (vLLM, `apps/ai/qwen-flash`), which has a 131K context, so a
multi-hour transcript fits in one request.

Riffado sends summaries with `max_tokens: 2000` and has no setting to turn
reasoning off. Qwen3.6 spent the whole budget thinking and returned an empty
summary. `summary-llm` ([`summary-llm/thinking.js`](summary-llm/thinking.js))
adds `chat_template_kwargs.enable_thinking=false` to each request unless the
request already sets it, then forwards it to qwen-flash. That way the vLLM
default for OpenCode and the other clients stays as it is. `/no_think` in the
prompt does not work on Qwen3.6. Short summaries take 5-30 s.

The provider row lives in Riffado's database, not Git: Settings -> AI
providers, Custom, as in First run above. Auto-summarize is on
(`user_settings.auto_summarize`).

## Speaker-labelled transcripts (Nemotron 3.5 Transcribe)

speaches returns plain text, so speaker-labelled transcripts come from
`nemotron-transcribe`: NVIDIA's
[Nemotron 3.5 Transcribe](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Transcribe-30B-A4B-NVFP4)
(30B-A4B, NVFP4) on vLLM
0.32 with NeMo Speech at the commit in `54-nemotron-deployment.yaml`. It
replaced VibeVoice-ASR on 2026-10-29.

[`nemotron/adapter.py`](nemotron/adapter.py) puts an OpenAI-compatible
`/v1/audio/transcriptions` in front of vLLM's chat endpoint and returns the same
shape VibeVoice did: `[hh:mm:ss] Speaker N` blocks in `text`, plus `segments`,
`language` and `duration`. Speaker turns come from the model's `<spk:N>` tags
and the word timings from its CTC timestamp head. It decodes any audio with
PyAV, sends up to ~30 min per request and splits longer recordings near a
pause; speaker numbers restart in each piece. (The model takes an hour, but on
the 32 GB 5090, where it ran until 2026-12-17, vLLM's startup profiling of a
60 min clip ran the audio encoder out of memory; the chunk size was kept.) The
model tags
at most four speakers.

**On demand, on the GB10.** Since 2026-12-17 nemotron-transcribe runs on the
DGX Spark (node-10) next to qwen-flash. vLLM only runs while there is work. A
request unloads ollama-5090's models (also on node-10), waits until host
`MemAvailable` minus a 12 GiB reserve covers its budget (the GB10 shares memory
with the CPU, and `nvidia-smi` reports no free memory there), starts vLLM
(several minutes from cold), transcribes, and vLLM stops after `IDLE_SECONDS`
(10 min), so it holds nothing while idle. vLLM's budget is 0.19 of the GB10
(~23 GiB, what it had on the 5090), without MTP speculative decoding (its
draft workspace sits outside the budget). Requests are processed one at a
time; others wait their turn.

The very first start on the GB10 JIT-compiles FlashInfer's FP4 GEMM and MoE
kernels for sm_120/121 (about 25 minutes, peaking near 40 GiB of host memory
with nvcc running). That was done on 2026-12-17 with qwen-flash scaled down;
the results are cached under `data/home` and `data/cache` on `nemotron-spark`,
so later cold starts only load the model (a few minutes). A 10 s clip then
transcribes in about 2 s. Wiping that volume, or bumping `NEMO_COMMIT`, means
paying the compile again, so do it while qwen-flash's watchdog has room.

**Storage.** The aarch64 venv (~15 GiB), compile caches and the 20 GiB
checkpoint share one local-path volume on node-10 (`nemotron-spark`, subPaths
`data` and `models`). The node-50 volumes it used before (`nemotron-models`,
local-path, and `nemotron-transcribe`, Longhorn, with an x86_64 venv) are kept
for rollback. The venv marker includes the CPU architecture, so moving the pod
between nodes rebuilds it. The init container builds the venv and
downloads the checkpoint on first start (or after bumping `NEMO_COMMIT` /
`MODEL_REVISION`); otherwise it is a no-op. No image to build: the pod runs the
stock `ghcr.io/astral-sh/uv:python3.13-trixie` image (Renovate-tracked; it has
the gcc/g++ FlashInfer's JIT needs) and the scripts come from a ConfigMap.

Riffado provider: Custom, base URL
`http://nemotron-transcribe.riffado.svc.cluster.local/v1`, model
**`nemotron-transcribe`** (a name containing `diarize` takes Riffado's OpenAI
diarization path). The API key is `NEMOTRON_API_KEY` in `11-secret.sops.yaml`.
`WHISPER_REQUEST_TIMEOUT_MS` is 6 h. An interrupted run (pod restart, node
reboot) starts over.

To backfill older recordings, run
[`scripts/transcribe-batch.py`](scripts/transcribe-batch.py) from a machine with
cluster access:

```sh
kubectl -n ai-stack port-forward svc/ollama-5090 11434:11434 &
python3 apps/ai/riffado/scripts/transcribe-batch.py              # all not yet on Nemotron
python3 apps/ai/riffado/scripts/transcribe-batch.py <id> [<id>]  # these, even if done
```

It transcribes each recording and re-runs every summary. Riffado lists these
transcripts with provider `browser` and model `nemotron-transcribe`; the
Re-transcribe button works too.

**Bun idle timeout:** v0.6.4 runs on Bun, whose fetch drops a response that
sends nothing for 300 s, whatever `WHISPER_REQUEST_TIMEOUT_MS` says. The
transcriber sends nothing until the transcript is done, so every request over
~5 min was lost. Summaries hit the same cutoff.
`BUN_CONFIG_HTTP_IDLE_TIMEOUT=21600` (seconds) in `20-deployment.yaml` lifts it;
verified on Bun 1.3.14 in the Riffado image (2026-10-27).

Manual uploads in v0.6.4 are cut off at 10 MiB by the Next.js middleware despite
the 500 MiB the UI advertises. Plaud sync downloads server-side and is
unaffected.
