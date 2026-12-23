# Run as an MCP server

Point any MCP client at it:

```json
{
  "mcpServers": {
    "modellens": {
      "command": "python3",
      "args": ["/path/to/modellens.py",
               "--config", "/path/to/config.json",
               "--data",   "/path/to/history.json"]
    }
  }
}
```

Works with Claude Desktop, Cursor, Windsurf, VS Code, and any other MCP client.

### DeepSeek Harness

Register it in the profile's `cordis.patch.yml` (note: a new entry needs
`- insert:`, not a bare `- id:` — a bare one means "modify an existing entry"):

```yaml
- insert:
    - id: modellens
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: "modellens"
        transport: "stdio"
        command: "python3"
        args:
          - "/data/workspace/modellens/modellens.py"
          - "--config"
          - "/data/workspace/modellens/config.json"
          - "--data"
          - "/data/workspace/modellens/history.json"
```

Then restart `dsh web`. Verified: the server runs as a child process of
`dsh-web` (`pgrep -P $(systemctl --user show dsh-web -p MainPID)`).

### Tools

| Tool | What it does |
|---|---|
| `list_models` | What each endpoint advertises (optional substring filter) |
| `probe` | Real requests: latency, success, streaming + TTFT, tool calls (`workers` optional); supports `check_json`, `plan`, `max_requests`, `max_output_tokens` |
| `ranking` | Quality ranking from recorded history |
| `recommend` | Best model for a profile: `fast` (≥90% success) \| `cheap` (zero-priced if advertised) \| `capable`. Optional `require` (check names) and `min_samples` enforce fresh measured checks; invalid input returns an MCP error |
| `report` | The whole picture as markdown |
| `audit` | One endpoint end to end: every advertised model probed, a shareable health report (`passes` for multi-round evidence; `plan`, `max_requests`, `max_output_tokens`, `check_json` — see [Audit a gateway](audit.md)) |

The ranking/recommend tools and reports score from recorded history, and also do
a live read-only `GET /models` on each endpoint.
`audit` and `report` accept `format: "json"`. `audit` rows include
`checks.<name>` (`tested`, `passed`, `last`, `at`) and `report` JSON carries the
ranking rows.
`recommend --require` accepts `chat`, `visible`, `exact`, `stream`, `complete`,
`tools`, `json` (comma text or list). Required checks must have at least
`min_samples` observations, a latest result of `true`, and a timestamp no older
than 6 hours and not in the future. Legacy rows expose only "at least one pass
observed" booleans, which are not a substitute for a latest-result check; an
unmeasured capability or non-chat/client-blocked rows never satisfy it, so the
tool can answer "No verified candidate".

Budget preview (`plan: true`) returns `modellens/plan@1` without completions;
exceeding `max_requests` or `max_output_tokens` raises `BudgetError` / MCP
`isError: true` before any worker starts. Discovery still calls `/models`.
Output-token totals are worst-case caps, not dollar estimates. These budgets
cover one `probe`/`audit` call; they do not bound the long-running monitor or
the proxy's background prober.

Non-chat model ids (for example embedding or image models) are recorded as
`verdict: "non_chat"` with no completion sent; they are not counted as failed
chat models.

### Example

```
probe(limit=20, check_tools=true, check_stream=true)
ranking(limit=10)
recommend(profile="fast")
```

`probe(workers=4)` runs probes concurrently (faster, but see the honest notes:
concurrency can self-induce 429s). Default is `workers=1` — sequential. `limit`
and `workers` are clamped (1–200, 1–16): `limit=-5` would otherwise slice
backwards and `workers=500` would fork 500 threads.

A probe only counts as success when the response is an actual completion. An
HTTP 200 that carries `{"error": ...}` (gateways wrap upstream failures like
this), `choices: []`, empty content, or a non-JSON body is recorded as a
failure with the reason — a status code alone is not evidence.

`check_stream` (on by default) opens a real `stream: true` request and measures
time-to-first-token (TTFT); `stream_ok` means the SSE stream delivered at least
one real token chunk and contained no error event.

Verdicts: `healthy` (≥95% success, <3 s median) · `mixed` · `unreliable`
(≥30% cancelled) · `quota_blocked` (all 429) · `auth_error` (all 401/403 — a
key/permission problem, not a flaky model) · `dead` (all 404) · `failing` (0%
success from real errors such as 5xx/timeouts) · `stale` (not probed in the
last 6 h — the evidence is too old to route on, so the model is never
recommended) · `untested`.
