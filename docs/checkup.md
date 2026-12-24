# checkup — the usage-first pipeline

One command: **log → state → attribution → picks → compare**. Zero tokens, no
probe, read-only; aggregates only.

```bash
modellens checkup ~/.config/magpie/usage.jsonl
modellens checkup ~/one-api.db                 # New API / one-api SQLite (auto-detected)
modellens checkup ~/litellm.db --window-hours 24
modellens checkup <log> --save before.json     # snapshot
# ... change a route, wait for traffic ...
modellens checkup <log> --compare before.json  # what changed
modellens checkup <log> --json --out report.json
```

**Magpie users:** `modellens magpie` is the simplified entry — it defaults to
`~/.config/magpie/usage.jsonl`, prints the state only, and `--full` gives this
whole checkup.

## What you get

1. **state** — six states (unknown / stale / low_evidence / failing / degraded /
   healthy) with n, success rate + 95% Wilson lower bound, TTFT p50/p95,
   freshness, sample size, and `picks` (most reliable / fastest healthy).
2. **analysis** — failure attribution by responsible layer, waste bill, demand
   map, routing regret, speed evidence (TTFT / decode / goodput) over the same
   window.
3. **compare** — `--save` a snapshot, change a route, run again with
   `--compare snapshot.json` to see state changes and metric deltas.

## Accepted logs (`--format auto|magpie|newapi|litellm`)

| format | source | what it records |
|---|---|---|
| `magpie` | Magpie `usage.jsonl` | every request incl. failures, ttft_ms, in/out/cache_read, agent |
| `newapi` | New API / one-api **SQLite** (`logs` + `channels`) | New API: type 2 = consume (success), type 5 = error log; one-api: only consume rows exist → **no failure side**, success rate reads ~100 % (caveat); `use_time` is seconds (new-api), `elapsed_time` is milliseconds (one-api); tokens = prompt_tokens/completion_tokens |
| `litellm` | LiteLLM **SQLite** (`LiteLLM_SpendLogs` + `LiteLLM_ErrorLogs`) | SpendLogs = successes (startTime/endTime → ms, prompt/completion tokens); ErrorLogs = failures with `status_code` |

Column names come from the upstream source structs (`one-api model/log.go`,
`new-api model/log.go`, `litellm/models/spend_logs.py`). Unknown schemas raise a
clear error instead of silently producing `unknown` everywhere.

TTFT is only available where the log has it (Magpie); New API / LiteLLM adapters
leave TTFT empty — success rate and volume still work.
