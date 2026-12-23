# LiteLLM — generate `model_list` from a ModelLens audit

LiteLLM already tells you when a model **you configured** breaks: it runs
`_run_model_health_check`, keeps a background health check and shares results
across workers. That is not the gap this fills.

The gap is one step earlier. A gateway advertises hundreds of models; LiteLLM
only knows the ones you hand it. Choosing that list by hand means either
configuring too few, or pasting in the catalog and inheriting its dead entries —
in the audit published with this repo, **145 of 359 advertised models never
answered a single real request**.

`make_model_list.py` reads an audit and emits a `model_list` containing only
models that answered. Optionally require measured protocol checks (for example
`--require stream,tools`) so a chat-only success is not enough for a model used
with streaming or tool calls.

## Use it

```bash
# 1. Measure the gateway (real completions; 2 passes ≈ 2 × models requests)
modellens --config config.json --data history.json --once audit \
  --endpoint gw --limit 200 --passes 2 --json > audit.json

# 2. Turn it into a LiteLLM config
python integrations/litellm/make_model_list.py \
  --audit audit.json \
  --base-url https://your-gateway/v1 \
  --api-key-env GATEWAY_API_KEY > litellm.yaml
```

```yaml
model_list:
  - model_name: "vendor/model"
    litellm_params:
      model: "openai/vendor/model"
      api_base: "https://your-gateway/v1"
      api_key: "os.environ/GATEWAY_API_KEY"
      # ModelLens: reliable, low evidence, success_lower=34.2, median_ms=1242.5
```

`openai/` is the right prefix for any OpenAI-compatible gateway. Change it with
`--prefix` if you are pointing at a native provider.

## Options

| flag | default | meaning |
|---|---|---|
| `--keep` | `reliable,flaky` | verdicts to include (`reliable`, `flaky`, `down`, `blocked`). `reliable` is the strict mode; `blocked` and `down` are excluded by default |
| `--min-success` | *(none)* | drop models whose `success_lower` is below this percent |
| `--require` | *(none)* | comma-separated measured checks to require: `chat`, `visible`, `exact`, `stream`, `complete`, `tools`, `json` |
| `--exclude` | *(none)* | regex of model ids to skip, e.g. `:free$` |
| `--limit` | *(none)* | keep at most N models |
| `--prefix` | `openai/` | LiteLLM provider prefix |

### What `--require` proves

- New audits carry `checks.<name>.last` (plus `tested`, `passed`, `at`). A
  required check passes only when `last` is exactly `true`. Missing checks and
  unknown names fail: the CLI exits with an error on an unknown `--require`
  name or non-string list entry.
- Older audits have only boolean/count fields (`ok`, `stream_ok`, `tools_ok`).
  Those mean **at least one pass was observed**, not that the latest attempt
  passed, and carry no per-check timestamp. They are accepted as legacy
  evidence but cannot substitute for a latest-result check; run a fresh audit
  before relying on `--require stream` or tools.
- `chat` is always required alongside requested checks. Models with
  `verdict: "non_chat"` or `"blocked"` are never included by default and do not
  count as dead chat models.

Example:

```bash
python integrations/litellm/make_model_list.py \
  --audit audit.json --base-url https://your-gateway/v1 \
  --require stream,tools > litellm.yaml
```

## Two things that will bite you

**`success_lower` is not a success rate.** It is the 95% Wilson lower bound, so
it is deliberately pessimistic: 2 of 2 scores **34.2**, 5 of 5 scores 56.6, 20 of
20 scores 83.9. Consequences:

- `--min-success 50` with a two-pass audit returns **nothing**. Either lower the
  threshold, or run more passes (`--passes 5`) so the bound can rise.
- Sorting is by this bound, so a model proven over many probes outranks one that
  answered a single lucky request. That is intended.

**This file ages.** An audit is a snapshot; quotas and catalogs change hourly.
Regenerate it on a schedule rather than editing it, and let LiteLLM's own health
checks cover the runtime window in between.

## Licence

MIT.
