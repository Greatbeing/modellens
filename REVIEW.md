# Repository review — 2026-12-15

## Executive assessment

ModelLens has an unusually coherent core for a small project: measure gateways, preserve evidence, rank conservatively, and route with explicit failover. The strongest assets are the provider-neutral design, standard-library implementation, auditable probe history, honest low-evidence/stale states, and broad offline tests.

The central strategic constraint is **validity of evidence**. Reachability and latency probes are useful infrastructure signals, but they do not establish task quality. A global score can only answer a narrow question unless evidence is conditioned on workload, request shape, region, and time. The next large value step is therefore not adding more score dimensions; it is making recommendations predict outcomes for a user's actual workload and showing the uncertainty.

This is a source-and-test review, not a formal penetration test or a live-provider benchmark. No credentials or real gateway traffic were used.

## Findings and actions

### High — cross-provider caller credential forwarding was enabled by default

`open_upstream()` uses the incoming `Authorization` header in preference to the configured endpoint key when `forward_client_auth` is true. In a multi-endpoint routing deployment, the same caller bearer credential could consequently be sent to a provider other than the one for which it was intended. This is especially risky when the proxy is exposed beyond a single trusted local client.

**Action taken:** made forwarding opt-in (`forward_client_auth: true`) and documented the compatibility option. Added tests for default-off behavior and the explicit opt-in setting, plus an end-to-end assertion that the caller token is not forwarded by default. Endpoint credentials now remain the routing authority unless an operator deliberately opts in.

**Operational note:** this is a safer default but changes behavior for clients that intentionally relied on the proxy forwarding their bearer token. Those deployments should set the option explicitly after confirming all configured endpoints are trusted to receive it.

### Medium — generic probes do not prove task fitness

A short completion can indicate that a model responds, but says little about correctness on code, extraction, tool use, or domain-specific tasks. Ranking such evidence as universal capability risks false confidence.

**Direction:** versioned, user-opt-in task profiles and paired evaluations; keep task-specific scores separate from generic availability/latency signals. Do not send production prompts to evaluation providers by default.

### Medium — heuristic context estimates are not token counts

Context estimation is approximate; provider tokenizers vary, images may consume substantial context beyond their URL/metadata, and model-specific framing is not visible. Advertised pricing may also be absent or stale.

**Action already in this branch:** include serialized request structures and non-ASCII bytes in a conservative input estimate; reserve requested completion tokens for context gating; separate input estimate from completion reservation in budget math to prevent double charging output as input.

**Remaining action:** surface the estimate's status and assumptions in explain/table output, validate token usage against provider-reported usage where available, and never represent unknown as zero.

### Medium — operational exposure depends on deployment configuration

The proxy defaults to loopback, but an operator can bind it to a public interface. Administrative endpoints are unauthenticated when no admin token is configured. Public binding without an admin token can expose operational data and allow probe-triggering endpoints to be called. CORS is permissive; it is not an authentication boundary.

**Direction:** retain loopback as default; make deployment guidance prominently require an admin token and network/TLS protection for non-loopback listeners. Consider startup warnings or refusal for an exposed listener without an admin token in a future compatibility-reviewed change.

### Medium — one scalar objective cannot represent every user's trade-off

`fast`, `cheap`, `capable`, and `balanced` are useful defaults, but can hide the user's actual objective, such as quality subject to a hard cost ceiling or latency subject to a reliability floor. More dimensions do not automatically improve a recommendation if the objective is ambiguous.

**Direction:** expose explicit constraints and a small set of interpretable objectives; keep the decision explanation and all hard gates visible. Treat missing prices or capabilities as unknown, not favorable.

### Low — broad provider compatibility creates an ongoing maintenance surface

OpenAI-compatible APIs differ in streaming completion behavior, tool-call formats, pricing metadata, and error bodies. Real-provider tests are expensive and may be nondeterministic, while fake fixtures cannot capture every divergence.

**Direction:** maintain sanitized compatibility fixtures for observed wire variations; add optional manual smoke tests outside default CI; never require real API secrets in the standard test suite.

## First-principles product model

A model-selection system creates value only when it improves a user decision and the improvement survives real use. A compact model is:

**Value = outcome improvement × coverage × trust**

- Outcome improvement: fewer failures, lower tail latency, or lower spend at an acceptable quality level.
- Coverage: fresh, representative evidence for the models, requests, and operational conditions the user actually has.
- Trust: transparent evidence, uncertainty, privacy boundaries, and vendor-neutral measurement.

The current product is strongest at operational coverage and trust; workload outcome improvement is the largest opportunity.

## Recommended sequence

1. **Protect correctness and secrets.** Keep estimates distinguishable from observations, hard limits conservative, and cross-provider credential propagation opt-in. Regression-test every routing/cost change.
2. **Make the decision legible.** Explanations should include evidence count/age, workload match, capability certainty, budget assumptions, and exclusion reasons.
3. **Add workload-specific evidence.** Build versioned, opt-in evaluation profiles with held-out cases and paired comparisons. Preserve generic health as a separate signal.
4. **Prove value in shadow mode.** Compare the current choice with alternatives without changing production routing; then allow bounded experiments, explicit rollback, and spend caps.
5. **Scale distribution only after validation.** Improve setup and compatibility fixtures first. Consider hosted coordination or public leaderboards only when evidence comparability and user demand justify the trust and operational costs.

## Success measures

Prefer outcomes over activity metrics:

- recommendation coverage backed by fresh and workload-matched evidence;
- paired task success difference with uncertainty reported;
- failure rate and p95 latency versus a user-declared baseline;
- spend per accepted result (not merely cost per call);
- setup-to-first-useful-recommendation time and repeat use;
- rate of estimate-vs-reported-usage divergence;
- bounded experiment regret and rollback time.

## Validation performed

- Offline unit and integration tests use fake endpoints and no real credentials.
- Full test suite after the credential-forwarding change: 197 tests passed.
- Remaining scope: no live-provider behavior was measured, and this document does not claim a complete adversarial security audit.
