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
request per pair, because that is what a health check is.) With `--apply-prune`
it also removes the models that failed from each channel's model list — see
[Apply prune](#apply-prune-remove-dead-models).

## Use

```bash
export NEWAPI_BASE_URL=http://localhost:3000
export NEWAPI_ADMIN_TOKEN=...      # New API admin access token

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

## Output

`newapi-report.md` — summary (channels, pairs, alive, dead, models dead on
every channel), the channels with dead models, and the two lists that matter:
**models dead on every channel** and **models alive on only one channel**.

`newapi-report.json` — `schema: modellens/newapi-audit@1`: summary, per-channel
counts, per-model counts, and every pair (`n`, `ok_count`, `verdict`,
`success_lower`, `time`, `message`).

`--prune-out` — `schema: modellens/newapi-prune@1`: for each channel, the model
ids that produced zero successes (dry-run candidates to remove from that
channel's model list). Nothing is applied; review before acting.

`--apply-prune` — the same candidates, actually applied (see below).

## Apply prune: remove dead models

After probing, `--apply-prune` calls `PUT /api/channel/` once per channel and
replaces that channel's `models` list with the list minus the models that had
zero successes. The body is only `{"id": …, "models": "a,b,c"}`: `models` is a
non-sensitive field in New API's update handler and every other field is left
out, so credentials, base URL and settings are untouched.

```bash
# inspect first
python integrations/newapi/modellens_newapi.py --apply-prune --json out.json
# writes out.json, out.apply.json and out.backup.json

# undo with the backup
python integrations/newapi/modellens_newapi.py --restore out.backup.json
```

Safety rails:

- **Only still-present ids are removed.** Channels are re-read right before the
  update; a model that was already removed or added since the audit is left
  alone. A channel whose candidate list no longer matches is reported as
  `skip` with the reason.
- **Backup first.** The original model lists of every channel about to change
  are written to `--backup-out` (default `<json>.backup.json`) *before* the
  first update. `--restore FILE` writes them back and verifies.
- **Never empties a channel by accident.** If every model on a channel is dead,
  that channel is skipped with a reason; `--allow-empty-channel` applies it.
- **Verifies after each write.** The channel is read back; a mismatch is
  reported as `failed` and the command exits non-zero.
- A partial audit (`--limit`, `--contains`, `--channel-id`) can only prune the
  models it tested — dead models outside the filter stay listed.

`--apply-prune` exits 0 when every planned change applied, 1 when any failed.

## Options

| flag | default | meaning |
|---|---|---|
| `--base-url` | `$NEWAPI_BASE_URL` | New API origin (e.g. `http://localhost:3000`) |
| `--token` | `$NEWAPI_ADMIN_TOKEN` | admin access token |
| `--passes` | 1 | test each pair N times; `verdict` becomes reliable/flaky/down |
| `--limit` | all | test at most N pairs |
| `--channel-id` | all | only this channel |
| `--contains` | all | only models containing this substring |
| `--include-disabled` | off | also test disabled channels |
| `--timeout` | 60 | per-request timeout, seconds |
| `--apply-prune` | off | after the audit, remove dead models from channel lists (writes) |
| `--backup-out` | `<json>.backup.json` | rollback backup written before applying |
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
