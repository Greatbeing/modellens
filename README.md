<!-- mcp-name: io.github.Greatbeing/modellens -->

<div align="center">

# 🔭 ModelLens

### Know which models on your gateway actually answer.

**Usage-first evidence for OpenAI-compatible gateways.** Your gateway's own
request log is the evidence: state, success rate, TTFT, freshness and sample
size from real traffic — zero tokens. Probing is an optional, budgeted
admission audit for models with no traffic.

**What it is.** An out-of-band, local evidence engine for the gateway you
already run: mine its usage log (`modellens analyze --state`), with five
explicit definitions — attempt, success rate (Wilson lower bound), TTFT,
freshness, sample size — and a six-state verdict. CLI + MCP tools for agents.

**What it is not.** Not a gateway or a proxy you must deploy (the routing proxy
is optional), not a tracing / eval platform, and not a synthetic uptime monitor
that pays for a probe every interval. A probe is an optional, budgeted
*admission audit* for a model with no traffic.

Why this niche (2026 landscape + our numbers): [docs/positioning.md](docs/positioning.md)

**Told by real complaints, not imagined.** Gateway health checks burn paid
tokens (LiteLLM #49089, #57377; New API #5420); a 429 does not say whose fault
it is (rate limit vs quota, LiteLLM #18003); a listed model is not a working
model. Evidence table with sources and our own log numbers:
[docs/pain-points.md](docs/pain-points.md).

[![PyPI](https://greatbeing.github.io/modellens/badges/version.svg)](https://pypi.org/project/modellens-mcp/)
[![downloads](https://greatbeing.github.io/modellens/badges/downloads.svg)](https://pypistats.org/packages/modellens-mcp)
[![tests](https://greatbeing.github.io/modellens/badges/tests.svg)](https://github.com/Greatbeing/modellens/actions/workflows/test.yml)
[![Python](https://greatbeing.github.io/modellens/badges/python.svg)](https://github.com/Greatbeing/modellens/blob/main/pyproject.toml)
[![dependencies](https://greatbeing.github.io/modellens/badges/dependencies.svg)](https://github.com/Greatbeing/modellens/blob/main/pyproject.toml)
[![license](https://greatbeing.github.io/modellens/badges/license.svg)](https://github.com/Greatbeing/modellens/blob/main/LICENSE)
<br>
[![MCP Registry](https://greatbeing.github.io/modellens/badges/registry.svg)](https://registry.modelcontextprotocol.io/servers/io.github.Greatbeing/modellens)
[![website](https://greatbeing.github.io/modellens/badges/website.svg)](https://greatbeing.github.io/modellens/)
[![Magpie community](https://greatbeing.github.io/modellens/badges/magpie.svg)](https://github.com/magpie-community/plugins/tree/main/packages/modellens)
[![Magpie models alive](https://greatbeing.github.io/modellens/badges/models-alive.svg)](https://greatbeing.github.io/modellens/api/gateways.json)

</div>

<p align="center"><b>English</b> · <a href="https://github.com/Greatbeing/modellens/blob/main/README.zh-CN.md">简体中文</a></p>

**A gateway advertised 359 models. 145 of them (40%) never answered a single
real request.** Channel-level health checks test one model per channel, so the
other dead models on the same channel stay listed. Models fail silently:
quota exhausted, upstream gone, the model name wrong.

ModelLens measures what the list only claims. Eight capabilities, one shared
history — use the ones you need, or the whole loop:

| Capability | What it gives you | The problem it solves |
|---|---|---|
| 🔎&nbsp;**Discover** | Reads `/v1/models` on every configured endpoint, with pricing when the gateway publishes it. No completion, no token. | “The gateway says it serves 359 models — what is actually there, and what does it cost?” |
| 🧪&nbsp;**Probe** | Sends each model one real completion — the same request a user would make — and records success, latency p50/p90, streaming TTFT, tool-call support, and **why** failures happen (400/402/403/404/410 vs 429, timeout, 5xx). | “It is listed — but does it answer? How fast? Is that 400 a dead model, or one that cannot chat?” |
| 📊&nbsp;**Rank** | Scores every model: success on its 95% **Wilson lower bound** (50%), speed (30%), stability (20%). Fewer than 5 probes is flagged `low_evidence`. | “A model that answered once must not outrank one proven forty times — and yesterday's winner must not stay on top by default.” |
| 🎯&nbsp;**Recommend** | `fast` / `cheap` / `capable` profiles choose from measured evidence, with the reason and sample size attached. | “Which model should this request use right now?” |
| 📋&nbsp;**Audit** | One command → a shareable Markdown + JSON report of the whole gateway: advertised vs alive, latency, failure breakdown, per-model verdict. `--passes` strengthens the evidence; `--json` gives `modellens/audit@1`. | “Show me the truth about my whole catalogue — and let me hand that truth to someone else.” |
| 📡&nbsp;**Monitor** | Stays running. Probes only what is due (adaptive intervals + structural-failure backoff), detects **new and removed models**, records up/down transitions, and can use the gateway's own request log as **zero-token evidence**. Writes `status.json` + `status.md`. | “Tell me when a model breaks or appears — without re-probing 150 dead models every hour.” |
| 🧭&nbsp;**Route** | OpenAI-compatible proxy: `model: "auto"` (or `auto:fast` / `auto:capable` / `auto:cheap` / `auto:balanced`) routes to the best measured model, with failover, circuit breaker, sticky sessions, cost ceiling, capability gates and Prometheus metrics. A real model id passes through untouched. | “My router picks the first entry in the list — which is the slow or dead one.” |
| 🔌&nbsp;**Use&nbsp;it&nbsp;everywhere** | MCP server (seven tools for agents), Open WebUI Pipe (hide dead models from the picker), LiteLLM `model_list` generator, New API channel×model audit with `--apply-prune` cleanup, public JSON API and a shields badge. | “My UI shows dead models”; “my agent cannot tell which models work”; “New API calls the channel green because its one test model answered.” |

Everything shares one `history.json` and one scoring model:
**Discover → Probe → Rank → Recommend → Route**, with **Audit** to see the whole
state once and **Monitor** to keep it current.

**Measured, not promised** — this repository ships its own numbers, reproducible
with [benchmarks/reproduce.py](https://github.com/Greatbeing/modellens/blob/main/benchmarks/reproduce.py):

- **359 models → 214 answered at least once; 145 never did.**
- **Real traffic is evidence — only when it is not our own probe.** After
  excluding ModelLens's probe rows (`agent: Python-urllib`) from a local
  Magpie log, **5 of the 359 models (1.4%)** had real client traffic within
  24 hours. An earlier figure of 72.4% here had counted our own probes; it is
  withdrawn. See [benchmarks](https://github.com/Greatbeing/modellens/blob/main/benchmarks/README.md#2-your-own-traffic-is-a-free-probe).
- On two live cloud gateways the monitor went from **~12,000 → ~1,600
  requests/day** using adaptive intervals, structural-failure backoff and a
  four-hour cadence — before counting any passive traffic.

**Running Magpie?** The monitor can read Magpie's request log as free liveness
evidence, and the [Magpie community plugin](https://github.com/magpie-community/plugins/tree/main/packages/modellens)
gives your agents `modellens_probe` and `modellens_status` (zero-token cached
state) — merged into the Magpie plugins repo on 2026-12-16 (PR #2574, #2635).
[Magpie setup guide →](https://github.com/Greatbeing/modellens/tree/main/integrations/magpie/)

## Start with evidence you already paid for

Every real call through your gateway — success or failure — already cost
tokens and left a record. Mining that log is free; probing to re-learn it is
not. **Evidence order, cheapest first: log mining → shared evidence → audit
probe (fills gaps) → just-in-time check at the decision point.**

```bash
# Zero tokens. Failure attribution, waste bill, routing regret, demand map,
# speed evidence (TTFT / decode tok/s / goodput) from real traffic.
modellens analyze ~/.config/magpie/usage.jsonl
modellens analyze --demo   # synthetic data, report shape only
```

`analyze` answers what a probe cannot: whose fault failures are (model gone
vs provider account in arrears vs quota vs your own client), what failed
calls wasted, whether your router picks well, which catalogue models have
zero demand, and how fast models really are under your payloads — including
**goodput** (successful output tokens over all wall time, failures counted),
the only honest speed. Details: [docs/analyze.md](docs/analyze.md).

### Usage-first state — `modellens analyze --state`

Real traffic only; five definitions with explicit rules:

| quantity | rule |
|---|---|
| attempt | a real (non-synthetic) request held against the served model; user cancellations and client errors are not attempts |
| success rate | ok / attempts, with its 95 % Wilson lower bound |
| latency | TTFT p50/p95 over successful attempts (total ms is reported, not ranked) |
| freshness | hours since newest attempt / newest success; stale past `--fresh-hours` |
| sample size | n = attempts; below `--min-evidence` (5) is `low_evidence` |

`state`: unknown → stale → low_evidence → failing (<50 %) → degraded (50–95 %) → healthy (≥95 %).

```bash
modellens analyze ~/.config/magpie/usage.jsonl --state
```

**Plain-language health report: `modellens doctor audit.json`** — turns a saved audit snapshot into advertised / responded / streaming / never answered, what needs attention and what to do next ([docs/doctor.md](docs/doctor.md)).

**One command for the whole pipeline: `modellens checkup <log>`** — state + failure
attribution + picks; `--save snap.json`, change a route, then
`--compare snap.json` to see what moved. It auto-detects Magpie `usage.jsonl`,
**New API / one-api SQLite** and **LiteLLM SQLite**. See
[docs/checkup.md](docs/checkup.md).

**Published example (2026-12-24):** [audits/usage-2026-12-24.md](audits/usage-2026-12-24.md) —
24 h of one local Magpie gateway's real traffic: 12 models with attempts, 1,727 attempts,
92.8 % success, states healthy 4 / degraded 4 / low_evidence 3 / unknown 1. Machine-readable:
[usage-2026-12-24.json](audits/usage-2026-12-24.json) (`modellens/usage-report@1`).



## 60-second start

**Try it offline** from a source checkout — no gateway, network or key:
`python benchmarks/reproduce.py` recomputes the published numbers from the
[two-pass snapshot](audits/magpie-2026-12.json), and `python modellens.py demo`
evaluates the bundled audit (214 models answered, but only 201 also passed a
streaming check at least once; all 359 have low evidence). `verify`, `explain`
and `diff` work on any saved `modellens/audit@1` snapshot.

**Check your own gateway:** set `GATEWAY_API_KEY` in your environment if required.
Replace the example URL. The audit below makes at most three completion calls;
continuous monitoring is optional and generates additional traffic.

```bash
pip install modellens-mcp

cat > config.json <<'EOF'
{"endpoints": [{"name": "gw", "base_url": "https://your-gateway/v1", "api_key_env": "GATEWAY_API_KEY"}]}
EOF

# One pass, no secondary streaming check
modellens --config config.json --data history.json --once audit --endpoint gw --limit 3 --no-stream
```

```bash
# Keep status current: probe alive models every 4h, take free liveness from Magpie's log
modellens-monitor --config config.json --data history.json --status status.json \
  --alive-interval 14400 --usage-log ~/.config/magpie/usage.jsonl
```

`status.json` is `modellens/status@1`: per-model state, why it failed, when it
last worked, and when it is due next. Any router, UI or agent can read it; a
live data panel is published at [greatbeing.github.io/modellens](https://greatbeing.github.io/modellens/#live).

**Docs:** [Quickstart](https://github.com/Greatbeing/modellens/blob/main/docs/quickstart.md) · [Monitor](https://github.com/Greatbeing/modellens/blob/main/docs/monitor.md) ·
[Scoring](https://github.com/Greatbeing/modellens/blob/main/docs/scoring.md) · [Integrations](https://github.com/Greatbeing/modellens/blob/main/docs/integrations.md) ·
[Benchmarks](https://github.com/Greatbeing/modellens/blob/main/benchmarks/README.md) · [Website](https://greatbeing.github.io/modellens/)

ModelLens is free and open source (MIT), has no paid tier and no hosted service.
Zero dependencies: Python 3.9+ standard library only; the optional plugins in
[`integrations/`](https://github.com/Greatbeing/modellens/tree/main/integrations/) run inside other apps and use their libraries.
[OpenDesign Go](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) is a ModelLens partner and provides the trial credits that
support early probing experiments.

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

`config.json` lists one or more OpenAI-compatible endpoints: `name`, `base_url`, an
optional `api_key`, an optional `models` filter and `enabled`. Optional presets only
prefill the URL and key environment variable — they never affect scoring or routing.
Any OpenAI-compatible gateway works without one.

Full options and presets: [docs/configuration.md](https://github.com/Greatbeing/modellens/blob/main/docs/configuration.md).

---

## Run as an MCP server

Point any MCP client at `modellens` with `--config` and `--data`; seven tools
(`list_models`, `probe`, `ranking`, `recommend`, `report`, `analyze`, `audit`) are exposed over
stdio. `audit` and `report` accept `format: "json"`.

Client configuration, DeepSeek Harness registration and tool parameters:
[docs/mcp-server.md](https://github.com/Greatbeing/modellens/blob/main/docs/mcp-server.md).

---

## Audit a gateway

One command, one shareable report: how many advertised models actually answer, how
fast, and why the rest fail.

```bash
modellens --config config.json --data history.json --once audit --endpoint gw --limit 100 > audit.md
```

Each probe is a real completion; `--passes` probes every model several times for a
publishable snapshot. Flags, failure breakdown and the JSON schema: [docs/audit.md](https://github.com/Greatbeing/modellens/blob/main/docs/audit.md).

---

## Monitor: keep model status current

`audit` is one pass and stops; model availability changes hourly. `modellens-monitor`
stays running: it probes the models that are due, adapts the cadence to what it
finds, and writes a live status file a person or another tool can read.
Full flag reference, cost model and caveats: [docs/monitor.md](https://github.com/Greatbeing/modellens/blob/main/docs/monitor.md).

```bash
modellens-monitor --config config.json --data history.json --status status.json
```

- **Adaptive cadence** — a model that answered is re-checked after
  `--alive-interval` (default 14400s = 4h); one that is down waits `--down-interval`
  (default 21600s). Never-probed models go first, then the oldest.
- **Failures that cannot fix themselves are checked rarely.** A model whose last
  probe returned 400, 402, 403, 404 or 410 is removed, unpaid, unauthorised or
  refuses chat — waiting will not change it. Those wait `--structural-interval`
  (default 86400s) instead of `--down-interval`. On the gateways measured, 72%
  and 85% of the down models were in this group, so this is most of the wasted
  quota. A transient failure (429, timeout, 5xx) keeps the shorter interval
  because it really can recover.
- **Sequential by default, concurrent when you ask** — `--concurrency N` runs up
  to N probes in flight at once (measured: 16 in flight, 9.3× on 11 models and
  14,927 probes/h on 24 healthy models, zero 429s); a 429 seen under concurrency
  is re-checked serially, so our own concurrency cannot be recorded as a model
  failure. `--batch` caps how many models one pass probes; `--adaptive-timeout`
  derives a per-model deadline from its own history instead of the flat 90 s.
- **Transitions** — `alive → down` and `down → alive` are recorded in
  `status.json` (last 100) and printed; `--webhook URL` POSTs each one as JSON.
- **Catalog changes** — every `--discover-interval` (default 600s) it re-reads
  `/models` and diffs it against the previous list: newly listed models are
  recorded in `catalog.changes` (and a `{"event":"catalog",…}` POST to
  `--webhook`) and get probed on the next pass — a newly added free model has
  no evidence yet so it goes first. Removed models drop out of the list.
- **Passive evidence, zero tokens** — `--usage-log` points at the gateway's own
  request log (Magpie's `~/.config/magpie/usage.jsonl`). A request from a real
  client is evidence: a model that just answered is proven alive without a
  probe, and a failure there records why; it is then probed only every
  `--usage-interval` (default 10800s — kept below the 6h routing freshness bar,
  or a traffic-proven model would lose routable evidence between probes).
  **Probe traffic is not evidence** — rows
  from ModelLens's own active probes (`agent: Python-urllib`) and Magpie's
  provider tests (`agent: magpie` / `source: probe`) are skipped, otherwise a
  probe would certify itself as "real traffic". The log is read from a byte
  offset and only the newest sample per model is kept. Real client traffic can
  be sparse: on one 359-model audit catalogue it covered **5 models (1.4%) in
  24 hours**, so probes remain the main evidence unless your users call many
  models. The earlier 72.4% measurement included our own probes and is
  withdrawn.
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

Run it as a service: [`deploy/modellens-monitor.service`](https://github.com/Greatbeing/modellens/blob/main/deploy/modellens-monitor.service).

## Integrations

ModelLens is most useful where a model list is trusted and shown to a person.

| Integration | What it does | Status |
|---|---|---|
| **[Magpie](https://github.com/Greatbeing/modellens/tree/main/integrations/magpie/)** | ModelLens was measured on Magpie: the monitor reads Magpie's `usage.jsonl` as zero-token liveness evidence, and the community plugin [`@magpie-community/tools-modellens`](https://github.com/magpie-community/plugins/tree/main/packages/modellens) gives agents `modellens_probe` (opt-in live check) plus `modellens_status` (cached status, zero tokens; v0.2.0 in review). | ready |
| **[Open WebUI Pipe](https://github.com/Greatbeing/modellens/tree/main/integrations/openwebui/)** | Fronts a gateway in Open WebUI and lists only the models an audit measured as alive — in a live run, 356 advertised models became 215 visible. `REQUIRE_CHECKS` (e.g. `stream,tools`) filters on measured checks; an invalid value prints a warning and is ignored (fail open). Fails open when the audit is unreachable too, showing everything rather than emptying the picker. | ready |
| **[LiteLLM](https://github.com/Greatbeing/modellens/tree/main/integrations/litellm/)** | Generates a `model_list` containing only models that answered. `--require stream,tools` filters on measured checks. LiteLLM health-checks what you configured; this decides what to configure. | ready |
| **[New API](https://github.com/Greatbeing/modellens/tree/main/integrations/newapi/)** | Model-level health audit for a New API gateway via its admin API: every channel × every model it claims, tested with New API's own channel-test endpoint. New API's 渠道健康 tests only one model per channel. `--apply-prune` now requires `--confirm-audit` with a same-gateway audit 1 hour to 7 days older, and only removes explicit model-level failures confirmed in both; a 429, timeout, 5xx, generic 404 or account-level fault stays under review. Backup first; `--restore` verifies gateway and that channels did not drift. Without `--apply-prune`, read-only plus dry-run candidates. | ready |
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
| 🎯&nbsp;**success** | 50% | Does it answer? | Success rate, **discounted for small samples** (below) |
| ⚡&nbsp;**speed** | 30% | How fast? | `100 × (1 − median / 8 s)`: 0 s → 100, 4 s → 50, ≥ 8 s → 0 |
| 🛡️&nbsp;**stability** | 20% | Does it hang or get cut off? | `100 − 2 × cancel rate`: 0% → 100, 50% → 0 |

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

`modellens_proxy.py` is an OpenAI-compatible `/v1/chat/completions` proxy that picks
a model from measured evidence and fails over when upstream misbehaves. Send
`model: "auto"` (or `auto:fast`, `auto:capable`); a real model id passes through untouched.

```bash
python3 modellens_proxy.py --config config.json --data history.json
```

Profiles, failover, circuit breaker, cost ceiling and configuration: [docs/proxy.md](https://github.com/Greatbeing/modellens/blob/main/docs/proxy.md).

---

## CLI

`modellens.py` doubles as a CLI: `--once probe|ranking|recommend|report|audit` with
flags such as `--limit`, `--passes`, `--contains`, `--endpoint`, `--check-tools`,
`--check-json`, `--plan`, `--max-requests`, `--max-output-tokens`, and for
`recommend` `--require`, `--min-samples`. Without `--once` it speaks MCP over stdio.

**Budget preflight:** add `--plan` to `probe`/`audit` to print the worst-case
requests and output-token caps without probing; `--max-requests` and
`--max-output-tokens` refuse the run before the first completion if the plan
exceeds them. Output tokens are an upper bound from requested caps, not a
dollar estimate: pricing is not collected. These budgets cover one CLI/MCP
`probe`/`audit` run; the long-running `modellens-monitor` and the proxy's
background prober are bounded by their own batch/interval settings instead.

**Offline evidence checks** read saved `modellens/audit@1` snapshots and never
touch the network or credentials:

```bash
python modellens.py demo                                   # bundled snapshot, no key
python modellens.py verify audit.json --require stream,tools --min-samples 5 --max-age-hours 6
python modellens.py explain audit.json --model vendor/model --require stream
python modellens.py diff before.json after.json --require stream --fail-on loss
```

Each check is `pass`, `fail`, `thin`, `unknown` or `stale`. Unknown checks never
pass. New audits carry per-check `checks.<name>` (`tested`, `passed`, `last`,
`at`) and inspect the last result and its timestamp. Legacy audits only have
boolean or count fields: those prove at most one observed pass, not the latest
result or its time, so their freshness is bounded by the snapshot's
`generated_at`. Add `--json`; `demo` and `verify` can also write a standalone
report with `--html NEW_FILE` (never overwrites), and all four commands support
`--fail-on empty|excluded` (for `diff`: `--fail-on loss|change`) for CI exit
code 1. Invalid input exits 2. Snapshots older than six hours are marked
`snapshot_stale` in JSON and carry a warning line in text output: eligibility
is historical, not a claim of current health.

Full list: [docs/cli.md](https://github.com/Greatbeing/modellens/blob/main/docs/cli.md).

---

## Use cases

- **Before you pick a model** — `recommend(profile="fast")`
- **When a provider goes quiet** — `ranking` shows it dropping before your users do
- **When your router misbehaves** — compare group members, find the slow one
- **Cost control** — spot the expensive model that is never chosen
- **Onboarding a new provider** — probe once, see what actually works

---

## Status and roadmap

Working today: discovery, probing (streaming/TTFT, tool calls, JSON), scoring on
evidence, ranking, recommendation with optional required checks, markdown and
JSON reports, MCP stdio, CLI, the routing proxy (with opt-in strict evidence
and explicit stale fallback), `modellens-monitor` (adaptive cadence,
structural-failure backoff, catalog-change detection, passive evidence from
Magpie's usage log), offline `demo`/`verify`/`explain`/`diff`, budget preflight,
and the Open WebUI, LiteLLM and New API integrations. Published audits, a
public JSON API and a shields badge live on
[greatbeing.github.io/modellens](https://greatbeing.github.io/modellens/).

Roadmap: more public-gateway audits (needs keys), HuggingFace dataset
publication, richer New API governance, and broader gateway coverage.
OpenAI-compatible `/v1/models` only for now; Anthropic and Gemini transports
are not implemented.

---

## Acknowledgements

Thanks to [**OpenDesign Go**](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) — a ModelLens partner — for the trial credits
that supported early model probing experiments.

---

## License

MIT. Use it, ship it, fork it.

---

## Honest notes

- **Probing costs tokens.** Each probe is a real completion. Keep `limit`
  sensible and don't probe a hundred models every minute.
- **A single probe is weak evidence.** The score is meaningful after several
  probes; the report says `n=1` so you can see the sample size.
- **A recommendation depends on the last success.** A known success older than
  6 hours is excluded even if a newer probe failed. Legacy successes without
  timestamps have unknown age and remain eligible. On free tiers
  a model that was healthy this morning can be quota-blocked by noon. The
  ranking table shows how long ago each model was last probed; failure
  verdicts (`dead` / `quota_blocked` / `unreliable`) are kept even when old,
  because they say what the last probe found.
- **Capability evidence is not implied by chat.** New audits record each check
  separately (`visible`, `exact`, `stream`, `complete`, `tools`, `json`) with
  `last`, counts and `probed_at`. A legacy `stream_ok: true` or `tools_ok: true`
  means at least one pass was observed — not that the latest attempt passed.
  Unknown, undated, future-dated or stale checks do not pass a requirement.
  `--require` on `recommend` and the proxy's opt-in `strict_evidence` mode ask
  for fresh measured evidence; they can return "no verified candidate" rather
  than fall back to a chat-only model. Non-chat responses and client-side blocks
  do not count as capability evidence. A model whose every attempt was rejected
  by the probe client (for example a Cloudflare 1010 block) gets audit verdict
  `blocked`, not `down`; integrations skip it instead of presenting it as broken.
- **Routing never assumes freshness by default.** Evidence older than six hours
  is not routed. Explicit `allow_stale_fallback: true` may route a stale
  candidate only when no fresh candidate is eligible and reports
  `stale_fallback`; `strict_evidence: true` disables that fallback and
  `permissive_caps` (unverified capabilities), and requires fresh repeated chat
  evidence plus fresh measured capabilities.
- **Budgets are upper bounds, not bills.** `--plan` and `--max-requests` /
  `--max-output-tokens` count requested completion calls and output-token caps
  before any request is sent; they do not know prices. They cover one
  CLI/MCP `probe`/`audit` run, not `modellens-monitor` or the proxy's background
  prober (use their batch/interval limits there). The proxy's
  `budget.max_cost_usd` uses advertised pricing and treats unpriced models as
  over budget unless `allow_unpriced` is set. Neither replaces provider-side
  spend limits.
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
