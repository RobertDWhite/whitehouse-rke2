# Humanizer

A self-hosted take on Scribbr's "AI humanizer" at <https://humanize.internal.white.fm> (internal only).

Paste text, pick a mode (Standard, Academic, Casual, Simple, Keep my voice) and strength, and the page rewrites it so it reads as human-written. Changed words show in red (new wording) or purple (moved). Click any word to get context-aware alternatives, or to rephrase the sentence it's in. Undo, copy, and Re-humanize (a fresh attempt from the original) are in the footer.

Both panels show an **AI %** from a perplexity detector, using the same signal GPTZero-style tools use. `POST /api/score` asks qwen-flash for `prompt_logprobs`. The page then feeds ln(perplexity), the top-1 token rate and the logprob standard deviation into a logistic regression. It was fit on 60 pre-2020 human texts (Hacker News comments and journal abstracts) and 38 LLM texts, and it classified 61/62 human and 37/38 AI correctly. Human text usually has perplexity 8+; LLM text has 2–6.

Each chunk is rewritten, scored, and rewritten again (up to 3 tries, at slightly higher temperature each time) until it scores under 35%. The page keeps the best attempt. In the output, sentences that still score as AI are shaded (threshold 0.75: ~6% of human sentences, ~79% of AI). Stock "AI" words are underlined in yellow. Swapping a word re-scores its chunk.

The rewrite prompt and sampling (`SAMPLING`: temperature 1.0/1.2/1.35 by strength, plus top_k) were tuned against the detector. In testing, the first prompt at temperature 0.8 left 14/32 rewrites flagged; the current prompt at temperature 1.3 left 0/16. vLLM rejects `min_p` with speculative decoding, so the page uses `top_k`.

Commercial detectors use their own models, so a low score here is strong evidence but not a guarantee.

## How it works

- A single `nginx` pod serves `src/index.html` from a generated ConfigMap. All logic, including chunking, diffing, scoring and the thesaurus, runs in the browser.
- `POST /api/chat` and `POST /api/score` are the only proxied paths. Chat goes to `qwen-flash.qwen-flash.svc:8000/v1/chat/completions` (Qwen3.6-35B-A3B on the GB10) with thinking disabled per request. Score goes to `/v1/completions` and is used for prompt logprobs only.
- Text is split into chunks of about 280 words on paragraph boundaries, and up to three chunks are rewritten in parallel. A paragraph takes about 1 to 2 s.
- The rewrite prompt lives in `SYSTEM` near the top of the script. Editing `src/index.html` rolls the pod through the ConfigMap hash.
- Text never leaves the cluster. The page keeps your last input in `localStorage`.
