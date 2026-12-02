# Humanizer

A self-hosted take on Scribbr's "AI humanizer" at <https://humanize.internal.white.fm> (internal only).

Paste text, pick a mode (Standard, Academic, Casual, Simple, Keep my voice) and strength, and the page rewrites it so it reads as human-written. Changed words show in red (new wording) or purple (moved). Click any word to get context-aware alternatives, or to rephrase the sentence it's in. Undo, copy, and Re-humanize (a fresh attempt from the original) are in the footer.

Both panels show an **AI-tell score**: a local heuristic built from stock LLM vocabulary, em dashes, formulaic transition openers, and uniform sentence lengths. Tell words in the output get a yellow underline so you can swap them. This is not a commercial detector, but it measures the same signals those detectors key on.

## How it works

- A single `nginx` pod serves `src/index.html` from a generated ConfigMap. All logic, including chunking, diffing, scoring and the thesaurus, runs in the browser.
- `POST /api/chat` is the only proxied path. It goes to `qwen-flash.qwen-flash.svc:8000/v1/chat/completions` (Qwen3.6-35B-A3B on the GB10) with thinking disabled per request. The rest of vLLM isn't exposed.
- Text is split into chunks of about 280 words on paragraph boundaries, and up to three chunks are rewritten in parallel. A paragraph takes about 1 to 2 s.
- The rewrite prompt lives in `SYSTEM` near the top of the script. Editing `src/index.html` rolls the pod through the ConfigMap hash.
- Text never leaves the cluster. The page keeps your last input in `localStorage`.
