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
