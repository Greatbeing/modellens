# ModelLens for New API — model-level health audit

[New API](https://github.com/QuantumNous/new-api) is the popular self-hosted AI
gateway (53k+ stars). Its built-in 渠道健康 tests **one model per channel**:
`channel.TestModel`, otherwise the channel's first model, otherwise
`gpt-4o-mini`. If that one model answers, the channel is considered healthy.

One model passing says nothing about the other models on the same channel. On a
real gateway we measured one upstream group with 46 models and **1 alive** while
another had 10 of 10. A channel-level test that happens to pick the lucky model
turns the whole channel green.

`modellens-newapi` walks every **channel × model** pair and calls New API's own
channel-test endpoint for each one — the same check the admin console runs for a
single model, but across the whole matrix:

```
GET {base}/api/channel/test/{channel_id}?model={model}
```

By default it only GETs: it does not change channel status, does not disable
anything and does not touch configuration. (It does send one real upstream
request per pair, because that is what a health check is.) `--apply-prune`
also removes models from each channel's model list, but only explicit
model-level failures confirmed in a second same-gateway audit — see
[Apply prune](#apply-prune-remove-dead-models).

## Use

```bash
export NEWAPI_BASE_URL=http://localhost:3000
export NEWAPI_ADMIN_TOKEN=...      # New API admin access token
# Optional, for New API versions before 1.0 that required the dashboard user id:
# export NEWAPI_USER_ID=1

python integrations/newapi/modellens_newapi.py \
  --out newapi-report.md --json newapi-report.json --prune-out prune-candidates.json
```

Or after `pip install modellens-mcp`, from a checkout:

```bash
python integrations/newapi/modellens_newapi.py --base-url http://localhost:3000 --token $NEWAPI_ADMIN_TOKEN
```

## What it reads

- `GET /api/channel/` — every channel: id, name, `models` (comma-separated),
  `status` (1 enabled; 2 manually disabled; 3 auto-disabled), group, priority.
  Disabled channels are skipped unless `--include-disabled`.
- `GET /api/channel/test/{id}?model=<model>` — `{success, message, time, error_code}`.
  New API wraps upstream HTTP failures as `bad response status code N, message:
  ..., body: ...` and passes the provider's `error_code` through when present
  (for example `model_not_found`). The cleanup matcher accepts those explicit
  model-removal signals, not generic `HTTP 404` text.
- `PUT /api/channel/` with only `{"id": ..., "models": "..."}` when applying a
  confirmed prune. `--user-id`/`NEWAPI_USER_ID` adds the optional `New-Api-User`
  header needed by older New API versions; 1.0+ ignores it.

## Output

`newapi-report.md` — summary (channels, pairs, alive, dead, models dead on
every channel), the channels with dead models, and the two lists that matter:
**models dead on every channel** and **models alive on only one channel**.

`newapi-report.json` — `schema: modellens/newapi-audit@1`: summary, per-channel
counts, per-model counts, and every pair (`n`, `ok_count`, `removed_count`,
`verdict`, `success_lower`, `time`, `message`). `removed_count` counts probes
whose result was an explicit model-removal failure.

`--prune-out` (without confirmation) — `schema: modellens/newapi-prune@1`:
for each channel, every model with zero successes. These are dry-run
candidates to review, not an automatic removal list: a single 429, timeout, 5xx
or account-level outage can produce zero successes. Nothing is applied.

`--apply-prune` — applies a confirmed plan and requires `--confirm-audit`
(see below).

## Apply prune: remove confirmed dead models

Automatic removal is deliberately narrow. A model enters the confirmed plan
only when **all** of these hold:

1. A previous audit of the **same `base_url`** was produced **1 hour to 7 days
   earlier** and passed via `--confirm-audit`.
2. In **both** audits, at least one model on that channel answered (so an
   account-wide or channel-wide outage cannot confirm anything).
3. In **both** audits, every probe of that channel×model pair returned an
   explicit model-removal failure (for example `model not found`,
   `model removed`, `model_not_found` / `model_removed` code, or New API's
   wrapped `bad response status code 404, message: The model ... does not
   exist ...` with an explicit model-level signal) with no success. Generic 404, 401/403,
   429, timeout, 5xx and other errors stay "under review" and are never applied
   automatically.
4. For applying, the channel must still be enabled, keep its audited name, and
   its pre-update model list must match the list captured for the backup.
   Otherwise it is skipped or marked `failed` instead of being overwritten.

```bash
# 1. First audit: read-only, save the baseline
python integrations/newapi/modellens_newapi.py \
  --json first.json --out first.md --prune-out first.prune.json

# wait at least 1 hour, then re-run against the same gateway
# 2. Second audit: confirm against the baseline and apply
python integrations/newapi/modellens_newapi.py --confirm-audit first.json \
  --json second.json --out second.md --prune-out second.prune.json \
  --apply-prune
# writes second.json, second.md, second.apply.json and second.backup.json

# 3. Undo from the backup (verifies the gateway and that lists did not drift)
python integrations/newapi/modellens_newapi.py --restore second.backup.json
```

Safety rails:

- **Confirmation is mandatory.** `--apply-prune` without `--confirm-audit`
  exits 2 before probing. The confirmation file must be a
  `modellens/newapi-audit@1` document for the same gateway, 1–7 days older;
  otherwise the CLI exits 2 after the audit. Input and output paths must be
  distinct, so the baseline cannot be overwritten.
- **Only still-present ids are removed.** Channels are re-read right before the
  update; models added since the audit are left alone, and a channel whose name,
  enabled state or model list changed is skipped or aborts as `failed`.
- **Backup first, exclusive create.** The original model lists are written to
  `--backup-out` (default `<json>.backup.json`) with create-exclusive semantics
  and fsync *before* the first update. It refuses to overwrite an existing
  backup file.
- **Never empties a channel by accident.** If every model on a channel is in the
  confirmed plan, that channel is skipped unless `--allow-empty-channel` is set.
- **Verifies after each write.** The channel is read back; a mismatch is
  reported as `failed` and the command exits non-zero.
- **Restore verifies too.** `--restore FILE` checks the backup schema and
  `base_url` (a backup from another gateway or without gateway identity is
  rejected), and only restores a channel whose current list is the applied
  `after` list or already `before`. Drift or a missing channel is reported
  `failed` for manual review, and the command exits 1. Backups written before
  0.3.0 lack gateway identity and the `after` list, so they are rejected; check
  their history and restore manually if needed.
- A partial audit (`--limit`, `--contains`, `--channel-id`) can only prune the
  models it tested — dead models outside the filter stay listed.

Exit codes: 0 when the audit/plan succeeded and every planned change applied;
1 for API/apply/restore failures or failed verification; 2 for invalid options,
missing/invalid confirmation or unreadable/invalid backup.

## Options

| flag | default | meaning |
|---|---|---|
| `--base-url` | `$NEWAPI_BASE_URL` | New API origin (e.g. `http://localhost:3000`) |
| `--token` | `$NEWAPI_ADMIN_TOKEN` | admin access token |
| `--user-id` | `$NEWAPI_USER_ID` | optional dashboard user id sent as `New-Api-User` for New API versions before 1.0; ignored by newer releases |
| `--passes` | 1 | test each pair N times; `verdict` becomes reliable/flaky/down |
| `--limit` | all | test at most N pairs |
| `--channel-id` | all | only this channel |
| `--contains` | all | only models containing this substring |
| `--include-disabled` | off | also test disabled channels |
| `--timeout` | 60 | per-request timeout, seconds |
| `--prune-out FILE` | off | write the candidate plan; confirmed when `--confirm-audit` is given |
| `--confirm-audit FILE` | — | earlier same-gateway audit (1h–7d old) required for `--apply-prune`; filters to explicitly confirmed model-level failures |
| `--apply-prune` | off | after the audit, remove models in the confirmed plan from channel lists (requires `--confirm-audit`; writes) |
| `--backup-out` | `<json>.backup.json` | rollback backup written before applying (must not already exist) |
| `--allow-empty-channel` | off | allow removing every model from a channel |
| `--restore FILE` | — | write the lists from a backup back, then exit |

## Cost warning

Every pair is a real completion sent through that channel to the upstream
provider. A New API deployment with 30 channels × 50 models is **1,500 real
requests** per sweep. Start with `--channel-id` or `--contains`, or `--limit`,
and prefer `--passes 1` for the first look. Testing sends the same request
volume as New API's own detailed 「测试连接」 dialog (which is limited to 5 per
batch and manual).

## Why not New API's built-in test?

- 渠道健康 定期测试 picks **one** test model per channel.
- The 「测试连接」 dialog can select several models (max 5 per batch) — but only
  manually, and "单个渠道的测试只显示结果，不改变渠道状态".
- Issue [#2620](https://github.com/QuantumNous/new-api/issues/2620)
  "关于增加模型健康度展示" was closed pointing to Uptime Kuma — an external
  monitor that also has no notion of a channel × model matrix.

## Licence

MIT.
