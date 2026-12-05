# Summarization setup

When scholarposter finds a link in a toot, it fetches the page, extracts the main
text, and generates a single-sentence summary (~150 characters) placed in the link
card description field on Bluesky and LinkedIn, not appended to the post text. Four
backends are available. The default list tries them in this order until one succeeds:

```
lemonade → ollama → agy → extractive
```

The order is a list in `config.toml`. Remove an entry to skip that backend, or
reorder the list:

```toml
[enrichment.summarization]
backends = ["lemonade", "ollama", "agy", "extractive"]
```

If a backend fails (process not found, timeout, API error), it logs a WARNING such as
`Summarizer: lemonade failed: HTTPStatusError`, and the next one in the list is tried. If all fail, the card omits the summary; the post still goes
through. An empty list `backends = []` summarizes nothing.

> **Cloud warning.** The default list includes `agy`, which sends the whole page or
> paper text (no size cut; a long text goes in chunks of up to 1,000,000 bytes, and
> each chunk is one call) to a cloud service when both local backends fail. The
> summarizer logs a WARNING once per summarized link, before the first `agy` call. To stay local, remove `"agy"`:
> `backends = ["lemonade", "ollama", "extractive"]`.

### Upgrading from the `backend` key

Older configs used a single `backend = "..."` key and an
`[enrichment.summarization.gemini]` table. Both are now errors. `config-update` and `auth mastodon` do not load the config.
`auth linkedin` loads it before the OAuth flow, prints
`Error: config could not be loaded: ...` and exits 2, with nothing written.
Every other command prints `Config error: ...` and exits 1 until you edit `config.toml`:
`backend` becomes the list `backends`, and the `gemini` table becomes `agy`.
`config-update` only appends new keys as comments and does not remove old ones. An
unattended cron run fails at config load until you make the edit.

## How summaries appear

### Card placement

The summary populates the link card description visible below the title. The original Mastodon post provides context in the main text body. When a post has media (images), the embed slot prioritizes images, and the link card drops the summary.

### Three-tiered description priority

The `card_description` property on each enriched link resolves via a three-tiered priority:

1. **DOI-enriched links** (any type): Crossref abstract → AI summary → OG description → empty
2. **File links** (PDFs, documents): AI summary → OG description → empty
3. **Web pages** (HTML): OG description → AI summary → empty

The `card_title` resolves similarly: Crossref title → OG/extracted title → empty. **LinkedIn only:** when the title is empty, scholarposter falls back to the link's domain name (e.g., `doi.org`) to satisfy LinkedIn's required title field.

The pipeline sanitizes all card text before display. It applies NFC Unicode normalization, strips control characters and bidi overrides, and hard-truncates at 150 graphemes (description) or 70 graphemes (title).

### LinkedIn thumbnail requirement

LinkedIn requires a thumbnail image for every article card. scholarposter uploads
`link.thumbnail_bytes` (fetched during enrichment) to the LinkedIn Images API and
uses the resulting `urn:li:image:…` as the card thumbnail.

If the enrichment pipeline produced no thumbnail (e.g. the page has no OG image),
scholarposter generates a fallback JPEG card (1200×627 by default) using Pillow. The card
shows the link title (up to two lines) and the word `scholarposter`. Size and colors come from
`[enrichment.thumbnail_fallback]`, see [configuration.md](configuration.md#enrichmentthumbnail_fallback). Disable with
`[enrichment.thumbnail_fallback] enabled = false`. If there is still no thumbnail
(`media.enabled = false`, fallback disabled, or fallback generation fails), the post
goes out text-only, without an article card. A failed thumbnail upload still fails the post.
LinkedIn commentary is escaped first and then cut to 3000 characters.

### Link selection

scholarposter selects the most enriched link for the card when a toot contains multiple URLs:

- DOI-resolved = rank 4 (highest)
- File type (PDF/doc) = rank 3
- HTML with OG metadata = rank 2
- Bare link = rank 1

First appearance in the text breaks any ties. LinkedIn selects the single highest-ranked link for the post. Bluesky uses per-chunk selection (see next section).

### Bluesky threading

scholarposter splits a toot into a thread when it exceeds 300 graphemes:

- Each chunk embeds the most-enriched link from its text
- The first chunk prefers images when media is present (no link card in chunk 1)

**Promotion rule**: If images consume chunk 1's embed slot, scholarposter promotes the post's most-enriched link to chunk 2 even if that URL does not appear in chunk 2's text.

## Extractive (no external service)

The extractive backend uses [sumy](https://github.com/miso-belica/sumy)'s
KL-divergence and LSA algorithms to select the most representative sentences from
the article. It needs no external service, but it needs the nltk tokenizer data
`punkt_tab`, which `pip` does not install. `install.sh` downloads it into the
virtualenv. After a manual `pip install` (for example in a development checkout), run
once:

```bash
python -m nltk.downloader punkt_tab
```

Without the data the extractive step logs the WARNING
`Summarizer: extractive failed: LookupError: nltk punkt_tab data missing` and gives no
summary.

Quality: sentences are extracted verbatim, so they are accurate but mechanical. Sufficient for
factual academic abstracts; less suitable for opinion pieces or articles that require
paraphrase.

To use extractive exclusively:

```toml
[enrichment.summarization]
enabled = true
backends = ["extractive"]

[enrichment.summarization.extractive]
max_sentences = 5
```

---

## Lemonade (local LLM — preferred)

[Lemonade](https://lemonade.ai) provides local LLM inference with an
OpenAI-compatible API. It is preferred over Ollama because it uses the standard
`/v1/chat/completions` endpoint with system/user message roles for better
instruction following. Both local backends repeat the instruction after the text,
because a small model ignores one that only precedes long input.

### Install

Install Lemonade from https://lemonade.ai or via your package manager. Start the
server:

```bash
lemonade status     # check if running
lemonade list       # see available models
```

### Pull a model

```bash
lemonade pull LFM3-1.7B-GGUF      # the default model: pull it before the first run
# or for higher quality (GPU recommended):
lemonade pull Qwen3-8B-GGUF
```

After an upgrade from an older release, run `lemonade unload`. A model that is
already loaded keeps its old context size.

### Configure

```toml
[enrichment.summarization]
backends = ["lemonade", "ollama", "extractive"]

[enrichment.summarization.lemonade]
model = "LFM3-1.7B-GGUF"                # empty = auto-detect from server
host = "http://127.0.0.1:13305"
timeout_seconds = 60                    # higher for cold starts
ctx_size = 32768                        # sent with every request
think_off = true                        # sends enable_thinking: false
```

When `model` is empty, scholarposter automatically loads the best available model.
The default port is `13305`; change `host` if your server listens elsewhere.

### Auto-loading models

When no model is loaded on the server:

1. Queries `lemonade list --downloaded` for available models
2. Picks the first match from `preferred_models` (or first downloaded if no match)
3. Loads it with `lemonade load <model> --ctx-size <ctx_size>`
4. Caches the model ID for subsequent calls (no redundant loading)

The default `preferred_models` list is ordered CPU-first: smaller instruction-tuned
models (3–4B) come first for fast CPU inference, with larger 8B models as options
when GPU is available.

```toml
[enrichment.summarization.lemonade]
ctx_size = 32768
load_timeout_seconds = 180
preferred_models = [
    "Phi-4-mini-instruct-GGUF",         # 3.8B, best quality/size for CPU
    "Qwen3-4B-Instruct-2507-GGUF",      # 4B, strongest fine-tuned performance
    "Qwen3-8B-GGUF",                    # 8B, GPU recommended
    "DeepSeek-Qwen3-8B-GGUF",           # 8B, GPU recommended
    "Llama-3.2-3B-Instruct-GGUF",       # 3B, lightweight fallback
    "Gemma-3-4b-it-GGUF",               # 4B, solid all-rounder
    "Qwen3-1.7B-GGUF",                  # 1.7B, ultra-light
    "Llama-3.2-1B-Instruct-GGUF",       # 1B, minimal hardware
]
```

### Choosing a model

The first downloaded model in `preferred_models` is auto-loaded. The default ranking
is based on cross-referencing benchmark results from
[MLCommons MLPerf](https://mlcommons.org/2025/09/small-llm-inference-5-1/),
[DistilLabs 12-SLM benchmark](https://www.distillabs.ai/blog/we-benchmarked-12-small-language-models-across-8-tasks-to-find-the-best-base-model-for-fine-tuning/),
and [HuggingFace model evaluations](https://huggingface.co/microsoft/Phi-4-mini-instruct),
prioritizing instruction-following quality and CPU inference speed.

| Tier | Model | Params | RAM (Q4_K_M) | Best for |
|------|-------|--------|--------------|----------|
| 1 (CPU) | Phi-4-mini-instruct-GGUF | 3.8B | ~2.5 GB | Best quality/size, beats 6–9B models on accuracy |
| 1 (CPU) | Qwen3-4B-Instruct-2507-GGUF | 4B | ~2.8 GB | #1 in fine-tuned benchmarks, strong multilingual |
| 2 (GPU) | Qwen3-8B-GGUF | 8B | ~5 GB | Strongest instruction-following at this tier |
| 2 (GPU) | DeepSeek-Qwen3-8B-GGUF | 8B | ~5 GB | DeepSeek distillation quality |
| 3 | Llama-3.2-3B-Instruct-GGUF | 3B | ~2 GB | 128K context, good instruction following |
| 3 | Gemma-3-4b-it-GGUF | 4B | ~2.8 GB | Solid all-rounder |
| 4 | Qwen3-1.7B-GGUF | 1.7B | ~1.2 GB | Rivals vintage 7B models |
| 4 | Llama-3.2-1B-Instruct-GGUF | 1B | ~1.5 GB | Minimal hardware, still usable |

**CPU-first rationale.** scholarposter runs as an unattended cron job. GPU may not be
available or may be dedicated to other workloads. Lemonade's llamacpp backend
auto-selects CPU/GPU at runtime, but 3–4B models are fast on CPU while producing
summaries nearly indistinguishable from larger models; summarization degrades less
under quantization than code generation.

**If you have a GPU:** Pull an 8B model (`lemonade pull Qwen3-8B-GGUF`) and it will
be used automatically. Reorder `preferred_models` in config to prioritize it.

**Quantization:** All models use Q4_K_M quantization, the community consensus for
best quality/speed tradeoff on CPU, retaining 90–95% of full-precision quality.

**Context window:** Default `ctx_size = 32768`. Each call gets at most
`ctx_size - 2 * prompt_bytes` bytes of text, where `prompt_bytes` is the longest prompt the
summarizer sends (it goes before and after the text). That is half of the window at 2 bytes per token (the worst case for
math-heavy or non-English text), so the reply has room. A text over that budget is
split into chunks (at Markdown headings, paragraphs and sentence ends); each chunk is
summarized, and the chunk summaries are joined and summarized again until they fit.
There is no global size cut. A smaller `ctx_size` saves RAM and means more chunks. If
`ctx_size` is not larger than twice the prompt, the backend is skipped for the run.

**Load the model with the configured context.** The budget assumes the model runs with
`ctx_size` tokens. If the loaded model has a smaller window (for example one loaded by
hand earlier), it can cut a chunk without an error. Run `lemonade unload` and let
scholarposter load the model, or load it with `--ctx-size` equal to `ctx_size`.

### Available models

```bash
lemonade list               # all available (Downloaded column shows Yes/No)
lemonade list --downloaded  # only downloaded
curl http://127.0.0.1:13305/v1/models  # currently loaded
```

---

## agy (cloud)

scholarposter calls the [agy (Antigravity CLI)](https://github.com/davdittrich/agy)
for non-interactive summarization. agy sends the text to a cloud
service, which summarizes it. The call runs in an empty temporary
directory with `--sandbox --mode plan`: the sandbox restricts terminal access and
plan mode keeps agy from acting on the text. The prompt and the text go to agy on
stdin as one stream-json line (`--print "" --input-format stream-json
--output-format stream-json`), so they do not appear in the process list. The
summary is the `response` of the last `result` event, and the call counts it only
when `result.status` is `SUCCESS`.

agy runs with an allowlisted environment, so the secrets that scholarposter loads
(for example `BLUESKY_PASSWORD` and `LINKEDIN_ACCESS_TOKEN`) never reach it or the
cloud service. The child receives `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TERM`,
`TMPDIR`, `DBUS_SESSION_BUS_ADDRESS`, `XDG_RUNTIME_DIR`, the proxy variables
(`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, and the lowercase forms),
`SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, and every variable that starts
with `LC_`, `XDG_`, `AGY_`, `ANTIGRAVITY_`, `GOOGLE_` or `GEMINI_`. To pass another
variable to agy, add it to `_ENV_NAMES` in `scholarposter/agy_client.py`.

### Install

```bash
# Install agy: see https://github.com/davdittrich/agy for install instructions
# Verify:
agy --version
```

### Authenticate

agy signs in with your Google account. Run any interactive `agy` session once to
complete OAuth if needed.

Verify the CLI is on your PATH:

```bash
which agy
```

### Verify

```bash
agy --print "Summarize in one sentence: The sky is blue because of Rayleigh scattering."
```

### Configure in `config.toml`

```toml
[enrichment.summarization]
backends = ["agy", "extractive"]

[enrichment.summarization.agy]
model = "gemini-4-hydrogen-low"    # Hydrogen tier, low effort; or "" for CLI default
timeout_seconds = 90               # per call; cloud calls take 25 to 50 s
```

### Model selection

| Model | Tier | Effort | Best for |
|-------|-------|------|----------|
| `gemini-4-hydrogen-low` | Hydrogen tier | Low effort | Summarization, triage |
| `gemini-4-carbon-high` | Carbon tier | High effort | Complex analysis |
| `""` (empty) | CLI default | Varies | Use whatever CLI is configured with |

### Graceful degradation

If the `agy` binary is not on PATH, or a call times out, the agy backend logs one
WARNING and the list continues to the next entry. No crash. Either failure marks
the backend as down: for the rest of the run (one `run`, `retry` or `enrich` command) the
summarizer skips it, so a later link does not repeat the failed call. Any other
failure (a bad `result.status`, an empty reply, a non-zero exit) fails that call
only.

Lemonade and Ollama behave the same way. A connection error or a timeout marks the
backend as down for the rest of the run. An empty reply, an HTTP error status or
"no model available" does not. `extractive` is never skipped. A slow single call
can therefore mark a healthy backend as down until the run ends. A timeout on a
text that needs several calls (map-reduce) is the exception: it logs one WARNING
and fails that link only, without marking the backend as down.

---

## Ollama (local LLM)

[Ollama](https://ollama.ai) runs a local inference server. scholarposter calls it
via HTTP at `/api/generate`.

### Install

```bash
curl -fsSL https://ollama.ai/install.sh | sh
systemctl enable --now ollama
```

### Pull a model

| Model | Pull command | RAM needed | Best for |
|-------|-------------|-----------|----------|
| `hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M` | `ollama pull hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M` | ~1.2 GB | Default; small and fast on CPU |
| `gemma3:12b` | `ollama pull gemma3:12b` | ~8.2 GB (model file) | Strong instruction following; set `think_off = false` |
| `phi4-mini:3.8b` | `ollama pull phi4-mini:3.8b` | ~2.5 GB (model file) | Lightweight; set `think_off = false` |

### Verify

```bash
curl http://localhost:11434/api/generate \
  -d '{"model":"hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M","prompt":"hello","stream":false,"think":false}'
```

### Configure in `config.toml`

```toml
[enrichment.summarization]
backends = ["ollama", "extractive"]

[enrichment.summarization.ollama]
model = "hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M"
host = "http://localhost:11434"
timeout_seconds = 30
num_ctx = 32768      # sent as options.num_ctx
think_off = true     # sends think:false
```

`think_off` is verified on LFM3 only. Without it, LFM3 returns its reasoning in
`response` and takes 15 to 29 s. A model that rejects the `think` field fails with an
`HTTPError` WARNING and the chain moves on: set `think_off = false` for such a model.
If a response still holds `</think>`, scholarposter keeps only the text after the last one.

If Ollama runs on a different machine, change `host` to that machine's address and
ensure port 11434 is reachable.

---

## Custom prompt

The summarization prompt applies to all LLM backends (agy, Lemonade, Ollama).
It is sent as the system prompt; the article text follows as the user input.
A long text is summarized in chunks with a built-in prompt; your prompt applies to
the final call only (a text that fits one call gets your prompt directly).

Every LLM backend gets one more instruction after your prompt. It asks for five
versions of the summary, one per line, from the most detailed to the shortest. A
small model cannot count characters, so the code counts: it takes the longest line of
at most `max_chars` characters, a complete sentence before a fragment. Think blocks,
list numbers and length notes such as `*(152 characters)*` are removed first. If no
line fits, the shortest line is cut at a word boundary and ends in `…`. Your prompt
needs no edit.

```toml
[enrichment.summarization]
prompt = "In one sentence, describe the main finding of this research for a non-specialist audience."
max_chars = 150
```

The extractive backend ignores the prompt; it uses statistical sentence selection
rather than generative text.

---

## Cron PATH fix

Cron runs with a minimal PATH. If `agy` or `lemonade` is not in `/usr/bin` or
`/bin`, cron will not find it. Add a PATH line at the top of your crontab:

```
PATH=/usr/local/bin:/usr/bin:/bin:/home/user/.local/bin
```

Replace the last entry with the directory containing your `agy` or `lemonade`
binary.
