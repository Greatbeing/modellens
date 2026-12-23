#!/usr/bin/env python3
"""Reproduce the numbers in benchmarks/README.md.

Usage:
    python benchmarks/reproduce.py
    python benchmarks/reproduce.py --usage-log ~/.config/magpie/usage.jsonl
    python benchmarks/reproduce.py --base-url http://127.0.0.1:3425   # zero-token lookup test

Reads an audit JSON (modellens/audit@1) and reports:
  1. how many advertised models actually answered, and why the rest failed;
  2. how much of the catalogue is covered by the gateway's own request log
     (passive liveness, zero tokens);
  3. optionally, how many models GET /v1/models/{id} resolves without a
     completion (it is a zero-token existence check, not a liveness proof).

Standard library only. No network unless --base-url is given.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import modellens_monitor as MON  # noqa: E402

STRUCTURAL = (400, 402, 403, 404, 410)


def pct(a, b):
    return 100.0 * a / b if b else 0.0


def catalog_stats(audit):
    entries = audit.get("models") or []
    advertised = (audit.get("summary") or {}).get("advertised", len(entries))
    models = [m for m in entries if m.get("verdict") != "non_chat"]
    total = len(models)
    alive = sum(1 for m in models if (m.get("ok") or 0) > 0)
    reliable = sum(1 for m in models if m.get("verdict") == "reliable")
    flaky = sum(1 for m in models if m.get("verdict") == "flaky")
    print("== catalogue reality ==")
    print(f"audit {audit.get('gateway')} @ {audit.get('generated_at')}")
    print(f"advertised {advertised} | audited {len(entries)} | non_chat {len(entries) - total}")
    print(f"chat sample {total} | answered at least once {alive} ({pct(alive, total):.1f}%) | "
          f"never answered {total - alive} ({pct(total - alive, total):.1f}%)")
    print(f"reliable {reliable} | flaky {flaky} | low_evidence "
          f"{sum(1 for m in models if m.get('low_evidence'))}")
    stream = Counter(m.get('stream_ok') for m in models if (m.get('ok') or 0) > 0)
    print(f"among responders: stream succeeded at least once {stream[True]} | "
          f"no stream success observed (tested) {stream[False]} | unknown {stream[None]}")

    # `audit["failures"]` counts every failed probe, including failures of
    # flaky models that also answered. For "why did these models never answer"
    # we need the recorded failing class of the models with zero successes.
    never_models = [m for m in models if (m.get("ok") or 0) == 0]
    fails = Counter((m.get("fail") or "(no failure recorded)") for m in never_models)
    struct = 0
    print("\nfailure classes of models that never answered (newest probe):")
    for reason, n in fails.most_common():
        m = re.search(r"\((\d{3})", reason)
        code = int(m.group(1)) if m else None
        tag = "STRUCTURAL" if code in STRUCTURAL else "transient"
        if code in STRUCTURAL:
            struct += n
        print(f"  {n:>4}  {tag:<10} {reason}")
    never = len(never_models)
    print(f"structural share of never-answered: {struct}/{never} = {pct(struct, never):.1f}%")

    groups = {}
    for m in models:
        mid = m.get("id") or ""
        g = mid.split("/", 1)[0] if "/" in mid else "(none)"
        a, t = groups.get(g, (0, 0))
        groups[g] = (a + (1 if (m.get("ok") or 0) > 0 else 0), t + 1)
    print("\nupstreams by chat sample size (alive / sampled):")
    for g, (a, t) in sorted(groups.items(), key=lambda kv: -kv[1][1])[:8]:
        print(f"  {g:<24} {a:>3} / {t:<3}  {pct(a, t):.0f}%")
    return models, total, alive


def usage_stats(audit, models, log, max_age):
    now = time.time()
    evidence, _ = MON.read_usage(log, 0, float(max_age), now, audit.get("gateway") or "")
    ids = [m.get("id") for m in models]
    covered = [i for i in ids if i in evidence]
    alive = [i for i in covered if evidence[i]["state"] == "alive"]
    down = [i for i in covered if evidence[i]["state"] == "down"]
    print("\n== passive evidence from the gateway's usage log ==")
    print(f"log {log} (window {max_age}s): evidence for {len(evidence)} ids")
    print(f"catalogue covered {len(covered)}/{len(ids)} = {pct(len(covered), len(ids)):.1f}% "
          f"(alive {len(alive)}, down {len(down)})")
    print(f"models still needing an active probe: {len(ids) - len(covered)}")
    # Illustrative saving: traffic-proven models can be probed once a day instead
    # of every 4 hours (6 probes/day) -- 5 fewer probes per covered model per day.
    saved = len(covered) * 5
    print(f"probes/day saved if covered models are probed 1x/day instead of 4h: {saved}")


def lookup_stats(audit, models, base_url, timeout=15.0):
    base = base_url.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    by_verdict = {}
    codes = Counter()
    lat = []
    for m in models:
        mid = m.get("id") or ""
        path = "/".join(urllib.parse.quote(p, safe="") for p in mid.split("/"))
        req = urllib.request.Request(base + "/models/" + path,
                                     headers={"Accept": "application/json"})
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                code = r.status
                r.read()
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception:  # noqa: BLE001
            code = 0
        lat.append((time.monotonic() - t0) * 1000)
        codes[code] += 1
        by_verdict.setdefault(m.get("verdict") or "?", Counter())[code] += 1
    print("\n== zero-token existence lookup: GET /v1/models/{id} ==")
    print(f"{base} — {len(models)} models, no completions")
    print("status codes: " + ", ".join(f"{k}:{v}" for k, v in sorted(codes.items())))
    resolved = codes.get(404, 0)
    print(f"resolved without a completion (404 = definitely gone): {resolved}/{len(models)} "
          f"= {pct(resolved, len(models)):.1f}%")
    for verdict in sorted(by_verdict):
        c = by_verdict[verdict]
        print(f"  audit verdict {verdict:<10} " +
              ", ".join(f"{k}:{v}" for k, v in sorted(c.items())))
    if lat:
        lat.sort()
        print(f"lookup latency p50 {lat[len(lat) // 2]:.0f}ms  max {lat[-1]:.0f}ms")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--audit", default=os.path.join(ROOT, "audits", "magpie-2026-12.json"))
    ap.add_argument("--usage-log", default="", help="Magpie usage.jsonl (optional)")
    ap.add_argument("--usage-max-age", type=float, default=86400.0)
    ap.add_argument("--base-url", default="", help="run the zero-token /v1/models/{id} lookup test (optional)")
    args = ap.parse_args(argv)
    with open(args.audit, encoding="utf-8") as fh:
        audit = json.load(fh)
    models, total, alive = catalog_stats(audit)
    if args.usage_log:
        usage_stats(audit, models, args.usage_log, args.usage_max_age)
    if args.base_url:
        lookup_stats(audit, models, args.base_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
