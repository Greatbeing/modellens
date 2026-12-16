# Benchmarks

The numbers ModelLens quotes are measured here, on a real gateway, and can be
reproduced with the script in this directory. No estimates are presented as
measurements.

```bash
python benchmarks/reproduce.py
python benchmarks/reproduce.py --usage-log ~/.config/magpie/usage.jsonl
python benchmarks/reproduce.py --base-url http://127.0.0.1:3425
```

`--usage-log` needs Magpie's request log (`~/.config/magpie/usage.jsonl`).
`--base-url` sends only `GET /v1/models/{id}` — no completions, no tokens.
The script is standard-library only.

Source audit: [`audits/magpie-2026-12.json`](../audits/magpie-2026-12.json)
(`modellens/audit@1`, 359 models, 2 completions each, generated
2026-12-15T16:32:20Z).

## 1. A model list is not a promise

```
advertised 359 | answered at least once 214 (59.6%) | never answered 145 (40.4%)
reliable 199 | flaky 15 | low_evidence 359
```

**40% of the advertised catalogue never answered a single real request** in two
passes. "The gateway serves 359 models" means the gateway *lists* 359.

Where the 145 failures came from:

| models | class | reason |
|---:|---|---|
| 46 | STRUCTURAL | bad request (400, model rejects the call) |
| 27 | transient | quota / rate limit (429) |
| 25 | STRUCTURAL | payment required (402, plan needed) |
| 17 | transient | server error (502) |
| 14 | transient | timeout / cancelled |
| 9 | STRUCTURAL | not found (404) |
| 5 | STRUCTURAL | auth (403) |
| 1 | STRUCTURAL | removed (410, model gone) |
| 1 | transient | server error (503) |

**59.3% (86/145) of the never-answered models were structural** — removed, unpaid,
no permission, or refusing chat. Re-probing those on a short interval spends
quota to learn nothing; `modellens-monitor --structural-interval` leaves them
for a day.

The failure is not uniform across the catalogue:

| upstream | alive / listed | alive % |
|---|---:|---:|
| trae-cn | 30 / 30 | 100% |
| auto | 38 / 46 | 83% |
| tencent-cloud | 4 / 29 | 14% |
| qwencloud | 1 / 46 | 2% |
| openrouter | 0 / 16 | 0% |

**A channel-level check that samples one model can turn a 2%-alive channel
green.** That is the gap `modellens-newapi` and model-level probing close.

## 2. Your own traffic is a free probe

`benchmarks/reproduce.py --usage-log ~/.config/magpie/usage.jsonl` (24h window):

```
evidence for 401 ids
catalogue covered 260/359 = 72.4% (alive 165, down 95)
models still needing an active probe: 99
probes/day saved if covered models are probed 1x/day instead of 4h: 1300
```

**72.4% of the catalogue was covered by real traffic within 24 hours.** Every
one of those models is proven alive (or its failure recorded) at zero token
cost. Only 99 models needed an active probe.

## 3. `GET /v1/models/{id}` is not a liveness check

`benchmarks/reproduce.py --base-url http://127.0.0.1:3425` — 359 lookups, no
completions, p50 31ms:

```
status codes: 200:340, 404:19
resolved without a completion (404 = definitely gone): 19/359 = 5.3%
  audit verdict down       200:126, 404:19
  audit verdict flaky      200:15
  audit verdict reliable   200:199
```

The lookup resolved **5.3%** of the catalogue (19 models, all of which the audit
also found down). **126 models that are actually down still answered 200** —
the gateway lists them, they just cannot answer. A model record says the
catalogue has the model, not that it works. It cannot replace a completion.

(For context: `GET /v1/models/{id}` is an optional Magpie/OpenAI-style endpoint;
ModelLens does not depend on it.)

## 4. What the optimisations did on two live gateways

The same monitor code running on two cloud hosts, measured from their
`status.json` on 2026-12-16:

| stage | being | god |
|---|---:|---:|
| monitor 0.2.9: 1h alive, 6h down, streaming | 2,824 probes (5,648 req) | 3,184 probes (6,368 req) |
| + structural failures wait 24h | 2,309 probes (4,618 req) | 2,482 probes (4,964 req) |
| + 4h alive interval, `--no-stream` | 797 | 803 |
| + passive usage evidence | **445** | **409** |

Requests are probes × 2 while streaming, probes × 1 after `--no-stream`. The
last line was computed from each host's live `status.json`: being 166 of 249
models had `evidence: usage`, god 181 of 256. Without passive evidence the same
status would need 910 and 896 probes/day.

These are two deployments (not a statistically representative sample), and the
catalogue changes over time as the gateway adds and drops models.

## Reproduce it yourself

```bash
git clone https://github.com/Greatbeing/modellens
cd modellens
python benchmarks/reproduce.py \
  --usage-log ~/.config/magpie/usage.jsonl \
  --base-url http://127.0.0.1:3425
```

To measure your own gateway:

```bash
modellens --config config.json --data history.json --once audit --json > my-audit.json
python benchmarks/reproduce.py --audit my-audit.json
```

## Limits

- The audit is **2 completions per model**: evidence of "answered at least
  once", not a long-run availability SLA. All rows are flagged `low_evidence`
  in this snapshot.
- The passive coverage is for one Magpie gateway and a 24-hour window; another
  gateway will have different traffic. The script recomputes it from *your* log.
- Probe latency includes the gateway's own overhead and the network path, so it
  is not comparable across gateways.
- The cost stage table is from two live deployments, worth reading as a case
  study rather than a universal constant.
