# ModelLens docs

ModelLens is a **model-level liveness layer for OpenAI-compatible gateways**:
it sends real completions (and reads your gateway's own traffic) to tell you
which models actually answer, why the rest fail, and when that changes.

Live site with the latest public audit, benchmarks and quickstart:
<https://greatbeing.github.io/modellens/>

| Doc | What is in it |
|---|---|
| [quickstart.md](quickstart.md) | install, configure, first audit, first monitor, read the status |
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
