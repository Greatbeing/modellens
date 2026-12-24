# Monitor: keep status current without burning quota

`audit` is one pass and stops. `modellens-monitor` stays running or is called
from cron / systemd-timer: it probes only the models that are due, adapts how
often by what the last probe found, notices catalogue changes, and writes
`status.json` (schema `modellens/status@1`) plus a human-readable `status.md`.

```bash
modellens-monitor --config config.json --data history.json --status status.json
```

## How the cadence works

| model state | how long until the next probe | why |
|---|---|---|
| never probed (`unknown`) | now — first in line | no evidence yet |
| `alive` | `--alive-interval` (default 14400s = 4h) | freshness is rent paid in quota; real traffic and `modellens analyze` cover the gap |
| `down`, transient (429, timeout, 5xx) | `--down-interval` (default 21600s) | can recover by itself |
| `down`, structural (400/402/403/404/410) | `--structural-interval` (default 86400s) | removed, unpaid, unauthorised, or refuses chat: waiting will not change it |
| non-chat model (embedding/image/audio, labelled `non_chat`) | never (due list excludes it) | a chat probe would always fail; it is not a dead chat model |
| state proven by real traffic (`--usage-log`) | `--usage-interval` (default 10800s) | its traffic **is** the probe |

Among due models, unknown ones first, then oldest-probed first. A single pass
probes up to `--batch` (default 5) and sleeps `--tick` between passes; `--once`
does one pass and exits.

A pass that finds nothing due writes nothing: the status files are rewritten
only when the document actually changed (the moving clocks are excluded from
the comparison), or every `--status-interval` (default 300s) so the file still
reads as a heartbeat rather than a dead letter. On a 508-model gateway the JSON
is ~180 KB and the markdown ~25 KB, so rewriting them on every 10-second tick
was ~1.8 GB/day of identical bytes.

Why structural failures get their own longer interval: on two live gateways
72% and 85% of down models were in that group, so probing them every 6 hours
spent quota to learn nothing.

### Passive evidence: zero-token liveness

If the gateway keeps a request log, pass `--usage-log`. Magpie writes one line
per served request to `~/.config/magpie/usage.jsonl` (model, provider, status,
latency, TTFT, error type, agent). ModelLens reads it from a byte offset and
treats entries from **real clients** as evidence. Probe traffic is not
evidence: rows from ModelLens's own active probes and Magpie's provider tests
(`agent: magpie`, `source: probe`/`search`, `kind: provider_test`…) are
skipped, otherwise a probe would certify itself as "real traffic".

Magpie fills `agent` from the request's User-Agent and falls back to the
executable name, so our probes used to show up as `Python-urllib`,
`ModelLens-Monitor` or `Simple-Launcher-Executable` depending on how they were
launched — **312 ids looked traffic-proven on the local gateway when only 9
were.** Every ModelLens request now sends `User-Agent: modellens/<version>`,
and the filter matches that prefix (plus the launcher name) instead of a list
of guessed executable names:

- a model that answered real traffic is proven alive without a probe;
- a failure records why (client cancellations are ignored — they say nothing
  about the model; an upstream "Arrearage" that arrives as HTTP 400 is a
  payment problem, not a model rejecting chat);
- either way that model is then probed only every `--usage-interval`
  (default 10800s). It must stay below `STALE_AFTER_HOURS` (6h): `recommend`
  and the proxy score from the probe history, which passive evidence never
  enters, so a traffic-proven model still needs a real probe row inside that
  bar. These two defaults used to disagree (24h against 6h), which made a
  traffic-proven model routable for only a quarter of every interval.

Only the newest sample per model is kept, so a busy gateway cannot flood the
history file. `--usage-max-age` (default 86400s) ignores old entries.

Real traffic can be sparse. On one 359-model audit catalogue, after excluding
synthetic rows, **5 models (1.4%)** had real client traffic within 24 hours —
probes remain the main source of evidence unless users call many models. An
earlier figure of 72.4% here had counted our own probes and is withdrawn. See
[benchmarks](../benchmarks/README.md).

## Catalog change detection

Every `--discover-interval` (default 600s) `/models` is re-read and compared
with the previous list:

- newly listed models are recorded in `catalog.changes` (last 100), shown under
  `## Catalog changes` in `status.md`, and GET a webhook `{"event":"catalog",
  "added":[...],"removed":[...]}`. They have no evidence, so the next pass
  probes them first.
- removed models drop out of the monitored list.
- the full id list is persisted in `catalog.ids`, so detection survives a
  restart; the first discovery ever is a baseline and is not reported as all-new.
- an empty/failed discovery is ignored — a network hiccup is not "everything
  was removed".

## Non-chat models and client-side blocks

Rows classified `non_chat` never cause an `alive → down` transition or a
webhook. They remain in the catalogue as `state: "unknown"` with
`probe: "non_chat"`, `evidence: null` and `next_due_at: null`, and `pick_due`
skips them so a chat probe is not wasted on an embedding or image model.
Rows where the probe *client* was rejected (`is_client_block`, e.g. Cloudflare
1010 browser-signature blocks) never change the reported state, cause a
transition or trigger a webhook: they leave any prior `alive`/`down` state
untouched, and a model with no prior evidence stays `state: "unknown"` with
`evidence: null`. To stop blocked ids from filling every pass and starving the
rest of the catalogue, a model whose latest attempt was rejected by the client
waits `--client-block-interval` (default 900 s) before being retried; a
blocked-only model also sorts after never-probed models. If it keeps being
blocked, the limitation is the probe client, not a model failure.

## Throughput: concurrency and adaptive timeout

`--concurrency N` lets up to N probes be in flight at once (default 1, the
serial loop). The loop is work-conserving: it sleeps `--tick` only after a pass
that found nothing due, so a backlog drains without a 10 s pause between waves.
Rows are persisted once per wave. A 429 that arrives while several probes were
in flight is re-checked serially: if that re-check succeeds, the 429 was our
own concurrency (the row is replaced and the AIMD limit halves); a 429 that
persists is a genuine model state. Transitions are recorded once per model
from the settled row. Measured on the local gateway: 11 models serial 73.5 s
-> 16 in flight 7.9 s (9.3x); 24 healthy models, 16 in flight: 5.8 s =
14,927 probes/h, all HTTP 200, zero 429.

`--adaptive-timeout` replaces the flat 90 s deadline with a per-model one
derived from that model's own success latencies (3x p95, floor 15 s, default
30 s when it has never answered, cap 90 s). On the local history the 27
timeouts were 2340 s = 33 % of all probe time; the rule would cut probe time
by about 27 %. It is opt-in because a slow-but-working model can be cut
(1.4 % of recorded successes were slower than the deadline) - the default
deadline stays 90 s so no classification changes by default.

## Transitions and webhooks

`alive → down` and `down → alive` are recorded in `transitions` (last 100) and
under `## Recent changes` in `status.md`. `--webhook URL` POSTs each one as
JSON `{"gateway": ..., "at": ..., "model": ..., "from": ..., "to": ...,
"fail": ...}`; catalog changes use `{"event": "catalog", "at": ..., "added":
[...], "removed": [...]}`.

## Flags

| flag | default | meaning |
|---|---|---|
| `--config` | `$MODELLENS_CONFIG` | config.json |
| `--data` | `$MODELLENS_DATA` | probe history JSON |
| `--endpoint` | first enabled | endpoint name |
| `--status` | `status.json` | status JSON to write (`.md` sibling too) |
| `--alive-interval` | 3600 | seconds between probes for an alive model |
| `--down-interval` | 21600 | seconds for a transient down model |
| `--structural-interval` | 86400 | seconds for a structural failure; set equal to `--down-interval` for the old uniform behaviour |
| `--batch` | 5 | models per pass |
| `--concurrency` | 1 | probes in flight at once (set `--batch` >= it). A 429 seen under concurrency is re-checked serially; the AIMD limit halves if it vanishes |
| `--adaptive-timeout` | off | per-model deadline from its own success latencies (3x p95, floor 15 s, default 30 s, cap 90 s) |
| `--client-block-interval` | 900 | seconds before retrying a model whose last attempt was rejected by the probe client; prevents blocked ids from monopolising the batch |
| `--tick` | 10 | seconds between passes |
| `--pace` | 0 | seconds between probes inside a pass |
| `--discover-interval` | 600 | seconds between `/models` refreshes |
| `--once` | off | one pass, write status, exit (cron-friendly) |
| `--no-stream` | off | one request per probe instead of two; no TTFT |
| `--check-tools` | off | also test tool calling on alive models |
| `--contains` | all | only monitor ids containing this substring (full catalogue count is still reported as `advertised`) |
| `--no-probe SUBSTR` | none | never probe ids containing this substring (repeatable); they stay in the status and real traffic still proves them |
| `--status-interval` | 300 | rewrite the status files at least this often; an unchanged pass is not rewritten |
| `--webhook URL` | — | POST transitions/catalog changes |
| `--usage-log PATH` | — | gateway usage log for passive evidence (Magpie format) |
| `--usage-max-age` | 86400 | ignore usage entries older than this |
| `--usage-interval` | 10800 | probe interval for traffic-proven models; keep it below the 6h routing freshness bar |

## status.json in one glance

- `summary`: `advertised`, `monitored`, `alive`, `down`, `structural_down`,
  `passive_alive`, `passive_down`, `probe_excluded`, `unknown`, `alive_pct`
- `models[]`: `id`, `state`, `fail`, `fail_status`, `evidence` (`probe` |
  `usage`, or `null` for `non_chat` and unknown/blocked rows), `latency_ms`,
  `probed_at`, `last_ok_at`, `next_due_at`, and `probe: "excluded"` (with
  `next_due_at: null`) for ids matched by `--no-probe`, or `probe: "non_chat"`
  (with `next_due_at: null`) for non-chat rows
- `intervals_s`, `transitions`, `catalog` (`checked_at`, `total`, `ids`,
  `changes`), `usage` (`log`, `offset`, `max_age_s`, `models`, `evidence`)
- `providers`: the same states rolled up by the id prefix (the provider), largest
  first — `total`, `alive`, `down`, `unknown`, `structural_down`, `excluded`.
  A channel-level outage shows up as one line instead of fifty scattered rows;
  `status.md` prints it as a "By provider" table.

`usage.evidence` is the derived per-model state, not just the byte offset: the
offset says where the log was left, and nothing in the log's future can
re-derive what the rows before it proved. Persisting it is what lets a restarted
monitor keep the states real traffic already paid for instead of calling those
models `unknown` and probing them again.

Magpie's community tools plugin reads this file for its zero-token
`modellens_status` tool (v0.2.0 merged into the Magpie plugins repo 2026-12-16, PR #2635). Setup:
[integrations/magpie](../integrations/magpie/README.md).

## systemd

`deploy/modellens-monitor.service` ships a unit tuned for quota: four hours for
alive models and `--no-stream`, with the reasoning in comments and how to get
one-hour freshness / TTFT back. `deploy/README.md` documents the deploy. The
unit can also be installed per-user (`systemctl --user`) — both cloud
deployments in this project run that way.

## Honest limits

- Passive evidence says "worked within the last `--usage-interval`" (default 3h),
  not "works this second".
  A traffic-proven model that breaks is exposed by the next real request — which
  is usually sooner than the 4h active interval; a model with no traffic is
  bounded by its active interval.
- `--usage-log` understands Magpie's `usage.jsonl` fields. Other gateways need
  an adapter or a file in that shape.
- Probes cost tokens. A probe is a real completion (`Reply with exactly: OK`,
  capped at 512 completion tokens). On the tested gateways prompt tokens were
  13–317 (p50 81) because the gateway injects its own prompt: the model's reply
  is tiny, the request is not.
