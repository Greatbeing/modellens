# Changelog

## 0.11.2 - 2026-12-24

### Added (tests only — no behaviour change)
- `tests/test_analyze_render.py`: a rich synthetic dataset exercises the
  render branches never covered before — speed evidence, TTFT by prompt size,
  providers by speed, provider consistency, routing regret, forecast signals
  and catalogue coverage.
- `tests/test_cli_dispatch.py`: top-level `modellens.py checkup|magpie|analyze
  --state|doctor|verify` dispatch via subprocess.
- `tests/test_usage_diff.py`: diff added / gone / state change / metric-only
  change.
- `modellens_analyze.py` coverage 74 % → 79 %; total 89 % → 90 %. 539 tests pass.

## 0.11.1 - 2026-12-24

### Fixed
- **`modellens doctor` was missing from the installed wheel**: `modellens_doctor`
  was not listed in `[tool.setuptools] py-modules` (found by the 0.11 audit —
  the built wheel shipped only modellens, modellens_analyze, modellens_monitor,
  modellens_proxy). Added; regression test added in test_version_consistency.
- Stale docs after the pivots: quickstart rewritten around the usage-first flow
  (checkup → doctor → budgeted audit → monitor → MCP); scoring.md notes the
  probe score is not the usage-first state; docs index quickstart row updated;
  MCP "six tools" → seven (adds analyze) on the site and integrations/magpie
  README.
- Removed the stale generated `STATUS.md` (a 0.2.7 snapshot, unreferenced).

530 tests pass.

## 0.11.0 - 2026-12-24

### Added
- **Cost budgets for probing**: `--max-cost USD` and `--daily-budget USD` on
  audit/probe. The plan now estimates `cost_usd` from advertised input/output
  pricing (prompt allowance + output caps); when any target's price is unknown
  the estimate is `null` and the run is refused — it never assumes a price.
  `--daily-budget` counts today's estimated spend from a local ledger
  (`MODELLENS_SPEND_FILE`, default `~/.config/modellens/spend.json`), written
  after each run. MCP tool schemas updated too.
- **Readable diff summary**: `modellens diff` text output starts with
  `+ N models added`, `- N models removed`, `↓ N models lost eligibility`,
  `↑ N recovered`, `! N lost streaming compatibility`, `! N became
  significantly slower` (median_ms ×1.5); JSON adds `slower` / `faster`.

### Changed
- Landing page: new "ModelLens Doctor" showcase section, 3-column capability
  grid, tighter section rhythm, updated nav; test count 529.

529 tests pass.

## 0.10.0 - 2026-12-24

### Added
- **`modellens doctor [audit.json]` — the plain-language Gateway Health Report.**
  Reads a saved `modellens/audit@1` snapshot (zero tokens, no network) and prints
  advertised / responded / passed streaming / failed both chat attempts, what
  needs attention (quota or rate-limit, payment-required, responders without a
  successful stream check, plus other failure classes) and recommendations.
  `--json` emits `modellens/doctor@1`; `--out` writes to a file.
- The previous offline eligibility command `modellens doctor` is now
  **`modellens verify`** (same flags: `--require`, `--min-samples`,
  `--max-age-hours`, `--fail-on`, `--json`, `--html`; schema
  `modellens/verify@1`). Docs and tests updated.

525 tests pass.

## 0.9.1 - 2026-12-24

### Added
- **Simplified adapter for Magpie users: `modellens magpie`.** Zero config,
  zero tokens: reads Magpie's own `~/.config/magpie/usage.jsonl` (or
  `$MAGPIE_USAGE_LOG`) and prints the usage-first state (six states, Wilson LB,
  TTFT, freshness, sample size, picks). `--full` adds attribution / waste /
  demand; `--save` / `--compare` for before/after; `--json` / `--out`.
- Magpie integration README: new "0. Simplified adapter" section; the merged
  community plugin wording (PR #2574 / #2635) fixed.
- 2 new tests → 521 tests pass.

## 0.9.0 - 2026-12-24

### Added
- **`modellens checkup <log>` — the usage-first pipeline in one command.** State
  (six states, Wilson LB, TTFT, freshness, sample size, picks) + attribution +
  analysis over the same window; `--save snapshot.json` then `--compare
  snapshot.json` after a routing change shows state changes and metric deltas
  (`diff_usage_reports`). `modellens/usage-report@1`.
- **Log adapters: New API / one-api SQLite and LiteLLM SQLite**, auto-detected
  (`--format auto|magpie|newapi|litellm`) in `analyze`, `analyze --state` and
  `checkup`. Columns copied from the real source structs:
  - New API / one-api `logs` + `channels`: type 2 = consume, New API type 5 =
    error log; `channel_id` → channel name as provider; `use_time` seconds
    (new-api) / `elapsed_time` ms (one-api); prompt/completion tokens; cache
    tokens from `other` JSON when present.
  - LiteLLM `LiteLLM_SpendLogs` (successes, startTime/endTime → ms) +
    `LiteLLM_ErrorLogs` (failures with status_code).
  Unknown schemas raise a clear error. `--format` added to `analyze`.
- `tests/test_adapters.py`: fixtures built from the real schemas (New API,
  one-api elapsed_time, LiteLLM SpendLogs+ErrorLogs, checkup + compare).
- 519 tests pass.

## 0.8.3 - 2026-12-24

### Added
- **Published usage report**: `audits/usage-2026-12-24.md` + `.json` (schema
  `modellens/usage-report@1` = `modellens/usage@1` + `modellens/analyze@1`) —
  24 h of one local Magpie gateway's real traffic, aggregates only: 12 models
  with attempts, 1,727 attempts, 92.8 % success, healthy 4 / degraded 4 /
  low_evidence 3 / unknown 1; failure attribution, waste, demand, speed.
  Linked from README; `audits/README.md` explains the snapshots.
- `render_markdown` is None-safe for a model whose attempts are 0 (all
  observations cancelled): prints "-" instead of crashing; +1 regression test.

514 tests pass.

## 0.8.2 - 2026-12-24

### Fixed
- **One success-rate definition across `analyze` and `--state`.** The full
  analyze report's `by_model` / `by_provider` / `by_agent` / `totals` still
  divided by all calls (cancelled included), so the same model read 90.48 %
  there and 93.06 % in `--state` on the local 24h log. `_group_stats()` and
  `totals` now use the attempt denominator (synthetic, user cancellations and
  client-side errors excluded); `totals.attempts` is reported explicitly.
  Found by running the analyzer against the local Magpie usage log.
- 513 tests pass (one new regression test: analyze's by-model success rate
  equals the state denominator).

## 0.8.1 - 2026-12-24

### Changed
- **Pain-point evidence first: [docs/pain-points.md](docs/pain-points.md).**
  Every counted pain has an artefact (GitHub issue, quoted user, our own log):
  paid health checks (LiteLLM #49089, #57377, #49930; New API #5420; our own
  2.58M-token probe log), 429 attribution confusion (#18003), listed != working,
  late health-check routing (#50084, #56212, #58482), channel-test breakage on
  stream-only / multi-key channels (#3298, #7040, #5061). Also records what the
  evidence does NOT support (SaaS dashboard, evals, another gateway).
- README top leads with the pain and links the evidence table; docs index
  gains the pain-points row.
- 512 tests pass.

## 0.8.0 - 2026-12-24

### Changed
- **Positioning: usage-first evidence layer.** New [docs/positioning.md](docs/positioning.md):
  the 2026 landscape (in-line gateways do passive health; synthetic uptime monitors
  burn probes; observability platforms are trace-first) and the gap ModelLens fills —
  out-of-band, gateway-neutral, zero-token evidence from the gateway's own log.
  README top now says explicitly what it is and is not; docs/README index updated.
- **Lint gate.** `ruff check .` is clean (9 findings fixed: 2 lambda assignments,
  semicolons in tests, ambiguous name); `[tool.ruff]` config added and a `lint`
  job added to the Tests workflow.
- 512 tests pass.

## 0.7.0 - 2026-12-24

### Changed
- **Usage-first evidence core in `modellens_analyze`.** `modellens analyze --state`
  defines, from real traffic only (zero tokens): **state** (unknown / stale /
  low_evidence / failing / degraded / healthy), **success rate** (ok / attempts,
  with 95 % Wilson lower bound — cancellations and client errors are not
  attempts), **latency** (TTFT p50/p95), **freshness** (hours since newest
  attempt/success; stale past --fresh-hours) and **sample size** (n attempts;
  below --min-evidence is low_evidence). `--window-hours`, `--fresh-hours`,
  `--min-evidence`; JSON schema `modellens/usage@1`.
- **`normalize()` now reads the real Magpie usage fields** `in` / `out` /
  `cache_read` (prompt_tokens = in + cache_read) — speed/waste evidence was
  empty on real logs before, because only OpenAI-style field names were read.
- **One synthetic-row rule** (the monitor's `is_synthetic_usage`: python-urllib /
  magpie / simple-launcher-executable, source probe/search, gateway kinds) is
  used by analyze too — probe traffic no longer counts as real traffic
  (was 14.8 % of "real" calls on the local log). MCP/tool-call rows (no
  provider/model) are dropped instead of becoming model ids.
- **Provider prefix is kept for slash model ids** (`provider/deepseek-ai/…`),
  so `--catalog` coverage is no longer under-counted (was 9/25 matched).
- Prompt-size strata and prefill use the total prompt (in + cache_read).

512 tests pass.

## 0.6.0 - 2026-12-24

### Added
- **`modellens analyze` — evidence from calls already paid for.** Mines a gateway
  usage log (Magpie `usage.jsonl`) at zero token cost: failure attribution by
  responsibility layer (provider account / quota / model / client / upstream /
  user; `arrearage` arriving as HTTP 400 is attributed to the provider account,
  not the model), reliability under real load (Wilson lower bound, latency/TTFT
  p50/p95), routing regret (group requests vs what actually served them,
  including calls served by proven-bad models), demand map with catalogue
  coverage, waste bill (failed calls, wasted wall time/tokens, suspected
  retries), forecast signals (quota drain, latency creep, failure bursts), and
  speed evidence: TTFT, decode tok/s, prefill proxy stratified by prompt size,
  tail ratio, and **goodput** (successful output tokens over all wall time,
  failures in the denominator). Same-model-across-providers consistency table.
  Probe/synthetic rows are excluded so a probe never certifies itself as real
  traffic. `--json` emits `modellens/analyze@1`; `--demo` runs on labelled
  synthetic data; `--catalog` measures demand coverage; `--since-hours`,
  `--out`. Also exposed as the MCP `analyze` tool (read-only, closed-world):
  agents should mine the log before spending quota on probes.
- Docs: `docs/analyze.md`. Evidence order is now stated project-wide:
  log mining → shared evidence → audit probe (fills gaps) → just-in-time check.

### Changed
- **Monitor defaults are frugal.** `--alive-interval` default 3600s → 14400s (4h,
  matching the shipped systemd unit), and the streaming/TTFT probe is opt-in via
  `--stream` (`--no-stream` kept as a compatibility no-op). Freshness is rent
  paid in quota; TTFT evidence comes cheaper from the usage log. On the measured
  gateways this is the ~12,000 → ~1,600 requests/day configuration, now the
  default instead of a tuning secret.
- 501 tests pass.

## 0.5.0 - 2026-12-24

### Changed
- **`Store.append()` writes a journal instead of rewriting the whole history.** It appends only the new rows as JSONL to `<history>.journal` (fsync'd); `save()` still does the full write and compacts the journal, and load()/refresh() read the main file plus the journal. Measured on a copy of a 4,031-row history: append 79.5 ms -> 5.4 ms (14.6x); at the 101,800-row `keep=200` cap 67 ms instead of a 1.1 s json.dumps + rewrite. A partial trailing line is left for the next read; a journal that shrank triggers a reload; a bad line is skipped. The content-hash change detection still reads the main file. 4 new tests (`StoreJournalTest`).
- 491 tests pass.

## 0.4.0 - 2026-12-23

### Added
- **`modellens-monitor --concurrency N` - bounded concurrent probing.** Up to N probes in flight at once (default 1: the serial loop). Rows are persisted once per wave (one history rewrite instead of one per probe); a 429 seen while several probes are in flight is re-checked serially so our own concurrency can never be recorded as a model failure - if the 429 vanishes on the serial check the row is replaced and the AIMD limit halves, if it persists it is a genuine quota state. Transitions are recorded once per model from the settled row. Measured on the local gateway: 11 models serial 73.5 s -> 16 in flight 7.9 s (9.3x); 24 healthy models, 16 in flight: 5.8 s = 14,927 probes/h, all HTTP 200, zero 429.
- **`modellens-monitor --adaptive-timeout` - per-model probe deadlines.** From the model's own success latencies: 3x p95, floor 15 s, default 30 s when it never answered, cap 90 s. On the local 1084-row history the 27 timeouts were 2340 s = 33 % of all probe time; the rule would cut probe time by about 27 %. Opt-in because a slow-but-working model can be cut (1.4 % of recorded successes were slower than the deadline) - the default deadline stays 90 s.
- `probe_model`, `_probe_stream_sse`, `_open_stream`, `probe_tools` and `probe_json` take an optional per-call `timeout` (default `PROBE_TIMEOUT`).

### Changed
- **Work-conserving loop.** The monitor sleeps `--tick` only after a pass that found nothing due. Before, every busy pass also slept 10 s; the measured peak of 414 probes/h matched the loop's own ceiling of 421/h (5 / (5 x 6.56 s + 10 s)).
- **History writes are batched per wave** (one `Store.append` per pass instead of one per probe).
- Six new tests; 487 tests pass.

## 0.3.2 - 2026-12-23

### Added
- **Per-provider rollup in the status document.** `status.json` gains a `providers` map: each id prefix (the provider) to `total`, `alive`, `down`, `unknown`, `structural_down` and `excluded`, largest first. `status.md` prints the same as a "By provider" table. A channel-level outage — one provider with 1 alive out of 49 — was previously visible only by reading 500 scattered model rows. Two tests.

## 0.3.1 - 2026-12-23

### Fixed
- **The monitor's passive re-probe interval now stays inside the routing freshness bar.** 0.3.0 made routing refuse success evidence older than 6 h (`STALE_AFTER_HOURS`), but `--usage-interval` still defaulted to 24 h. A model proven alive by real traffic was therefore re-probed only once a day, while `recommend` and the proxy — which score from the probe history and never from passive evidence — saw its newest success age past 6 h and marked it `stale` (never recommended) for 18 of every 24 hours. Measured on the local 509-model gateway: 74 models were `stale`, 15 of them traffic-proven. The default is now `USAGE_INTERVAL = STALE_AFTER_HOURS / 2` (3 h, 10800 s), and the monitor warns at startup when `--alive-interval` or `--usage-interval` is at or above the bar. Docs and READMEs updated. One test.

## 0.3.0 - 2026-12-23

### Behaviour change / upgrade note
- **Stale evidence no longer routes by default.** Normal proxy candidates must
  have fresh evidence (a success within 6 hours). If every candidate's evidence
  is stale, the proxy now returns no verified candidate instead of silently
  routing on old evidence. To restore the old fallback explicitly, set
  `"allow_stale_fallback": true` — it is used only when no fresh candidate is
  eligible and is reported as `stale_fallback`. `"strict_evidence": true`
  (opt-in) goes further: it forbids stale fallback and `permissive_caps`
  entirely and requires fresh repeated chat evidence plus fresh measured
  `stream`/`tools`/`json`. Magpie users upgrading: if routing suddenly finds
  no candidate, refresh evidence with an audit/probe first, or opt in to
  `allow_stale_fallback` knowingly.

### Added
- **Offline evidence tools** (no network, discovery or credentials):
  `modellens demo` (bundled 359-model snapshot), `doctor` (per-model eligibility
  and check states), `explain --model` (per-check counts, basis, timestamps) and
  `diff before after` (gained/lost/changed eligibility, sample-only entries,
  scope drift). Supports `--require`, `--min-samples`, `--max-age-hours`,
  `--json`, `--html NEW_FILE` (exclusive create) and CI exit codes
  (`--fail-on empty|excluded|loss|change`; 2 for invalid input).
  Schemas: `modellens/doctor@1`, `explain@1`, `diff@1`.
- **Budget preflight** for `probe` and `audit`: `--plan` returns
  `modellens/plan@1` worst-case `max_requests`/`max_output_tokens` and scope
  without sending completions; `--max-requests` / `--max-output-tokens` stop
  before any worker starts (`BudgetError`; CLI exit 2, MCP `isError`). Totals
  reserve every enabled check (chat 512, stream 32, tools 256, json 64) and are
  upper bounds, not price estimates (`cost_usd: null`).
- **Per-check evidence** in audit JSON: `checks.<name>` with `tested`,
  `passed`, `last`, `at` for `chat`, `visible`, `exact`, `stream`, `complete`,
  `tools`, `json`; new `probe_json()` checks `{"ping":"pong"}` with
  `response_format: json_object`; `--check-json` CLI flag; MCP `recommend`
  accepts `require` and `min_samples`; CLI exposes `--require`/`--min-samples`
  for recommend (and offline commands).
- **Explicit routing trust controls** in the proxy: `strict_evidence`,
  `allow_stale_fallback`, `permissive_caps`. Stale fallback is off by default,
  used only when nothing fresh is eligible, and reported as `stale_fallback`.
  Strict mode forbids stale fallback and permissive capabilities, requires
  non-low fresh chat evidence and fresh measured `stream`/`tools`/`json` (explicit
  per-model overrides still win), and ignores non-chat/client-blocked rows.
- **Open WebUI / LiteLLM requirement filters**: `REQUIRE_CHECKS` valve and
  `--require` flag over `chat`, `visible`, `exact`, `stream`, `complete`,
  `tools`, `json`; new audits use `checks.<name>.last`, legacy audits fall back
  to boolean fields with their weaker "observed at least once" meaning. Open
  WebUI warns and ignores invalid requirement names (fail open), and an
  unavailable/empty audit still lists every model even when requirements or
  `HIDE_UNKNOWN` are set. LiteLLM rejects unknown names with an error.
- **New API confirmed pruning**: `--confirm-audit FILE` (same gateway, 1 hour
  to 7 days older) is mandatory for `--apply-prune`; only pairs with explicit
  model-removal failures in both audits, on channels with at least one working
  model in each audit, enter the confirmed plan. The matcher accepts New API's
  real wrapped errors (`bad response status code N, message: ...`, provider
  `error_code` such as `model_not_found`) as well as explicit short phrases;
  429/timeout/5xx/generic-404/auth failures stay review-only. Audit pairs record
  `removed_count`. Optional `--user-id` / `NEWAPI_USER_ID` sends `New-Api-User`
  for New API versions before 1.0. Applying requires matching gateway, refuses
  existing backup files (created exclusively + fsync), re-checks channel
  name/enabled/models before each write, and refuses to empty a channel unless
  allowed. Restores verify backup schema, gateway identity and non-empty
  channel entries, and reject drifted or missing channels.

### Changed
- Recommendation and proxy share base routing eligibility; capability evidence
  excludes `non_chat` and client-blocked rows; `score_model` ignores them too.
- **Client blocks are not model failures.** Audits now report `verdict:
  "blocked"` (and `summary.blocked`) when every attempt was rejected by the
  probe client; blocked-only rows are excluded from `probed`, `never`, failure
  classes and success rates, and LiteLLM/Open WebUI skip them by default.
  Monitor keeps prior state for blocked rows, shows blocked-only models as
  `unknown` with `evidence: null`, and backs off retries for
  `--client-block-interval` (default 900 s) so blocked ids cannot starve the
  rest of the catalogue.
- **Offline snapshots carry age warnings.** `doctor`/`explain`/`demo` mark
  snapshots older than 6 h with `snapshot_stale` and print a warning line;
  `diff` reports `before_stale`/`after_stale`. Eligibility remains historical.
- Budget preflight docs now state its scope: one CLI/MCP `probe`/`audit` run,
  not the monitor or the proxy's background prober.
- Monitor: `non_chat` and client-block rows never create state transitions or
  webhooks; `non_chat` entries are `state: "unknown"`, `probe: "non_chat"`,
  `evidence: null`, `next_due_at: null` and are never scheduled; status
  derivation is timestamp-ordered.
- Stream probe distinguishes `complete` (finish marker / `[DONE]`) from tokens
  without a clean finish; stream error events and `finish_reason` `error` /
  `content_filter` fail the probe. Tool probe requires exactly one
  `modellens_ping` call whose arguments parse to `{}`.
- Store: read errors other than missing-file propagate instead of looking like
  empty history; removed a Windows lock-file write race; added consistent
  `grouped_snapshot()` for ranking/table construction.

### Fixed
- CLI flags are scoped to their commands (`--require`/`--min-samples` only for
  recommend; `--plan`/budget/`--check-json` only for audit/probe);
  `modellens audit|probe|recommend ...` works without typing `--once`.
- Offline commands reject malformed snapshots, inconsistent check counts,
  duplicate ids, unknown requirement names, bad sample minima and bad ages with
  exit code 2 instead of fabricated pass states.

### Verification boundary
- Local test suite passes; gateway behaviour was simulated with local fake
  servers. The real New API v1.0.0-rc.53 official release binary was exercised
  locally on SQLite (audit -> confirmed prune -> restore) against a fake
  upstream and a backdated baseline timestamp to trigger the 1 h window. No
  real external gateway/provider, paid API, Linux container, external user
  retention or PyPI publication was exercised for this candidate.

## 0.2.22 - 2026-12-23

### Fixed
- **A Cloudflare 1010 client fingerprint rejection is no longer recorded as a dead model.** Our probe of `arena/*` returned 40/40 HTTP 403 with "The site owner has blocked access based on your browser's signature" while a real `opencode` client got 49/49 HTTP 200 on `arena/gpt-6.3-astra`. Because 403 is a structural status, the monitor also froze those false negatives for 24 hours — so even after 0.2.20 added our own User-Agent (which alone makes the same request return 200), 39 arena models stayed marked down. `is_client_block()` detects this marker, `probe_model()` sets `error_type: "client_blocked"`, `_failure_class()` names it explicitly, and `derive_states()` skips such rows so a working model is never overwritten with `down` and a never-probed model stays `unknown` (first in line next pass). Four tests.

## 0.2.21 - 2026-12-23

### Fixed
- **An unchanged pass no longer rewrites the status files.** Every `--tick` (10 s) rebuilt and atomically rewrote `status.json` and `status.md` even when no model was due and nothing had changed: on a 508-model gateway that is ~180 KB + 25 KB every 10 s, about 1.8 GB/day of identical bytes, and the same churn on both deployed gateways. `write_status()` now compares a signature that ignores the moving clocks (`updated_at`, `catalog.checked_at`) and the per-model `next_due_at` (for a never-probed model that value is literally "now", so it moved every pass while the model did not change), and skips the write when nothing changed — while still rewriting at least every `--status-interval` (default 300 s) so the file stays a visible heartbeat. Four tests.

## 0.2.20 - 2026-12-23

### Added
- **Model type labels: chat / embedding / image / audio / video / unknown.** Aggregating gateways mix every modality into one `/models` list, and a chat probe against an embedding or video model always failed — filed next to genuinely dead chat models. Classification is metadata-first (`architecture.modality`, `output_modalities`, `type`/`task` fields), then conservative name signals (sora/veo/kling, dall-e/flux, whisper/tts, embed…), and anything ambiguous stays `unknown` and still gets probed — vision/audio-capable chat models are never hidden. Non-chat models skip the chat probe entirely; a 400 whose error body names the right endpoint (`/embeddings`, `/images`, `/audio`, `/videos`) is relabelled instead of counted as down. `list_models` shows `[type]`, audit reports gain a type column and count non-chat separately, audit JSON adds `type` per model, `verdict: "non_chat"`, and `summary.non_chat`. Validated on OpenRouter's public catalogue (488 models): 466 chat / 15 image / 5 audio / 2 video by metadata; name-only flags 7, all true image generators, zero chat false positives.

### Fixed
- **The routing proxy no longer relabels its callers.** `open_upstream()` built a fresh header set and dropped the caller's `User-Agent`. Since Magpie fills its usage log's `agent` field from that header, every request that went through the proxy would have been logged as ModelLens and then discarded by the monitor as synthetic traffic — losing the free evidence for exactly the traffic the proxy exists to carry. The caller's UA is now forwarded verbatim, and when the caller sent none the proxy still invents nothing (an anonymous call must not be recorded under a name it never claimed). Two tests.
- **Every request ModelLens makes now carries `User-Agent: modellens/<version>`.** Magpie fills its usage log's `agent` field from the request's User-Agent (and falls back to the executable name when there is none), so our own probes kept arriving under names we could not predict: `Python-urllib`, then `ModelLens-Monitor` (installed exe) and `Simple-Launcher-Executable` (pip console-script launcher). The passive-evidence filter matched only `python-urllib`/`magpie`, so on the local gateway **312 catalogue ids looked "proven by traffic" while only 9 came from a real client**. `_post`, `_get`, `_open_stream` now send `modellens/<SERVER_VERSION>`, and `is_synthetic_usage()` matches the `modellens` prefix plus the launcher name, so a probe cannot certify itself as real traffic under a name nobody guessed. Four tests.
- **Passive evidence now survives a restart.** `status.json` recorded the log `offset` but not the states derived from the rows before it, so a restarted monitor resumed at the new offset and only ever saw future rows: traffic-proven models fell back to `unknown` and were probed again, spending exactly the quota the passive path exists to save (measured locally: 293 traffic-proven states became 12 on one restart, and `passive_alive` went 134 → 2). `usage.evidence` now persists the derived states; `_restore_usage()` reloads them, dropping anything older than `--usage-max-age` or malformed; `_prune_usage()` expires them on the same cadence as the log read. Five tests, including a restart cycle that asserts no probe is spent the second time.
- **Passive evidence now finds the model that actually served the request.** Magpie logs a request through a routing group as `req: "group/auto-…"` and records the real model only in `provider` + `model`; `model` on its own is the bare served name. `read_usage()` keyed evidence on `req` and the bare `model`, so on a real 511-model gateway it matched **0** catalogue ids through `model` and missed 24 ids that `provider/model` recovers (a group request credited the group and gave the answering model nothing). It now uses all three shapes and only falls back to a bare `model` when no provider was recorded — otherwise a served name that itself contains a slash (`deepseek-ai/DeepSeek-V4.1-Flash-1214`) produced a phantom id. Measured on the local log: catalogue matches went from 5 to 15, phantom ids from 5 to 2 (both genuine routing-group ids that are no longer listed). Three regression tests.

### Added
- **`--no-probe SUBSTR` (repeatable): keep a provider in the picture without probing it.** One slow provider can dominate a monitor pass — `opendesign-go` answered in 52 s, 60 s and 90 s on the local gateway, so a pass of five models could take minutes and every other model waited behind it. `--no-probe opendesign-go` removes those ids from the probe queue only: they stay in `status.json` / `status.md` with the state they already have, real traffic from `--usage-log` still proves them alive or down at zero tokens, and each entry carries `probe: "excluded"` plus `next_due_at: null` so a past due time is not read as "about to be checked". `summary.probe_excluded` counts them. Four tests.
- **`make_badge.py`: the README badges are now generated and self-hosted.** Every badge in both READMEs is a plain SVG served from our own GitHub Pages (`badges/version.svg`, `badges/downloads.svg`, `badges/tests.svg`, `badges/models-alive.svg`, plus the static `python` / `dependencies` / `license` / `registry` / `website` / `magpie` ones), built by `pages.yml` and published with the site. Two problems go away:
  - **They no longer disappear.** `img.shields.io` is frequently blocked or very slow on some networks, and a badge that cannot load looks exactly like a missing download count. GitHub Pages loads wherever the site loads.
  - **They update on our schedule, not a cache's.** Shields sends `cache-control: max-age=43200` for the PyPI downloads badge (12 h) and `max-age=21600` for the version badge; `pages.yml` now rebuilds the badges every six hours and on every push, so the download number is at most one scheduled run old, and the version badge is read straight from `SERVER_VERSION`.
- `badges/badges.json` publishes the same numbers in machine-readable form (`modellens/badges@1`): `version`, `downloads` (`last_day`/`last_week`/`last_month`), `downloads_source` (`pypistats` / `cached` / `unavailable`), `ci`, `models_alive_pct`.
- The `tests` badge reads the latest `test.yml` conclusion from the GitHub API at build time (and `models-alive` reads the newest audit), so no badge depends on a third-party badge service at render time.

### Changed
- `tests/test_version_consistency.py` now asserts both READMEs contain **no** `img.shields.io` reference at all, and that `make_badge.py` derives the version from `SERVER_VERSION` instead of hard-coding it.
- `docs/audit.md` and `docs/integrations.md` point at the self-hosted `badges/models-alive.svg` (the shields endpoint payload is still documented for anyone who prefers it). The landing page's integrations card now renders the real badge from that file, and the live panel footer reads `badges/badges.json` to show "N downloads/month on PyPI" — the same number the README badge shows, so the two cannot disagree.

## 0.2.19 - 2026-12-17

### Fixed
- **Passive evidence no longer counts ModelLens's own probes.** Magpie's `usage.jsonl` records ModelLens's active probe requests as `agent: Python-urllib` (and gateway tests as `agent: magpie` / `source: probe`). `read_usage()` treated them as "real traffic", which inflated the measured passive coverage: the previous 72.4% (260/359) had mainly measured our own probes. Synthetic rows (`agent` Python-urllib/magpie, `source` probe/search, `kind` provider_test/model_list/api_detect/auto_mode_check_inferred) are now skipped; real clients (dsh, claude, opencode, hermes, …) are still evidence. Corrected measurement: **5/359 models (1.4%)** had real client traffic in 24 h on the local log. Withdrawn claims were corrected in both READMEs, docs/monitor.md, benchmarks/README.md, integrations/magpie/README.md and the website (hero fact, evidence card, Magpie card, OG image). `benchmarks/README.md` and the changelog record the withdrawal.
- README version badge no longer lags a release. Shields caches its dynamic PyPI badge for six hours (`cache-control: max-age=21600`), so after a bump it showed the previous version. Both READMEs now use a static `badge/PyPI-v<version>` URL that changes with the version, and new `tests/test_version_consistency.py` fails if `modellens.SERVER_VERSION`, `pyproject.toml`, `server.json`, the latest CHANGELOG heading or either README badge disagree.
- README (EN) relative links are absolute GitHub URLs so they also resolve on PyPI, where relative targets become `pypi.org/project/modellens-mcp/docs/...` (404). This includes the language switch, docs, integrations, deploy unit and benchmarks.
- Site: test count in the loop/footer updated to match the suite (now 322).

### Changed
- GitHub repository **About** now has Homepage = https://greatbeing.github.io/modellens/ (plus refreshed description and topics `magpie`, `llm-gateway`).
- `pyproject.toml` project URLs: Homepage points to the Pages site, the duplicate Website entry is gone, Changelog is added.
- `CONTRIBUTING.md`: documented that README / docs / site changes go straight to main with no version bump or release; releases are only for changes to what users install. README version badges must stay static.

## 0.2.18 - 2026-12-16

### Changed
- README (zh): each Chinese character in the first-column labels of the capability table and the scoring table is joined to its neighbours with a word joiner (U+2060), inside the NBSP-bound emoji + word. GitHub's CJK line breaking can no longer split `发现`、`探测`、`推荐`、`成功率`、`稳定性`、`处处可用` and the rest; verified in GitHub's actual render.
- OpenDesign Go is now described as a ModelLens partner that provides trial credits (体验使用额度), in the README EN/ZH intro and acknowledgements, and in the site footer.
- README: the remaining `Use it everywhere` / `处处 可用` labels now join with non-breaking spaces (verified in GitHub's render); Magpie callout and docs state precisely that `modellens_probe` is already in the store while `modellens_status` is in review as PR magpie-community/plugins#2635 (checks green, awaiting maintainer merge).
- `docs/monitor.md` points at the Magpie community plugin as a `status.json` consumer.

## 0.2.17 - 2026-12-16

### Added
- **Magpie integration**: `integrations/magpie/README.md` documents the continuous monitor with Magpie's `usage.jsonl`, the 14,400s / `--no-stream` Magpie cadence, and the community plugin. README (EN + ZH) gets a Magpie callout, an integrations row and a `Magpie community · tools-modellens` badge; `docs/integrations.md` and `docs/README.md` index it.
- **`@magpie-community/tools-modellens` 0.2.0** (PR [magpie-community/plugins#2635](https://github.com/magpie-community/plugins/pull/2635)): new zero-token `modellens_status` tool reading the monitor's `status.json` (summary + named models: state, failure class, evidence, freshness; file path from user-owned plugin options; no network; missing/malformed file returns a setup hint; works with `allow_probing` off). `modellens_probe` now asks for `max_tokens: 512` with `Reply with exactly: OK` instead of `max_tokens: 1`/`ping`, so a reasoning model gets room to answer instead of being misreported as `error` while alive. Package version 0.2.0; README + registry summary (en/zh) updated; 9 tests pass, `bun scripts/check.mjs modellens` passes.

### Changed
- README badges rebuilt as a consistent `flat-square` dark-label set (PyPI version/downloads, tests via shields, Python, zero deps, license, MCP Registry, website, Magpie community, live Magpie health) with matching accent colours.
- Language switch is now centred and minimal: `<p align="center"><b>English</b> · <a …>简体中文</a></p>` (and mirrored in the Chinese README), current language plain bold, no "Language:" label.
- Every emoji+label in README tables uses a non-breaking space (`🔎&nbsp;**Discover**`, `🛡️&nbsp;**stability**`, and the Chinese equivalents) so GitHub's narrow first columns never split an emoji from its label.

## 0.2.16 - 2026-12-16

### Added
- `README.zh-CN.md`: full Simplified Chinese translation of the README (same structure, tables, commands, JSON example, scoring formula and honest notes), with language links at the top of both READMEs.
- README mentions the OpenDesign Go trial-credit acknowledgement in the opening section as well as the Acknowledgements section, with the referral link.

### Changed
- The OpenDesign Go acknowledgement in the site footer and README now links to its referral URL (`rel="sponsored noopener"` on the site).
- README capability table: `🎯 Recommend` uses a non-breaking space so the emoji and the word stay on one line in GitHub's narrow first column.

## 0.2.15 - 2026-12-16

### Added
- **New landing page** in `site/`: a self-contained, responsive dark-theme site with self-hosted fonts (Inter, Space Grotesk, JetBrains Mono), inline SVG lens mark, OG preview image (`assets/og.png`), sitemap and robots. Sections: hero with a real audit terminal, the evidence (40.4% never answered / 86 structural / 72.4% traffic-covered / 5.3% lookup), eight capability cards (Discover, Probe, Rank, Recommend, Audit, Monitor, Route, Use it everywhere), the loop (Discover → Probe → Rank → Recommend → Route + one-shot Audit / always-on Monitor), a **live audit panel** that reads `api/gateways.json` + `api/magpie.json` (static snapshot baked in for no-JS / fetch failure), quickstart with copy buttons, integrations, final CTA and footer. Mobile nav, scroll reveal (reduced-motion aware), accessible labels and focus styles.
- `.github/workflows/pages.yml` (replaces `pages-api.yml`): builds `api/` from `audits/*.json`, verifies the payloads and the site assets, then replaces the whole gh-pages tree with `site/` + `api/`. Triggers on `site/**`, `audits/**`, `make_api.py` or the workflow itself. `deploy_status.sh` is now a thin wrapper that dispatches this workflow (it can no longer overwrite the site with the old STATUS.md page).

### Changed
- `benchmarks/reproduce.py` + `benchmarks/README.md`: the failure-class breakdown is now computed from the models with zero successes instead of `audit.failures` (which includes failed probes of flaky models). Corrected: 86/145 (59.3%) of never-answered models were structural, not 87/145 (60%). The live dashboard's "Why models fail" panel keeps using the audit's per-model dominant class and says so.
- README trimmed from ~610 to ~430 lines: the Configure, MCP server, audit, proxy and CLI reference sections moved to `docs/` (configuration, mcp-server, audit, proxy, cli) with short summaries left in the README.
- README: the capability list is back and explicit — Discover, Probe, Rank, Recommend, Audit, Monitor, Route and "Use it everywhere" — each with what it gives you and the problem it solves, plus the shared loop Discover → Probe → Rank → Recommend → Route.
- README: removed the affiliate disclosure section and the OpenDesign Go tracking link; `opendesign-go` remains a plain endpoint preset. A separate Acknowledgements note thanks OpenDesign Go for trial credits.
- Tests renamed to MeasurementIndependenceTest to match: measurement output must not carry promo links or partner names.

## 0.2.14 - 2026-12-16

### Added
- `modellens-newapi --apply-prune`: after the channel x model audit, remove the models that failed on a channel from that channel's model list via New API's admin API. The body sent is only `{"id": ..., "models": "..."}` (id and models are non-sensitive fields; credentials, base URL and settings are untouched). Channels are re-read right before the write, only ids still present are removed, a channel that would become empty is skipped unless `--allow-empty-channel`, every write is verified, and a rollback backup is written before the first update. `--restore FILE` puts the lists back. Without `--apply-prune` nothing is written.
- `benchmarks/`: `reproduce.py` (standard library) recomputes the README claims from an audit JSON, a Magpie usage log and/or `GET /v1/models/{id}` lookups. `benchmarks/README.md` records the measurements and their limits.
- `docs/`: quickstart, monitor reference (cadence, passive evidence, catalog changes, status schema), scoring, integrations. `CONTRIBUTING.md`, `SECURITY.md`, issue forms and a PR template give the project a contribution path.

### Changed
- README first screen now states what ModelLens is (model-level liveness for OpenAI-compatible gateways) and leads with the measured numbers: 359 listed / 214 answered / 145 never answered, 72% covered by real traffic, ~12,000 -> ~850 probe requests/day across two live gateways. The stale "Status and roadmap" text (it still listed alerting webhooks as a roadmap item) is corrected.
- `deploy/modellens-monitor.service` now ships `--alive-interval 14400 --no-stream`, with the reasoning written into the unit file. On two measured gateways (~330 models, ~40% alive) one hour plus streaming cost about 10,900 requests a day; four hours without streaming costs about 1,600, and a dead model is still noticed within four hours while the router's fallbacks and circuit breaker cover the gap. `deploy/README.md` documents the cadence as quota and how to restore one-hour freshness or TTFT measurement.

### Changed
- `deploy/modellens-monitor.service` now ships `--alive-interval 14400 --no-stream`, with the reasoning written into the unit file. On two measured gateways (~330 models, ~40% alive) one hour plus streaming cost about 10,900 requests a day; four hours without streaming costs about 1,600, and a dead model is still noticed within four hours while the router's fallbacks and circuit breaker cover the gap. `deploy/README.md` documents the cadence as quota and how to restore one-hour freshness or TTFT measurement.

### Added
- `modellens-monitor --usage-log PATH`: passive liveness at zero token cost. The gateway's own request log (Magpie writes one line per served request to `~/.config/magpie/usage.jsonl` with model, provider, status, latency, TTFT and error type) is read from a byte offset and treated as evidence: a model that answered real traffic is proven alive without a probe, a failure there records why, and either way the model is then probed only every `--usage-interval` (default 86400s) because its traffic is the probe. Measured on a 359-model catalogue, 260 models were covered by traffic within 24h and active probes fell 72%.

### Changed
- Passive evidence does not go into the history file: only the newest sample per model is kept (bounded by the catalogue), so a busy gateway cannot flood `history.json`. Client cancellations are ignored (they say nothing about the model), and an upstream `Arrearage` reported as HTTP 400 is classified as a payment problem, not as a model that rejects requests.

## 0.2.13 - 2026-12-16

## 0.2.12 - 2026-12-16

### Added
- `modellens-monitor --structural-interval` (default 86400s): a model whose last probe failed with 400/402/403/404/410 is removed, unpaid, unauthorised or refuses chat completions, so waiting will not change it. Those now wait the structural interval instead of `--down-interval`. Measured on two gateways, 72% and 85% of down models were in this group, so this removes most of the wasted quota. Transient failures (429, timeout, 5xx) keep the shorter interval because they can recover. The status document reports `summary.structural_down`, per-model `fail_status`, and `intervals_s.structural_down`; `status.md` says how many models are being checked rarely and why. Set `--structural-interval` equal to `--down-interval` to restore the old uniform behaviour.

## 0.2.11 - 2026-12-16

### Added
- `modellens-monitor` now detects catalog changes: every `--discover-interval` it re-reads `/models` and diffs against the previous list. Newly listed models are recorded in `catalog.changes` (and `{"event":"catalog",...}` to `--webhook`) and get probed on the next pass (they have no evidence so pick_due puts them first). Removed models drop out of the list. The full catalog ids are persisted in `status.json` so changes survive a restart.

## 0.2.10 - 2026-12-16

### Added
- `integrations/newapi/`: model-level health audit for a New API gateway. New API's 渠道健康 tests one model per channel (`TestModel` → first model → gpt-4o-mini), so a channel can be green with dozens of dead models. `modellens-newapi` walks every channel × model via New API's own admin API (`GET /api/channel/test/:id?model=`) and reports the whole matrix, models dead on every channel, and dry-run prune candidates. Read-only. 18 tests.

## 0.2.9 - 2026-12-16

### Added
- `modellens-monitor`: a long-running active probe that keeps model status current. It probes the models that are due, adapts the cadence to what it finds (`--alive-interval` for a model that answered, `--down-interval` for one that is down; never-probed first, then the oldest), records `alive → down` / `down → alive` transitions (last 100 in the status file; `--webhook URL` POSTs each one as JSON), and writes `status.json` (schema `modellens/status@1`) plus a human-readable `status.md`. `--once` probes up to `--batch` due models and exits; `--no-stream` halves the requests per probe; `--contains` restricts to matching model ids. Runs on the same history file as the CLI and the proxy (multi-writer safe).
- `deploy/modellens-monitor.service`: systemd unit for running the monitor on the gateway host.

## 0.2.8 - 2026-12-16

### Added
- `--json` (or `format=json` over MCP) for `audit` and `report`: the measurement as data instead of prose, so a router hook, a model-picker filter or a dataset can consume it without parsing markdown. Schemas `modellens/audit@1` and `modellens/report@1`; the audit's per-model `success_lower` (95% Wilson bound) is the field to sort a router by, and `verdict` is `reliable` / `flaky` / `down`. An audit that cannot run returns JSON with an `error` field rather than a sentence.
- `make_report.py` writes a `.json` twin beside each published audit.

### Changed
- README documents the JSON shape as a contract other projects depend on.

## 0.2.7 - 2026-12-15

### Fixed
- `audit` / `report` name HTTP 402 (`payment required (402, plan needed)`) and 410 (`removed (410, model gone)`) instead of filing them under `other`. On a real 359-model gateway 402 was the third largest failure class (25 models needing a paid plan).
- The published audit's failure counts are per model, matching the table they summarise; the header previously mixed probe rows (92) with models (145 / 359) in one table.

### Changed
- `STATUS.md` is generated from the full catalog audit (718 probes, 1 untested) instead of a 40-probe hand run (319 untested). README lists `audit` in the MCP tools table.

## 0.2.6 - 2026-12-15

### Added
- `audits/magpie-2026-12.md`: first published gateway audit — 359 models advertised, 718 real completions (2 passes each), 60% answered at least once. `audit_catalog.py` walks a whole catalog in resumable passes (`audit` caps at 200 models per call); `make_report.py` adds a computed finding header to the build_audit tables.

### Fixed
- Streaming probes are bounded by a 45s wall-clock deadline (`PROBE_SSE_DEADLINE_S`) and `_probe_one` by a hard watchdog: a gateway that sends SSE keep-alives forever could stall an audit indefinitely (observed: 18+ min on one model). A stalled probe is now a timeout row.

## 0.2.5 - 2026-12-15

### Removed
- The paid hosted tier is gone: `server_x402.py`, the Cloudflare Worker (`worker/`), the x402 buyer guide, the MCPize submission doc and the two paid landing pages were deleted. ModelLens is a free, open-source local tool (CLI, MCP stdio server, routing proxy) and nothing in it takes payment.
- `server.json` no longer advertises a remote endpoint; `worker` CI job and the leftover paid gitignore/dockerignore entries are gone.

### Changed
- README: replaced the pricing/hosted sections with an affiliate disclosure. Affiliate referral links remain as the only revenue and are labelled where they appear; measurement never reads revenue data.

## 0.2.4 - 2026-11-30

### Fixed
- A rejected API key is no longer reported as `advertises no models`. `audit` and `list_models` now name the real cause: HTTP 401/403 as an authentication failure to fix, 404 as a likely wrong `base_url`, and an empty list as a gateway that is up but bare. Getting this wrong would read as `your gateway has no models` to a partner whose key was simply mistyped.

## 0.2.3 - 2026-11-30

### Added
- `audit --passes N`: probe each model several times (interleaved) and fold the results per model. The report marks models `reliable` / `flaky` / `down`, orders them by how certain their success rate is (95% Wilson lower bound), and stops calling a one-probe snapshot a ranking.

### Changed
- `report` ranks tested models only (untested ones are counted, not padded into the table), marks low-evidence rows, warns when the top of the table is thin evidence, and prints the generating version.
- `audit` labels `full reply` and `first token` as the separate requests they are, and discloses concurrency: at `--workers` > 1 any 429 is flagged as possibly the audit's own doing. Endpoint presets are vendor-neutral (`openrouter`, `siliconflow`, `deepinfra`, `groq`, `opendesign-go`).

### Fixed
- x402 tests no longer write `settlements_pending.jsonl` into the working directory; the hosted worker returns a JSON-RPC error for unknown tools and no longer offers `probe` without a backend (it would have settled $0.05 for an unavailable tool).

## 0.2.2 - 2026-11-24

### Added
- `audit` tool / `--once audit`: probe every model one gateway advertises and get a shareable markdown health report (advertised vs. working, latency p50/p90/max, TTFT, streaming and tool-call support, failure reasons). Not exposed by the hosted x402 server, which now only serves tools that have an explicit price.

### Fixed
- Streaming TTFT is timed from request start, not from response headers; gateways that hold headers until the first token were reported at ~0ms.
- 400 responses get their own failure class; CLI output is UTF-8 so reports piped to files on Windows keep their punctuation.

## 0.2.1 - 2026-11-24

### Changed
- Scoring: success now counts as the 95% Wilson lower bound, not the raw rate,
  so one lucky probe (1/1, ~21%) can no longer outrank a model proven over 40
  probes. Rows carry `success_lower_bound` and `low_evidence` (< 5 probes).
  The hosted worker scores identically.
- Proxy prober: probes once right after start-up (`probe.warmup_limit`,
  default 10, 0 = off) so a fresh proxy stops answering `503 no_candidate`
  for a whole interval, and now targets untested/stale models too, thinnest
  evidence first.

### Added
- `deploy/`: a proxy Dockerfile (non-root, read-only root, `/data` volume,
  healthcheck), a Compose file, a hardened systemd unit and install notes. CI
  builds and smoke-runs the image on every push (job `docker`), and the
  Dockerfile's packaging steps were verified locally (wheel → console scripts →
  `modellens-proxy --once`).

### Changed
- **modellens-proxy**: `auto:balanced` now penalises latency tails. Once a
  model has ≥20 latency samples, its effective latency is
  `median + 0.5 × (p95 − median)` (`P95_TAIL_WEIGHT`), so at equal medians a
  steady model outranks a spiky one. Without a p95 the median stands alone.

## 0.2.0 - 2026-11-23

### Added
- **modellens-proxy**: OpenAI-compatible proxy that routes on measured evidence.
  `auto`, `auto:fast|cheap|capable|balanced` profiles, three-state capability
  gating, sticky sessions, bounded exploration, circuit breaker, failover before
  the first byte (4xx is relayed, never retried), chunk-by-chunk SSE relay with
  TTFT, dry-run, `/modellens/table|explain|health|metrics`.
- Background prober can learn tool support (`probe.check_tools`).
- Token and USD cost accounting per request (history rows, response headers,
  metrics). Unknown prices yield no number rather than a guess.
- Keep-alive upstream connection pool (`pool.max_idle`, `pool.idle_s`) with one
  retry on a stale pooled connection.
- Per-request cost ceiling (`budget.max_cost_usd`, `X-Modellens-Max-Cost`);
  the header can only tighten the configured cap.

### Fixed
- Shared history file is safe for several writers (lock + atomic write).
- x402: two-phase verify -> execute -> settle; never re-charge delivered work.
- Aggregation groups by (endpoint, model) without string keys or sentinels.
- Honesty, safety and transport fixes across core, hosted server and worker.
