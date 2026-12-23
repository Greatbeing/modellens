#!/usr/bin/env python3
"""Generate a LiteLLM model_list from a ModelLens audit.

LiteLLM health-checks the models you configured, so it tells you when one of
*your* entries breaks. It cannot tell you which of the 359 models a gateway
advertises are worth configuring in the first place — that is what an audit
answers. This turns an audit into a `model_list` that contains only models that
actually answered.

    modellens --config config.json --once audit --endpoint gw --passes 2 --json > audit.json
    python make_model_list.py --audit audit.json --base-url https://gw.example/v1 \\
        --api-key-env GATEWAY_API_KEY > litellm.yaml

Only stdlib: this must run anywhere, and the project it serves has no
dependencies either.
"""
import argparse
import json
import re
import sys

VERDICTS = ("reliable", "flaky", "down", "blocked")
CHECKS = ("chat", "visible", "exact", "stream", "complete", "tools", "json")


def parse_require(value) -> tuple:
    """Normalize --require (comma text or list); reject unknown check names."""
    if value is None:
        return ()
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("require must be check names (strings)")
            raw.extend(item.split(","))
    else:
        raise ValueError("require must be comma-separated check names")
    names = tuple(dict.fromkeys(part.strip().lower() for part in raw if part.strip()))
    unknown = [name for name in names if name not in CHECKS]
    if unknown:
        raise ValueError(f"unknown check(s): {', '.join(unknown)} "
                         f"(use {', '.join(CHECKS)})")
    return names


def check_passed(row: dict, name: str) -> bool:
    """New audits carry checks.<name>.last; old audits carry boolean fields.

    Old fields mean "at least one pass observed", not "the latest pass" —
    accept True only, and never infer chronology from them.
    """
    checks = row.get("checks")
    if isinstance(checks, dict):
        item = checks.get(name)
        if isinstance(item, dict) and "last" in item:
            return item.get("last") is True
    if name == "chat":
        return bool(row.get("ok"))
    return row.get(name + "_ok") is True


def load_audit(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        audit = json.load(handle)
    if not isinstance(audit, dict) or not isinstance(audit.get("models"), list):
        raise SystemExit(f"{path} is not a ModelLens audit (no models[])")
    return audit


def select_models(audit: dict, keep=("reliable", "flaky"), min_success=None,
                  exclude=None, require=()) -> list:
    """Models worth configuring, best-evidenced first.

    Sorted by `success_lower` — the 95% Wilson lower bound — so a model proven
    over several probes outranks one that answered a single lucky request.
    """
    pattern = re.compile(exclude) if exclude else None
    required = set(parse_require(require))
    chosen = []
    for row in audit["models"]:
        if not isinstance(row, dict):
            continue
        model_id = row.get("id")
        if not isinstance(model_id, str):
            continue
        if row.get("verdict") not in keep:
            continue
        if required and not all(check_passed(row, k) for k in required | {"chat"}):
            continue
        if min_success is not None:
            bound = row.get("success_lower")
            if bound is None or bound < min_success:
                continue
        if pattern and pattern.search(model_id):
            continue
        chosen.append(row)
    chosen.sort(key=lambda r: (-(r.get("success_lower") or 0.0), r["id"]))
    return chosen


def render(rows: list, base_url: str, api_key_env: str, prefix: str = "openai/") -> str:
    """LiteLLM config fragment: YAML by hand, so no PyYAML dependency."""
    lines = [
        "# Generated from a ModelLens audit — models that answered a real request.",
        "# Regenerate rather than editing: an audit is a snapshot, this file ages.",
        "model_list:",
    ]
    if not rows:
        lines.append("  []  # nothing survived the filter; check --keep/--min-success")
        return "\n".join(lines) + "\n"
    for row in rows:
        model_id = row["id"]
        lines.append(f"  - model_name: {json.dumps(model_id)}")
        lines.append("    litellm_params:")
        lines.append(f"      model: {json.dumps(prefix + model_id)}")
        lines.append(f"      api_base: {json.dumps(base_url)}")
        if api_key_env:
            lines.append(f"      api_key: {json.dumps('os.environ/' + api_key_env)}")
        note = row.get("verdict")
        if row.get("low_evidence"):
            note += ", low evidence"
        lines.append(f"      # ModelLens: {note}, "
                     f"success_lower={row.get('success_lower')}, "
                     f"median_ms={row.get('median_ms')}")
    return "\n".join(lines) + "\n"


def main() -> int:
    # Config files go to stdout and get redirected into a file. A Windows
    # console code page would encode the non-ASCII comments as invalid UTF-8
    # and the result is unparseable YAML — observed, so pin the encoding.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--audit", required=True, help="audit JSON from `modellens --once audit --json`")
    ap.add_argument("--base-url", required=True, help="gateway base URL, e.g. https://gw.example/v1")
    ap.add_argument("--api-key-env", default="", help="env var LiteLLM reads the key from")
    ap.add_argument("--keep", default="reliable,flaky",
                    help="verdicts to keep (default reliable,flaky; 'reliable' is strict)")
    ap.add_argument("--min-success", type=float, default=None,
                    help="drop models whose success_lower is below this percent")
    ap.add_argument("--exclude", default=None, help="regex of model ids to skip")
    ap.add_argument("--prefix", default="openai/",
                    help="LiteLLM provider prefix (default openai/ for OpenAI-compatible)")
    ap.add_argument("--limit", type=int, default=None, help="keep at most N models")
    ap.add_argument('--require', default='', help='comma-separated required checks, e.g. stream,tools')
    args = ap.parse_args()

    keep = tuple(k.strip() for k in args.keep.split(",") if k.strip())
    unknown = [k for k in keep if k not in VERDICTS]
    if unknown:
        raise SystemExit(f"unknown verdict(s): {', '.join(unknown)} (use {', '.join(VERDICTS)})")
    try:
        require = parse_require(args.require)
    except ValueError as exc:
        raise SystemExit(f"invalid --require: {exc}") from exc

    audit = load_audit(args.audit)
    rows = select_models(audit, keep=keep, min_success=args.min_success,
                         exclude=args.exclude, require=require)
    if args.limit is not None:
        rows = rows[:args.limit]
    sys.stdout.write(render(rows, args.base_url, args.api_key_env, args.prefix))
    summary = audit.get("summary") or {}
    print(f"# {len(rows)} of {summary.get('probed', '?')} probed models kept "
          f"(gateway advertises {summary.get('advertised', '?')})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
