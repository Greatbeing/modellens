# Quickstart

## Install

```bash
pip install modellens-mcp
```

Python 3.9+, standard library only. No API keys are shipped; you point it at a
gateway you already have.

## Try it offline

From a source checkout (or installed wheel), evaluate the bundled audit with no
gateway, network or key. After `pip install`, use `modellens ...`; from a source
checkout, `python modellens.py ...`:

```bash
modellens demo
modellens verify saved-audit.json --require stream,tools --min-samples 5
modellens explain saved-audit.json --model vendor/model --require stream
modellens diff before.json after.json --require stream
```

Each check state is `pass`, `fail`, `thin`, `unknown` or `stale`. New audits
record per-check `checks.<name>` counts, latest result and timestamp. Legacy
audits only prove an observed pass, not the latest result, and can only be aged
by the snapshot's `generated_at`. All four support `--json` and
`--fail-on`; `demo` and `verify` can also write `--html NEW_FILE`; invalid input
exits 2.

## Configure

`config.json` lists one or more OpenAI-compatible endpoints:

```json
{
  "endpoints": [
    {"name": "gw", "base_url": "https://your-gateway/v1", "api_key_env": "GATEWAY_API_KEY"}
  ]
}
```

Set `GATEWAY_API_KEY` if your gateway requires it. `models` optionally filters the advertised list;
`enabled: false` keeps an endpoint configured but inactive. Presets such as
`{"preset": "openrouter"}` only prefill the URL and the key environment variable.

## First audit

Every probe is a real completion. Check how many models the gateway advertises
and how many actually answer:

```bash
modellens --config config.json --data history.json --once audit --endpoint gw --limit 3 --no-stream
```

- This smoke test makes at most three completion requests. One pass gives weak evidence.
- `--limit` caps models, not dollars. With `--limit 50 --passes 2` and default streaming,
  up to 100 ordinary calls and 100 follow-up streaming calls can run. Add
  `--check-tools` (tool call) or `--check-json` (JSON object check) for one more
  request per successful probe when enabled.
- Preview before spending: add `--plan` to `probe` or `audit` to print the
  worst-case `max_requests` and `max_output_tokens` (plus the sampled scope)
  without sending any completion. `--max-requests N` and
  `--max-output-tokens N` refuse the run before the first completion if the plan
  exceeds them. These are upper bounds from requested caps, not a dollar price.
  They cover one CLI/MCP `probe`/`audit` run; `modellens-monitor` and the
  proxy's background prober have their own batch/interval limits.
- Add `--json` to get `modellens/audit@1` instead of markdown; each model row
  carries `checks.<name>` (`tested`, `passed`, `last`, `at`) for the measured
  capabilities.
- `modellens --once list_models --config config.json` is free (it only reads `/models`).

The text report shows: how many models advertised / probed / answered, latency
p50/p90/max, first-token p50, streaming and tool support, a failure breakdown,
and every probed model with its verdict.

## Run the monitor

`audit` is one pass. To keep the status current at low cost:

```bash
modellens-monitor \
  --config config.json --data history.json --status status.json \
  --alive-interval 14400 \
  --usage-log ~/.config/magpie/usage.jsonl
```

Then `status.json` (schema `modellens/status@1`) and `status.md` are kept up to
date. Read them from a dashboard, a router or an agent. See
[monitor.md](monitor.md) for every flag and the cost model.

## Read the status

```json
{
  "schema": "modellens/status@1",
  "gateway": "gw",
  "updated_at": "2026-12-16T05:49:31Z",
  "summary": {"advertised": 270, "monitored": 270, "alive": 121, "down": 149,
              "structural_down": 97, "passive_alive": 97, "passive_down": 91,
              "unknown": 0, "alive_pct": 44.8},
  "models": [
    {"id": "vendor/model", "state": "alive", "fail": null, "fail_status": null,
     "evidence": "usage", "latency_ms": 797.0, "probed_at": "2026-12-16T05:30:00Z",
     "last_ok_at": "2026-12-16T05:30:00Z", "next_due_at": "2026-12-17T05:30:00Z"}
  ]
}
```

- `state`: `alive` | `down` | `unknown`
- `evidence`: `probe` (active completions) or `usage` (real traffic seen in the
  gateway's request log)
- `fail_status`: the HTTP-ish status of the failure when `state` is `down`

## Use it from an agent (MCP)

Point any MCP client at `modellens` with your config. Six tools are exposed:
`list_models`, `probe`, `ranking`, `recommend`, `report`, `audit`. `audit` and
`report` accept `format: "json"` (schemas `modellens/audit@1`, `modellens/report@1`).

## Next

- [Monitor](monitor.md) — adaptive cadence, catalog changes, passive evidence
- [Scoring](scoring.md) — Wilson lower bound and verdicts
- [Integrations](integrations.md) — Open WebUI, LiteLLM, New API
- [Benchmarks](../benchmarks/README.md) — the measured numbers
