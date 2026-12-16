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
| `probe` | Real requests: latency, success, streaming + TTFT, tool calls (`workers` optional) |
| `ranking` | Quality ranking from recorded history |
| `recommend` | Best model for a profile: `fast` (≥90% success) \| `cheap` (zero-priced if advertised) \| `capable` |
| `report` | The whole picture as markdown |
| `audit` | One endpoint end to end: every advertised model probed, a shareable health report (`passes` for multi-round evidence — see [Audit a gateway](#audit-a-gateway)) |

`ranking` / `recommend` / `report` score from recorded history but also do a
live read-only `GET /models` on each endpoint (no inference, no token cost).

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
