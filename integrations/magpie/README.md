# ModelLens for Magpie

[Magpie](https://github.com/yetone/magpie) is the local gateway ModelLens was
measured on (359 advertised models on one install). If you run Magpie, you get
more from ModelLens than the generic `/v1/models` flow: **Magpie's own request
log is already a free liveness probe**, and its community plugin store gives
your agents an on-demand probe plus a zero-token status lookup.

## 0. Simplified adapter — `modellens magpie`

Magpie users get a zero-config entry. It reads Magpie's own
`~/.config/magpie/usage.jsonl` (or `$MAGPIE_USAGE_LOG`), sends nothing, needs no
config file and no endpoint: it prints the usage-first state — six states,
success rate with its Wilson lower bound, TTFT, freshness, sample size, picks.

```bash
modellens magpie                 # 24h state from Magpie's usage.jsonl, zero tokens
modellens magpie --full          # + failure attribution / waste / demand (same as checkup)
modellens magpie --save before.json
modellens magpie --compare before.json
modellens magpie --json
```

This is the Magpie-shaped subset of the full toolkit: Magpie already routes,
enforces quotas and fails over; what it lacks is this evidence layer.

## 1. Continuous monitoring — `modellens-monitor`

Point ModelLens at Magpie's local OpenAI-compatible endpoint and give it
Magpie's usage log:

```bash
pip install modellens-mcp
mkdir -p ~/.config/magpie/modellens

cat > ~/.config/magpie/modellens/config.json <<'EOF'
{"endpoints": [{"name": "magpie", "base_url": "http://127.0.0.1:3425/v1"}]}
EOF

modellens-monitor \
  --config ~/.config/magpie/modellens/config.json \
  --data ~/.config/magpie/modellens/history.json \
  --status ~/.config/magpie/modellens/status.json \
  --usage-log ~/.config/magpie/usage.jsonl \
  --alive-interval 14400 --no-stream
```

What is Magpie-specific here:

- **`--usage-log ~/.config/magpie/usage.jsonl`** — a request from a **real
  client** (with `req`, `status`, `ms`, `ttft_ms`, `err_type`, `agent`) is
  evidence. A model that answered real traffic is proven alive without an
  extra completion; a failure records why. Rows produced by probes are skipped
  (`agent: Python-urllib` is ModelLens's own probe; `agent: magpie` /
  `source: probe` is Magpie's test), otherwise a probe would certify itself as
  real traffic. Real traffic can be sparse: on one 359-model catalogue, after
  excluding synthetic rows, only **5 models (1.4%) had real client traffic in
  24 hours** — probes remain the main evidence. (An earlier 72.4% figure
  counted our own probe rows and is withdrawn.) Clients cancelling a request
  are ignored, and upstream `Arrearage` (arriving as HTTP 400) is classified
  as a payment problem, not a model that rejects chat.
- **`--alive-interval 14400 --no-stream`** — the shipped Magpie cadence: alive
  models every four hours, one request per probe, structural failures only once
  a day. On two live Magpie hosts adaptive intervals + structural backoff +
  this cadence took traffic from about 12,000 requests/day to ~1,600/day
  before any passive evidence; real client traffic can lower that further
  depending on how many models your users actually call.
- The monitor also re-reads `/v1/models` every `--discover-interval` (600 s) and
  records new/removed models under `catalog.changes`.

Full options and the cost model: [docs/monitor.md](../../docs/monitor.md).
Prefer systemd? [`deploy/modellens-monitor.service`](../../deploy/modellens-monitor.service).

## 2. Agent tools — the Magpie community plugin

Magpie connects agents to MCP tools. The community-maintained package
**[`@magpie-community/tools-modellens`](https://github.com/magpie-community/plugins/tree/main/packages/modellens)**
exposes:

```bash
magpie plugin add @magpie-community/tools-modellens
magpie plugin options modellens '{"allow_probing": true, "status_file": "~/.config/magpie/modellens/status.json"}'
magpie plugin    # lists modellens_probe and modellens_status
```

- **`modellens_status`** (merged in
  [magpie-community/plugins#2635](https://github.com/magpie-community/plugins/pull/2635))
  reads the `status.json` the monitor above writes — no network, no tokens,
  works while `allow_probing` is off. It returns the gateway summary and named
  models' state, failure class, evidence source (`probe` or `usage`), latency
  and freshness (`age_s`). The path is a user-set plugin option, never an agent
  argument.
- **`modellens_probe`** checks up to five named models on request through
  Magpie's own gateway: one real completion each, serially, opt-in
  (`allow_probing: true`), classified `healthy` / `dead` / `quota_blocked` /
  `auth` / `error` with latency. It is the right tool when the cached status is
  not enough and a fresh answer is needed.

Both tools are built for Magpie's plugin host: the gateway address and key come
from the host-injected `MAGPIE_ADDR` / `MAGPIE_KEY`; the probe accepts no
destination or credential arguments. The package README has the full contract:
[Magpie plugin README](https://github.com/magpie-community/plugins/blob/main/packages/modellens/README.md).

> Both tools are merged in the community repo (PR #2574, #2635, 2026-12-16);
> the package is `@magpie-community/tools-modellens` 0.2.0.

## 3. Direct ModelLens MCP server (optional)

The full ModelLens MCP server exposes seven tools (`list_models`, `probe`,
`ranking`, `recommend`, `report`, `analyze`, `audit`) over stdio; register it as an MCP
server in Magpie or any MCP client with `modellens --config ... --data ...`.
The community `tools-modellens` package is the lightweight Magpie-native option;
the full server is the right one for audits and rankings:
[docs/mcp-server.md](../../docs/mcp-server.md).

## Why Magpie plus ModelLens fits

Magpie pools the plans you pay for behind one gateway and already handles a
delisted model inside a routing group. ModelLens adds the model-level evidence
layer around it:

| question | answered by |
|---|---|
| which listed models actually answer right now? | one-shot audit or `modellens_probe` |
| which are dead, rate-limited, unauthorised or refuse chat? | failure classes in `audit` / `status.json` |
| what changed since yesterday? | `modellens-monitor`: transitions + `catalog.changes` |
| which models are alive without spending tokens? | Magpie `usage.jsonl` read by `modellens-monitor` |
| which model should this request use? | `recommend` or the routing proxy |

Measured on two live Magpie hosts (2026-12-16): **270 and 278 advertised models,
about 45% answering**, with 188 and 201 models whose state was proven by real
Magpie traffic at zero token cost. The numbers and methodology are reproducible:
[benchmarks/README.md](../../benchmarks/README.md).
