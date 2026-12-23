# Security policy

## Reporting a vulnerability

Please **do not** open a public issue. Use GitHub's private vulnerability
reporting: **Security → Report a vulnerability** on
[github.com/Greatbeing/modellens](https://github.com/Greatbeing/modellens).

Include the affected version, a minimal reproduction, and what an attacker
could do. You should get an acknowledgement within a few days.

## What matters here

ModelLens runs on a machine that holds gateway API keys and admin tokens, so:

- **Secrets**: keys belong in environment variables or `config.json` that is
  never committed. `config.json`, `history.json`, `status.json`, backups and
  audit outputs are in `.gitignore`; check before committing.
- **Admin tokens**: `modellens-newapi --token` is a New API admin credential.
  It is sent only to the `--base-url` you give it. `--apply-prune` changes
  channel model lists, only for explicit model-level failures confirmed in two
  same-gateway audits via `--confirm-audit`; a backup is written first and
  `--restore` verifies the gateway and channel model lists before writing back.
- **Untrusted gateway responses**: a gateway controls the model ids, model
  metadata and error text ModelLens stores and prints. Treat those as data, not
  as instructions; the JSON report is the machine-readable form.
- **SSRF / local network**: probes go to the endpoints you configure in
  `config.json` (or the New API base URL); ModelLens does not fetch arbitrary
  URLs from model output.

## Not a vulnerability

- A gateway returning wrong or stale model metadata — that is the thing
  ModelLens exists to measure.
- Rate limits or quota exhaustion caused by probing: probing is a real
  completion by design; use `--limit`, intervals and passive evidence.
- Missing hardening of a deliberately local-only, stdio MCP server.

## Supported versions

Only the latest minor release on `main` receives fixes.
