# Pain points — evidence first

Rule for this repo: **a pain point only counts if there is an artefact** — a
filed issue, a quoted user, or our own logged data. No artefact, no feature.

Collected 2026-12-24 for ModelLens 0.8.x.

## P1 — "My own health checks cost money"

- LiteLLM #49089: *“Background health checks execute live commercial rendering
  on image_generation models, burning thousands of dollars”*
  <https://github.com/BerriAI/litellm/issues/49089>
- LiteLLM #57377: *“Health check on a Runway video model runs a billed
  generation ($1.40 for happywan_prime)”*
  <https://github.com/BerriAI/litellm/issues/57377>
- LiteLLM #49930: *“Health probes cause context to be evicted”*
  <https://github.com/BerriAI/litellm/issues/49930>
- New API #5420: periodic channel testing “会持续产生额外测试请求和 token 消耗”
  <https://github.com/QuantumNous/new-api/issues/5420>
- **Our own log**, 2026-12-23: 3,389 probes in 10.5 h = **2.58 M tokens** — for
  answers the gateway's own request log already held.
- **Our own log**, 24 h snapshot: 126 failed calls wasted 1,891 s wall time and
  55,603 tokens; 120 calls look like retries within 120 s.

**What ModelLens does about it:** usage-log evidence is the default
(`modellens analyze --state`, zero tokens, local only). A probe is an optional,
budgeted *admission audit* for a model with no traffic — not the source of
truth. Gateways that already do passive health (LiteLLM cooldown, New API
passive_recovery) prove the same direction.

## P2 — "A 429 does not tell me whose fault it is"

- LLM Gateway docs, *Fix the OpenAI 429*: one status code, two fixes —
  `rate_limit_exceeded` (wait and retry) vs `insufficient_quota` (retry will not
  help). <https://docs.llmgateway.io/troubleshooting/openai-429-rate-limit>
- LiteLLM #18003: *“rate-limit errors … are often misleading because they can
  come from concurrency caps rather than token quotas”*
  <https://github.com/BerriAI/litellm/issues/18003>
- New API's auto-disable rule is a keyword list (“Your credit balance is too
  low”, “You exceeded your current quota”, …) — a string-matching proxy for
  attribution.
- **Our own log**, 24 h: one status code is not one cause —
  `upstream_5xx 76, rate_limit 19, quota 12, permission 8, arrearage 2,
  timeout 2, bad_request 3` → layers `upstream 78, provider_quota 31,
  provider_account 10, client 3, unknown 4`. `arrearage` arrives as HTTP 400:
  the model is fine, the provider account is out of money.

**What ModelLens does about it:** `analyze` attributes every failure to the
layer that owns the fix (`provider_account`, `provider_quota`, `model`,
`client`, `upstream`, `user`) instead of equating a status code with a verdict.

## P3 — "A listed model is not a working model; silence is not death"

- Original ModelLens measurement: 359 advertised → 214 answered at least once,
  145 never did.
- **Our own log**, 24 h: 13 of 507 catalogue models had attempts
  (`top5_share 94.7 %`) — most of the list is silence, not evidence.

**What ModelLens does about it:** state is only ever computed from attempts
inside the window; a model with no traffic is `unknown` (or `stale`), never
"healthy". `low_evidence` (n < 5) is a state of its own.

## P4 — "Health-check routing is late, and its latency is not what users feel"

- LiteLLM #50084: health-check routing *“does not exclude a dead deployment
  until the first background health check finishes”*
  <https://github.com/BerriAI/litellm/issues/50084>
- LiteLLM #56212: health check history `response_time_ms` *“is not the probe
  latency”* <https://github.com/BerriAI/litellm/issues/56212>
- LiteLLM #58482: asks for a `/health` that routes *“without generating
  tokens”* <https://github.com/BerriAI/litellm/issues/58482>

**What ModelLens does about it:** state comes from every real request (as fresh
as the latest one), and latency is **TTFT on your payloads** (p50/p95), not a
synthetic "Reply OK" latency. `freshness` (age of newest attempt/success) is a
first-class field, and evidence older than the horizon is `stale`.

## P5 — "Channel tests break on stream-only / multi-key channels"

- New API #3298: 渠道自动测试硬编码为非流式，强制流式的渠道测试失败
  <https://github.com/QuantumNous/new-api/issues/3298>
- New API #7040: 多密钥渠道所有 Key 自动禁用后，定期测试无法恢复渠道
  <https://github.com/QuantumNous/new-api/issues/7040>
- New API #5061: 多 Key 渠道支持单独测试每个 Key
  <https://github.com/QuantumNous/new-api/issues/5061>
- New API #5218: 定期渠道测试失效
  <https://github.com/QuantumNous/new-api/issues/5218>

**What ModelLens does about it:** the real request log records what the client
actually sent (stream vs non-stream, which key/account served it) — evidence
without a synthetic request that can take the wrong shape.

## What the evidence does NOT support (so we do not build it)

- a hosted dashboard / SaaS account — no issue or quote asks for it;
- prompt-level tracing / evals — that is Langfuse/Helicone's job, not this one;
- another gateway / proxy — optional consumer at most;
- "100× probe throughput" as a headline — the evidence above says probes are
  the cost, not the product.

## Priorities that follow

1. zero-token default from the gateway's own log (P1) — done (`analyze --state`);
2. attribution by responsibility layer (P2) — done (`analyze` failure table);
3. state only from attempts, silence = unknown/stale (P3) — done (`--state`);
4. real-traffic freshness and TTFT (P4) — done (`--state` fields);
5. **next, if evidence appears:** a reader for a second log format than Magpie
   (LiteLLM / New API exports), because P1–P5 users mostly run those gateways.
   Do not start it without a real user asking for it.
