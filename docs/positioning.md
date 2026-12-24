# Positioning — the usage-first evidence layer for OpenAI-compatible gateways

Status: 2026-12-24 · ModelLens 0.7.0

## One sentence

**ModelLens turns the request log your gateway already writes into evidence:
state, success rate, TTFT, freshness, sample size — zero tokens.**

A probe is an optional, budgeted *admission audit* for a model that has no
traffic yet — not the source of truth.

## The 2026 landscape

"Which model actually answers, and how fast?" is solved in three ways today.
Each leaves the same gap for the operator of a multi-provider gateway.

| Who | How they know | What it stops at |
|---|---|---|
| **In-line gateways** — LiteLLM (~65k★), New API (~54k★), Portkey (~13.6k★), Bifrost (~10.6k★), Helicone (~6.3k★) | Passive health from live requests: cooldown, auto-disable, failover. LiteLLM's default is reactive cooldown; its docs say *"There is no probe request and no early reset on success"*. New API merged a *passive_recovery* channel mode (PR #5592). OpenRouter's uptime is "share of minutes where ≥80% of provider attempts succeeded" from real attempts. | It is bound to that gateway. You cannot compare gateways, audit a third-party gateway, or ask "what does my log say about this model" from outside. |
| **Synthetic uptime monitors** — llm-api-uptime (1★), DysektAI/ai-api-monitor (3★), Better Stack, … | Periodic probe calls. | Every probe is a paid request and a rate-limit risk; it measures a synthetic prompt, not your traffic; no failure attribution. |
| **Observability platforms** — Langfuse, Datadog, Helicone, … | Trace-level storage, dashboards, evals. | Built for prompts/traces, not for deciding which model to route to now; heavy to run; usually SaaS or a stack of dependencies. |

The direction of the industry is clear: **real traffic is the evidence**. What
is missing is the *out-of-band instrument* for it — one that works on top of any
gateway, asks for no probe budget, and puts explicit definitions on the table.

## What ModelLens is

- An **out-of-band evidence engine**: reads a gateway usage log (Magpie
  `usage.jsonl`, OpenAI-style token fields also accepted), locally, zero
  dependencies, no network.
- It **defines five quantities** with explicit rules — attempt, success rate
  (Wilson lower bound), latency (TTFT p50/p95), freshness, sample size — and a
  six-state verdict: `unknown → stale → low_evidence → failing → degraded →
  healthy`. See [analyze.md](analyze.md#usage-first-state--modellens-analyze---state).
- It **attributes failures** to the layer that owns the fix (provider account,
  provider quota, model, client, upstream, user) — `arrearage` arriving as HTTP
  400 is not a dead model.
- It exposes evidence as a **CLI** (`modellens analyze`, `--state`) and as an
  **MCP server** so agents mine the log before spending quota on a probe.
- **Probe / audit remain**, but as an optional, explicitly budgeted admission
  check for models with no traffic (the cold-start gap logs cannot fill).
- Optional extras that share the same evidence model: the routing proxy, the
  monitor, integrations (Magpie, New API, LiteLLM, Open WebUI).

## What ModelLens is not

- **not a gateway / not a proxy you must deploy** — the proxy is an optional
  consumer of the evidence;
- **not a synthetic uptime monitor** — it does not pay for a probe every
  interval by default;
- **not a prompt-level observability / eval platform** — no traces, no answer
  quality claims;
- **not SaaS** — local file in, local report out; aggregates only.

## Who it is for

- operators of an OpenAI-compatible gateway routing across many providers and
  models (LiteLLM, New API, Magpie, a home-grown router) who want to know which
  models are usable now without burning tokens to find out;
- agents that need to choose a model: the MCP server returns state, evidence
  and a reason, with sample size attached;
- people who need to audit a gateway they do not control: the usage log (or a
  budgeted admission probe) is the only way in.

## Proof points (our own data, 2026-12-24)

- A local Magpie gateway: **59k real calls** in the log; zero-token analysis finds
  the failure layers and cost structure without a single probe (see
  [analyze.md](analyze.md)).
- The same log, `--state` (24h window): 14 models with attempts, 1707 attempts;
  e.g. `workbuddy-ai/deepseek-v4.1-flash` — healthy, n=278, 99.3% success,
  Wilson LB 0.97, TTFT p50 3.4 s; `opendesign-go/deepseek-v4.1-flash-1214` —
  degraded, n=1034, 92.5%.
- Probing cost measured before the pivot: 3,389 probes = 2.58 M tokens in 10.5h
  on that gateway — for answers its own log already held. This is why the
  default is zero-token and the probe is an *optional admission audit*.
- The 100× probe-throughput work (concurrency 16, adaptive timeout, journal
  store) is kept for the admission-audit path; it is not the default path.

## The one-line for directories and the GitHub description

> Usage-first evidence layer for OpenAI-compatible gateways: turn your request
> log into per-model state, success rate, TTFT, freshness and sample size —
> zero tokens. Optional budgeted admission probes.

## What we will not build

- no background probing by default;
- no SaaS account / hosted dashboard;
- no second gateway;
- no claim in the README that is not reproducible with
  [benchmarks/reproduce.py](../benchmarks/reproduce.py).
