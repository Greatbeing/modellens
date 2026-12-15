# Ecosystem integration strategy: Open WebUI + Ollama

## Recommendation

Start with a documented, tested **Open WebUI → ModelLens Proxy → Ollama/provider** path. Do not begin with a bespoke plugin. ModelLens already exposes an OpenAI-compatible proxy and `/v1/models`; validate the standard connection first. Open WebUI supplies the user-facing workflow, Ollama is a compelling local upstream, and ModelLens adds evidence-based model selection across configured endpoints.

GitHub star counts checked 2026-12-15 are only a popularity proxy, not user counts or active usage: Ollama ~190k, Dify ~163k, Open WebUI ~161k, LangChain ~151k, LiteLLM ~65k. Counts change. This shortlist does not prove which project has the most users. Open WebUI is the best first integration surface because it is a direct user-facing entry point and the protocol boundary is already supported. Dify is a reasonable next experiment for workflow builders; LiteLLM is adjacent but overlaps more directly with routing and gateway functions.

## MVP experience

```text
Open WebUI → http://modellens:8766/v1 → Ollama and/or other gateways
```

1. Add a reproducible Compose example with Open WebUI, ModelLens and optionally Ollama on one private Docker network.
2. Configure ModelLens upstream URLs with network-reachable service DNS names (for example, `ollama`, not container-local `127.0.0.1`).
3. Pull/prepare at least one Ollama model before ModelLens probes it; no discovered/probed candidate means `auto` has nothing to select.
4. Configure Open WebUI's OpenAI-compatible connection to ModelLens at `http://modellens:8766/v1` and verify `/v1/models` lists the aliases.
5. Test actual chat, streaming, tool-capability gating where relevant, error handling and failover through the UI.
6. Bind host-published ports to loopback for the local quickstart. Do not expose the chat endpoint publicly without an authenticating front proxy; `admin_token` protects `/modellens/*`, not `/v1/chat/completions`.

## Distribution sequence

- **First:** own README Quickstart and Compose guide; a user must get a working end-to-end path before promotion.
- **Then:** open a focused issue/discussion or documentation PR upstream, asking for the right integration location. Lead with a reproducible setup, not a promotional claim.
- **Later:** consider a dedicated extension only if users demonstrate recurring UI friction that standard OpenAI-compatible configuration cannot solve.
- **Next ecosystem test:** Dify if workflow teams request it. Treat LiteLLM as an interoperability target or upstream endpoint first; build deeper integration only when there is a clear non-overlapping user outcome.

## Validation

Measure:
- time from starting the stack to first successful response;
- whether Open WebUI discovers aliases and `auto` routes correctly;
- end-to-end success and understandable failure/fallback messages;
- setup completion and common failure points from opt-in pilot feedback;
- repeat use after one week and use of more than one upstream.

Do not infer adoption from stars, clones, or documentation page views alone. Avoid hidden telemetry; use explicit opt-in feedback or user-reported pilot outcomes. If users connect once but do not return, improve recurring value (freshness, failure alerts, workload evidence) before adding more integrations.
