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
    if not isinstance(obj, dict):
        return None
    provider = str(obj.get("provider") or "").strip()
    model = str(obj.get("model") or "").strip()
    req = str(obj.get("req") or obj.get("requested_model") or "").strip()
    if provider and model and "/" not in model:
        served = f"{provider}/{model}"
    elif model:
        served = model
        if not provider and "/" in model:
            provider = model.split("/", 1)[0]
    else:
        served = req
    if not served and not req:
        return None
    cls = classify(obj)
    tokens_in = _num(obj, "prompt_tokens", "input_tokens", "tokens_in", "in_tokens")
    tokens_out = _num(obj, "completion_tokens", "output_tokens", "tokens_out", "out_tokens")
    usage = obj.get("usage")
    if isinstance(usage, dict):
        if tokens_in is None:
            tokens_in = _num(usage, "prompt_tokens", "input_tokens")
        if tokens_out is None:
            tokens_out = _num(usage, "completion_tokens", "output_tokens")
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
        "synthetic": str(obj.get("source") or "").lower() in ("probe", "synthetic")
                     or str(obj.get("agent") or "").lower().startswith("modellens"),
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
    n = len(rows)
    ok = sum(1 for r in rows if r["ok"])
    lat = [r["ms"] for r in rows if r["ok"] and r["ms"] is not None]
    ttft = [r["ttft_ms"] for r in rows if r["ok"] and r["ttft_ms"] is not None]
    failed = [r for r in rows if not r["ok"] and r["class"] != "cancelled"]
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
        if r["tokens_in"] and r["ttft_ms"]:
            prefill_tps.append(r["tokens_in"] / (r["ttft_ms"] / 1000))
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
                and r["tokens_in"] is not None and r["tokens_in"] >= lo
                and (hi is None or r["tokens_in"] < hi)]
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
            "success": sum(1 for r in rows if r["ok"]),
            "success_rate": round(sum(1 for r in rows if r["ok"]) / n, 4) if n else None,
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
    lines = [
        "# ModelLens analyze — evidence from calls already paid for",
        "",
        f"Window: {rep['window']['from']} → {rep['window']['to']} · "
        f"{t['calls']} real calls ({rep['window']['synthetic_rows_excluded']} synthetic/probe rows excluded) · "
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
        lines.append(f"| {m} | {s['n']} | {s['success_rate']:.0%} | {s['wilson_lb']:.2f} | "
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
            lines.append(f"| {m} | {s['n']} | {s['success_rate']:.0%} | "
                         f"{s['ttft_p50_ms']}/{s['ttft_p95_ms']} | "
                         f"{s['decode_tokens_per_s_p50']} | {s['goodput_tokens_per_s']} |")
    consistency = rep["speed_evidence"].get("consistency_same_model_across_providers") or {}
    if consistency:
        lines += ["", "## Consistency — same model, different providers", "",
                  "The closest thing to a controlled experiment a log offers: gaps here "
                  "are provider evidence, not model evidence.", ""]
        for model, per in consistency.items():
            lines.append(f"- **{model}**: " + "; ".join(
                f"{prov} n={v['n']} success {v['success_rate']:.0%} "
                f"TTFT p50 {v['ttft_p50_ms']}ms decode {v['decode_tokens_per_s_p50']} tok/s "
                f"goodput {v['goodput_tokens_per_s']} tok/s"
                for prov, v in per.items()))
    if rep["routing"]:
        lines += ["", "## Routing regret", ""]
        for g, s in rep["routing"].items():
            lines.append(f"- `{g}`: {s['n']} calls, success {s['success_rate']:.0%}, "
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
    args = ap.parse_args(argv)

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
        rows, bad = load_rows(args.path)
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
