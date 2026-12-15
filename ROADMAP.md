# ModelLens: strategy and development direction

## Strategic thesis

ModelLens should become the **decision and evidence layer between model gateways and production workloads**. The durable value is not another model directory or a universal leaderboard: it is fewer failed, slow, unsuitable, and unexpectedly expensive model calls—backed by evidence that users can inspect and reproduce.

A useful first-principles model is:

> User value = decision quality × decision coverage × trust

- **Decision quality:** the selected model succeeds for this request, not merely on a generic ping.
- **Coverage:** the system has enough fresh evidence across the user's actual models and workload patterns.
- **Trust:** scores, costs, and fallbacks are explainable, uncertainty is explicit, and measurements are not commercially biased.

If any factor approaches zero, feature count will not rescue the product. Optimize these three factors before expanding into a broad observability platform.

## What the repository already has

The current product has a meaningful foundation: OpenAI-compatible model discovery; active probes; confidence-aware rankings; profile recommendations; a routing proxy with capability gates, failover, circuit breakers, budget limits, metrics, and a local history store. It is dependency-light and its tests use fake gateways rather than real credentials or provider traffic.

The key limitation is that much of the evidence is **generic and sparse**. A short probe can establish reachability and rough latency, but not whether a model is good at coding, extraction, tool use, multilingual work, or the user's own acceptance criteria. Routing on generic scores alone risks false confidence.

## Product principles

1. **Measure the decision, not the catalog.** A listed model is not necessarily usable; a successful ping is not proof of task quality.
2. **Make uncertainty visible.** Keep sample count, recency, workload match, and confidence next to every recommendation. Never disguise missing evidence as a score.
3. **Fail safely and explainably.** A fallback must preserve request semantics and capability requirements; responses must explain the selected model and retry history.
4. **Separate observed from estimated.** Usage-reported token counts and provider pricing are observations; tokenizer estimates and unreported prices are estimates or unknowns.
5. **Earn trust as a product feature.** Keep measurement independent of affiliate revenue; avoid silent vendor-specific behavior; make data retention and outbound requests clear.
6. **Earn complexity.** Keep the zero-dependency path until a specific user outcome justifies adding dependencies or hosted infrastructure.

## Development sequence

### P0 — Correctness and safety of current routing

- Keep context-window estimates conservative and separate from cost estimates; do not charge output reservations as input tokens.
- Label heuristics as estimates, and expose why a candidate was rejected.
- Test malformed inputs, large tool schemas, non-ASCII content, absent pricing, max-token fields, and failure/failover paths.
- Add a testable invariant: a budget gate must never admit a request whose conservative estimated cost exceeds its configured ceiling; unknown prices must follow explicit policy.

**Exit condition:** full offline test suite passes; estimate-vs-observed distinctions are explicit in API/report output; no regression makes a heuristic look like provider-reported truth.

### P1 — Workload-aware evidence (highest product leverage)

- Define opt-in workload profiles (for example: coding, structured extraction, tool use, multilingual) with small, versioned, reproducible test sets.
- Record profile/version with each result; do not pool unlike tasks into one universal score.
- Support user-defined assertions or evaluators and store only the minimum needed evidence. Make prompt/data handling explicit; never send user production content to probes by default.
- Compare candidates with paired tests under equivalent conditions; report uncertainty and failures, not just a rank.

**Success measures:** fraction of recommendations backed by fresh, matching-profile evidence; paired win rate with confidence interval; production failure/latency/cost change versus the user's baseline.

### P2 — Close the recommendation feedback loop

- Offer shadow/dry-run routing first, then opt-in bounded traffic experiments with rollback.
- Separate probe traffic from real workload outcomes and stratify user outcomes by task/profile; avoid letting volume alone make a model appear universally good.
- Add safety constraints: allow/deny lists, max spend, freshness limits, pinned-model behavior, and clear fallback policy.
- Measure regret: how often the recommended choice was worse than an available alternative on the user's chosen objective.

**Success measures:** lower failure rate and p95 latency at equal or lower spend, measured against an explicit baseline; low and bounded experiment regret.

### P3 — Distribution and ecosystem

- Improve first-run experience: validate config, explain failed discovery, give users a safe dry run, and surface a single actionable next step.
- Add provider compatibility fixtures from sanitized protocol examples; preserve a provider-neutral core.
- Publish reproducible benchmark methodology and artifacts, including sample size, timestamp, region, and workload definition. Treat public leaderboards as a later consequence of comparable evidence, not the initial product.
- Consider hosted coordination only if users demonstrate a need for shared fleet-wide evidence; local-first remains the default.

**Success measures:** time to first useful recommendation; successful setup rate; recurring use; external contributors and independent reproduction.

## Immediate implementation focus

Prioritize the **trustworthy request-to-model decision loop**:

1. Keep protocol and cost accounting correct under diverse request shapes.
2. Make routing explanations identify evidence age, sample size, workload mismatch, capability uncertainty, and budget assumptions.
3. Add opt-in, versioned task evaluations that produce comparable evidence without transmitting private production prompts by default.
4. Introduce controlled shadow evaluation before automatic traffic shifting.

Do not prioritize a hosted dashboard, broad provider-specific integrations, or a global “best model” ranking until these steps prove measurable improvement for real workloads.

## Risks and falsifiable assumptions

- **Assumption:** users value fewer bad calls more than a larger catalog. Test by tracking repeat use and outcome improvements, not stars or raw model counts.
- **Assumption:** workload-specific evidence beats generic probe scores. Test with paired evaluations and out-of-sample production outcomes.
- **Risk:** benchmark leakage or prompt overfitting. Version test sets, rotate held-out cases, and distinguish public from private evaluations.
- **Risk:** spending or privacy surprises from active probing. Keep probes bounded, disclose outbound requests, and require explicit opt-in for non-synthetic workload data.
- **Risk:** false precision from heuristic token estimates and provider price metadata. Preserve `unknown`, state assumptions, and compare estimates to reported usage where available.
- **Risk:** routing changes can increase cost or regress quality. Start in dry-run/shadow mode, cap exposure, and support immediate rollback.

## Decision rule for future features

A proposed feature should answer all three questions before implementation:

1. Which user decision or outcome improves?
2. What evidence will show that it improved rather than merely adding activity?
3. What failure mode, privacy cost, maintenance burden, or trust risk does it introduce?

If those answers are unclear, improve measurement or user discovery first rather than adding another feature surface.
