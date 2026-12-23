# How ModelLens scores a model

Every probe is a real completion, so every number is evidence — not an estimate.

```math
\text{score} = 0.5 \times \text{success} + 0.3 \times \text{speed} + 0.2 \times \text{stability}
```

| Part | Weight | What it measures | How it is computed |
|---|---|---|---|
| 🎯 success | 50% | does it answer? | success rate discounted for small samples (Wilson 95% lower bound) |
| ⚡ speed | 30% | how fast? | `100 × (1 − median / 8s)` — 0s → 100, 4s → 50, ≥8s → 0 |
| 🛡️ stability | 20% | does it hang or get cut off? | `100 − 2 × cancel rate` |

A model with 0% success scores 0, whatever its speed.

## Why the Wilson lower bound

One lucky reply is not proof. Success is counted at the **95% Wilson lower
bound** — the rate we can be 95% sure the model beats. Fewer probes, bigger
discount:

| Probes that succeeded | Raw rate | Counted as |
|---|---|---|
| 1 of 1 | 100% | **21%** |
| 5 of 5 | 100% | **57%** |
| 20 of 20 | 100% | **84%** |
| 40 of 40 | 100% | **91%** |

Rows with fewer than 5 probes are flagged `low_evidence`. The discount applies
to the composite score. `fast` filters on observed success and sorts by latency;
1/1 can still beat 40/40 there. `capable` measures operational performance only.

## Verdicts

The report/audit assigns a short verdict to each model from its recent probes:

- `healthy` — answers, quickly and consistently
- `mixed` — answers, but slow or with some failures
- `flaky` / `unreliable` — sometimes answers
- `failing` — server errors (5xx/timeouts), not mixed health
- `quota_blocked` — 429 / quota exhausted
- `auth_error` — 401/403: a key or permission problem, not the model itself
- `dead` — all recorded attempts returned 404 in the ranking scorer
- `untested` / `stale` — no evidence, or evidence too old

`age_hours` measures the latest attempt. `success_age_hours` measures the latest
dated success. Above six hours the latter excludes a model from recommendation
and automatic routing, even if its diagnostic verdict remains `unreliable`.
Undated legacy successes retain unknown freshness. Audit labels describe the
sample: `reliable` means every sampled attempt passed, even for 1/1.

## Failure classes are part of the answer

"The model is down" is not actionable. ModelLens separates:

| class | meaning | what to do |
|---|---|---|
| 400 / 402 / 403 / 404 / 410 | removed, unpaid, no permission, or refuses chat (image/embedding models) | structural — waiting will not fix it |
| 429 | quota / rate limit | may recover; back off |
| timeout / 5xx | transient | may recover; retry later |
| 401 | bad key for this upstream | fix credentials |

`modellens-monitor` uses this split to decide how often to re-probe:
structural failures wait 24h, transient ones 6h.

## What the score is not

- Not a benchmark of answer *quality* — ModelLens measures liveness and speed.
- Not comparable across gateways with different network distance.
- Not a guarantee: it is the measured evidence so far, with its sample size.
