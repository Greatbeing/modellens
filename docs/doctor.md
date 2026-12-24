# doctor — the plain-language gateway health report

`modellens doctor [audit.json]` reads a saved `modellens/audit@1` snapshot and
prints a report an ordinary user can read: how many models were advertised, how
many responded, how many passed streaming, how many never answered — then what
needs attention and what to do next. Zero tokens: it only reads the file.

```bash
modellens doctor audit.json
modellens doctor audit.json --json     # modellens/doctor@1
modellens doctor audit.json --out report.txt
```

Example (the published 2026-12-15 audit):

```
ModelLens Gateway Health Report

359 models advertised
214 models responded
201 models passed streaming
145 models failed both chat attempts

Attention required:
  27 quota or rate-limit failures
  25 payment-required failures
  13 responders without a successful stream check
  ...

Recommendations:
  Review provider quotas
  Recheck affected channels
  Verify streaming before enabling stream-only clients
  ...
```

## Where the snapshot comes from

```bash
modellens --config config.json --once audit --endpoint gw --passes 2 --json > audit.json
```

A usage log needs no probe at all — use `modellens checkup <log>` (zero tokens)
for state, attribution and picks.

## What the sections mean

- **advertised / responded / passed streaming / failed both chat attempts** —
  plain counts from the snapshot: `summary.advertised`, models with `ok > 0`,
  models with `stream_ok is True`, models with `ok == 0`.
- **Attention required** — failure classes among the never-answered models
  (quota or rate-limit, payment-required, then 400 / timeouts / 5xx / 403 /
  404-410), plus responders without a successful stream check.
- **Recommendations** — one rule per attention kind (quota → review quotas;
  payment → recheck affected channels; no stream check → verify streaming …).
- The footer gives gateway, snapshot time, passes per model, and a stale note
  when the snapshot is older than the freshness bar.

## doctor vs verify

`modellens doctor` is the plain-language health report.
`modellens verify` is the offline eligibility gate (this command was called
`doctor` before 0.10.0): `--require`, `--min-samples`, `--max-age-hours`,
`--fail-on`, `--json`, `--html` for CI.
