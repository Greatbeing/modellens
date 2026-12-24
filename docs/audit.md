# Audit a gateway

One command, one shareable report: how many of the models a gateway advertises
actually answer right now, how fast, and why the rest fail.

```bash
modellens --config config.json --data history.json --once audit --endpoint gw --limit 100 > audit.md
```

The report has a summary (advertised vs. working, latency p50/p90/max, time to
first token, streaming and tool-call support), a failure breakdown (404, 429,
auth, 5xx, timeouts, unusable 200s) and every probed model. Each probe is real
traffic: one ordinary completion, plus — when the model answers — a streaming
check (default on, `--no-stream` to skip), an optional tool-call check
(`--check-tools`) and an optional JSON-object check (`--check-json`). Set
`--limit` to what you are willing to spend. Results are also saved as probe
history, so `ranking`, `recommend` and the proxy reuse them.

### Know the upper bound before probing

```bash
modellens --config config.json --once audit --endpoint gw --limit 100 --passes 2 --plan
modellens --config config.json --data history.json --once audit --endpoint gw --limit 100 \
  --passes 2 --max-requests 600 --max-output-tokens 200000
```

`--plan` still reads `/models` to compute the sampled scope, then prints
`modellens/plan@1` (`models`, `passes`, `calls` per check, `max_requests`,
`max_output_tokens`, `limits`, `exceeded`, `scope`, `cost_usd: null`) without
sending any completion. Each enabled check is reserved for every attempted model
and pass, so the total is a worst-case upper bound: `chat` 512 output tokens,
`stream` 32, `tools` 256, `json` 64. `--max-requests` and
`--max-output-tokens` stop the run before the first completion with exit code 2
when exceeded. No price is collected, so this is not a dollar limit. Budget
preflight covers a single CLI/MCP `probe`/`audit` run only; `modellens-monitor`
and the proxy's background prober use their own batch and interval limits.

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
    "reliable": 199, "flaky": 15, "never": 145, "blocked": 0,
    "latency_ms": {"p50": 1938.0, "p90": 8140.0, "max": 85200.0},
    "ttft_ms": {"p50": 1133.0},
    "stream": {"ok": 381, "known": 413},
    "tools": {"ok": 0, "known": 0}
  },
  "failures": [{"reason": "bad request (400, model rejects the call)", "models": 47}],
  "models": [
    {"id": "vendor/model", "verdict": "reliable", "probes": 2, "ok": 2,
     "success_lower": 34.2, "median_ms": 1062.5, "ttft_ms": 453.0,
     "stream_ok": true, "complete_ok": true, "tools_ok": null, "json_ok": null,
     "fail": null, "low_evidence": true,
     "checks": {
       "chat": {"tested": 2, "passed": 2, "last": true, "at": "2026-12-16T00:00:00Z"},
       "visible": {"tested": 2, "passed": 2, "last": true, "at": "2026-12-16T00:00:00Z"},
       "exact": {"tested": 2, "passed": 2, "last": true, "at": "2026-12-16T00:00:00Z"},
       "stream": {"tested": 2, "passed": 2, "last": true, "at": "2026-12-16T00:00:00Z"},
       "complete": {"tested": 2, "passed": 2, "last": true, "at": "2026-12-16T00:00:00Z"},
       "tools": {"tested": 0, "passed": 0, "last": null, "at": null},
       "json": {"tested": 0, "passed": 0, "last": null, "at": null}
     }}
  ]
}
```

- `verdict` is one of `reliable` (answered every evaluated chat probe), `flaky`
  (some), `down` (none), `non_chat` (no chat probe sent), or `blocked` (every
  recorded attempt was rejected by the probe client, so the model has no usable
  evidence; it is counted in `summary.blocked`, not in `never`).
- `probes` counts recorded rows; client-blocked attempts remain in the raw
  count but are excluded from `checks.*`, reliability counts and failure classes.
  `success_lower` is the 95% Wilson lower bound on evaluated chat probes — sort
  a router by it, not by the raw rate, or a single lucky probe wins.
- `low_evidence` marks fewer than 5 probes. Treat those rows as a snapshot.
- `checks.<name>` (new in 0.3.0) records `tested`, `passed`, the `last` observed
  result and its `at` timestamp for `chat`, `visible` (non-empty reply text),
  `exact` (reply exactly `OK`), `stream` (SSE delivered stream data), `complete`
  (stream ended with a finish marker, not a truncated or error stream), `tools`
  (one exact function call with `{}` arguments) and `json` (reply is exactly
  `{"ping":"pong"}`). `last` is `null` when untested. Non-chat rows and
  client-blocked responses do not count as capability evidence. Older audit
  files have no `checks`: their `ok`, `stream_ok` and `tools_ok` fields mean at
  least one observed pass, not the latest result, and cannot establish when
  that pass occurred. The streaming probe requires a clean finish; earlier
  versions counted any token chunk without an error.
- `report --json` uses `schema: modellens/report@1` and carries the full
  `build_ranking` rows (`score`, `success_rate`, `verdict`, `p95_latency_ms`, …).

### Offline evidence checks

`verify`, `explain`, `diff` and `demo` evaluate saved audits without discovery,
credentials or network. Each recorded check is classified `pass`, `fail`,
`thin` (fewer than `--min-samples`), `unknown` (unmeasured, undated, future
timestamp, non-chat or blocked) or `stale` (older than `--max-age-hours`).
Unknown never passes. Snapshots older than six hours carry
`snapshot_stale: true` in JSON and a warning line in text output because their
eligibility describes the snapshot, not current health. Exit codes: 0 success,
1 `--fail-on` condition, 2 invalid input. Details: [cli.md](cli.md).

### Published audits

Real reports, run against real catalogs with the command above:

- [audits/magpie-2026-12.md](../audits/magpie-2026-12.md) — 359 models advertised,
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
| [`badges/models-alive.svg`](https://greatbeing.github.io/modellens/badges/models-alive.svg) | the same health badge as SVG, served by us |

Drop a live health badge on any gateway or client README — the number is
measured, and it updates when the audit is republished:

```markdown
![models alive](https://greatbeing.github.io/modellens/badges/models-alive.svg)
```

The SVG is served from GitHub Pages, so it loads on networks where
`img.shields.io` is blocked or slow. If you prefer shields, the endpoint payload
above still works — it just renders through a third party that caches it.
