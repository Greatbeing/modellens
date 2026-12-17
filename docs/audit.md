# Audit a gateway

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
