#!/usr/bin/env python3
"""Audit every model a gateway advertises, in resumable passes.

Why this exists instead of `--once audit`: the audit tool caps at 200 models
(PROBE_MAX_LIMIT) and builds its report from a single run, but a real gateway
advertises 359. This walks the whole catalog N passes deep, one model at a time
(concurrency was measured to cause self-inflicted 429s), appends every probe to
the normal history file so a crash resumes, and finally renders the report with
the very same build_audit() the CLI uses.

    python audit_catalog.py --config audit.json --data audit-history.json \
        --passes 5 --out report.md
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modellens as M  # noqa: E402


def done_counts(store):
    """How many probes each model already has in the history file."""
    counts = {}
    for row in store.rows:
        key = row.get("model")
        counts[key] = counts.get(key, 0) + 1
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="audit.json")
    ap.add_argument("--data", default="audit-history.json")
    ap.add_argument("--passes", type=int, default=5)
    ap.add_argument("--out", default="report.md")
    ap.add_argument("--endpoint", default="")
    ap.add_argument("--check-tools", action="store_true")
    args = ap.parse_args()

    ctx = M.Context(args.config, args.data)
    enabled = [ep for ep in ctx.endpoints if ep.enabled]
    if not enabled:
        sys.exit("no endpoints enabled in " + args.config)
    ep = next((e for e in enabled if e.name == args.endpoint), enabled[0]) \
        if args.endpoint else enabled[0]

    models = M.discover_models(ep)
    if not models:
        sys.exit("gateway advertises no models: " + (M._discovery_failure(ep) or "empty list"))
    advertised = len(models)
    store = M.Store(args.data)
    have = done_counts(store)

    print(f"{advertised} models advertised, {args.passes} passes each "
          f"= {advertised * args.passes} probes", file=sys.stderr)

    t0 = time.monotonic()
    probes = 0

    def render():
        """Write the report from whatever is in the history so far.

        Called after every pass: a run over a real catalog can take hours, and a
        crash at pass 4 must not throw away the coverage pass 1 already proved.
        """
        rows = M.Store(args.data).rows
        modelset = set(models)
        chosen = [r for r in rows if r.get("model") in modelset]
        report = M.build_audit(ep.name, advertised, chosen)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(report)
        got = len({r["model"] for r in chosen})
        print(f"  report -> {args.out} ({got}/{advertised} models, {len(chosen)} probes)",
              file=sys.stderr)

    # Interleave: every model gets its first probe before any gets a second, so
    # a rate-limit burst lands on one pass instead of the tail of the catalog.
    for p in range(1, args.passes + 1):
        for model in models:
            if have.get(model, 0) >= p:
                continue
            row = M._probe_one(ep, model, args.check_tools, True)
            store.append([row])
            probes += 1
            if probes % 25 == 0:
                rate = probes / max(1e-9, time.monotonic() - t0)
                left = (advertised * args.passes - probes) / rate if rate else 0
                print(f"  {probes} probes, {rate:.2f}/s, ~{left / 60:.0f} min left",
                      file=sys.stderr)
        render()

    rows = M.Store(args.data).rows
    chosen = [r for r in rows if r.get("model") in set(models)]
    print(f"\nwrote {args.out} ({len(chosen)} probes over {len(models)} models)", file=sys.stderr)
    print(json.dumps({"advertised": advertised, "probes": len(chosen)}), file=sys.stderr)


if __name__ == "__main__":
    main()
