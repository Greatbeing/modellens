# ModelLens docs

ModelLens is the **usage-first evidence layer for OpenAI-compatible gateways**:
it turns the gateway's own request log into per-model state, success rate,
TTFT, freshness and sample size — zero tokens, no probe. Probing is an
optional, budgeted admission audit for models with no traffic.

Start with [positioning.md](positioning.md) for why this exists and what it
is (and is not); then [quickstart.md](quickstart.md).

Live site with the latest public audit, benchmarks and quickstart:
<https://greatbeing.github.io/modellens/>

| Doc | What is in it |
|---|---|
| [pain-points.md](pain-points.md) | real complaints (GitHub issues, our log) and what we do about each; what the evidence does not support |
| [positioning.md](positioning.md) | the niche, the 2026 landscape, what ModelLens is and is not |
| [doctor.md](doctor.md) | the plain-language Gateway Health Report from an audit snapshot (advertised / responded / streaming / never answered → attention → recommendations) |
| [checkup.md](checkup.md) | the usage-first pipeline: log -> state -> attribution -> picks -> compare; New API/one-api/LiteLLM log adapters |
| [quickstart.md](quickstart.md) | install → zero-token checkup → doctor → budgeted audit when there is no log → monitor → MCP |
| [configuration.md](configuration.md) | config.json options and endpoint presets |
| [audit.md](audit.md) | one-shot audit: passes, report, JSON schema |
| [monitor.md](monitor.md) | how the long-running monitor decides when to probe and how it stays cheap |
| [scoring.md](scoring.md) | how scores and verdicts are computed, and what they cannot tell you |
| [proxy.md](proxy.md) | the OpenAI-compatible routing proxy: `auto`, failover, circuit breaker, cost ceiling |
| [mcp-server.md](mcp-server.md) | MCP client setup, tools and parameters |
| [cli.md](cli.md) | the `--once` command surface |
| [integrations.md](integrations.md) | Magpie, Open WebUI, LiteLLM, New API, the JSON API and the badge |
| [../benchmarks/README.md](../benchmarks/README.md) | the reproducible measurements behind the claims in the README |
| [../integrations/magpie/README.md](../integrations/magpie/README.md) | Magpie usage-log evidence, the monitor setup and the community tools plugin |
| [../integrations/newapi/README.md](../integrations/newapi/README.md) | model-level audit and cleanup for New API |

The top-level [README](../README.md) is the entry point; these pages go deeper
than the README needs to.
