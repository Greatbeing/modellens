#!/usr/bin/env python3
"""Turn an audit history into a publishable report: a short finding, then the tables.

The tables come from modellens.build_audit() so a published report is exactly what
the CLI prints. The finding on top is computed from the same rows — no hand-written
numbers, and nothing that a reader could not re-derive by rerunning the audit.

    python make_report.py --data audit-history.json --config audit.json \
        --out audits/magpie-2026-12.md --title "Magpie, December 2026"
"""
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modellens as M  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="audit-history.json")
    ap.add_argument("--config", default="audit.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="Magpie")
    args = ap.parse_args()

    ctx = M.Context(args.config, args.data)
    ep = [e for e in ctx.endpoints if e.enabled][0]
    # The catalog at audit time — not a fresh discovery: gateways add and drop
    # models between the run and the write-up (this one went 359 -> 356 in 2h),
    # and the report must describe the set that was actually probed.
    rows = M.Store(args.data).rows
    models = sorted({r.get("model") for r in rows if r.get("model")})
    if not rows:
        sys.exit("no probe rows for this endpoint in " + args.data)

    per = collections.Counter(r["model"] for r in rows)
    passes = max(per.values())
    ok = collections.Counter(r["model"] for r in rows if r.get("ok"))
    never = [m for m in models if ok.get(m, 0) == 0]
    always = [m for m in models if ok.get(m, 0) == per.get(m, 1) and per.get(m, 0)]
    flaky = [m for m in models if 0 < ok.get(m, 0) < per.get(m, 0)]
    rate = len(ok) / len(models) * 100 if models else 0

    # Counted per MODEL (not per probe row: "92 bad requests" next to
    # "145 / 359" mixed two units in one table) and with the very same folding
    # the body table uses, so the two can never disagree. Duplicating that logic
    # here already produced "31 models" in the header and 32 in the table,
    # because the two tie-breaks differed.
    folded = M._audit_models(rows)
    fails = collections.Counter(m["fail"] for m in folded if m["fail"])

    lines = [
        f"# {args.title}: {len(models)} models advertised, "
        f"{rate:.0f}% answered at least once",
        "",
        f"{len(models)} models listed, {len(rows)} real completions "
        f"({passes} per model, sequential). "
        f"**{len(never)} models never answered a single request.**",
        "",
        "| | |",
        "| --- | --- |",
        f"| Never answered | {len(never)} / {len(models)} |",
        f"| Answered every pass | {len(always)} |",
        f"| Answered some passes only | {len(flaky)} |",
    ]
    if fails:
        top = ", ".join(f"{k}: {n} models" for k, n in fails.most_common(3))
        lines.append(f"| Most common failure | {top} |")
    lines += [
        "",
        "A model that never answers is the expensive failure: it is in the catalog,",
        "so clients route to it, and every request to it is a dead end.",
        "",
        "---",
        "",
        M.build_audit(ep.name, len(models), rows, workers=1),
        "",
    ]
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    # The machine-readable twin, written next to the prose. Everything downstream
    # (the gh-pages API, the badge, the dataset, LiteLLM) reads this, never the
    # markdown — parsing a table to get a success rate is how consumers break.
    json_out = os.path.splitext(args.out)[0] + ".json"
    with open(json_out, "w", encoding="utf-8") as fh:
        json.dump(M.build_audit_json(ep.name, len(models), rows),
                  fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(json.dumps({"models": len(models), "passes": passes, "never": len(never),
                      "always": len(always), "flaky": len(flaky),
                      "json": json_out}), file=sys.stderr)


if __name__ == "__main__":
    main()
