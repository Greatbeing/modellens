# Analyze: evidence from calls already paid for

Active probes buy certainty with new tokens. Your gateway usage log is
evidence whose cost is already sunk: every real request, success or failure,
left a structured record. `modellens analyze` mines that log — zero tokens,
local only, aggregates only in the report.

```bash
modellens analyze ~/.config/magpie/usage.jsonl          # markdown report
modellens analyze ~/.config/magpie/usage.jsonl --json   # modellens/analyze@1
modellens analyze --demo                                # synthetic data, report shape only
modellens analyze usage.jsonl --catalog models.txt      # demand coverage vs catalogue
```

## What it answers

1. **Failure attribution** — whose fault is it? Model gone, provider account
   in arrears (`arrearage` arrives as HTTP 400; it is a billing problem, not
   a dead model), quota exhausted, client bad request, user cancelled. Each
   layer gets its own fix; fixing the wrong layer wastes more than the failure.
2. **Reliability under real load** — per model/provider success rate with
   Wilson lower bound, latency and TTFT p50/p95 from real payloads.
3. **Routing regret** — the log records what the client asked for (`req`,
   often a routing group) and what actually served it (`provider`/`model`),
   so the router itself can be audited, including calls served by
   proven-bad models.
4. **Demand map** — which models real traffic uses and how concentrated it
   is; with `--catalog`, how much of the catalogue has zero demand and
   should consume no probe/monitor budget.
5. **Waste bill** — failed calls, wasted wall time, wasted tokens (when the
   log carries token fields), suspected retries within 120s.
6. **Forecast signals** — rising quota/rate-limit share, latency creep,
   failure bursts across the window.

Probe and synthetic rows are excluded: a probe must not certify itself as
real traffic.

## Honest limits

- Selection bias: models never routed to have no log data; silence is not
  death. That gap is what a low-frequency audit probe is for.
- Confounding: hard tasks routed to strong models fail more; compare within
  agent/task strata before ranking.
- Liveness is not quality: success, latency and cancellation are measured;
  answer quality is not.

Evidence order, cheapest first: **log mining → shared evidence → audit
probe (fills gaps) → just-in-time check at the decision point.** Probes are
for what logs cannot see, not a substitute for reading them.

## Usage-first state — `modellens analyze --state`

Real traffic only, zero tokens. Five definitions, each with an explicit rule:

| quantity | definition |
|---|---|
| **attempt** | one real (non-synthetic) request held against the model that served it (`provider/model`, never cut at a slash). Cancellations and client-side errors (bad request / non-chat) are **not** attempts. |
| **success rate** | ok / attempts over the window, with its 95 % Wilson lower bound |
| **latency** | TTFT (ms to first token) over successful attempts: p50/p95; total ms and decode tok/s are reported but not used for ranking |
| **freshness** | hours since the newest attempt and newest success; older than `--fresh-hours` (default 24 h) is stale |
| **sample size** | n = attempts in the window; n < `--min-evidence` (default 5) is `low_evidence` and never recommended |

`state` — first matching rule wins:

| state | rule |
|---|---|
| `unknown` | no usable attempt in the window |
| `stale` | newest attempt older than the freshness horizon |
| `low_evidence` | n < min-evidence |
| `failing` | success rate < 0.50 |
| `degraded` | 0.50 ≤ success rate < 0.95 |
| `healthy` | success rate ≥ 0.95 |

```bash
modellens analyze ~/.config/magpie/usage.jsonl --state
modellens analyze ~/.config/magpie/usage.jsonl --state --json   # modellens/usage@1
modellens analyze ... --state --window-hours 24 --fresh-hours 24 --min-evidence 5
```

Synthetic rows (our own probes, `python-urllib`, `magpie` self-tests, source
`probe`/`search`) are excluded first; a MCP/tool call row (no provider/model)
is not a model and is dropped. The provider prefix is always kept, so a model
whose own name contains a slash (`deepseek-ai/…`) still joins the catalogue.
