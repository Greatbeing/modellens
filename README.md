<!-- mcp-name: io.github.Greatbeing/modellens -->

<div align="center">

# 🔭 ModelLens

### Know which models on your gateway actually answer.

**Active liveness probing for OpenAI-compatible gateways.** Real completions,
your own traffic as free evidence, and a live status any router, UI or agent
can consume.

[![PyPI version](https://img.shields.io/pypi/v/modellens-mcp.svg?color=2563eb)](https://pypi.org/project/modellens-mcp/)
[![PyPI downloads](https://img.shields.io/pypi/dm/modellens-mcp.svg?color=7c3aed)](https://pypistats.org/packages/modellens-mcp)
[![Tests](https://github.com/Greatbeing/modellens/actions/workflows/test.yml/badge.svg)](https://github.com/Greatbeing/modellens/actions/workflows/test.yml)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab)](pyproject.toml)
[![Zero deps](https://img.shields.io/badge/dependencies-0-16a34a)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b)](LICENSE)
<br>
[![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.Greatbeing%2Fmodellens-blue)](https://registry.modelcontextprotocol.io/servers/io.github.Greatbeing/modellens)
[![Live status](https://img.shields.io/badge/status-live_probe_report-blue)](https://greatbeing.github.io/modellens/)
[![Magpie gateway: models alive](https://img.shields.io/endpoint?url=https%3A%2F%2Fgreatbeing.github.io%2Fmodellens%2Fapi%2Fbadge%2Fmagpie.json)](https://greatbeing.github.io/modellens/api/gateways.json)

</div>

**A gateway advertised 359 models. 145 of them (40%) never answered a single
real request.** Channel-level health checks test one model per channel, so the
other dead models on the same channel stay listed. Free models fail silently:
quota exhausted, upstream gone, the model name wrong.

ModelLens measures what the list only claims:

| | |
|---|---|
| 🧪 **Audit** | `modellens --once audit --passes 2` — one real completion per model, Wilson lower bound, failure classes. Shareable markdown + JSON. |
| 📡 **Monitor** | `modellens-monitor` — stays running, probes only what is due, watches for new/removed models, and reads the gateway's own request log as **zero-token evidence** (72% of a real catalogue). Writes `status.json` + `status.md`. |
| 🧭 **Use it** | OpenAI-compatible proxy (`model: "auto"`), Open WebUI Pipe, LiteLLM `model_list`, New API audit + cleanup, public JSON API and a shields badge. |

**Measured, not promised** — this repository ships its own numbers, reproducible
with [benchmarks/reproduce.py](benchmarks/reproduce.py):

- **359 models → 214 answered at least once; 145 never did.**
- **72%** of those 359 were covered by *real traffic* within 24 hours — their
  liveness costs zero tokens.
- On two live cloud gateways the monitor went from **~12,000 → ~850 probe
  requests/day** using adaptive intervals, structural-failure backoff and
  passive usage evidence.

## 60-second start

```bash
pip install modellens-mcp

cat > config.json <<'EOF'
{"endpoints": [{"name": "gw", "base_url": "https://your-gateway/v1", "api_key": "sk-..."}]}
EOF

# One real completion per model (use --limit/--passes to control spend)
modellens --config config.json --data history.json --once audit --endpoint gw --limit 50 --passes 2

# Keep status current: probe alive models every 4h, take free liveness from Magpie's log
modellens-monitor --config config.json --data history.json --status status.json \
  --alive-interval 14400 --usage-log ~/.config/magpie/usage.jsonl
```

`status.json` is `modellens/status@1`: per-model state, why it failed, when it
last worked, and when it is due next. Any router, UI or agent can read it; a
live sample is published at [greatbeing.github.io/modellens](https://greatbeing.github.io/modellens/).

**Docs:** [Quickstart](docs/quickstart.md) · [Monitor](docs/monitor.md) ·
[Scoring](docs/scoring.md) · [Integrations](docs/integrations.md) ·
[Benchmarks](benchmarks/README.md) · [Live status](https://greatbeing.github.io/modellens/)

ModelLens is free and open source (MIT), has no paid tier and no hosted service.
Zero dependencies: Python 3.9+ standard library only; the optional plugins in
[`integrations/`](integrations/) run inside other apps and use their libraries.

## Why

If you run more than one model provider, you already have this problem:

- The gateway says it serves 89 models. How many actually answer?
- Which one is fast *today*? Yesterday's answer is already stale.
- Your router picks the first entry in a list — and the first entry is slow.
- Failures are invisible until a user complains.

ModelLens makes that visible. It is the difference between trusting a model
list and measuring it.

Real example from a live gateway (89 models, 16 probed):

```
magpie/kilo/nvidia/nemotron-3.5-super-vl:free     97.6  100.0%    0.0%      628ms   healthy
magpie/auto/beam-free                             96.6  100.0%    0.0%      909ms   healthy
magpie/longcat/LongCat-2.5                        88.4  100.0%    0.0%     3104ms   mixed
magpie/group/daily                                70.0  100.0%    0.0%    77345ms   mixed
magpie/radeon-cloud/DeepSeek-V4.1-Flash           70.0  100.0%    0.0%    87388ms   mixed
magpie/nvidia/deepseek-ai/deepseek-v4.1-flash     0.0    0.0%  100.0%         -    unreliable
magpie/modelscope/Qwen/Qwen3.8-27B                 0.0    0.0%    0.0%         -    quota_blocked
```

The default routing group was putting an 87-second model first and a 0.9-second
model third. ModelLens found that in one pass.

---

## Install

```bash
# from PyPI
pip install modellens-mcp
modellens --config config.json --data history.json --once ranking
```

or straight from source — no dependencies, no install step:

```bash
curl -fsSL https://raw.githubusercontent.com/Greatbeing/modellens/main/modellens.py -o modellens.py
python3 modellens.py --config config.json --data history.json --once ranking
```

## Configure

```json
{
  "endpoints": [
    {"name": "magpie",  "base_url": "http://127.0.0.1:3425/v1", "api_key": ""},
    {"name": "openai",  "base_url": "https://api.openai.com/v1", "api_key": "sk-..."},
    {"name": "ollama",  "base_url": "http://127.0.0.1:11434/v1"}
  ]
}
```

`api_key` may be empty for a localhost gateway. `models` optionally filters the
advertised list; `enabled: false` disables an endpoint without deleting it.

### Optional endpoint presets

A preset only prefills `name`, `base_url` and the `api_key` environment variable —
nothing else. Presets get no scoring, ranking or routing preference of any kind:
every gateway is probed by the same rules and the numbers are published as
measured. Any OpenAI-compatible gateway works without a preset (plain entry).

| preset | base URL | API key env |
|---|---|---|
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `siliconflow` | `https://api.siliconflow.cn/v1` | `SILICONFLOW_API_KEY` |
| `deepinfra` | `https://api.deepinfra.com/v1/openai` | `DEEPINFRA_API_KEY` |
| `groq` | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| [`opendesign-go`](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) | `https://amr-link.open-design.ai/v1` | `OPENDESIGN_API_KEY` |

> **Affiliate link.** Signing up for OpenDesign Go through the link above earns
> ModelLens a referral commission, at no extra cost to you. It buys nothing
> else: the preset is not a measurement input, and a gateway that pays earns no
> rank, no score adjustment and no softer write-up. See
> [How ModelLens makes money](#how-modellens-makes-money).

```json
{
  "endpoints": [
    {"preset": "openrouter"},
    {"preset": "opendesign-go", "enabled": false}
  ]
}
```

```bash
export OPENROUTER_API_KEY="sk-..."
modellens --config config.json --data history.json --once list_models
```

Entries override any preset field (`name`, `base_url`, `api_key`, `enabled`);
unknown presets without a `base_url` are skipped. Preset entries stay connection
details only. Affiliate links are welcome for any gateway that runs a referral
programme, as long as each one is labelled: a table where only one vendor is
monetised reads as an ad slot, not a list.

## Affiliate disclosure

Some gateway links in this README are affiliate links: if you sign up through
one, the gateway pays ModelLens a referral commission. They are labelled where
they appear. You pay nothing extra; the project earns on a choice you were
already making.

ModelLens is free and open source; it has no paid tier, no hosted service and no
subscription. Affiliate links are the only revenue.

The rule that makes this work: **measurement is independent of revenue.** Scoring,
ranking, routing and audit output never read revenue data. No gateway gets a
higher score, a better position or a softer write-up because of a referral
relationship.

What ModelLens will not do: paid placement in rankings, undisclosed affiliate
links, or edits to a measured result at a partner's request.

## Run as an MCP server

Point any MCP client at it:

```json
{
  "mcpServers": {
    "modellens": {
      "command": "python3",
      "args": ["/path/to/modellens.py",
               "--config", "/path/to/config.json",
               "--data",   "/path/to/history.json"]
    }
  }
}
```

Works with Claude Desktop, Cursor, Windsurf, VS Code, and any other MCP client.

### DeepSeek Harness

Register it in the profile's `cordis.patch.yml` (note: a new entry needs
`- insert:`, not a bare `- id:` — a bare one means "modify an existing entry"):

```yaml
- insert:
    - id: modellens
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: "modellens"
        transport: "stdio"
        command: "python3"
        args:
          - "/data/workspace/modellens/modellens.py"
          - "--config"
          - "/data/workspace/modellens/config.json"
          - "--data"
          - "/data/workspace/modellens/history.json"
```

Then restart `dsh web`. Verified: the server runs as a child process of
`dsh-web` (`pgrep -P $(systemctl --user show dsh-web -p MainPID)`).

### Tools

| Tool | What it does |
|---|---|
| `list_models` | What each endpoint advertises (optional substring filter) |
| `probe` | Real requests: latency, success, streaming + TTFT, tool calls (`workers` optional) |
| `ranking` | Quality ranking from recorded history |
| `recommend` | Best model for a profile: `fast` (≥90% success) \| `cheap` (zero-priced if advertised) \| `capable` |
| `report` | The whole picture as markdown |
| `audit` | One endpoint end to end: every advertised model probed, a shareable health report (`passes` for multi-round evidence — see [Audit a gateway](#audit-a-gateway)) |

`ranking` / `recommend` / `report` score from recorded history but also do a
live read-only `GET /models` on each endpoint (no inference, no token cost).

### Example

```
probe(limit=20, check_tools=true, check_stream=true)
ranking(limit=10)
recommend(profile="fast")
```

`probe(workers=4)` runs probes concurrently (faster, but see the honest notes:
concurrency can self-induce 429s). Default is `workers=1` — sequential. `limit`
and `workers` are clamped (1–200, 1–16): `limit=-5` would otherwise slice
backwards and `workers=500` would fork 500 threads.

A probe only counts as success when the response is an actual completion. An
HTTP 200 that carries `{"error": ...}` (gateways wrap upstream failures like
this), `choices: []`, empty content, or a non-JSON body is recorded as a
failure with the reason — a status code alone is not evidence.

`check_stream` (on by default) opens a real `stream: true` request and measures
time-to-first-token (TTFT); `stream_ok` means the SSE stream delivered at least
one real token chunk and contained no error event.

Verdicts: `healthy` (≥95% success, <3 s median) · `mixed` · `unreliable`
(≥30% cancelled) · `quota_blocked` (all 429) · `auth_error` (all 401/403 — a
key/permission problem, not a flaky model) · `dead` (all 404) · `failing` (0%
success from real errors such as 5xx/timeouts) · `stale` (not probed in the
last 6 h — the evidence is too old to route on, so the model is never
recommended) · `untested`.

---

## Audit a gateway

One command, one shareable report: how many of the models a gateway advertises
actually answer right now, how fast, and why the rest fail.

```bash
modellens --config config.json --data history.json --once audit --endpoint gw --limit 100 > audit.md
```

The report has a summary (advertised vs. working, latency p50/p90/max, time to
first token, streaming and tool-call support), a failure breakdown (404, 429,
auth, 5xx, timeouts, unusable 200s) and every probed model. Each probe is one
real, billed completion, so set `--limit` to what you are willing to spend.
Results are also saved as probe history, so `ranking` and the proxy reuse them.

### A report you intend to publish

One probe per model is a snapshot: a single lucky reply is worth only ~21% under
the Wilson scoring below. Pass `--passes` to probe each model several times —
the passes are interleaved so a brief hiccup cannot land on one end of the list
— and the report folds them per model, marking each `reliable`, `flaky` or
`down` and ordering by how certain its success rate is:

```bash
modellens --config config.json --data history.json --once audit --endpoint gw --limit 100 --passes 5 > audit.md
```

Keep it sequential. Probes run one at a time by default, and that is the honest
setting: in a real run, four models looked `flaky` with ~11 s medians at
`--workers 4`, and came back `reliable 5/5` at 1–5 s when probed one at a
time — the 429s were the audit hitting the gateway's rate limit, not the
models failing. If you do raise `--workers`, the report says so and flags any
429s next to the failure table.

### Machine-readable output

`audit` and `report` also emit JSON, so other tools can consume the measurement
instead of parsing a markdown table:

```bash
modellens --config config.json --data history.json --once audit --endpoint gw \
  --limit 100 --passes 2 --json > gw.json
modellens --config config.json --data history.json --once report --json > report.json
```

Over MCP the same switch is `{"format": "json"}`. The shape is a contract — a
router hook or a model-picker filter reads these keys:

```json
{
  "schema": "modellens/audit@1",
  "gateway": "gw",
  "generated_at": "2026-12-16T00:00:00Z",
  "workers": 1,
  "summary": {
    "advertised": 359, "probed": 359, "passes": 2,
    "alive": 214, "alive_pct": 59.6,
    "reliable": 199, "flaky": 15, "never": 145,
    "latency_ms": {"p50": 1938.0, "p90": 8140.0, "max": 85200.0},
    "ttft_ms": {"p50": 1133.0},
    "stream": {"ok": 381, "known": 413},
    "tools": {"ok": 0, "known": 0}
  },
  "failures": [{"reason": "bad request (400, model rejects the call)", "models": 47}],
  "models": [
    {"id": "vendor/model", "verdict": "reliable", "probes": 2, "ok": 2,
     "success_lower": 34.2, "median_ms": 1062.5, "ttft_ms": 453.0,
     "stream_ok": true, "tools_ok": null, "fail": null, "low_evidence": true}
  ]
}
```

- `verdict` is one of `reliable` (answered every probe), `flaky` (some) or
  `down` (none).
- `success_lower` is the 95% Wilson lower bound on success — sort a router by
  it, not by the raw rate, or a single lucky probe wins.
- `low_evidence` marks fewer than 5 probes. Treat those rows as a snapshot.
- `report --json` uses `schema: modellens/report@1` and carries the full
  `build_ranking` rows (`score`, `success_rate`, `verdict`, `p95_latency_ms`, …).

### Published audits

Real reports, run against real catalogs with the command above:

- [audits/magpie-2026-12.md](audits/magpie-2026-12.md) — 359 models advertised,
  718 real completions (2 passes each), 60% answered at least once.

The point of publishing these is that anyone can rerun them: same tool, same
passes, same scoring, and the gateway's catalog is the only input. Catalogs move
— that gateway advertised 359 models when the audit ran and 356 a couple of hours
later — so each report describes the set it actually probed, not today's list.

### Public API and badges

The same numbers are served as static JSON, so another project can consume them
without depending on anyone's uptime:

| URL | What |
|---|---|
| [`api/gateways.json`](https://greatbeing.github.io/modellens/api/gateways.json) | every audited gateway, newest audit each |
| [`api/<gateway>.json`](https://greatbeing.github.io/modellens/api/magpie.json) | one gateway's full audit (`modellens/audit@1`) |
| [`api/badge/<gateway>.json`](https://greatbeing.github.io/modellens/api/badge/magpie.json) | shields.io endpoint payload |

Drop a live health badge on any gateway or client README — the number is
measured, and it updates when the audit is republished:

```markdown
![models alive](https://img.shields.io/endpoint?url=https%3A%2F%2Fgreatbeing.github.io%2Fmodellens%2Fapi%2Fbadge%2Fmagpie.json)
```

## Monitor: keep model status current

`audit` is one pass and stops; free models change state hourly. `modellens-monitor`
stays running: it probes the models that are due, adapts the cadence to what it
finds, and writes a live status file a person or another tool can read.
Full flag reference, cost model and caveats: [docs/monitor.md](docs/monitor.md).

```bash
modellens-monitor --config config.json --data history.json --status status.json
```

- **Adaptive cadence** — a model that answered is re-checked after
  `--alive-interval` (default 3600s); one that is down waits `--down-interval`
  (default 21600s). Never-probed models go first, then the oldest.
- **Failures that cannot fix themselves are checked rarely.** A model whose last
  probe returned 400, 402, 403, 404 or 410 is removed, unpaid, unauthorised or
  refuses chat — waiting will not change it. Those wait `--structural-interval`
  (default 86400s) instead of `--down-interval`. On the gateways measured, 72%
  and 85% of the down models were in this group, so this is most of the wasted
  quota. A transient failure (429, timeout, 5xx) keeps the shorter interval
  because it really can recover.
- **Sequential** — one probe at a time, the honest setting (concurrency caused
  self-inflicted 429s in testing). `--batch` caps how many models one pass probes.
- **Transitions** — `alive → down` and `down → alive` are recorded in
  `status.json` (last 100) and printed; `--webhook URL` POSTs each one as JSON.
- **Catalog changes** — every `--discover-interval` (default 600s) it re-reads
  `/models` and diffs it against the previous list: newly listed models are
  recorded in `catalog.changes` (and a `{"event":"catalog",…}` POST to
  `--webhook`) and get probed on the next pass — a newly added free model has
  no evidence yet so it goes first. Removed models drop out of the list.
- **Passive evidence, zero tokens** — `--usage-log` points at the gateway's own
  request log (Magpie's `~/.config/magpie/usage.jsonl`). Every served request in
  it is evidence: a model that just answered is proven alive without a probe,
  and a failure there records why. Those models are then probed only every
  `--usage-interval` (default 86400s), because their traffic *is* the probe —
  if one breaks, the next real request writes the error to the same log.
  Measured on a 359-model catalogue: 260 models were covered by real traffic in
  24 hours, cutting active probes by 72%. The log is read from a byte offset and
  only the newest sample per model is kept, so it never floods the history file.
- **Two files** — `status.json` (schema `modellens/status@1`) and `status.md`.

`--once` probes up to `--batch` due models, writes status and exits (cron /
systemd-timer friendly). `--no-stream` halves the requests per probe;
`--contains` limits monitoring to a substring of model ids.

```json
{
  "schema": "modellens/status@1",
  "gateway": "magpie",
  "updated_at": "2026-12-16T01:00:00Z",
  "summary": {"advertised": 359, "monitored": 359, "alive": 214, "down": 145,
              "structural_down": 102, "passive_alive": 164, "passive_down": 96,
              "unknown": 0, "alive_pct": 59.6},
  "models": [
    {"id": "agnes/agnes-3.0-flash", "state": "alive", "fail": null,
     "fail_status": null, "evidence": "usage",
     "latency_ms": 797.0, "probed_at": "2026-12-16T00:59:00Z",
     "last_ok_at": "2026-12-16T00:59:00Z", "next_due_at": "2026-12-16T01:59:00Z"}
  ],
  "transitions": [
    {"at": "2026-12-16T00:55:00Z", "model": "auto/x", "from": "alive", "to": "down",
     "fail": "quota / rate limit (429)"}
  ],
  "catalog": {"checked_at": "2026-12-16T01:00:00Z", "total": 359,
              "ids": ["agnes/agnes-3.0-flash"],
              "changes": [{"at": "2026-12-16T01:00:00Z", "change": "added",
                           "model": "auto/new-free:free"}]},
  "usage": {"log": "~/.config/magpie/usage.jsonl", "offset": 32048061,
            "max_age_s": 86400.0, "models": 260}
}
```

Run it as a service: [`deploy/modellens-monitor.service`](deploy/modellens-monitor.service).

## Integrations

ModelLens is most useful where a model list is trusted and shown to a person.

| Integration | What it does | Status |
|---|---|---|
| **[Open WebUI Pipe](integrations/openwebui/)** | Fronts a gateway in Open WebUI and lists only the models an audit measured as alive — in a live run, 356 advertised models became 215 visible. Fails open: an unreachable audit shows everything rather than emptying the picker. | ready |
| **[LiteLLM](integrations/litellm/)** | Generates a `model_list` containing only models that answered. LiteLLM health-checks what you configured; this decides what to configure. | ready |
| **[New API](integrations/newapi/)** | Model-level health audit for a New API gateway via its admin API: every channel × every model it claims, tested with New API's own channel-test endpoint. New API's 渠道健康 tests only one model per channel. `--apply-prune` removes models that failed on a channel from its model list (backup first, `--restore` to undo); without it, read-only plus dry-run candidates. | ready |
| **JSON API** | [`api/gateways.json`](https://greatbeing.github.io/modellens/api/gateways.json) and [`api/<gateway>.json`](https://greatbeing.github.io/modellens/api/magpie.json) — anything that routes models can read them | live |
| **Badge** | A measured health badge for any gateway README (see above) | live |
| **MCP** | `audit` / `report` over MCP with `format=json` | live |

## How it scores

Every probe is a real request, so the numbers are evidence, not estimates.

**In one line:**

```math
\text{score} = 0.5 \times \text{success} + 0.3 \times \text{speed} + 0.2 \times \text{stability}
```

Each part is a 0–100 number:

| Part | Weight | What it measures | How it is computed |
|---|---|---|---|
| 🎯 **success** | 50% | Does it answer? | Success rate, **discounted for small samples** (below) |
| ⚡ **speed** | 30% | How fast? | `100 × (1 − median / 8 s)`: 0 s → 100, 4 s → 50, ≥ 8 s → 0 |
| 🛡️ **stability** | 20% | Does it hang or get cut off? | `100 − 2 × cancel rate`: 0% → 100, 50% → 0 |

A model with **0% success scores 0**, whatever its speed.

#### Why "discounted for small samples"?

One lucky reply is not proof. ModelLens scores success on the
[Wilson](https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval)
95% lower bound: *the success rate we can be 95% sure the model beats*. The
fewer the probes, the bigger the discount:

| Probes that succeeded | Raw rate | Counted as |
|---|---|---|
| 1 of 1 | 100% | **21%** |
| 5 of 5 | 100% | **57%** |
| 20 of 20 | 100% | **84%** |
| 40 of 40 | 100% | **91%** |

<details>
<summary>The formula (for the curious)</summary>

With $k$ successes out of $n$ probes, $\hat p = k/n$ and $z = 1.96$:

```math
\text{success} = 100 \times \frac{\hat p + \frac{z^2}{2n} - z\sqrt{\frac{\hat p(1-\hat p)}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}
```

</details>

#### Worked example

| | Lucky model | Proven model |
|---|---|---|
| Evidence | 1 of 1 ok, 150 ms | 40 of 40 ok, 400 ms |
| success × 0.5 | 21 × 0.5 = 10.3 | 91 × 0.5 = 45.6 |
| speed × 0.3 | 98 × 0.3 = 29.4 | 95 × 0.3 = 28.5 |
| stability × 0.2 | 100 × 0.2 = 20.0 | 100 × 0.2 = 20.0 |
| **score** | **59.8** | **94.1** |

The lucky model is faster, but the proven one ranks first. Rows with fewer
than 5 probes are also flagged `low_evidence`.

History is kept per model (newest 200 probes) in `history.json`, so rankings
improve as you use it. One file can be shared by several writers — the CLI and the
MCP server coordinate through an advisory file lock
and merge on write, so a concurrent probe batch is never clobbered; a history
file that cannot be parsed is copied aside as `history.json.corrupt-<ts>`
instead of being overwritten.

---

## Proxy: route on evidence

`modellens_proxy.py` is an OpenAI-compatible `/v1/chat/completions` proxy that
picks the model from what ModelLens measured, then fails over when upstream
misbehaves. Point your client at it and send `model: "auto"`:

```bash
python3 modellens.py --once probe --limit 20 --check-tools   # seed the evidence
python3 modellens_proxy.py --config config.json --data history.json
# → modellens-proxy on http://127.0.0.1:8766

curl -s localhost:8766/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto:fast","messages":[{"role":"user","content":"hi"}]}'
```

A **real model id passes through untouched**, so the proxy is drop-in: existing
clients keep working, and only `auto*` requests are routed.

| alias | picks |
|---|---|
| `auto` | the configured default profile |
| `auto:fast` | lowest median latency among models ≥90% success |
| `auto:capable` | highest quality score |
| `auto:cheap` | zero-priced models when the endpoint advertises pricing |
| `auto:balanced` | score per second of latency; with ≥20 samples the p95 tail counts too (median + 0.5 × (p95 − median)), so a steady model beats a spiky one |

Every response says what happened, so a routing decision is never a mystery:

```
X-Modellens-Model: gpt-4o          X-Modellens-Reason: best|sticky|explore
X-Modellens-Endpoint: a            X-Modellens-Attempts: 1
X-Modellens-Profile: fast          X-Modellens-Evidence: probe n=12, age=0.1h
X-Modellens-Fallback-From: a/mini  (only when a retry happened)
X-Modellens-Tokens: 1000+500       (non-stream only, from the upstream usage block)
X-Modellens-Cost-USD: 0.00125      (only when the endpoint advertises pricing)
```

`config.json` gains an optional `proxy` section:

```json
{
  "endpoints": [
    {"name": "a", "base_url": "http://127.0.0.1:3425/v1", "api_key": "sk-...",
     "capabilities": {"gpt-4o": {"tools": true, "json": true, "vision": true,
                                 "ctx": 128000}}}
  ],
  "proxy": {
    "listen": "127.0.0.1:8766",
    "profile": "capable",
    "table_ttl_s": 30,
    "max_attempts": 3,
    "explore_ratio": 0.05,
    "sticky_ttl_s": 1800,
    "probe": {"enabled": true, "interval_s": 900, "limit": 3, "check_tools": true},
    "pool": {"max_idle": 8, "idle_s": 60},
    "deny": ["*-preview"]
  }
}
```

Operational endpoints: `GET /modellens/table` (every candidate plus why it was
blocked), `GET /modellens/explain` (dry-run a decision), `GET /modellens/health`
(spend, breakers, pool), `GET /modellens/metrics` (Prometheus: requests,
failovers, tokens, cost per model, pool hits). `X-Modellens-Dry-Run: 1` returns
the decision without calling any upstream — the safe way to try it in production.

Behaviour worth knowing:

- **Client credentials are not forwarded by default.** The proxy always
  sends the endpoint's own `api_key` upstream, never the client's
  `Authorization` header, so a key for one provider cannot leak to
  another when a request is routed or failed over. Set
  `"forward_client_auth": true` in the `proxy` section only if your
  upstream expects the client's own credential (compatibility mode) —
  understand that the client's key will then be sent to whichever
  endpoint serves the request.
- **Failover only before the first byte.** After bytes reach the client a retry
  would duplicate output and the token bill, so the error is surfaced instead.
- **A 4xx is never retried** and never recorded as a model failure: it is the
  request's or the key's fault, and recording it would poison the score.
- **Capabilities are three-state.** `stream`/`tools` come from probes; `json`,
  `vision` and the context window cannot be measured, so declare them under
  `capabilities` (or set `permissive_caps: true` to route anyway). Requests that
  need a tool call skip models whose `tools` was never verified — enable
  `probe.check_tools` and the prober turns that "unknown" into a real answer.
- **Spend is accounted, not guessed.** Token counts come from the upstream
  `usage` block (including the final SSE chunk when the gateway sends one) and
  cost from the endpoint's advertised per-million pricing. Missing either yields
  no number rather than an invented one; totals land in `/modellens/metrics` and
  in each history row (`prompt_tokens`, `completion_tokens`, `cost_usd`).
- **Connections are pooled.** Chat requests reuse a keep-alive connection per
  endpoint (`pool.max_idle`, `pool.idle_s`), so the proxy does not pay a TCP/TLS
  handshake per call; a connection the peer closed while idle is retried once on
  a fresh socket instead of surfacing as an upstream failure.
- **Sessions stick.** A conversation stays on one model (`X-Modellens-Session`
  or a hash of the system prompt) so multi-turn quality does not flap.
- **Exploration is deliberate and bounded** (top-K, above the success bar), and
  the background prober re-measures the stalest models — without that the
  runner-up starves, goes stale and is gone exactly when it is needed.
- **Proxy traffic is recorded** with `source: "proxy"`, so routing decisions
  improve from real traffic while probe evidence stays the honest baseline.

---

### Per-request cost ceiling

```json
"proxy": { "budget": { "max_cost_usd": 0.05, "default_max_tokens": 1024, "allow_unpriced": false } }
```

Before forwarding, each candidate's worst-case cost is estimated as
`ctx_estimate x input_price + max_tokens x output_price` (per-million pricing; `default_max_tokens`
when the client sent no `max_tokens`). Candidates above the ceiling are skipped with `over_budget`;
candidates without both prices are skipped with `unpriced` unless `allow_unpriced` is set.
Clients can tighten (never loosen) the ceiling per request with `X-Modellens-Max-Cost: 0.002`;
`/modellens/explain?max_cost=...` shows the effect without calling upstream. No ceiling configured
and no header = no budget gate.

### Deploy it

- **Docker**: `docker compose -f deploy/docker-compose.yml up -d --build` — non-root
  image, read-only root, `/data` volume for history, healthcheck on
  `/modellens/health`. CI builds and runs the image on every push, so the
  Dockerfile cannot rot silently.
- **systemd**: `deploy/modellens-proxy.service` — hardened unit (`ProtectSystem=strict`,
  `StateDirectory=modellens`, `NoNewPrivileges`), listening on `127.0.0.1:8766`.
- **Seed first**: a fresh proxy has no history and answers `503 no_candidate`
  until something is probed — run `--once probe --limit 20 --check-tools` once.

Full steps, including the cron line that keeps evidence fresh: [`deploy/README.md`](deploy/README.md).

## CLI

The server doubles as a command-line tool:

```bash
python3 modellens.py --config config.json --data history.json --once probe --limit 20
python3 modellens.py --config config.json --data history.json --once ranking
python3 modellens.py --once recommend --profile fast
```

`--once` accepts the tool arguments as flags: `--limit N`, `--workers N`,
`--contains S`, `--model M`, `--endpoint E`, `--check-tools`, `--no-stream`,
`--profile P`, `--all`. Without `--once` the server speaks MCP over stdio.

---

## Use cases

- **Before you pick a model** — `recommend(profile="fast")`
- **When a provider goes quiet** — `ranking` shows it dropping before your users do
- **When your router misbehaves** — compare group members, find the slow one
- **Cost control** — spot the expensive model that is never chosen
- **Onboarding a new provider** — probe once, see what actually works

---

## Status and roadmap

Working today: discovery, probing (streaming/TTFT, tool calls), scoring on
evidence, ranking, recommendation, markdown and JSON reports, MCP stdio, CLI,
the routing proxy, and `modellens-monitor` (adaptive cadence, structural-failure
backoff, catalog-change detection, passive evidence from Magpie's usage log),
plus the Open WebUI, LiteLLM and New API integrations. Published audits, a
public JSON API and a shields badge live on
[greatbeing.github.io/modellens](https://greatbeing.github.io/modellens/).

Roadmap: more public-gateway audits (needs keys), HuggingFace dataset
publication, richer New API governance, and broader gateway coverage.
OpenAI-compatible `/v1/models` only for now; Anthropic and Gemini transports
are not implemented.

---

## License

MIT. Use it, ship it, fork it.

---

## Honest notes

- **Probing costs tokens.** Each probe is a real completion. Keep `limit`
  sensible and don't probe a hundred models every minute.
- **A single probe is weak evidence.** The score is meaningful after several
  probes; the report says `n=1` so you can see the sample size.
- **A recommendation is only as fresh as its last probe.** A model not probed
  in the last 6 hours is marked `stale` and never recommended — on free tiers
  a model that was healthy this morning can be quota-blocked by noon. The
  ranking table shows how long ago each model was last probed; failure
  verdicts (`dead` / `quota_blocked` / `unreliable`) are kept even when old,
  because they say what the last probe found.
- **Latency depends on you.** Your network, not just the provider, is in the
  measurement. Run it from where your agents run.
- **`fast` keeps a ≥90% success bar.** If nothing qualifies it says so instead
  of handing you a flaky "fast" model.
- **`cheap` is honest about pricing.** It prefers models the endpoint advertises
  as $0 input/output; when no pricing is advertised it falls back to reliability
  then latency and says so — true per-token cost is not collected.
- **Probing is sequential by default.** `workers>1` is faster, but concurrent
  probes can self-induce 429s that misread a model's real quality.
- **HTTP 200 is not success.** Gateways often return 200 with `{"error": ...}`,
  empty `choices`, or an HTML page. Those are recorded as failures (with the
  transport reason, e.g. `timeout` / `dns_error`), because a status code alone
  would make a broken model look healthy.
- **`ranking`/`recommend`/`report` are read-only but not offline.** They GET
  each endpoint's `/models` list live (no inference, no token cost).

## Development

Zero dependencies, standard library only. Run the unit tests (network is
stubbed, so they are fast and deterministic):

```bash
python -m unittest discover -s tests -v
```

`tests/test_modellens.py` covers scoring, verdicts, p95, the history store,
recommendations, discovery/pricing parsing, response validation, the streaming
probe, argument parsing and the MCP wire protocol; `tests/test_proxy.py` covers
the routing proxy end to end. CI runs the suite on Python 3.9 through 3.13 on
every push and PR.
