<!-- mcp-name: io.github.Greatbeing/modellens -->

<div align="center">

# 🔭 ModelLens

### Know which models on your gateway actually answer.

**Usage-first evidence for OpenAI-compatible gateways.** Your gateway's own
request log is the evidence: state, success rate, TTFT, freshness and sample
size from real traffic — zero tokens. Probing is an optional, budgeted
admission audit for models with no traffic.

[![PyPI](https://greatbeing.github.io/modellens/badges/version.svg)](https://pypi.org/project/modellens-mcp/)
[![downloads](https://greatbeing.github.io/modellens/badges/downloads.svg)](https://pypistats.org/packages/modellens-mcp)
[![tests](https://greatbeing.github.io/modellens/badges/tests.svg)](https://github.com/Greatbeing/modellens/actions/workflows/test.yml)
[![Python](https://greatbeing.github.io/modellens/badges/python.svg)](https://github.com/Greatbeing/modellens/blob/main/pyproject.toml)
[![dependencies](https://greatbeing.github.io/modellens/badges/dependencies.svg)](https://github.com/Greatbeing/modellens/blob/main/pyproject.toml)
[![license](https://greatbeing.github.io/modellens/badges/license.svg)](https://github.com/Greatbeing/modellens/blob/main/LICENSE)
<br>
[![MCP Registry](https://greatbeing.github.io/modellens/badges/registry.svg)](https://registry.modelcontextprotocol.io/servers/io.github.Greatbeing/modellens)
[![Greatbeing/modellens MCP server](https://glama.ai/mcp/servers/Greatbeing/modellens/badges/score.svg)](https://glama.ai/mcp/servers/Greatbeing/modellens)
[![website](https://greatbeing.github.io/modellens/badges/website.svg)](https://greatbeing.github.io/modellens/)
[![Magpie community](https://greatbeing.github.io/modellens/badges/magpie.svg)](https://github.com/magpie-community/plugins/tree/main/packages/modellens)
[![Magpie models alive](https://greatbeing.github.io/modellens/badges/models-alive.svg)](https://greatbeing.github.io/modellens/api/gateways.json)

</div>

<p align="center"><b>English</b> · <a href="https://github.com/Greatbeing/modellens/blob/main/README.zh-CN.md">简体中文</a></p>

## Start with evidence you already paid for

Your gateway already writes a request log. `modellens checkup <log>` turns it
into a decision — **state → attribution → picks → compare** — with zero
tokens and no probe:

```bash
modellens checkup ~/.config/magpie/usage.jsonl
```

```
# ModelLens usage — state from real traffic only (zero tokens)

Window: last 24h · 12 models with attempts · 1,727 attempts · success 92.8%

| model                              | state    | n    | success | Wilson LB | TTFT p50 |
|------------------------------------|----------|-----:|--------:|----------:|---------:|
| workbuddy-ai/deepseek-v4.1-flash   | healthy  |  278 |   99.3% |      0.97 |     3398 |
| trae-cn/deepseek-v4.1-flash        | healthy  |   92 |   97.8% |      0.92 |     2908 |
| opendesign-go/deepseek-v4.1-flash-1214 | degraded | 1151 | 93.1% |   0.92 |     7568 |
| radeon-cloud/DeepSeek-V4.1-Flash   | degraded |   58 |   72.4% |      0.60 |    17884 |
...
Picked (highest Wilson LB among healthy): workbuddy-ai/deepseek-v4.1-flash
Fastest healthy: trae-cn/deepseek-v4.1-flash
```

The same run prints failure attribution by responsible layer, the waste bill,
the demand map, routing regret and speed evidence (TTFT / decode / goodput).

**One command for the whole pipeline: `modellens checkup <log>`.** Snapshot
before, change a route, compare after:

```bash
modellens checkup <log> --save before.json
modellens checkup <log> --compare before.json
```

### Accepted logs (`--format auto|magpie|newapi|litellm`)

| format | source | notes |
|---|---|---|
| `magpie` | Magpie `usage.jsonl` | every request incl. failures, TTFT, in/out/cache_read |
| `newapi` | New API / one-api **SQLite** (`logs` + `channels`) | type 2 = consume, New API type 5 = error log; `use_time` is seconds (new-api), `elapsed_time` is milliseconds (one-api); one-api only records successful consumption → no failure side, success rate reads ~100% |
| `litellm` | LiteLLM **SQLite** (`LiteLLM_SpendLogs` + `LiteLLM_ErrorLogs`) | successes from SpendLogs (startTime/endTime → ms), failures from ErrorLogs with `status_code` |

TTFT is only available where the log has it (Magpie). Unknown schemas raise a
clear error instead of silently producing `unknown` everywhere. Details:
[docs/checkup.md](https://github.com/Greatbeing/modellens/blob/main/docs/checkup.md).

### The five definitions

| quantity | rule |
|---|---|
| attempt | a real (non-synthetic) request held against the served model; user cancellations and client errors are not attempts |
| success rate | ok / attempts, with its 95 % Wilson lower bound |
| latency | TTFT p50/p95 over successful attempts (total ms is reported, not ranked) |
| freshness | hours since newest attempt / newest success; stale past `--fresh-hours` |
| sample size | n = attempts; below `--min-evidence` (5) is `low_evidence` |

`state`: unknown → stale → low_evidence → failing (<50 %) → degraded (50–95 %) → healthy (≥95 %).

### Doctor — a report anyone can read

`modellens doctor audit.json` turns a saved `modellens/audit@1` snapshot into a
plain-language Gateway Health Report — four numbers, what needs attention and
what to do next:

```
ModelLens Gateway Health Report

359 models advertised
214 models responded
201 models passed streaming
145 models failed both chat attempts

Attention required:
  27 quota or rate-limit failures
  25 payment-required failures
  13 responders without a successful stream check
...

Recommendations:
  Review provider quotas
  Recheck affected channels
  Verify streaming before enabling stream-only clients
```

`--json` emits `modellens/doctor@1`. Details:
[docs/doctor.md](https://github.com/Greatbeing/modellens/blob/main/docs/doctor.md).

### No log? A budgeted admission audit

When there is no log to read (a third-party gateway, a brand-new gateway), use
one budgeted `audit` — a real completion per model — and then `doctor`:

```bash
modellens --config config.json --data history.json --once audit \
  --endpoint gw --limit 3 --no-stream --plan          # show the upper bounds first
modellens --config config.json --data history.json --once audit \
  --endpoint gw --limit 3 --no-stream \
  --max-requests 12 --max-output-tokens 20000 --max-cost 0.50
```

`--plan` prints `modellens/plan@1`: calls per check, `max_requests`,
`max_output_tokens`, `cost_usd` (estimated from advertised pricing) and
`exceeded`. `--max-cost` refuses a run whose estimate exceeds the limit, and
refuses when any target's price is unknown. `--daily-budget` adds a local
spend ledger (`MODELLENS_SPEND_FILE`, default `~/.config/modellens/spend.json`).
See [docs/cli.md](https://github.com/Greatbeing/modellens/blob/main/docs/cli.md).

---

## Install

```bash
pip install modellens-mcp
modellens checkup ~/.config/magpie/usage.jsonl
```

or straight from source — no dependencies, no install step:

```bash
curl -fsSL https://raw.githubusercontent.com/Greatbeing/modellens/main/modellens.py -o modellens.py
python3 modellens.py checkup ~/.config/magpie/usage.jsonl
```

Zero dependencies: Python 3.9+ standard library only.

## Configure (only needed for the probe/audit path)

`config.json` lists one or more OpenAI-compatible endpoints: `name`, `base_url`,
an optional `api_key`, an optional `models` filter and `enabled`.

```json
{"endpoints": [{"name": "gw", "base_url": "https://your-gateway/v1",
                "api_key_env": "GATEWAY_API_KEY"}]}
```

Full options and presets:
[docs/configuration.md](https://github.com/Greatbeing/modellens/blob/main/docs/configuration.md).

## Magpie users

```bash
modellens magpie            # zero config: reads ~/.config/magpie/usage.jsonl, state only
modellens magpie --full     # + attribution / waste / demand (same as checkup)
```

The Magpie community plugin ships `modellens_probe` + `modellens_status`
(merged in PR #2574 / #2635). See
[integrations/magpie](https://github.com/Greatbeing/modellens/tree/main/integrations/magpie/).

## Run as an MCP server

Point any MCP client at `modellens` with `--config` and `--data`; seven tools
(`list_models`, `probe`, `ranking`, `recommend`, `report`, `analyze`, `audit`)
are exposed over stdio. `audit` and `report` accept `format: "json"`.

Client configuration and tool parameters:
[docs/mcp-server.md](https://github.com/Greatbeing/modellens/blob/main/docs/mcp-server.md).

## Also in the box (the full suite)

The usage-first pipeline is the default path; the probe-based toolkit is still
here for when there is no log or you need to verify capabilities.

| tool | what it does |
|---|---|
| `audit` | one pass over a gateway: advertised vs alive, latency, failure breakdown, per-model verdicts (Markdown + JSON) |
| `probe` | a real chat request per model; optional streaming/TTFT, tool calls, JSON mode |
| `ranking` / `recommend` | Wilson-lower-bound scoring; `--require stream,tools,json --min-samples 5` |
| `explain` | per-model evidence for one saved snapshot (`explain audit.json --model ID`) |
| `verify` | offline eligibility gate for CI (`--require`, `--max-age-hours`, `--fail-on`) |
| `diff` | before/after: added/removed/lost/recovered/lost streaming/slower |
| `monitor` | long-running prober with adaptive cadence and passive evidence from Magpie's log |
| `proxy` | OpenAI-compatible routing proxy (`model: "auto"`), strict evidence opt-in |

Integrations: Open WebUI Pipe, LiteLLM `model_list`, New API cleanup, Magpie
usage log, the Magpie community plugin, MCP server, public JSON API, health
badges. See [docs/integrations.md](https://github.com/Greatbeing/modellens/blob/main/docs/integrations.md).

## Docs

[Quickstart](https://github.com/Greatbeing/modellens/blob/main/docs/quickstart.md) ·
[checkup](https://github.com/Greatbeing/modellens/blob/main/docs/checkup.md) ·
[doctor](https://github.com/Greatbeing/modellens/blob/main/docs/doctor.md) ·
[analyze](https://github.com/Greatbeing/modellens/blob/main/docs/analyze.md) ·
[CLI](https://github.com/Greatbeing/modellens/blob/main/docs/cli.md) ·
[audit](https://github.com/Greatbeing/modellens/blob/main/docs/audit.md) ·
[scoring](https://github.com/Greatbeing/modellens/blob/main/docs/scoring.md) ·
[monitor](https://github.com/Greatbeing/modellens/blob/main/docs/monitor.md) ·
[proxy](https://github.com/Greatbeing/modellens/blob/main/docs/proxy.md) ·
[integrations](https://github.com/Greatbeing/modellens/blob/main/docs/integrations.md) ·
[configuration](https://github.com/Greatbeing/modellens/blob/main/docs/configuration.md) ·
[MCP server](https://github.com/Greatbeing/modellens/blob/main/docs/mcp-server.md) ·
[positioning](https://github.com/Greatbeing/modellens/blob/main/docs/positioning.md) ·
[pain points](https://github.com/Greatbeing/modellens/blob/main/docs/pain-points.md) ·
[benchmarks](https://github.com/Greatbeing/modellens/blob/main/benchmarks/README.md) ·
[website](https://greatbeing.github.io/modellens/)

## Honest notes

- **Usage evidence covers only traffic that happened.** A model with no
  attempts is `unknown` or `stale` — silence is not health. The audit probe is
  the cold-start gap logs cannot fill.
- **It is observational.** Success, latency and cancellations are measured;
  answer quality is not. Hard tasks routed to strong models fail more —
  compare within agent/task strata before ranking.
- **Success rate needs the attempt denominator.** Synthetic rows, user
  cancellations and client errors are excluded (that is what `--state` and
  `checkup` use; `analyze` uses the same definition since 0.8.2).
- **Probing costs tokens.** Each probe is a real completion. `--plan`,
  `--max-requests`, `--max-output-tokens`, `--max-cost`, `--daily-budget`
  refuse a run before the first request. The cost estimate is an upper bound
  from advertised pricing, not a bill; unknown price → refused.
- **Budgets cover one CLI/MCP `probe`/`audit` run.** `modellens-monitor` and
  the proxy's background prober have their own batch/interval limits.
- **A single probe is weak evidence.** n=2 is `low_evidence`; the report shows
  sample size and the Wilson lower bound everywhere.
- **Capability evidence is not implied by chat.** Checks are recorded
  separately (`visible`, `exact`, `stream`, `complete`, `tools`, `json`);
  unknown, undated or stale checks do not pass a requirement.
- **HTTP 200 is not success.** 200 with `{"error": ...}`, empty choices or HTML
  is a failure.
- **Latency depends on you.** Your network is in the measurement.
- **`ranking`/`recommend`/`report` are read-only but not offline** — they GET
  each endpoint's `/models` list (no inference, no token cost).

## Development

Zero dependencies, standard library only. Run the unit tests (network is
stubbed):

```bash
python -m unittest discover -s tests -v
```

`tests/` covers scoring, verdicts, the history store, recommendations,
discovery/pricing parsing, the streaming probe, MCP wire protocol, the proxy,
the usage-first definitions and log adapters (`test_adapters.py`), `checkup`,
`doctor`, and the cost budget. CI runs on Python 3.9–3.13 and runs `ruff check .`.

## Acknowledgements

Thanks to [**OpenDesign Go**](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_038&ref=d3f2ddeaef9e4c35979f48f0b744a653) — a ModelLens partner — for the trial credits
that supported early model probing experiments.

## License

MIT. Use it, ship it, fork it.
