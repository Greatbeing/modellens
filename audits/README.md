# Published snapshots

Aggregates only — no prompts, keys or raw request rows.

| file | what it is | schema |
|---|---|---|
| `magpie-2026-12.md` / `.json` | the two-pass **probe** audit of a 359-model Magpie gateway (214 answered, 145 never did) | `modellens/audit@1` |
| `usage-2026-12-24.md` / `.json` | a **usage-first** snapshot: 24 h of the same gateway's real traffic, zero tokens — state, success rate (Wilson), TTFT, freshness, sample size, failure attribution, waste, demand, speed | `modellens/usage-report@1` = `modellens/usage@1` + `modellens/analyze@1` |

Reproduce the usage snapshot from a Magpie `usage.jsonl`:

```bash
modellens analyze <usage.jsonl> --state --json        # modellens/usage@1
modellens analyze <usage.jsonl> --since-hours 24 --json  # modellens/analyze@1
```

`make_api.py` (the site API) ignores files without an audit `summary`, so the usage
report sits here for people and machines without changing the badge/audit API.
