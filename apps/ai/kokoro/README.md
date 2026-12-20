# kokoro

[Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) text-to-speech on the
DGX Spark (GB10, rke2-node-10), one time-sliced GPU slot. Upstream's
`kokoro-fastapi-gpu` image includes an arm64 build that runs on sm_121 unchanged.

- API: OpenAI-compatible `POST /v1/audio/speech`, model `kokoro`, 72 voices
  (e.g. `af_heart`, `am_michael`).
- In cluster: `http://kokoro.kokoro.svc.cluster.local:8880/v1`
- LAN: `http://10.99.5.129:8880/v1` (no auth; private ranges only)
- Home Assistant uses it through the OpenAI Text-to-speech integration.

A ~5 s sentence takes ~0.6 s to synthesize as MP3; the pod uses ~2 GiB after
warm-up. The model and voices are baked into the image, so egress is denied.

## Check

```sh
curl -s http://10.99.5.129:8880/v1/audio/speech -H 'Content-Type: application/json' \
  -d '{"model":"kokoro","input":"Hello from the Spark.","voice":"af_heart"}' -o /tmp/k.mp3
```
