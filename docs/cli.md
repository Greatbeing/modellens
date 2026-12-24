# CLI

The server doubles as a command-line tool:

```bash
python3 modellens.py --config config.json --data history.json --once probe --limit 20
python3 modellens.py --config config.json --data history.json --once ranking
python3 modellens.py --once recommend --profile fast
python3 modellens.py --once recommend --require stream,tools --min-samples 5
```

`--once` accepts the tool arguments as flags: `--limit N`, `--workers N`,
`--contains S`, `--model M`, `--endpoint E`, `--passes N`, `--check-tools`,
`--check-json`, `--no-stream`, `--profile P`, `--all`; for `recommend`:
`--require C1,C2` and `--min-samples N`; for `audit`/`probe`: `--plan`,
`--max-requests N`, `--max-output-tokens N`. Flags outside their command are
rejected with exit code 2. Without `--once` the server speaks MCP over stdio.

## Budget preflight

```bash
python3 modellens.py --config config.json --once probe --limit 20 --plan
python3 modellens.py --config config.json --once audit --endpoint gw \
  --limit 100 --passes 2 --check-tools --max-requests 600 --max-output-tokens 200000
```

`--plan` reads `/models` for discovery and returns `modellens/plan@1` with
`calls` per check, `max_requests`, `max_output_tokens` (upper bounds from
requested caps), `limits`, `exceeded`, `cost_usd` (estimated from advertised
pricing; `null` when any target's price is unknown), `cost_known` and `scope`
for audit. It sends no completion. If a budget is exceeded, the tool raises
before any worker starts and the CLI exits 2. Output-token reservations are
worst-case caps (chat 512, stream 32, tools 256, json 64), not a dollar quote.

**Cost budgets.** `--max-cost 0.50` refuses a run whose estimated USD cost
exceeds the limit (advertised input/output pricing × prompt allowance + output
caps). When any target's price is unknown the estimate is `null` and the run is
refused — it never assumes a price. `--daily-budget 1.00` also counts today's
estimated spend from a local ledger (`MODELLENS_SPEND_FILE`, default
`~/.config/modellens/spend.json`), written after each run.

These budgets cover one CLI/MCP `probe`/`audit` run; they do not bound
`modellens-monitor` or the proxy's background prober, which have their own
batch and interval limits.

## Offline snapshot checks

These commands read a saved `modellens/audit@1` snapshot and never discover
models, call completions, or need credentials:

```bash
python3 modellens.py demo
python3 modellens.py verify audit.json --require stream,tools --min-samples 5 \
  --max-age-hours 6 --json
python3 modellens.py explain audit.json --model vendor/model --require stream
python3 modellens.py diff before.json after.json --require stream --fail-on loss
```

- `demo` evaluates the bundled snapshot (default `--require stream`).
- `verify` summarizes sample, answered-at-least-once, eligible, low-evidence,
  failure classes and reasons. `--require` is a comma list of `chat`, `visible`,
  `exact`, `stream`, `complete`, `tools`, `json` (always includes `chat`).
- `explain FILE --model ID` prints per-check state, count, basis and timestamp
  for one model; unknown model or absent evidence exits 2.
- `diff BEFORE AFTER` requires the same gateway, chronological order and
  identical requirement settings. It reports `gained`, `lost` or `changed`
  eligibility, `only_before`/`only_after` (sample-only), `scope_changed` and the
  count of lost candidates.
- `--json` emits `modellens/verify@1` / `explain@1` / `diff@1`. `demo` and
  `verify` also accept `--html NEW_FILE` to write a standalone HTML report and
  refuse to overwrite an existing file. `--max-age-hours H` marks older checks
  `stale`.
- Snapshots older than six hours are flagged `snapshot_stale` in JSON and get a
  warning line in text output (`diff` flags `before_stale`/`after_stale`).
  Eligibility in an old snapshot is historical, not a current-health claim.
- Exit codes: `0` success, `1` `--fail-on` condition
  (`empty`/`excluded` for verify, `loss`/`change` for diff; `excluded` means at
  least one sampled model is not eligible; `change` means any diff entry),
  `2` invalid input or runtime error.

Check states are `pass`, `fail`, `thin` (fewer than `--min-samples`), `unknown`
(untested, undated pass, future timestamp, non-chat or blocked) and `stale`.
Only `pass` makes a required check pass; `non_chat` and `blocked` models are
excluded from eligibility. New audits use `checks.<name>.last` and its timestamp;
legacy boolean/count fields mean at least one pass was observed, so they can
only be dated by the snapshot's `generated_at`.


## Health report — `modellens doctor`

`modellens doctor [audit.json]` reads a saved `modellens/audit@1` snapshot and
prints the plain-language Gateway Health Report: advertised / responded /
passed streaming / failed chat attempts, what needs attention and what to do
next. `--json` emits `modellens/doctor@1`. See [doctor.md](doctor.md).

`modellens verify` is the offline eligibility gate (this command was called
`doctor` before 0.10.0): `--require`, `--min-samples`, `--max-age-hours`,
`--fail-on`, `--json`, `--html`.

`modellens diff before.json after.json` text output starts with a readable
summary — `+ N models added`, `- N models removed`, `↓ N models lost
eligibility`, `↑ N recovered`, `! N models lost streaming compatibility`,
`! N models became significantly slower` (median_ms ×1.5; JSON adds `slower`
and `faster` lists).
