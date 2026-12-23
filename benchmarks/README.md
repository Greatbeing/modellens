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
advertised 359 | audited 359 | non_chat 0
chat sample 359 | answered at least once 214 (59.6%) | never answered 145 (40.4%)
reliable 199 | flaky 15 | low_evidence 359
among responders: stream succeeded at least once 201 | no stream success observed (tested) 13 | unknown 0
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

**Earlier revisions of this benchmark reported that 72.4% (260/359) of the
catalogue was covered by real traffic in 24 hours. That was wrong and is
withdrawn.** Magpie's usage log also records ModelLens's own active probes
(HTTP requests from `agent: Python-urllib`) and Magpie's provider tests
(`agent: magpie`, `source: probe`). In a 48-hour slice those Python-urllib
probe rows alone touched 273 of the 359 models. The old number was measuring
our own probes.

`read_usage()` now skips synthetic rows: `agent` Python-urllib or magpie,
`source` probe or search, and `kind` provider_test / model_list / api_detect /
auto_mode_check_inferred. Real client requests (dsh, claude, opencode, …) are
still evidence. Re-run:

`benchmarks/reproduce.py --usage-log ~/.config/magpie/usage.jsonl` (24h window, 2026-12-17):

```
evidence for 14 ids
catalogue covered 5/359 = 1.4% (alive 4, down 1)
models still needing an active probe: 354
probes/day saved if covered models are probed 1x/day instead of 4h: 25
```

**5 of 359 models (1.4%) had real client traffic within 24 hours.** Traffic
that does show up is still free evidence — for those models — but on this
gateway real traffic is sparse and active probes do the work. The earlier
72.4% / 1300-probes-saved rows were products of the self-probe contamination.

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

Requests are probes × 2 while streaming, probes × 1 after `--no-stream`. This
is about **12,000 → ~1,600 requests/day** across the two hosts with active
probing alone.

An earlier draft added a row "passive usage evidence: 445 / 409". That row is
withdrawn: the `evidence: usage` states it counted were largely the monitor's
own probe requests, which Magpie records in the same log. After synthetic rows
are filtered (section 2), real client traffic is a bonus where it exists, not
a guaranteed saving. We have not re-measured the two cloud hosts' corrected
passive coverage; the reproducible local number is 5/359 models in 24h.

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
