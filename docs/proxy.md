# Proxy: route on evidence

`modellens_proxy.py` is an OpenAI-compatible `/v1/chat/completions` proxy that
picks the model from what ModelLens measured, then fails over when upstream
misbehaves. Point your client at it and send `model: "auto"`:

```bash
python3 modellens.py --once probe --limit 20 --check-tools   # seed the evidence
python3 modellens_proxy.py --config config.json --data history.json
# → modellens-proxy on http://127.0.0.1:8766

curl -s localhost:8766/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto:fast","messages":[{"role":"user","content":"hi"}]}'
```

A **real model id passes through untouched**, so the proxy is drop-in: existing
clients keep working, and only `auto*` requests are routed.

| alias | picks |
|---|---|
| `auto` | the configured default profile |
| `auto:fast` | lowest median latency among models ≥90% success |
| `auto:capable` | highest quality score |
| `auto:cheap` | zero-priced models when the endpoint advertises pricing |
| `auto:balanced` | score per second of latency; with ≥20 samples the p95 tail counts too (median + 0.5 × (p95 − median)), so a steady model beats a spiky one |

Every response says what happened, so a routing decision is never a mystery:

```
X-Modellens-Model: gpt-4o          X-Modellens-Reason: best|sticky|explore
X-Modellens-Endpoint: a            X-Modellens-Attempts: 1
X-Modellens-Profile: fast          X-Modellens-Evidence: probe n=12, age=0.1h
X-Modellens-Fallback-From: a/mini  (only when a retry happened)
X-Modellens-Tokens: 1000+500       (non-stream only, from the upstream usage block)
X-Modellens-Cost-USD: 0.00125      (only when the endpoint advertises pricing)
```

`config.json` gains an optional `proxy` section:

```json
{
  "endpoints": [
    {"name": "a", "base_url": "http://127.0.0.1:3425/v1", "api_key": "sk-...",
     "capabilities": {"gpt-4o": {"tools": true, "json": true, "vision": true,
                                 "ctx": 128000}}}
  ],
  "proxy": {
    "listen": "127.0.0.1:8766",
    "profile": "capable",
    "strict_evidence": false,
    "allow_stale_fallback": false,
    "permissive_caps": false,
    "table_ttl_s": 30,
    "max_attempts": 3,
    "explore_ratio": 0.05,
    "sticky_ttl_s": 1800,
    "probe": {"enabled": true, "interval_s": 900, "limit": 3, "check_tools": true},
    "pool": {"max_idle": 8, "idle_s": 60},
    "deny": ["*-preview"]
  }
}
```

Operational endpoints: `GET /modellens/table` (every candidate plus why it was
blocked), `GET /modellens/explain` (dry-run a decision), `GET /modellens/health`
(spend, breakers, pool), `GET /modellens/metrics` (Prometheus: requests,
failovers, tokens, cost per model, pool hits). `X-Modellens-Dry-Run: 1` returns
the decision without calling any upstream — the safe way to try it in production.

Behaviour worth knowing:

- **Client credentials are not forwarded by default.** The proxy always
  sends the endpoint's own `api_key` upstream, never the client's
  `Authorization` header, so a key for one provider cannot leak to
  another when a request is routed or failed over. Set
  `"forward_client_auth": true` in the `proxy` section only if your
  upstream expects the client's own credential (compatibility mode) —
  understand that the client's key will then be sent to whichever
  endpoint serves the request.
- **The caller's `User-Agent` is forwarded.** Magpie fills its usage log's
  `agent` field from that header, so a request routed through the proxy is
  still recorded as the real client and can count as passive evidence for the
  monitor. Substituting ModelLens's own UA would have relabelled callers as
  synthetic probe traffic — the monitor would then discard exactly the traffic
  the proxy exists to carry. When the caller sends no UA, the proxy invents
  none.
- **Failover only before the first byte.** After bytes reach the client a retry
  would duplicate output and the token bill, so the error is surfaced instead.
- **A 4xx is never retried** and never recorded as a model failure: it is the
  request's or the key's fault, and recording it would poison the score.
- **Capabilities are three-state.** `stream`/`tools`/`json` come from probe
  rows (`json` only when `--check-json`/`check_json` was enabled; values are
  read from the newest measured row). The proxy's own background prober can
  enable `probe.check_tools`; refresh `json_ok` with an audit/probe using
  `--check-json` or supply an explicit override. `vision` and the context window
  cannot be measured, so declare them under `capabilities` (or set
  `permissive_caps: true` to route anyway). Requests that need a tool call skip
  models whose `tools` was never verified — enable `probe.check_tools` and the
  prober turns that "unknown" into a real answer.
- **Strict evidence is opt-in.** `"strict_evidence": true` requires non-low
  evidence, a fresh chat success (`last` true, timestamp within 6h and not in
  the future), and for each requested capability among `stream`/`tools`/`json`
  a fresh measured value unless an explicit per-model capability override
  supplies it. An unverified capability is gated with `stream_unverified`,
  `tools_unverified` or `json_unverified`. Strict mode supersedes both
  `allow_stale_fallback` and `permissive_caps`: stale candidates are never
  routed, even when the fallback is enabled, and unverified capabilities are not
  let through. Client-blocked and non-chat rows do not count as capability
  measurements.
- **Stale fallback is explicit and off by default.** Normal candidates must
  have fresh evidence (success within 6h). With `"allow_stale_fallback": true`,
  when no fresh candidate is eligible, the proxy may use a stale candidate with
  a positive score and reports `reason: "stale_fallback"` in the decision
  headers/explain rather than pretending it is fresh. Strict mode forbids it.
- **Spend is accounted, not guessed.** Token counts come from the upstream
  `usage` block (including the final SSE chunk when the gateway sends one) and
  cost from the endpoint's advertised per-million pricing. Missing either yields
  no number rather than an invented one; totals land in `/modellens/metrics` and
  in each history row (`prompt_tokens`, `completion_tokens`, `cost_usd`).
- **Connections are pooled.** Chat requests reuse a keep-alive connection per
  endpoint (`pool.max_idle`, `pool.idle_s`), so the proxy does not pay a TCP/TLS
  handshake per call; a connection the peer closed while idle is retried once on
  a fresh socket instead of surfacing as an upstream failure.
- **Sessions stick.** A conversation stays on one model (`X-Modellens-Session`
  or a hash of the system prompt) so multi-turn quality does not flap.
- **Exploration is deliberate and bounded** (top-K, above the success bar), and
  the background prober re-measures the stalest models — without that the
  runner-up starves, goes stale and is gone exactly when it is needed. Its
  probing is bounded by `probe.enabled`, `probe.limit` and `probe.interval_s`,
  not by the CLI/MCP `--max-requests` budget.
- **Proxy traffic is recorded** with `source: "proxy"`, so routing decisions
  improve from real traffic while probe evidence stays the honest baseline.

---

### Per-request cost ceiling

```json
"proxy": { "budget": { "max_cost_usd": 0.05, "default_max_tokens": 1024, "allow_unpriced": false } }
```

Before forwarding, each candidate's worst-case cost is estimated as
`ctx_estimate x input_price + max_tokens x output_price` (per-million pricing; `default_max_tokens`
when the client sent no `max_tokens`). Candidates above the ceiling are skipped with `over_budget`;
candidates without both prices are skipped with `unpriced` unless `allow_unpriced` is set.
Clients can tighten (never loosen) the ceiling per request with `X-Modellens-Max-Cost: 0.002`;
`/modellens/explain?max_cost=...` shows the effect without calling upstream. No ceiling configured
and no header = no budget gate.

### Deploy it

- **Docker**: `docker compose -f deploy/docker-compose.yml up -d --build` — non-root
  image, read-only root, `/data` volume for history, healthcheck on
  `/modellens/health`. CI builds and runs the image on every push, so the
  Dockerfile cannot rot silently.
- **systemd**: `deploy/modellens-proxy.service` — hardened unit (`ProtectSystem=strict`,
  `StateDirectory=modellens`, `NoNewPrivileges`), listening on `127.0.0.1:8766`.
- **Seed first**: a fresh proxy has no history and answers `503 no_candidate`
  until something is probed — run `--once probe --limit 20 --check-tools` once.

Full steps, including the cron line that keeps evidence fresh: [`deploy/README.md`](../deploy/README.md).
