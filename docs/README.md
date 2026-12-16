# ModelLens docs

ModelLens is a **model-level liveness layer for OpenAI-compatible gateways**:
it sends real completions (and reads your gateway's own traffic) to tell you
which models actually answer, why the rest fail, and when that changes.

| Doc | What is in it |
|---|---|
| [quickstart.md](quickstart.md) | install, configure, first audit, first monitor, read the status |
| [monitor.md](monitor.md) | how the long-running monitor decides when to probe and how it stays cheap |
| [scoring.md](scoring.md) | how scores and verdicts are computed, and what they cannot tell you |
| [integrations.md](integrations.md) | Open WebUI, LiteLLM, New API, the JSON API and the badge |
| [../benchmarks/README.md](../benchmarks/README.md) | the reproducible measurements behind the claims in the README |
| [../integrations/newapi/README.md](../integrations/newapi/README.md) | model-level audit and cleanup for New API |

The top-level [README](../README.md) is the entry point; these pages go deeper
than the README needs to.
