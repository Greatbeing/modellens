#!/usr/bin/env python3
"""ModelLens Doctor — a plain-language gateway health report.

Reads a saved modellens/audit@1 snapshot (the JSON an audit already wrote) and
turns it into the four lines an ordinary user understands:

    ModelLens Gateway Health Report
    359 models advertised
    214 models responded
    201 models passed streaming
    145 models failed both chat attempts

plus what needs attention and what to do next. Zero tokens: it only reads a
file; it sends no request and needs no credential.
"""
from collections import Counter
import argparse
import json
import sys
import time

import modellens as ml

LABELS = {
    "quota_or_rate_limit": "quota or rate-limit failures",
    "payment_required": "payment-required failures",
    "no_stream_check": "responders without a successful stream check",
    "bad_request": "models rejected the chat request (400)",
    "timeout": "timeouts / cancellations",
    "server_error": "server errors (5xx)",
    "auth": "authentication failures (403)",
    "not_found": "models not found / removed (404, 410)",
    "other": "other failures",
}

RECS = {
    "quota_or_rate_limit": "Review provider quotas",
    "payment_required": "Recheck affected channels",
    "no_stream_check": "Verify streaming before enabling stream-only clients",
    "bad_request": "Check request compatibility for models rejecting chat (400)",
    "timeout": "Recheck slow or timed-out models",
    "server_error": "Recheck upstream stability",
    "auth": "Check provider credentials and permissions",
    "not_found": "Remove delisted models from the gateway",
    "other": "Inspect the remaining failure reasons in the audit snapshot",
}

ORDER = ("quota_or_rate_limit", "payment_required", "no_stream_check",
         "bad_request", "timeout", "server_error", "auth", "not_found", "other")


def classify(fail):
    """Map an audit failure string to one attention bucket (keyword rules)."""
    f = str(fail or "").lower()
    if "quota" in f or "rate limit" in f or "rate-limit" in f or "429" in f:
        return "quota_or_rate_limit"
    if "payment" in f or "402" in f:
        return "payment_required"
    if "bad request" in f or "400" in f:
        return "bad_request"
    if "timeout" in f or "timed out" in f or "cancel" in f:
        return "timeout"
    if "server error" in f or "500" in f or "502" in f or "503" in f or "5xx" in f:
        return "server_error"
    if "auth" in f or "403" in f:
        return "auth"
    if "not found" in f or "removed" in f or "404" in f or "410" in f:
        return "not_found"
    return "other"


def build_report(doc, now=None):
    """audit@1 dict -> doctor@1 dict (counts, attention, recommendations)."""
    if (not isinstance(doc, dict) or doc.get("schema") != "modellens/audit@1"
            or not isinstance(doc.get("models"), list)):
        raise ValueError("expected a modellens/audit@1 snapshot (JSON)")
    models = [m for m in doc["models"] if isinstance(m, dict)]
    if not models:
        raise ValueError("the audit snapshot has no models")
    summary = doc.get("summary") or {}
    advertised = summary.get("advertised")
    if not isinstance(advertised, int):
        advertised = len(models)
    passes = summary.get("passes")
    if not isinstance(passes, int) or passes < 1:
        passes = 2

    responded = sum(1 for m in models if (m.get("ok") or 0) > 0)
    passed_streaming = sum(1 for m in models if m.get("stream_ok") is True)
    failed_chat = sum(1 for m in models if (m.get("ok") or 0) == 0)
    no_stream_check = sum(1 for m in models
                          if (m.get("ok") or 0) > 0 and m.get("stream_ok") is not True)

    counts = Counter()
    for m in models:
        if (m.get("ok") or 0) == 0 and m.get("fail"):
            counts[classify(m["fail"])] += 1
    counts["no_stream_check"] = no_stream_check

    attention = []
    for kind in ORDER:
        if counts.get(kind):
            attention.append({"kind": kind, "count": counts[kind], "label": LABELS[kind]})
    recommendations = []
    for a in attention:
        rec = RECS[a["kind"]]
        if rec not in recommendations:
            recommendations.append(rec)

    generated = doc.get("generated_at")
    ts = ml._parse_ts(generated) if generated else None
    age_hours = None
    if ts is not None:
        age_hours = round(max(0.0, (time.time() if now is None else now) - ts) / 3600.0, 1)
    stale = age_hours is not None and age_hours > ml.STALE_AFTER_HOURS
    return {
        "schema": "modellens/doctor@1",
        "gateway": doc.get("gateway"),
        "generated_at": generated,
        "advertised": advertised,
        "responded": responded,
        "passed_streaming": passed_streaming,
        "failed_chat": failed_chat,
        "passes": passes,
        "attention": attention,
        "recommendations": recommendations,
        "snapshot_age_hours": age_hours,
        "snapshot_stale": stale,
    }


def render(report):
    passes = report["passes"]
    failed_label = ("failed both chat attempts" if passes == 2
                    else f"failed all {passes} chat attempts")
    lines = ["ModelLens Gateway Health Report", "",
             f"{report['advertised']} models advertised",
             f"{report['responded']} models responded",
             f"{report['passed_streaming']} models passed streaming",
             f"{report['failed_chat']} models {failed_label}",
             "", "Attention required:"]
    if report["attention"]:
        for a in report["attention"]:
            lines.append(f"  {a['count']} {a['label']}")
    else:
        lines.append("  nothing")
    lines += ["", "Recommendations:"]
    if report["recommendations"]:
        for r in report["recommendations"]:
            lines.append(f"  {r}")
    else:
        lines.append("  No action needed.")
    lines += ["", f"Snapshot: {report['gateway']} · {report['generated_at']} · "
                  f"{report['passes']} passes per model · a snapshot, not an SLA"]
    if report["snapshot_stale"]:
        lines.append(f"Note: snapshot is {report['snapshot_age_hours']} h old — "
                     "run a new audit for current health.")
    return "\n".join(lines)


def doctor_main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="modellens doctor",
        description="ModelLens Gateway Health Report — a plain-language summary of "
                    "a modellens/audit@1 snapshot. Zero tokens: reads a file only.")
    ap.add_argument("audit", nargs="?", default="audit.json",
                    help="a modellens/audit@1 JSON snapshot (default audit.json)")
    ap.add_argument("--json", action="store_true", help="emit modellens/doctor@1 JSON")
    ap.add_argument("--out", help="write the report to this file")
    args = ap.parse_args(argv)
    try:
        with open(args.audit, encoding="utf-8-sig") as fh:
            doc = json.load(fh)
        report = build_report(doc)
    except (OSError, ValueError) as exc:
        print(f"modellens doctor: {exc}", file=sys.stderr)
        print("hint: produce a snapshot with `modellens --config config.json "
              "--once audit ... --json > audit.json`", file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else render(report)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"modellens doctor: wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0
