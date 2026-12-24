#!/usr/bin/env python3
"""ModelLens analyze — mine evidence from calls you already paid for.

Active probes buy certainty with new tokens. A gateway usage log (Magpie's
``usage.jsonl``) is evidence whose cost is already sunk: every real request,
success or failure, left a structured record. This module reads that log and
answers the questions a probe cannot:

  1. Failure attribution — whose fault is it? Model gone, provider account in
     arrears, quota exhausted, client sent a bad request, user cancelled.
     Fixing the wrong layer wastes more than the failure did.
  2. Reliability under real load — success rate (Wilson lower bound),
     latency/TTFT distribution per model and provider, from real payloads,
     not from a "Reply with exactly: OK" probe.
  3. Routing regret — the log records both what the client asked for
     (``req``, often a routing group) and what actually served it
     (``provider``/``model``), so the router itself can be audited.
  4. Demand map — which models real traffic actually uses, and how
     concentrated that demand is. Catalog entries with no demand should not
     consume probe or monitor budget.
  5. Waste bill — failed calls burned tokens and wall-clock time. Quantified
     per provider/model, this is the language of pruning and negotiation.
  6. Forecast signals — rising 429 share (quota exhaustion), latency creep
     (degradation), recent failure bursts. Demote before users hit the wall.

Zero tokens, zero dependencies, local only: raw records never leave the
machine; the report contains aggregates only.

Honest limits, stated in every report: logs have selection bias (models
never routed to have no data — silence is not death; that gap is what a
low-frequency audit probe is for), confounding (hard tasks routed to strong
models fail more; rankings are stratified by agent where possible), and
liveness is not quality (success/latency/cancellation are measured, answer
quality is not).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from collections import Counter, defaultdict
from statistics import median

SCHEMA = "modellens/analyze@1"

# Failure classes and the layer that owns the fix. Attribution is the point:
# "arrearage" reported as HTTP 400 looks like a client bug but is a provider
# billing problem; treating it as a dead model prunes a healthy catalogue.
STATE_SCHEMA = "modellens/usage@1"

WINDOW_HOURS = 24.0      # observation window for rate / latency / sample size
FRESH_HOURS = 24.0       # newest attempt older than this -> stale
MIN_EVIDENCE = 5         # attempts needed before a model can be judged
HEALTHY_RATE = 0.95
DEGRADED_RATE = 0.50

FAILURE_LAYERS = {
    "arrearage": "provider_account",      # provider account out of money
    "auth": "provider_account",           # bad/expired provider credential
    "permission": "provider_account",
    "quota": "provider_quota",            # free pool exhausted / rate limited
    "rate_limit": "provider_quota",
    "model_gone": "model",                # 404/410: listed but not served
    "bad_request": "client",              # malformed request from the caller
    "non_chat": "client",                 # chat call to embedding/TTS model
    "overloaded": "upstream",             # 503/529 capacity
    "upstream_5xx": "upstream",
    "timeout": "upstream",
    "cancelled": "user",
    "unknown": "unknown",
}

CLIENT_CLASSES = frozenset(c for c, layer in FAILURE_LAYERS.items() if layer == "client")
NON_ATTEMPT_CLASSES = CLIENT_CLASSES | {"cancelled"}

LAYER_ACTIONS = {
    "provider_account": "fix the provider account (top up / rotate credential); do not prune models for this",
    "provider_quota": "quota is the binding constraint: shift traffic, wait for reset, or buy capacity; probing more only burns what is left",
    "model": "listed but not served: prune from the catalogue or demand the provider fix the listing",
    "client": "the caller is sending bad requests: fix the client, the models are innocent",
    "upstream": "upstream capacity/instability: failover and backoff, re-check after the burst",
    "user": "users cancelling: usually latency or quality disappointment, read it as a demand signal",
    "unknown": "unclassified failures: inspect raw error text before acting",
}

_ERR_TYPE_CLASS = {
    "arrearage": "arrearage",
    "insufficient_quota": "quota",
    "rate_limit_error": "rate_limit",
    "authentication_error": "auth",
    "permission_error": "permission",
    "not_found_error": "model_gone",
    "invalid_request_error": "bad_request",
    "overloaded_error": "overloaded",
    "service_unavailable": "overloaded",
    "timeout": "timeout",
    "timed_out": "timeout",
}

# -- synthetic rows (same rule the monitor uses for passive evidence) --------
SYNTHETIC_USAGE_AGENT_PREFIXES = ("modellens",)
SYNTHETIC_USAGE_AGENTS = frozenset({"python-urllib", "magpie", "simple-launcher-executable"})
SYNTHETIC_USAGE_SOURCES = frozenset({"probe", "search"})
SYNTHETIC_USAGE_KINDS = frozenset({"provider_test", "model_list", "api_detect",
                                   "auto_mode_check_inferred"})


def is_synthetic(obj: dict) -> bool:
    """A usage-log row generated by ModelLens/Magpie itself, not real traffic."""
    agent = str(obj.get("agent") or "").strip().lower()
    if agent in SYNTHETIC_USAGE_AGENTS or agent.startswith(SYNTHETIC_USAGE_AGENT_PREFIXES):
        return True
    source = str(obj.get("source") or "").strip().lower()
    if source in SYNTHETIC_USAGE_SOURCES:
        return True
    kind = str(obj.get("kind") or "").strip().lower()
    return kind in SYNTHETIC_USAGE_KINDS


def _num(obj, *keys):
    for k in keys:
        v = obj.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return None


def _parse_ts(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) / 1000.0 if v > 1e12 else float(v)
    if isinstance(v, str) and v:
        try:
            from datetime import datetime, timezone
            s = v.replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def classify(obj) -> str:
    """Outcome class for one log row: 'success', 'cancelled', or a failure
    class from FAILURE_LAYERS. err_type beats status: it is more specific
    (arrearage arrives as HTTP 400)."""
    etype = str(obj.get("err_type") or "").strip().lower()
    err = str(obj.get("err") or obj.get("error") or "").strip()
    stop = str(obj.get("stop") or obj.get("stop_reason") or "").lower()
    if "cancel" in etype or "cancel" in stop:
        return "cancelled"
    if etype in _ERR_TYPE_CLASS:
        return _ERR_TYPE_CLASS[etype]
    low = err.lower()
    if "arrearage" in low or "insufficient balance" in low or "余额不足" in err:
        return "arrearage"
    if "quota" in low or "rate limit" in low or "rate_limit" in low:
        return "quota"
    if "timeout" in low or "timed out" in low:
        return "timeout"
    if "not a chat model" in low or "embedding" in low and "chat" in low:
        return "non_chat"
    status = _num(obj, "status", "status_code", "http_status")
    if status is None and etype.isdigit():
        status = float(etype)
    if not err and (status is None or status == 200):
        return "success"
    if status == 200 and not err:
        return "success"
    if status in (401,):
        return "auth"
    if status in (402,):
        return "arrearage"
    if status in (403,):
        return "permission"
    if status in (404, 410):
        return "model_gone"
    if status in (429,):
        return "rate_limit"
    if status in (400, 422):
        return "bad_request"
    if status in (503, 529):
        return "overloaded"
    if status is not None and status >= 500:
        return "upstream_5xx"
    if status is not None and status >= 400:
        return "bad_request"
    return "unknown" if err else "success"


def normalize(obj) -> dict | None:
    """One usage-log line -> one evidence row, or None if it names no model.

    Field names follow the real Magpie usage.jsonl: `in` / `out` (tokens),
    `cache_read`, `ttft_ms`, `ms`, `provider`, `model`, `req`. The provider is
    always kept: a model whose own name contains a slash ("deepseek-ai/X")
    must not lose the provider prefix that makes it a catalogue id.
    """
    if not isinstance(obj, dict):
        return None
    provider = str(obj.get("provider") or "").strip()
    model = str(obj.get("model") or "").strip()
    req = str(obj.get("req") or obj.get("requested_model") or "").strip()
    if provider and model:
        served = f"{provider}/{model}"
    elif model:
        served = model
        if not provider and "/" in model:
            provider = model.split("/", 1)[0]
    elif "/" in req:
        served = req
        if not provider:
            provider = req.split("/", 1)[0]
    else:
        # A tool/MCP call logs only `req` (e.g. "find_tools") with no
        # provider/model: it is not a model completion and is not evidence
        # about any model. Drop it instead of inventing a model id.
        return None
    if not served and not req:
        return None
    cls = classify(obj)
    tokens_in = _num(obj, "prompt_tokens", "input_tokens", "tokens_in", "in_tokens", "in")
    tokens_out = _num(obj, "completion_tokens", "output_tokens", "tokens_out",
                      "out_tokens", "out")
    usage = obj.get("usage")
    if isinstance(usage, dict):
        if tokens_in is None:
            tokens_in = _num(usage, "prompt_tokens", "input_tokens")
        if tokens_out is None:
            tokens_out = _num(usage, "completion_tokens", "output_tokens")
    cache_read = _num(obj, "cache_read", "cached_tokens", "cache_tokens")
    prompt_tokens = None
    if tokens_in is not None or cache_read is not None:
        prompt_tokens = (tokens_in or 0.0) + (cache_read or 0.0)
    return {
        "ts": _parse_ts(obj.get("t", obj.get("ts", obj.get("time", obj.get("timestamp"))))),
        "req": req,
        "served": served,
        "provider": provider or "(unknown)",
        "agent": str(obj.get("agent") or obj.get("client") or "(unknown)"),
        "class": cls,
        "ok": cls == "success",
        "ms": _num(obj, "ms", "latency_ms", "duration_ms", "elapsed_ms"),
        "ttft_ms": _num(obj, "ttft_ms", "ttft"),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cache_read": cache_read,
        "prompt_tokens": prompt_tokens,
        "synthetic": is_synthetic(obj),
    }



def wilson_lb(successes: int, n: int, z: float = 1.96) -> float:
    if n == 0:
        return 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - margin) / denom)


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))
    return s[idx]


def _group_stats(rows):
    # Same denominator as `--state`: attempts only. Synthetic rows are already
    # gone; a user cancellation or a client-side error (bad request / non-chat)
    # is not the model's fault and is not an attempt.
    attempts = [r for r in rows if is_attempt(r)]
    n = len(attempts)
    ok = sum(1 for r in attempts if r["ok"])
    lat = [r["ms"] for r in attempts if r["ok"] and r["ms"] is not None]
    ttft = [r["ttft_ms"] for r in attempts if r["ok"] and r["ttft_ms"] is not None]
    failed = [r for r in attempts if not r["ok"]]
    waste_ms = sum(r["ms"] or 0 for r in failed)
    waste_tok = [ (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
                  for r in failed if r["tokens_in"] is not None or r["tokens_out"] is not None]
    # Speed evidence. TTFT = queue + prefill + network until first token.
    # Decode speed = output tokens over generation time (ms - ttft), the
    # number users feel as "how fast it types". Prefill proxy = prompt
    # tokens per TTFT second (confounded by queueing; compare within
    # prompt-size strata, never raw across providers). Goodput = successful
    # output tokens over ALL wall time including failures: the speed you
    # actually got, retries and dead models included.
    decode_tps, e2e_tps, prefill_tps = [], [], []
    for r in rows:
        if not r["ok"]:
            continue
        if r["tokens_out"] and r["ms"] and r["ttft_ms"] is not None and r["ms"] > r["ttft_ms"]:
            decode_tps.append(r["tokens_out"] / ((r["ms"] - r["ttft_ms"]) / 1000))
        if r["tokens_out"] and r["ms"]:
            e2e_tps.append(r["tokens_out"] / (r["ms"] / 1000))
        if r.get("prompt_tokens") and r["ttft_ms"]:
            prefill_tps.append(r["prompt_tokens"] / (r["ttft_ms"] / 1000))
    ok_out = sum(r["tokens_out"] or 0 for r in rows if r["ok"])
    all_ms = sum(r["ms"] or 0 for r in rows)
    return {
        "n": n,
        "ok": ok,
        "success_rate": round(ok / n, 4) if n else None,
        "wilson_lb": round(wilson_lb(ok, n), 4),
        "latency_p50_ms": round(median(lat)) if lat else None,
        "latency_p95_ms": round(_pct(lat, 0.95)) if lat else None,
        "ttft_p50_ms": round(median(ttft)) if ttft else None,
        "failures": len(failed),
        "cancelled": sum(1 for r in rows if r["class"] == "cancelled"),
        "waste_ms": round(waste_ms),
        "waste_tokens": round(sum(waste_tok)) if waste_tok else None,
        "failure_classes": dict(Counter(r["class"] for r in failed).most_common()),
        "ttft_p95_ms": round(_pct(ttft, 0.95)) if ttft else None,
        "tail_ratio_p95_p50": round(_pct(lat, 0.95) / median(lat), 2)
            if lat and median(lat) else None,
        "decode_tokens_per_s_p50": round(median(decode_tps), 1) if decode_tps else None,
        "e2e_tokens_per_s_p50": round(median(e2e_tps), 1) if e2e_tps else None,
        "prefill_tokens_per_s_p50": round(median(prefill_tps)) if prefill_tps else None,
        "goodput_tokens_per_s": round(ok_out / (all_ms / 1000), 1)
            if ok_out and all_ms else None,
        "speed_samples": len(decode_tps),
    }


def analyze(rows, catalog=None, top=15):
    """rows: normalized dicts. Returns the modellens/analyze@1 report dict."""
    real = [r for r in rows if not r["synthetic"]]
    synthetic_n = len(rows) - len(real)
    rows = real
    n = len(rows)
    ts = [r["ts"] for r in rows if r["ts"] is not None]
    failures = [r for r in rows if not r["ok"] and r["class"] != "cancelled"]
    cancelled = [r for r in rows if r["class"] == "cancelled"]

    by_class = Counter(r["class"] for r in failures)
    by_layer = Counter(FAILURE_LAYERS.get(c, "unknown") for c in
                       (r["class"] for r in failures))

    def grouped(key):
        groups = defaultdict(list)
        for r in rows:
            groups[r[key]].append(r)
        out = {k: _group_stats(v) for k, v in groups.items()}
        return dict(sorted(out.items(), key=lambda kv: -kv[1]["n"]))

    by_model = grouped("served")
    by_provider = grouped("provider")
    by_agent = grouped("agent")

    # Demand map: concentration + catalogue coverage.
    demand = Counter(r["served"] for r in rows)
    top5_share = sum(c for _, c in demand.most_common(5)) / n if n else 0
    demand_map = {
        "models_with_traffic": len(demand),
        "top5_share": round(top5_share, 4),
        "top_models": [{"model": m, "calls": c, "share": round(c / n, 4) if n else 0}
                       for m, c in demand.most_common(top)],
    }
    if catalog:
        seen = set(demand)
        demand_map["catalogue_size"] = len(catalog)
        demand_map["catalogue_with_traffic"] = len(seen & set(catalog))
        demand_map["catalogue_no_traffic"] = len(set(catalog) - seen)
        demand_map["no_traffic_sample"] = sorted(set(catalog) - seen)[:top]

    # Routing regret: group requests vs what actually served them.
    groups_req = defaultdict(list)
    for r in rows:
        if r["req"].startswith("group/") or (r["req"] and r["req"] != r["served"]):
            groups_req[r["req"]].append(r)
    routing = {}
    for g, grows in sorted(groups_req.items(), key=lambda kv: -len(kv[1])):
        stats = _group_stats(grows)
        served_counts = Counter(r["served"] for r in grows)
        bad_picks = sum(c for m, c in served_counts.items()
                        if by_model.get(m, {}).get("n", 0) >= 20
                        and by_model[m]["success_rate"] is not None
                        and by_model[m]["success_rate"] < 0.5)
        routing[g] = {
            **stats,
            "served_by": dict(served_counts.most_common(5)),
            "calls_served_by_proven_bad_models": bad_picks,
        }

    # Waste bill.
    waste_ms = sum(r["ms"] or 0 for r in failures)
    waste_tok_rows = [r for r in failures
                      if r["tokens_in"] is not None or r["tokens_out"] is not None]
    waste_tokens = (round(sum((r["tokens_in"] or 0) + (r["tokens_out"] or 0)
                               for r in waste_tok_rows)) if waste_tok_rows else None)
    # Retry suspicion: same agent+req again within 120s after a failure.
    retries = 0
    last_fail = {}
    for r in sorted((r for r in rows if r["ts"] is not None), key=lambda r: r["ts"]):
        key = (r["agent"], r["req"] or r["served"])
        if key in last_fail and r["ts"] - last_fail[key] <= 120:
            retries += 1
            del last_fail[key]
        if not r["ok"] and r["class"] != "cancelled":
            last_fail[key] = r["ts"]

    # Forecast signals: first half vs second half of the window.
    signals = []
    if ts and n >= 40:
        mid = (min(ts) + max(ts)) / 2
        first = [r for r in rows if r["ts"] is not None and r["ts"] < mid]
        second = [r for r in rows if r["ts"] is not None and r["ts"] >= mid]
        def quota_share(part):
            return (sum(1 for r in part if r["class"] in ("quota", "rate_limit"))
                    / len(part)) if part else 0
        q1, q2 = quota_share(first), quota_share(second)
        if q2 > 0.05 and q2 > 2 * max(q1, 0.005):
            signals.append({
                "signal": "quota_exhaustion_rising",
                "detail": f"quota/rate-limit share rose {q1:.1%} -> {q2:.1%} across the window; "
                          "the pool is draining faster than it resets"})
        def med_lat(part):
            lat = [r["ms"] for r in part if r["ok"] and r["ms"] is not None]
            return median(lat) if lat else None
        l1, l2 = med_lat(first), med_lat(second)
        if l1 and l2 and l2 > 1.5 * l1:
            signals.append({
                "signal": "latency_creep",
                "detail": f"median successful latency rose {l1:.0f}ms -> {l2:.0f}ms; "
                          "degradation usually precedes failure bursts"})
        f1 = sum(1 for r in first if not r["ok"]) / len(first) if first else 0
        f2 = sum(1 for r in second if not r["ok"]) / len(second) if second else 0
        if f2 > 0.1 and f2 > 2 * max(f1, 0.01):
            signals.append({
                "signal": "failure_burst",
                "detail": f"failure share rose {f1:.1%} -> {f2:.1%} across the window"})

    # TTFT by prompt-size strata: TTFT grows with prompt length (prefill).
    # Comparing raw TTFT across providers without stratifying punishes whoever
    # got the long-context tasks. Bucket first, compare inside buckets.
    buckets = [(0, 2000, "<2k"), (2000, 8000, "2-8k"), (8000, 32000, "8-32k"),
               (32000, None, "32k+")]
    ttft_strata = {}
    for lo, hi, label in buckets:
        part = [r for r in rows if r["ok"] and r["ttft_ms"] is not None
                and r.get("prompt_tokens") is not None and r["prompt_tokens"] >= lo
                and (hi is None or r["prompt_tokens"] < hi)]
        if part:
            ttft_strata[label] = {
                "n": len(part),
                "ttft_p50_ms": round(median([r["ttft_ms"] for r in part])),
                "ttft_p95_ms": round(_pct([r["ttft_ms"] for r in part], 0.95)),
            }
    # Same served model name via different providers: the closest thing to a
    # controlled experiment a log offers. Speed/success gaps here are
    # provider evidence, not model evidence.
    bare = defaultdict(set)
    for r in rows:
        bare[r["served"].split("/", 1)[-1]].add(r["provider"])
    multi_provider_models = sorted(m for m, ps in bare.items() if len(ps) > 1)
    consistency = {}
    for bare_name in multi_provider_models:
        per_provider = {}
        for prov in sorted(bare[bare_name]):
            part = [r for r in rows if r["provider"] == prov
                    and r["served"].split("/", 1)[-1] == bare_name]
            if len(part) >= 10:
                st = _group_stats(part)
                per_provider[prov] = {k: st[k] for k in
                    ("n", "success_rate", "wilson_lb", "ttft_p50_ms",
                     "decode_tokens_per_s_p50", "goodput_tokens_per_s")}
        if len(per_provider) > 1:
            consistency[bare_name] = per_provider
    # Demand rhythm: calls and failure share by hour of day (UTC).
    hourly = {}
    for r in rows:
        if r["ts"] is None:
            continue
        h = time.gmtime(r["ts"]).tm_hour
        slot = hourly.setdefault(h, {"calls": 0, "failures": 0})
        slot["calls"] += 1
        if not r["ok"] and r["class"] != "cancelled":
            slot["failures"] += 1
    # Agent x model matrix (top agents, their top models): who actually
    # depends on what — the blast radius when a model dies.
    agent_models = {}
    for agent in list(by_agent)[:5]:
        counts = Counter(r["served"] for r in rows if r["agent"] == agent)
        agent_models[agent] = dict(counts.most_common(5))

    recommendations = []
    for layer, count in by_layer.most_common():
        if failures and count / len(failures) >= 0.15:
            recommendations.append(
                f"{count} failures ({count / len(failures):.0%}) belong to layer "
                f"'{layer}': {LAYER_ACTIONS[layer]}.")
    prune = [m for m, s in by_model.items()
             if s["n"] >= 20 and s["success_rate"] is not None and s["success_rate"] < 0.5]
    if prune:
        recommendations.append(
            f"Prune or demote proven-bad models (n>=20, success<50%): "
            f"{', '.join(prune[:10])}.")
    if catalog and demand_map.get("catalogue_no_traffic", 0) > 0:
        recommendations.append(
            f"{demand_map['catalogue_no_traffic']} of {demand_map['catalogue_size']} "
            "catalogue models had zero real traffic: spend no probe/monitor budget on "
            "them until demand appears; a low-frequency audit is enough.")
    if retries:
        recommendations.append(
            f"~{retries} calls look like retries within 120s of a failure: each re-sends "
            "context. Failover to a proven model beats retrying a failing one.")
    ranked_speed = [(m, s) for m, s in by_model.items()
                    if s["n"] >= 20 and s.get("decode_tokens_per_s_p50")
                    and s.get("goodput_tokens_per_s")]
    if len(ranked_speed) >= 2:
        fastest = max(ranked_speed, key=lambda kv: kv[1]["decode_tokens_per_s_p50"])
        best_goodput = max(ranked_speed, key=lambda kv: kv[1]["goodput_tokens_per_s"])
        if fastest[0] != best_goodput[0]:
            recommendations.append(
                f"Fastest decoder is {fastest[0]} "
                f"({fastest[1]['decode_tokens_per_s_p50']} tok/s) but best goodput is "
                f"{best_goodput[0]} ({best_goodput[1]['goodput_tokens_per_s']} tok/s "
                "including failures): route by goodput, not peak speed.")
    if not recommendations and n:
        recommendations.append("No dominant failure layer and no proven-bad model: "
                               "the pool is healthy; keep evidence flowing from logs "
                               "instead of adding probes.")

    _attempts_n = sum(1 for r in rows if is_attempt(r))
    _ok_n = sum(1 for r in rows if r["ok"])
    return {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "window": {
            "rows": n,
            "synthetic_rows_excluded": synthetic_n,
            "from": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(min(ts))) if ts else None,
            "to": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(ts))) if ts else None,
        },
        "totals": {
            "calls": n,
            "attempts": _attempts_n,
            "success": _ok_n,
            "success_rate": round(_ok_n / _attempts_n, 4) if _attempts_n else None,
            "failures": len(failures),
            "cancelled": len(cancelled),
        },
        "failure_attribution": {
            "by_class": dict(by_class.most_common()),
            "by_layer": dict(by_layer.most_common()),
            "layer_actions": {k: LAYER_ACTIONS[k] for k in by_layer},
        },
        "by_provider": dict(list(by_provider.items())[:top]),
        "by_model": dict(list(by_model.items())[:top]),
        "by_agent": dict(list(by_agent.items())[:top]),
        "demand_map": demand_map,
        "routing": dict(list(routing.items())[:top]),
        "waste_bill": {
            "failed_calls": len(failures),
            "wasted_wall_seconds": round(waste_ms / 1000, 1),
            "wasted_tokens": waste_tokens,
            "wasted_tokens_note": None if waste_tokens is not None else
                "log carries no token fields; waste is counted in calls and wall time only",
            "suspected_retries_within_120s": retries,
        },
        "forecast_signals": signals,
        "speed_evidence": {
            "ttft_by_prompt_size": ttft_strata,
            "multi_provider_models": multi_provider_models,
            "consistency_same_model_across_providers": consistency,
            "hourly_utc": {str(h): hourly[h] for h in sorted(hourly)},
            "agent_model_matrix": agent_models,
            "note": "decode tps = output tokens / (ms - ttft); prefill tps is a "
                    "proxy confounded by queueing — compare within prompt-size "
                    "strata; goodput counts failures in the denominator",
        },
        "recommendations": recommendations,
        "honest_limits": [
            "Selection bias: models never routed to have no log data; silence is not death. That gap is what a low-frequency audit probe is for.",
            "Confounding: hard tasks routed to strong models fail more; compare within agent/task strata before ranking.",
            "Liveness is not quality: success, latency and cancellation are measured; answer quality is not.",
            "Aggregates only: raw records were read locally and are not in this report.",
        ],
    }


def render_markdown(rep) -> str:
    t, w = rep["totals"], rep["waste_bill"]
    def pct(x):
        # attempts can be 0 (all observations cancelled / client errors): n=0 -> "-"
        return f"{x:.0%}" if isinstance(x, (int, float)) else "-"
    lines = [
        "# ModelLens analyze — evidence from calls already paid for",
        "",
        f"Window: {rep['window']['from']} → {rep['window']['to']} · "
        f"{t['calls']} real calls · {t.get('attempts', t['calls'])} attempts "
        f"({rep['window']['synthetic_rows_excluded']} synthetic/probe rows excluded) · "
        f"success {t['success_rate']:.1%} · failures {t['failures']} · cancelled {t['cancelled']}"
        if t["success_rate"] is not None else "No real calls in log.",
        "",
        "## Failure attribution — whose fault is it?",
        "",
    ]
    for layer, count in rep["failure_attribution"]["by_layer"].items():
        lines.append(f"- **{layer}**: {count} — {rep['failure_attribution']['layer_actions'][layer]}")
    lines += ["", "By class: " + ", ".join(
        f"{k} {v}" for k, v in rep["failure_attribution"]["by_class"].items()), ""]
    lines += ["## Waste bill", "",
              f"- Failed calls: {w['failed_calls']}, wasted wall time: {w['wasted_wall_seconds']}s, "
              f"wasted tokens: {w['wasted_tokens'] if w['wasted_tokens'] is not None else 'unknown (no token fields in log)'}, "
              f"suspected retries ≤120s: {w['suspected_retries_within_120s']}", ""]
    lines += ["## Demand map", "",
              f"- Models with real traffic: {rep['demand_map']['models_with_traffic']}; "
              f"top 5 take {rep['demand_map']['top5_share']:.0%} of calls."]
    if "catalogue_size" in rep["demand_map"]:
        lines.append(f"- Catalogue: {rep['demand_map']['catalogue_with_traffic']}/"
                     f"{rep['demand_map']['catalogue_size']} models had traffic; "
                     f"{rep['demand_map']['catalogue_no_traffic']} had none.")
    lines += ["", "## Models (by call volume)", "",
              "| model | calls | success | Wilson LB | p50 ms | p95 ms | failures |",
              "|---|---|---|---|---|---|---|"]
    for m, s in rep["by_model"].items():
        lines.append(f"| {m} | {s['n']} | {pct(s['success_rate'])} | {s['wilson_lb']:.2f} | "
                     f"{s['latency_p50_ms']} | {s['latency_p95_ms']} | {s['failures']} |")
    speed_rows = [(m, s) for m, s in rep["by_model"].items()
                  if s.get("decode_tokens_per_s_p50") is not None]
    if speed_rows:
        lines += ["", "## Speed evidence (real traffic, not probes)", "",
                  "| model | TTFT p50/p95 ms | decode tok/s | e2e tok/s | prefill tok/s | goodput tok/s | tail p95/p50 |",
                  "|---|---|---|---|---|---|---|"]
        for m, s in speed_rows:
            lines.append(f"| {m} | {s['ttft_p50_ms']}/{s['ttft_p95_ms']} | "
                         f"{s['decode_tokens_per_s_p50']} | {s['e2e_tokens_per_s_p50']} | "
                         f"{s['prefill_tokens_per_s_p50']} | {s['goodput_tokens_per_s']} | "
                         f"{s['tail_ratio_p95_p50']} |")
        strata = rep["speed_evidence"]["ttft_by_prompt_size"]
        if strata:
            lines += ["", "TTFT by prompt size (compare providers inside a bucket, never raw): "
                      + "; ".join(f"{k}: p50 {v['ttft_p50_ms']}ms p95 {v['ttft_p95_ms']}ms (n={v['n']})"
                                  for k, v in strata.items())]
    prov_speed = [(m, s) for m, s in rep["by_provider"].items()
                  if s.get("decode_tokens_per_s_p50") is not None]
    if prov_speed:
        lines += ["", "Providers by speed evidence:", "",
                  "| provider | calls | success | TTFT p50/p95 ms | decode tok/s | goodput tok/s |",
                  "|---|---|---|---|---|---|"]
        for m, s in prov_speed:
            lines.append(f"| {m} | {s['n']} | {pct(s['success_rate'])} | "
                         f"{s['ttft_p50_ms']}/{s['ttft_p95_ms']} | "
                         f"{s['decode_tokens_per_s_p50']} | {s['goodput_tokens_per_s']} |")
    consistency = rep["speed_evidence"].get("consistency_same_model_across_providers") or {}
    if consistency:
        lines += ["", "## Consistency — same model, different providers", "",
                  "The closest thing to a controlled experiment a log offers: gaps here "
                  "are provider evidence, not model evidence.", ""]
        for model, per in consistency.items():
            lines.append(f"- **{model}**: " + "; ".join(
                f"{prov} n={v['n']} success {pct(v['success_rate'])} "
                f"TTFT p50 {v['ttft_p50_ms']}ms decode {v['decode_tokens_per_s_p50']} tok/s "
                f"goodput {v['goodput_tokens_per_s']} tok/s"
                for prov, v in per.items()))
    if rep["routing"]:
        lines += ["", "## Routing regret", ""]
        for g, s in rep["routing"].items():
            lines.append(f"- `{g}`: {s['n']} calls, success {pct(s['success_rate'])}, "
                         f"{s['calls_served_by_proven_bad_models']} served by proven-bad models; "
                         f"served by {s['served_by']}")
    if rep["forecast_signals"]:
        lines += ["", "## Forecast signals", ""]
        for s in rep["forecast_signals"]:
            lines.append(f"- **{s['signal']}**: {s['detail']}")
    lines += ["", "## Recommendations", ""]
    lines += [f"- {r}" for r in rep["recommendations"]]
    lines += ["", "## Honest limits", ""]
    lines += [f"- {r}" for r in rep["honest_limits"]]
    lines.append("")
    return "\n".join(lines)


def load_rows(path):
    rows, bad = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                bad += 1
                continue
            row = normalize(obj)
            if row is None:
                bad += 1
            else:
                rows.append(row)
    return rows, bad



# ---------------------------------------------------------------------------
# Usage-log adapters — the same evidence from the log a gateway already has.
#
#   magpie   usage.jsonl                      (already supported by load_rows)
#   newapi   New API / one-api SQLite `logs`  (columns from model/log.go)
#   litellm  LiteLLM SQLite: LiteLLM_SpendLogs + LiteLLM_ErrorLogs
#            (litellm/models/spend_logs.py)
#
# Read-only: sqlite3 only runs SELECTs. Column names are introspected, not
# assumed: an unknown schema raises a clear error instead of silently making
# everything "unknown".
# ---------------------------------------------------------------------------

def _sqlite_tables(path):
    import sqlite3
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    finally:
        con.close()


def detect_format(path: str) -> str:
    """'jsonl' (Magpie usage.jsonl), 'newapi', 'litellm' or 'unknown'."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return "jsonl"
    if head.startswith(b"SQLite format 3\x00"):
        try:
            tables = _sqlite_tables(path)
        except Exception:
            return "unknown"
        if "LiteLLM_SpendLogs" in tables or "LiteLLM_ErrorLogs" in tables:
            return "litellm"
        if "logs" in tables:
            return "newapi"
        return "unknown"
    return "jsonl"


def _low(r):
    return {str(k).lower(): v for k, v in dict(r).items()}


def load_newapi(path):
    """New API / one-api SQLite logs -> normalized rows.

    New API: type 2 = consume (success), type 5 = error log.
    one-api: only consumption rows exist (type 2); success rate then has no
    failure side — the report says so via a `caveats` note.
    """
    import sqlite3
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "logs" not in tables:
            raise ValueError("no `logs` table in this SQLite file (not New API / one-api)")
        cols = {str(r[1]).lower() for r in con.execute("PRAGMA table_info(logs)")}
        if "model_name" not in cols:
            raise ValueError("`logs` has no model_name column — not a New API / one-api log")
        channel_names = {}
        if "channels" in tables:
            ccols = {str(r[1]).lower() for r in con.execute("PRAGMA table_info(channels)")}
            if "id" in ccols and "name" in ccols:
                for rr in con.execute("SELECT id, name FROM channels"):
                    channel_names[rr[0]] = rr[1]
        rows, bad = [], 0
        for rr in con.execute("SELECT * FROM logs"):
            d = _low(rr)
            t = d.get("type")
            if t not in (2, 5):
                continue                      # topups / management / logins, not model attempts
            model = str(d.get("model_name") or "").strip()
            if not model:
                bad += 1
                continue
            cid = d.get("channel_id", d.get("channel"))
            prov = str(d.get("channel_name") or "").strip() or str(channel_names.get(cid) or "").strip()
            if not prov:
                prov = f"channel-{cid}" if cid not in (None, 0, "") else "(unknown)"
            obj = {"t": d.get("created_at"), "provider": prov, "model": model,
                   "prompt_tokens": d.get("prompt_tokens"),
                   "completion_tokens": d.get("completion_tokens")}
            ms = d.get("elapsed_time")
            if ms is None:
                ut = d.get("use_time")
                ms = float(ut) * 1000.0 if isinstance(ut, (int, float)) else None
            if isinstance(ms, (int, float)) and ms:
                obj["ms"] = ms
            if t == 2:
                obj["status"] = 200
            else:
                # New API error log: status code is not a column; let classify()
                # read whatever the content says (quota/timeout/... -> unknown).
                obj["err"] = str(d.get("content") or "error log")[:200]
            other = d.get("other")
            if isinstance(other, str) and other.strip():
                try:
                    o = json.loads(other)
                    if isinstance(o, dict):
                        for k in ("cache_tokens", "cache_read", "cached_tokens"):
                            if isinstance(o.get(k), (int, float)):
                                obj["cache_read"] = o[k]
                                break
                except ValueError:
                    pass
            row = normalize(obj)
            if row is None:
                bad += 1
            else:
                rows.append(row)
        return rows, bad
    finally:
        con.close()


def load_litellm(path):
    """LiteLLM SQLite: SpendLogs (successes) + ErrorLogs (failures) -> rows."""
    import sqlite3
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables & {"LiteLLM_SpendLogs", "LiteLLM_ErrorLogs"}:
            raise ValueError("no LiteLLM_SpendLogs / LiteLLM_ErrorLogs table in this SQLite file")
        rows, bad = [], 0
        if "LiteLLM_SpendLogs" in tables:
            for rr in con.execute("SELECT * FROM LiteLLM_SpendLogs"):
                d = _low(rr)
                model = str(d.get("model") or "").strip()
                if not model:
                    bad += 1
                    continue
                prov = str(d.get("custom_llm_provider") or "").strip()
                if not prov:
                    prov = model.split("/", 1)[0] if "/" in model else "litellm"
                t0 = _parse_ts(d.get("starttime") or d.get("start_time"))
                t1 = _parse_ts(d.get("endtime") or d.get("end_time"))
                obj = {"t": t0, "provider": prov, "model": model, "status": 200,
                       "prompt_tokens": d.get("prompt_tokens"),
                       "completion_tokens": d.get("completion_tokens")}
                if t0 is not None and t1:
                    obj["ms"] = max(0.0, (t1 - t0) * 1000.0)
                row = normalize(obj)
                if row is None:
                    bad += 1
                else:
                    rows.append(row)
        if "LiteLLM_ErrorLogs" in tables:
            for rr in con.execute("SELECT * FROM LiteLLM_ErrorLogs"):
                d = _low(rr)
                model = str(d.get("litellm_model_name") or d.get("model_group") or "").strip()
                if not model:
                    bad += 1
                    continue
                prov = str(d.get("custom_llm_provider") or "").strip() or "litellm"
                st = d.get("status_code")
                try:
                    status = int(st) if st not in (None, "") else None
                except (TypeError, ValueError):
                    status = None
                obj = {"t": _parse_ts(d.get("starttime") or d.get("start_time")),
                       "provider": prov, "model": model,
                       "err": str(d.get("exception_type") or d.get("exception_string") or "error")[:200]}
                if status is not None:
                    obj["status"] = status
                row = normalize(obj)
                if row is None:
                    bad += 1
                else:
                    rows.append(row)
        return rows, bad
    finally:
        con.close()


def load_evidence(path, fmt: str = "auto"):
    """Load evidence rows from any supported source.

    fmt='auto' detects Magpie usage.jsonl vs New API / one-api SQLite vs
    LiteLLM SQLite. Returns (rows, bad). Read-only.
    """
    fmt = (fmt or "auto").lower()
    if fmt == "auto":
        fmt = detect_format(path)
    if fmt in ("magpie", "jsonl", "usage"):
        return load_rows(path)
    if fmt in ("newapi", "new-api", "oneapi", "one-api"):
        return load_newapi(path)
    if fmt == "litellm":
        return load_litellm(path)
    raise ValueError(f"unknown usage-log format {fmt!r}; use auto|magpie|newapi|litellm")


def diff_usage_reports(old, new):
    """State changes + metric deltas between two usage reports/states.

    Accepts a checkup report ({"state": {...}}), a state report
    (modellens/usage@1) or a plain list of models. Returns (lines, payload).
    """
    def models_of(rep):
        if isinstance(rep, dict) and "state" in rep and isinstance(rep["state"], dict):
            rep = rep["state"]
        if isinstance(rep, dict):
            return {m["id"]: m for m in rep.get("models") or []}
        return {m["id"]: m for m in (rep or [])}

    om, nm = models_of(old), models_of(new)
    lines = []
    changed = []
    for mid, m in nm.items():
        o = om.get(mid)
        if o is None:
            lines.append(f"+ {mid}: {m['state']} (n={m['n']})")
            continue
        so, sn = o.get("state"), m.get("state")
        if so != sn:
            lines.append(f"~ {mid}: {so} -> {sn} "
                         f"(success {o.get('success_rate')} -> {m.get('success_rate')}, "
                         f"TTFT p50 {o.get('ttft_p50_ms')} -> {m.get('ttft_p50_ms')}, "
                         f"n {o.get('n')} -> {m.get('n')})")
            changed.append({"id": mid, "from": so, "to": sn})
        elif (o.get("success_rate") != m.get("success_rate")
              or o.get("ttft_p50_ms") != m.get("ttft_p50_ms")):
            lines.append(f"  {mid}: {sn} (success {o.get('success_rate')} -> "
                         f"{m.get('success_rate')}, TTFT p50 {o.get('ttft_p50_ms')} -> "
                         f"{m.get('ttft_p50_ms')})")
    for mid, o in om.items():
        if mid not in nm:
            lines.append(f"- {mid}: gone (was {o.get('state')}, n={o.get('n')})")
    if not lines:
        lines = ["no change"]
    return lines, {"changed": changed, "old_models": len(om), "new_models": len(nm)}


def is_attempt(row: dict) -> bool:
    """Does this observation count in the model's denominator?

    Synthetic rows were dropped before; a user cancellation and a client-side
    error are not the model's fault.
    """
    return row.get("class") not in NON_ATTEMPT_CLASSES


def state_of(n: int, success_rate: float | None, age_hours: float | None,
             fresh_hours: float = FRESH_HOURS,
             min_evidence: int = MIN_EVIDENCE) -> str:
    """The six-state verdict. First matching rule wins (see module docstring)."""
    if n <= 0 or success_rate is None:
        return "unknown"
    if age_hours is not None and age_hours > fresh_hours:
        return "stale"
    if n < min_evidence:
        return "low_evidence"
    if success_rate < DEGRADED_RATE:
        return "failing"
    if success_rate < HEALTHY_RATE:
        return "degraded"
    return "healthy"


STATE_ORDER = {"healthy": 0, "degraded": 1, "low_evidence": 2, "failing": 3,
               "stale": 4, "unknown": 5}


def summarize(rows, now: float | None = None, window_hours: float = WINDOW_HOURS,
              fresh_hours: float = FRESH_HOURS, min_evidence: int = MIN_EVIDENCE,
              top: int = 25) -> dict:
    """Per-model usage-first state, from real traffic only."""
    now = time.time() if now is None else now
    real = [r for r in rows if not r.get("synthetic")]
    synthetic_n = len(rows) - len(real)
    cutoff = now - window_hours * 3600.0
    win = [r for r in real if r.get("ts") is not None and r["ts"] >= cutoff]

    by_model = defaultdict(list)
    for r in win:
        by_model[r["served"]].append(r)

    all_seen = defaultdict(float)
    for r in real:
        if r.get("ts") is not None and r["ts"] > all_seen.get(r["served"], -1.0):
            all_seen[r["served"]] = r["ts"]

    models = []
    for mid, rs in by_model.items():
        attempts = [r for r in rs if is_attempt(r)]
        n = len(attempts)
        oks = [r for r in attempts if r.get("class") == "success"]
        ok = len(oks)
        rate = (ok / n) if n else None
        ttfts = sorted(r["ttft_ms"] for r in oks
                       if isinstance(r.get("ttft_ms"), (int, float)) and r["ttft_ms"] > 0)
        mss = sorted(r["ms"] for r in oks
                     if isinstance(r.get("ms"), (int, float)) and r["ms"] > 0)
        decode = []
        for r in oks:
            t = r.get("tokens_out")
            ms = r.get("ms")
            tt = r.get("ttft_ms")
            if (isinstance(t, (int, float)) and t > 0 and isinstance(ms, (int, float))
                    and isinstance(tt, (int, float)) and ms > tt):
                decode.append(t / ((ms - tt) / 1000.0))
        last_ts = max(r["ts"] for r in rs)
        last_ok_ts = max((r["ts"] for r in oks), default=None)
        age_h = max(0.0, now - last_ts) / 3600.0
        s_age_h = (max(0.0, now - last_ok_ts) / 3600.0) if last_ok_ts else None
        layers = Counter(FAILURE_LAYERS.get(r["class"], "unknown")
                         for r in attempts if r.get("class") != "success")
        models.append({
            "id": mid,
            "state": state_of(n, rate, age_h, fresh_hours, min_evidence),
            "n": n, "ok": ok,
            "success_rate": round(rate, 4) if rate is not None else None,
            "wilson_lb": round(wilson_lb(ok, n), 4),
            "low_evidence": n < min_evidence,
            "ttft_p50_ms": round(median(ttfts)) if ttfts else None,
            "ttft_p95_ms": round(_pct(ttfts, 0.95)) if ttfts else None,
            "ms_p50_ms": round(median(mss)) if mss else None,
            "ms_p95_ms": round(_pct(mss, 0.95)) if mss else None,
            "decode_tokens_per_s_p50": round(median(decode), 1) if decode else None,
            "age_hours": round(age_h, 2),
            "success_age_hours": round(s_age_h, 2) if s_age_h is not None else None,
            "failures": dict(Counter(r["class"] for r in attempts
                                     if r.get("class") != "success").most_common()),
            "layers": dict(layers.most_common()),
            "cancelled": sum(1 for r in rs if r.get("class") == "cancelled"),
            "client_errors": sum(1 for r in rs if r.get("class") in CLIENT_CLASSES),
        })

    models.sort(key=lambda m: (STATE_ORDER.get(m["state"], 9), -m["wilson_lb"],
                               m["ttft_p50_ms"] if m["ttft_p50_ms"] is not None else 1e9,
                               m["id"]))
    state_counts = Counter(m["state"] for m in models)

    stale = []
    for mid, ts in all_seen.items():
        if mid in by_model:
            continue
        stale.append({"id": mid, "state": "stale",
                      "age_hours": round(max(0.0, now - ts) / 3600.0, 2)})
    stale.sort(key=lambda s: s["age_hours"])

    attempts_all = sum(m["n"] for m in models)
    ok_all = sum(m["ok"] for m in models)
    healthy = [m for m in models if m["state"] == "healthy"]
    fastest = min((m for m in healthy if m["ttft_p50_ms"] is not None),
                  key=lambda m: m["ttft_p50_ms"], default=None)
    return {
        "schema": STATE_SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "window_hours": window_hours,
        "fresh_hours": fresh_hours,
        "min_evidence": min_evidence,
        "synthetic_rows_excluded": synthetic_n,
        "totals": {
            "models": len(models),
            "attempts": attempts_all,
            "success": ok_all,
            "success_rate": round(ok_all / attempts_all, 4) if attempts_all else None,
            "states": dict(state_counts),
        },
        "definitions": {
            "attempt": "one real (non-synthetic) request held against the served model; "
                       "user cancellations and client-side errors are excluded",
            "success_rate": "ok / attempts over the window, with its 95% Wilson lower bound",
            "latency": "TTFT (ms to first token) p50/p95 over successful attempts",
            "freshness": "hours since the newest attempt / newest success; "
                         f"older than {fresh_hours}h is stale",
            "sample_size": f"n = attempts in the window; n < {min_evidence} is low_evidence",
        },
        "models": models[:top],
        "model_count": len(models),
        "stale_models": stale[:top],
        "stale_model_count": len(stale),
        "picks": {
            "reliable": healthy[0]["id"] if healthy else None,
            "fastest": fastest["id"] if fastest else None,
        },
    }


def render_state_markdown(rep) -> str:
    t = rep["totals"]
    lines = [
        "# ModelLens usage — state from real traffic only (zero tokens)",
        "",
        f"Window: last {rep['window_hours']:g}h · {t['models']} models with attempts · "
        f"{t['attempts']} attempts · success {t['success_rate']:.1%}"
        if t["success_rate"] is not None else "No attempts in the window.",
        f"Synthetic rows excluded: {rep['synthetic_rows_excluded']}",
        "",
        "## State",
        "",
        "| model | state | n | success | Wilson LB | TTFT p50 | TTFT p95 | last seen |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for m in rep["models"]:
        rate = f"{m['success_rate']:.1%}" if m["success_rate"] is not None else "-"
        lines.append(
            f"| {m['id']} | {m['state']} | {m['n']} | {rate} | {m['wilson_lb']:.2f} | "
            f"{m['ttft_p50_ms'] if m['ttft_p50_ms'] is not None else '-'} | "
            f"{m['ttft_p95_ms'] if m['ttft_p95_ms'] is not None else '-'} | "
            f"{m['age_hours']:g}h |")
    if rep["stale_model_count"]:
        lines += ["", f"{rep['stale_model_count']} more model(s) were seen only outside the "
                      "window (stale): " + ", ".join(s["id"] for s in rep["stale_models"][:10])]
    picks = rep.get("picks") or {}
    if picks.get("reliable"):
        lines += ["", f"Picked (highest Wilson LB among healthy): {picks['reliable']}"
                      + (f"; fastest healthy: {picks['fastest']}" if picks.get("fastest") else "")]
    lines += ["", "## Definitions", ""]
    for k, v in rep["definitions"].items():
        lines.append(f"- **{k}**: {v}")
    lines += ["", "Methods: `modellens usage --json` (schema modellens/usage@1). "
              "Probing is not used here; an audit probe is an optional admission check.",
              ""]
    return "\n".join(lines)

def synthetic_rows(seed=20261224, n=6000):
    """Deterministic synthetic Magpie-like log, clearly labelled. Exists so
    the report shape can be judged before a real usage.jsonl is at hand; it
    proves nothing about any real gateway."""
    rng = random.Random(seed)
    now = time.time()
    providers = {
        "kilo": [("nemotron-free", 0.97, 700), ("beam-free", 0.95, 900)],
        "modelscope": [("Qwen3-32B", 0.55, 2400), ("DeepSeek-V3", 0.8, 1800)],
        "longcat": [("LongCat-2.5", 0.9, 3100)],
        "radeon": [("DeepSeek-V4.1-Flash", 0.35, 30000)],
        "brokecloud": [("GPT-lookalike", 0.05, 1200)],
    }
    agents = ["claude", "opencode", "dsh", "hermes"]
    rows = []
    flat = [(p, m, ok_p, lat) for p, ms in providers.items() for m, ok_p, lat in ms]
    weights = [38, 22, 14, 12, 7, 4, 3]
    for i in range(n):
        p, m, ok_p, lat = rng.choices(flat, weights=weights)[0]
        ts = now - (n - i) * 36  # ~2.5 days
        # quota drains over time on modelscope
        drain = 0.25 * (i / n) if p == "modelscope" else 0
        roll = rng.random()
        if p == "brokecloud" and roll < 0.9:
            cls, status, err_type = "arrearage", 400, "arrearage"
        elif roll < drain:
            cls, status, err_type = "quota", 429, "insufficient_quota"
        elif roll < ok_p:
            cls, status, err_type = "success", 200, ""
        elif roll < ok_p + 0.02:
            cls, status, err_type = "cancelled", 200, "cancelled"
        else:
            cls, status, err_type = rng.choice(
                [("upstream_5xx", 502, "service_unavailable"),
                 ("timeout", 504, "timeout"),
                 ("bad_request", 400, "invalid_request_error")])
        ms = max(120, rng.gauss(lat, lat * 0.35)) if cls == "success" else rng.uniform(300, 20000)
        rows.append(normalize({
            "t": ts, "req": rng.choice(["group/auto", f"{p}/{m}", f"{p}/{m}"]),
            "provider": p, "model": m, "status": status, "err_type": err_type,
            "err": "" if cls == "success" else cls, "ms": round(ms),
            "ttft_ms": round(ms * 0.4), "agent": rng.choice(agents),
            "prompt_tokens": rng.randint(800, 24000),
            "completion_tokens": rng.randint(50, 3000) if cls == "success" else 0,
        }))
    return rows



def checkup_main(argv=None) -> int:
    """The pipeline: usage log -> state -> attribution -> picks -> re-check.

    One command runs the checkup over a real-traffic log (Magpie usage.jsonl,
    New API / one-api SQLite, LiteLLM SQLite). ``--save`` writes the
    modellens/usage-report@1 snapshot; after a routing change run it again with
    ``--compare snapshot.json`` to see what changed.
    """
    ap = argparse.ArgumentParser(
        prog="modellens checkup",
        description="Usage-first checkup pipeline: log -> state -> attribution -> "
                    "picks -> compare. Zero tokens; no probe is sent.")
    ap.add_argument("path", nargs="?", default=os.path.expanduser("~/.config/magpie/usage.jsonl"),
                    help="usage log: Magpie usage.jsonl or New API/one-api/LiteLLM SQLite")
    ap.add_argument("--format", default="auto", choices=["auto", "magpie", "newapi", "litellm"])
    ap.add_argument("--catalog", help="file with one catalogue model id per line")
    ap.add_argument("--window-hours", type=float, default=WINDOW_HOURS)
    ap.add_argument("--fresh-hours", type=float, default=FRESH_HOURS)
    ap.add_argument("--min-evidence", type=int, default=MIN_EVIDENCE)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="write the report to this file")
    ap.add_argument("--save", help="write a modellens/usage-report@1 snapshot JSON here")
    ap.add_argument("--compare", help="previous snapshot/report JSON: show state changes")
    args = ap.parse_args(argv)

    if not os.path.exists(args.path):
        print(f"modellens checkup: no usage log at {args.path}", file=sys.stderr)
        return 2
    catalog = None
    if args.catalog:
        with open(args.catalog, encoding="utf-8") as fh:
            catalog = [ln.strip() for ln in fh if ln.strip()]
    try:
        rows, bad = load_evidence(args.path, args.format)
    except ValueError as exc:
        print(f"modellens checkup: {exc}", file=sys.stderr)
        return 2
    now = time.time()
    state = summarize(rows, now=now, window_hours=args.window_hours,
                      fresh_hours=args.fresh_hours, min_evidence=args.min_evidence,
                      top=args.top)
    cutoff = now - args.window_hours * 3600.0
    win = [r for r in rows if r.get("ts") is None or r["ts"] >= cutoff]
    analysis = analyze(win, catalog=catalog, top=args.top)
    fmt = detect_format(args.path)
    report = {
        "schema": "modellens/usage-report@1",
        "generated_at": state["generated_at"],
        "source": {"what": "usage log", "format": fmt,
                   "window_hours": args.window_hours,
                   "privacy": "aggregates only — no raw rows, prompts, keys or accounts"},
        "state": state,
        "analysis": analysis,
    }
    if bad:
        report["unparseable_rows"] = bad
    if args.save:
        with open(args.save, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print(f"modellens checkup: wrote {args.save}", file=sys.stderr)
    lines = []
    if args.compare:
        try:
            with open(args.compare, encoding="utf-8") as fh:
                old = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"modellens checkup: cannot read --compare {args.compare}: {exc}", file=sys.stderr)
            return 2
        lines, payload = diff_usage_reports(old, report)
        report["compare"] = {"against": args.compare, "lines": lines, **payload}
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2)
    else:
        text = render_state_markdown(state) + "\n---\n\n" + render_markdown(analysis)
        if lines:
            text += "\n---\n\n## Since the previous snapshot\n\n" + "\n".join(lines) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"modellens checkup: wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0



def magpie_main(argv=None) -> int:
    """Simplified adapter for Magpie users: zero config, zero tokens.

    Magpie already routes, enforces quotas and writes its own
    ~/.config/magpie/usage.jsonl. This adds the usage-first evidence layer on
    top of that file — state, success rate with Wilson lower bound, TTFT,
    freshness, sample size, picks. No config, no endpoint, no probe.
    ``--full`` adds attribution / waste / demand (same as ``modellens checkup``).
    """
    ap = argparse.ArgumentParser(
        prog="modellens magpie",
        description="Simplified Magpie adapter: usage-first checkup of Magpie's own "
                    "usage.jsonl — zero config, zero tokens.")
    ap.add_argument("path", nargs="?", default=None,
                    help="Magpie usage.jsonl (default ~/.config/magpie/usage.jsonl)")
    ap.add_argument("--full", action="store_true",
                    help="also attribution / waste / demand (same as modellens checkup)")
    ap.add_argument("--window-hours", type=float, default=WINDOW_HOURS)
    ap.add_argument("--fresh-hours", type=float, default=FRESH_HOURS)
    ap.add_argument("--min-evidence", type=int, default=MIN_EVIDENCE)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--save", help="write the state snapshot (modellens/usage@1) JSON here")
    ap.add_argument("--compare", help="previous snapshot: show what changed")
    args = ap.parse_args(argv)

    path = (args.path or os.environ.get("MAGPIE_USAGE_LOG")
            or os.path.expanduser("~/.config/magpie/usage.jsonl"))
    if args.full:
        extra = [path, "--format", "magpie",
                 "--window-hours", str(args.window_hours),
                 "--fresh-hours", str(args.fresh_hours),
                 "--min-evidence", str(args.min_evidence),
                 "--top", str(args.top)]
        if args.json:
            extra.append("--json")
        if args.out:
            extra += ["--out", args.out]
        if args.save:
            extra += ["--save", args.save]
        if args.compare:
            extra += ["--compare", args.compare]
        return checkup_main(extra)

    if not os.path.exists(path):
        print(f"modellens magpie: no Magpie usage log at {path}", file=sys.stderr)
        return 2
    rows, bad = load_evidence(path, "magpie")
    state = summarize(rows, now=time.time(), window_hours=args.window_hours,
                      fresh_hours=args.fresh_hours, min_evidence=args.min_evidence,
                      top=args.top)
    lines = []
    if args.compare:
        try:
            with open(args.compare, encoding="utf-8") as fh:
                old = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"modellens magpie: cannot read --compare {args.compare}: {exc}", file=sys.stderr)
            return 2
        lines, payload = diff_usage_reports(old, state)
        state["compare"] = {"against": args.compare, "lines": lines, **payload}
    if args.save:
        with open(args.save, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print(f"modellens magpie: wrote {args.save}", file=sys.stderr)
    if args.json:
        text = json.dumps(state, ensure_ascii=False, indent=2)
    else:
        text = render_state_markdown(state)
        if lines:
            text += "\n---\n\n## Since the previous snapshot\n\n" + "\n".join(lines) + "\n"
        text += "\nFull attribution / waste / demand: `modellens magpie --full`\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"modellens magpie: wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="ModelLens analyze: mine a gateway usage log (Magpie usage.jsonl) "
                    "for failure attribution, waste, routing regret and demand. Zero tokens.")
    ap.add_argument("path", nargs="?", default=os.path.expanduser("~/.config/magpie/usage.jsonl"),
                    help="usage log path (default ~/.config/magpie/usage.jsonl)")
    ap.add_argument("--json", action="store_true", help="emit modellens/analyze@1 JSON")
    ap.add_argument("--top", type=int, default=15, help="rows per table (default 15)")
    ap.add_argument("--catalog", help="file with one catalogue model id per line, "
                                      "to measure demand coverage")
    ap.add_argument("--since-hours", type=float,
                    help="only rows from the last N hours")
    ap.add_argument("--out", help="write the report to this file instead of stdout")
    ap.add_argument("--demo", action="store_true",
                    help="run on a deterministic SYNTHETIC log (report shape only, "
                         "proves nothing about a real gateway)")
    ap.add_argument("--state", action="store_true",
                    help="usage-first state report: state, success rate with Wilson lower "
                         "bound, TTFT p50/p95, freshness, sample size — real traffic only")
    ap.add_argument("--format", default="auto", choices=["auto", "magpie", "newapi", "litellm"],
                    help="usage log format: auto (detect) | magpie usage.jsonl | "
                         "newapi (New API / one-api SQLite) | litellm (LiteLLM SQLite)")
    ap.add_argument("--window-hours", type=float, default=WINDOW_HOURS,
                    help=f"state: observation window (default {WINDOW_HOURS:g}h)")
    ap.add_argument("--fresh-hours", type=float, default=FRESH_HOURS,
                    help=f"state: evidence older than this is stale (default {FRESH_HOURS:g}h)")
    ap.add_argument("--min-evidence", type=int, default=MIN_EVIDENCE,
                    help=f"state: attempts needed before a model is judged "
                         f"(default {MIN_EVIDENCE})")
    args = ap.parse_args(argv)

    if args.state:
        if args.demo:
            rows, bad = synthetic_rows(), 0
        else:
            if not os.path.exists(args.path):
                print(f"modellens analyze: no usage log at {args.path}", file=sys.stderr)
                return 2
            rows, bad = load_evidence(args.path, args.format)
            if args.since_hours:
                cutoff = time.time() - args.since_hours * 3600
                rows = [r for r in rows if r["ts"] is None or r["ts"] >= cutoff]
        rep = summarize(rows, window_hours=args.window_hours,
                        fresh_hours=args.fresh_hours,
                        min_evidence=args.min_evidence, top=args.top)
        rep["unparseable_rows"] = bad
        text = (json.dumps(rep, ensure_ascii=False, indent=2) if args.json
                else render_state_markdown(rep))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
            print(f"modellens analyze: wrote {args.out}", file=sys.stderr)
        else:
            print(text)
        return 0

    catalog = None
    if args.catalog:
        with open(args.catalog, encoding="utf-8") as fh:
            catalog = [ln.strip() for ln in fh if ln.strip()]

    if args.demo:
        rows = synthetic_rows()
        if catalog is None:
            catalog = [f"pool/model-{i}" for i in range(340)] + \
                      ["kilo/nemotron-free", "kilo/beam-free", "modelscope/Qwen3-32B",
                       "modelscope/DeepSeek-V3", "longcat/LongCat-2.5",
                       "radeon/DeepSeek-V4.1-Flash", "brokecloud/GPT-lookalike"]
        rep = analyze(rows, catalog=catalog, top=args.top)
        rep["synthetic_demo"] = True
    else:
        if not os.path.exists(args.path):
            print(f"modellens analyze: no usage log at {args.path}\n"
                  "Point it at your gateway log, e.g. "
                  "`modellens analyze ~/.config/magpie/usage.jsonl`, "
                  "or run `modellens analyze --demo` to see the report shape "
                  "on synthetic data.", file=sys.stderr)
            return 2
        rows, bad = load_evidence(args.path, args.format)
        if args.since_hours:
            cutoff = time.time() - args.since_hours * 3600
            rows = [r for r in rows if r["ts"] is None or r["ts"] >= cutoff]
        rep = analyze(rows, catalog=catalog, top=args.top)
        rep["unparseable_rows"] = bad

    if args.json:
        text = json.dumps(rep, ensure_ascii=False, indent=2)
    else:
        text = render_markdown(rep)
        if rep.get("synthetic_demo"):
            text = "> SYNTHETIC DEMO DATA — report shape only, not a real gateway.\n\n" + text
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"modellens analyze: wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
