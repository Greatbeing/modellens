#!/usr/bin/env python3
"""Generate the README badges we host ourselves.

Why not shields.io:

* ``img.shields.io`` is frequently slow or unreachable from mainland China, so
  a shields badge renders as a broken image for a large part of the audience —
  which looks exactly like "the download count is missing";
* shields caches every badge (``cache-control: max-age=43200`` for the PyPI
  downloads badge), so the number can be up to 12 hours old and there is no way
  to ask for a fresher one.

These badges are plain SVG files served from our own GitHub Pages, so they load
wherever the site loads, and they are as fresh as the last publish run
(``pages.yml`` runs them on a schedule).

    python make_badge.py --out .badges

Writes ``<out>/badges/``:

    version.svg        PyPI   v0.2.19
    downloads.svg      downloads   2.1k/month
    models-alive.svg   magpie models   60% alive      (newest audit, if any)
    python.svg / dependencies.svg / license.svg
    registry.svg / website.svg / magpie.svg            (static facts)
    badges.json        the raw numbers, for the site or any other consumer

Standard library only. The download figure comes from the public pypistats API
(PyPI publishes no download counts of its own). If that request fails the
previous ``badges.json`` is reused, so a network hiccup never replaces a good
number with an error.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import urllib.error
import urllib.request

PACKAGE = "modellens-mcp"
PYPISTATS = "https://pypistats.org/api/packages/{pkg}/recent"
CI_RUNS = ("https://api.github.com/repos/{repo}/actions/workflows/test.yml"
           "/runs?branch=main&per_page=1")
REPO = "Greatbeing/modellens"
LABEL_BG = "#0d1528"
LABEL_FG = "#cbd5e1"
FONT = "Verdana,Geneva,DejaVu Sans,sans-serif"

ACCENT = "#38bdf8"
VIOLET = "#8b5cf6"
TEAL = "#2dd4bf"
SLATE = "#64748b"

# Approximate advance widths of Verdana 11px, in px. Shields uses a real font
# metric table; an estimate keeps this file dependency free and only shifts a
# box edge by a pixel or two.
NARROW = set("ilj|.,:;'`!()[]{}")
WIDE = set("mwMW@")


def text_width(text: str, size: float = 11.0) -> float:
    total = 0.0
    for ch in str(text):
        if ch in NARROW:
            total += 4.0
        elif ch in WIDE:
            total += 9.5
        elif ch.isupper():
            total += 8.0
        elif ch.isdigit():
            total += 7.0
        else:
            total += 6.6
    return total * size / 11.0


def _esc(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def badge_svg(label: str, message: str, color: str) -> str:
    """A flat-square badge: dark label, coloured message, 20px tall."""
    pad = 6.0
    label_w = text_width(label) + 2 * pad
    msg_w = text_width(message) + 2 * pad
    total = label_w + msg_w
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total:.0f}" height="20" '
        f'role="img" aria-label="{_esc(label)}: {_esc(message)}">'
        f'<title>{_esc(label)}: {_esc(message)}</title>'
        f'<rect width="{label_w:.1f}" height="20" fill="{LABEL_BG}"/>'
        f'<rect x="{label_w:.1f}" width="{msg_w:.1f}" height="20" fill="{_esc(color)}"/>'
        f'<g fill="#fff" text-anchor="middle" '
        f'font-family="{FONT}" font-size="11">'
        f'<text x="{label_w / 2:.1f}" y="14" fill="{LABEL_FG}">{_esc(label)}</text>'
        f'<text x="{label_w + msg_w / 2:.1f}" y="14" font-weight="bold">{_esc(message)}</text>'
        "</g></svg>\n"
    )


def human(n) -> str:
    n = int(n)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def alive_color(pct: float) -> str:
    """Same buckets as make_api.badge_color, so the two never disagree."""
    if pct >= 90:
        return "#4ade80"
    if pct >= 75:
        return "#22c55e"
    if pct >= 60:
        return "#84cc16"
    if pct >= 40:
        return "#eab308"
    if pct >= 20:
        return "#f97316"
    return "#ef4444"


def fetch_recent(package: str = PACKAGE, timeout: float = 20.0) -> dict | None:
    req = urllib.request.Request(PYPISTATS.format(pkg=package),
                                 headers={"Accept": "application/json",
                                          "User-Agent": "modellens-badges"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"make_badge: downloads unavailable: {exc}", file=sys.stderr)
        return None
    recent = data.get("data") if isinstance(data, dict) else None
    if not isinstance(recent, dict):
        print("make_badge: unexpected pypistats payload", file=sys.stderr)
        return None
    return {k: int(recent.get(k) or 0) for k in ("last_day", "last_week", "last_month")}


def version_of(root: str) -> str:
    with open(os.path.join(root, "modellens.py"), encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("SERVER_VERSION"):
                return line.split("=", 1)[1].strip().strip("\"'")
    raise SystemExit("make_badge: SERVER_VERSION not found in modellens.py")


def newest_audit(root: str) -> dict | None:
    """The most recently generated audit, keyed by its own timestamp."""
    best = None
    for path in glob.glob(os.path.join(root, "audits", "*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                audit = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(audit, dict) or "summary" not in audit:
            continue
        if best is None or (audit.get("generated_at") or "") >= (best.get("generated_at") or ""):
            best = audit
    return best


def fetch_ci(repo: str = REPO, timeout: float = 20.0) -> str | None:
    """Latest `test.yml` conclusion on main: success / failure / pending."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "modellens-badges"}
    if token:
        # Unauthenticated requests from shared CI runner IPs hit the 60/hour
        # limit easily; the workflow passes its token so this stays reliable.
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        CI_RUNS.format(repo=repo),
        headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"make_badge: CI status unavailable: {exc}", file=sys.stderr)
        return None
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not runs:
        return None
    run = runs[0]
    conclusion = str(run.get("conclusion") or "")
    if not conclusion:
        return "pending" if run.get("status") in ("queued", "in_progress") else None
    return conclusion


def previous_numbers(out_dir: str) -> dict | None:
    try:
        with open(os.path.join(out_dir, "badges", "badges.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the README badges.")
    ap.add_argument("--out", default=".badges", help="site root to write badges/ into")
    ap.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--package", default=PACKAGE)
    args = ap.parse_args(argv)

    version = version_of(args.root)

    recent = fetch_recent(args.package)
    cached = previous_numbers(args.out) or {}
    if recent is None:
        recent = cached.get("downloads")
        downloads_source = "cached" if recent else "unavailable"
    else:
        downloads_source = "pypistats"

    files = {
        "version.svg": badge_svg("PyPI", "v" + version, ACCENT),
        # A failed fetch must not paint a red error badge: say what is true.
        "downloads.svg": badge_svg(
            "downloads",
            human(recent.get("last_month", 0)) + "/month" if recent else "see pypistats",
            VIOLET if recent else SLATE),
        "python.svg": badge_svg("Python", "3.9+", TEAL),
        "dependencies.svg": badge_svg("dependencies", "0", TEAL),
        "license.svg": badge_svg("license", "MIT", SLATE),
        "registry.svg": badge_svg("MCP Registry", "listed", VIOLET),
        "website.svg": badge_svg("website", "live", ACCENT),
        "magpie.svg": badge_svg("Magpie community", "tools-modellens", VIOLET),
    }

    ci = fetch_ci()
    if ci is None:
        ci = cached.get("ci")
        ci_source = "cached" if ci else "unavailable"
    else:
        ci_source = "github api"
    # GitHub's own vocabulary is "success"/"failure"; a badge reads better with
    # the words a person uses. An unknown state still gets a file: a missing
    # badge would render as a broken image, which is worse than "unknown".
    ci_text, ci_color = {
        "success": ("passing", "#22c55e"),
        "failure": ("failing", "#ef4444"),
        "cancelled": ("cancelled", "#eab308"),
        "pending": ("running", "#eab308"),
    }.get(ci or "", ("unknown", SLATE))
    files["tests.svg"] = badge_svg("tests", ci_text, ci_color)

    audit = newest_audit(args.root)
    alive = None
    if audit:
        summary = audit.get("summary") or {}
        try:
            alive = float(summary.get("alive_pct") or 0)
        except (TypeError, ValueError):
            alive = None
    if alive is not None:
        files["models-alive.svg"] = badge_svg(
            f"{audit.get('gateway') or 'gateway'} models",
            f"{alive:.0f}% alive", alive_color(alive))
    else:
        files["models-alive.svg"] = badge_svg("models", "no audit yet", SLATE)

    badge_dir = os.path.join(args.out, "badges")
    os.makedirs(badge_dir, exist_ok=True)
    for name, svg in files.items():
        with open(os.path.join(badge_dir, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(svg)

    payload = {
        "schema": "modellens/badges@1",
        "package": args.package,
        "version": version,
        "downloads": recent,
        "downloads_source": downloads_source,
        "models_alive_pct": alive,
        "models_alive_gateway": (audit or {}).get("gateway"),
        "ci": ci,
        "ci_source": ci_source,
    }
    with open(os.path.join(badge_dir, "badges.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"make_badge: v{version}, downloads {recent or 'n/a'} ({downloads_source}), "
          f"ci {ci or 'n/a'} ({ci_source}), "
          f"models alive {alive if alive is not None else 'n/a'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
