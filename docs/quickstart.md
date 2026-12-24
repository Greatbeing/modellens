# Quickstart

## Install

```bash
pip install modellens-mcp
```

Python 3.9+, standard library only. No API keys are shipped.

## 1. Zero-token checkup — start from the log you already have

Your gateway already writes a request log. Point `checkup` at it:

```bash
modellens checkup ~/.config/magpie/usage.jsonl
# New API / one-api SQLite and LiteLLM SQLite are auto-detected too:
modellens checkup ~/one-api.db
modellens checkup ~/litellm.db
```

It prints the usage-first **state** (six states, success rate + Wilson lower
bound, TTFT p50/p95, freshness, sample size, picks) plus failure attribution,
waste bill, demand map, routing regret and speed evidence — zero tokens, no
probe, read-only. See [checkup.md](checkup.md).

```bash
modellens checkup <log> --save before.json     # snapshot
modellens checkup <log> --compare before.json  # after a routing change
modellens checkup <log> --json --out report.json
```

Magpie users get a zero-config shortcut:

```bash
modellens magpie            # reads ~/.config/magpie/usage.jsonl, state only
modellens magpie --full     # + attribution / waste / demand
```

`modellens analyze <log> --state` is the state-only view; `modellens analyze <log>`
is the full attribution report. `--format auto|magpie|newapi|litellm` overrides
detection.

## 2. Doctor — a plain-language report

```bash
modellens doctor audit.json
```

Turns a saved `modellens/audit@1` snapshot into advertised / responded /
passed streaming / failed chat attempts, what needs attention and what to do
next. See [doctor.md](doctor.md).

## 3. No log? A budgeted admission audit

Configure one or more OpenAI-compatible endpoints in `config.json`:

```json
{
  "endpoints": [
    {"name": "gw", "base_url": "https://your-gateway/v1", "api_key_env": "GATEWAY_API_KEY"}
  ]
}
```

Every probe is a real completion. Preview first, then run with limits:

```bash
modellens --config config.json --once audit --endpoint gw --limit 3 --no-stream --plan
modellens --config config.json --once audit --endpoint gw --limit 3 --no-stream \
  --max-requests 12 --max-output-tokens 20000 --max-cost 0.50
```

- `--plan` prints `modellens/plan@1`: calls per check, `max_requests`,
  `max_output_tokens`, `cost_usd` (estimated from advertised pricing) and
  `exceeded`, without sending a completion.
- `--max-cost` refuses a run whose estimate exceeds the limit — and refuses
  when any target's price is unknown. `--daily-budget` adds a local ledger
  (`MODELLENS_SPEND_FILE`, default `~/.config/modellens/spend.json`).
- `--passes N` probes each model N times; `--check-tools` / `--check-json`
  add capability checks. See [audit.md](audit.md) and [cli.md](cli.md).
- `--json` emits `modellens/audit@1`.

## 4. Keep it current (optional)

```bash
modellens-monitor --config config.json --data history.json --status status.json \
  --alive-interval 14400 --usage-log ~/.config/magpie/usage.jsonl
```

`status.json` (`modellens/status@1`) is per-model state from probes and passive
usage evidence. See [monitor.md](monitor.md).

## 5. Use it from an agent (MCP)

Point any MCP client at `modellens` with your config. Seven tools are exposed:
`list_models`, `probe`, `ranking`, `recommend`, `report`, `analyze`, `audit`.
`audit` and `report` accept `format: "json"`. See [mcp-server.md](mcp-server.md).

## Next

- [checkup.md](checkup.md) — the usage-first pipeline and log adapters
- [doctor.md](doctor.md) — the plain-language health report
- [scoring.md](scoring.md) — probe scoring (Wilson lower bound and verdicts)
- [monitor.md](monitor.md) — adaptive cadence, catalog changes, passive evidence
- [integrations.md](integrations.md) — Open WebUI, LiteLLM, New API, Magpie
- [benchmarks](../benchmarks/README.md) — the measured numbers
