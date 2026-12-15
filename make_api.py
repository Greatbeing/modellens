#!/usr/bin/env python3
"""Turn published audits into the static API the gh-pages site serves.

Why a static API and not a server: nothing here needs to be dynamic. The audit
is already a file; publishing it as JSON at a stable URL is what lets another
project consume it (and lets a README embed a badge) without depending on our
uptime. One gateway down does not take the data offline.

Output, under <out>/api/:
  <gateway>.json        the latest audit for that gateway (schema modellens/audit@1)
  badge/<gateway>.json  shields.io endpoint payload: "60% alive"
  gateways.json         the index: every gateway, newest audit each

    python make_api.py --audits audits --out .deploy-tmp
"""
import argparse
import glob
import json
import os
import sys

INDEX_SCHEMA = "modellens/gateways@1"


def badge_color(alive_pct: float) -> str:
    """shields colour buckets, so the badge is readable at a glance."""
    if alive_pct >= 90:
        return "brightgreen"
    if alive_pct >= 75:
        return "green"
    if alive_pct >= 60:
        return "yellowgreen"
    if alive_pct >= 40:
        return "yellow"
    if alive_pct >= 20:
        return "orange"
    return "red"


def load_audits(audits_dir: str) -> dict:
    """Latest audit per gateway, keyed by the gateway name inside the file.

    Keyed by content, not filename: a file can be renamed, and two dated audits
    of the same gateway must collapse to one entry rather than duplicate it.
    """
    latest: dict[str, dict] = {}
    for path in sorted(glob.glob(os.path.join(audits_dir, "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                audit = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"make_api: skipping {path}: {exc}", file=sys.stderr)
            continue
        if not isinstance(audit, dict) or "summary" not in audit:
            print(f"make_api: skipping {path}: not an audit", file=sys.stderr)
            continue
        name = audit.get("gateway") or os.path.splitext(os.path.basename(path))[0]
        prev = latest.get(name)
        if prev is None or (audit.get("generated_at") or "") >= (prev.get("generated_at") or ""):
            latest[name] = audit
    return latest


def write_api(audits_dir: str, out_dir: str) -> dict:
    latest = load_audits(audits_dir)
    api_dir = os.path.join(out_dir, "api")
    badge_dir = os.path.join(api_dir, "badge")
    os.makedirs(badge_dir, exist_ok=True)

    index = []
    for name in sorted(latest):
        audit = latest[name]
        summary = audit["summary"]
        with open(os.path.join(api_dir, f"{name}.json"), "w", encoding="utf-8") as fh:
            json.dump(audit, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        alive_pct = summary.get("alive_pct") or 0.0
        badge = {
            "schemaVersion": 1,
            "label": f"{name} models",
            "message": f"{alive_pct:.0f}% alive",
            "color": badge_color(alive_pct),
        }
        with open(os.path.join(badge_dir, f"{name}.json"), "w", encoding="utf-8") as fh:
            json.dump(badge, fh, ensure_ascii=False)
            fh.write("\n")
        index.append({
            "gateway": name,
            "generated_at": audit.get("generated_at"),
            "advertised": summary.get("advertised"),
            "probed": summary.get("probed"),
            "passes": summary.get("passes"),
            "alive": summary.get("alive"),
            "alive_pct": alive_pct,
            "never": summary.get("never"),
            "audit_url": f"api/{name}.json",
            "badge_url": f"api/badge/{name}.json",
        })

    payload = {"schema": INDEX_SCHEMA, "gateways": index}
    with open(os.path.join(api_dir, "gateways.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audits", default="audits", help="directory of published audit JSON")
    ap.add_argument("--out", default=".deploy-tmp", help="site root to write api/ into")
    args = ap.parse_args()
    if not os.path.isdir(args.audits):
        print(f"make_api: no audits directory at {args.audits}", file=sys.stderr)
        return 1
    payload = write_api(args.audits, args.out)
    print(json.dumps({"gateways": [g["gateway"] for g in payload["gateways"]]}), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
