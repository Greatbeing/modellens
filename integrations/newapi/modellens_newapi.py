#!/usr/bin/env python3
"""modellens-newapi — model-level health audit for a New API gateway.

New API's own 渠道健康 tests ONE model per channel: `channel.TestModel`, else
the channel's first model, else gpt-4o-mini. One model passing says nothing
about the other models on the same channel — on a real gateway 46 models shared
a channel with one alive. This walks every channel × every model the channel
claims and calls New API's own channel-test endpoint for each cell:

    GET {base}/api/channel/test/{channel_id}?model={model}

Read-only: it only calls GET endpoints (list channels, test one model).
Requires a New API admin access token (the same credential the admin console
uses). See README.md in this directory.

    modellens-newapi --base-url http://localhost:3000 --token $NEWAPI_ADMIN_TOKEN
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import modellens as ml
except ImportError:  # running from a checkout without pip install
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    import modellens as ml

AUDIT_SCHEMA = "modellens/newapi-audit@1"
PRUNE_SCHEMA = "modellens/newapi-prune@1"


class NewAPIError(Exception):
    """A request to the New API admin API failed."""


class NewAPIClient:
    """Minimal client for the New API admin API (channel list + channel test)."""

    def __init__(self, base_url: str, token: str = "", timeout: float = 60.0):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = timeout

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read()[:200].decode("utf-8", "replace")
            except Exception:
                pass
            raise NewAPIError(f"HTTP {exc.code} from {path}: {detail}") from None
        except Exception as exc:  # noqa: BLE001
            raise NewAPIError(f"request to {path} failed: {exc}") from None
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise NewAPIError(f"non-JSON response from {path}: {raw[:200]!r}") from None
        if not isinstance(body, dict):
            raise NewAPIError(f"unexpected response from {path}: {type(body).__name__}")
        return body

    def list_channels(self) -> list[dict]:
        """Every channel in the instance (paged through the admin API)."""
        out: list[dict] = []
        page = 1
        page_size = 100
        while True:
            body = self._get("/api/channel/", {"p": page, "page_size": page_size})
            if body.get("success") is False:
                raise NewAPIError("list channels: " + str(body.get("message") or "failed"))
            data = body.get("data")
            if isinstance(data, dict):
                items = data.get("items") or []
                total = data.get("total")
                got_page_size = data.get("page_size") or page_size
            elif isinstance(data, list):
                items = data
                total = None
                got_page_size = page_size
            else:
                items = []
                total = None
                got_page_size = page_size
            out.extend(x for x in items if isinstance(x, dict))
            if not items:
                break
            if total is not None:
                if len(out) >= int(total):
                    break
            elif len(items) < int(got_page_size or page_size):
                break
            page += 1
        return out

    def test_channel_model(self, channel_id: int, model: str) -> dict:
        """Run New API's own channel test for one model.

        Returns the parsed response: {ok, time, message, error_code}.
        """
        body = self._get(f"/api/channel/test/{int(channel_id)}", {"model": model})
        ok = bool(body.get("success"))
        return {
            "ok": ok,
            "time": body.get("time"),
            "message": (str(body.get("message") or ""))[:500],
            "error_code": body.get("error_code"),
        }


def channel_models(channel: dict) -> list[str]:
    """The model ids a channel claims. New API stores them comma-separated."""
    raw = channel.get("models")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return []


def channel_enabled(channel: dict) -> bool:
    """New API channel status: 1 = enabled; 2 = manually disabled; 3 = auto disabled."""
    try:
        return int(channel.get("status", 1)) == 1
    except (TypeError, ValueError):
        return True


def classify_failure(message: str, error_code: str | None = None) -> str:
    """Short bucket for a New API test failure message."""
    msg = (message or "").lower()
    for code in ("401", "403", "404", "429", "402"):
        if code in msg:
            return f"HTTP {code}"
    if any(w in msg for w in ("timeout", "timed out", "deadline")):
        return "timeout"
    if "overloaded" in msg or "rate limit" in msg:
        return "rate limit"
    if error_code:
        return str(error_code)
    return (message or "unknown")[:60]


def _round(v, nd=1):
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def probe_pairs(client: NewAPIClient, channels: list[dict], passes: int = 1,
                workers: int = 1, limit: int | None = None) -> list[dict]:
    """Test every (channel, model) pair ``passes`` times. Sequential by default."""
    pairs: list[dict] = []
    for ch in channels:
        for model in channel_models(ch):
            pairs.append({"channel_id": ch.get("id"), "channel": ch.get("name") or "",
                          "model": model})
    if limit is not None:
        pairs = pairs[:limit]

    results: list[dict] = []
    for p in range(passes):
        for pair in pairs:
            r = client.test_channel_model(pair["channel_id"], pair["model"])
            key = (pair["channel_id"], pair["model"])
            hit = next((x for x in results if (x["channel_id"], x["model"]) == key), None)
            if hit is None:
                hit = {"channel_id": pair["channel_id"], "channel": pair["channel"],
                       "model": pair["model"], "ok_count": 0, "n": 0,
                       "time": None, "message": "", "error_code": None}
                results.append(hit)
            hit["n"] += 1
            if r["ok"]:
                hit["ok_count"] += 1
            if not r["ok"] and not hit["message"]:
                hit["message"] = r["message"]
                hit["error_code"] = r.get("error_code")
            if r.get("time") is not None:
                hit["time"] = r["time"]
    return results


def build_audit(base_url: str, channels: list[dict], pairs: list[dict],
                generated_at: str | None = None) -> dict:
    """Aggregate pair results into the newapi-audit document."""
    generated_at = generated_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    enabled = [c for c in channels if channel_enabled(c)]

    alive = sum(1 for p in pairs if p["ok_count"] > 0)
    models = {}
    for p in pairs:
        m = models.setdefault(p["model"], {"id": p["model"], "pairs": 0, "alive_channels": 0})
        m["pairs"] += 1
        if p["ok_count"] > 0:
            m["alive_channels"] += 1
    for m in models.values():
        m["dead_everywhere"] = m["alive_channels"] == 0
        m["only_one_channel"] = m["alive_channels"] == 1 and m["pairs"] > 1

    ch_out = []
    for c in channels:
        cid = c.get("id")
        cp = [p for p in pairs if p["channel_id"] == cid]
        ch_out.append({
            "id": cid, "name": c.get("name") or "", "status": c.get("status", 1),
            "enabled": channel_enabled(c), "group": c.get("group") or "",
            "models": len(channel_models(c)), "tested": len(cp),
            "alive": sum(1 for p in cp if p["ok_count"] > 0),
            "dead": sum(1 for p in cp if p["ok_count"] == 0),
        })

    return {
        "schema": AUDIT_SCHEMA,
        "base_url": base_url,
        "generated_at": generated_at,
        "summary": {
            "channels": len(channels),
            "channels_enabled": len(enabled),
            "pairs": len(pairs),
            "alive": alive,
            "dead": len(pairs) - alive,
            "models": len(models),
            "models_dead_everywhere": sum(1 for m in models.values() if m["dead_everywhere"]),
            "models_only_one_channel": sum(1 for m in models.values() if m["only_one_channel"]),
        },
        "channels": ch_out,
        "models": sorted(models.values(), key=lambda m: (-m["dead_everywhere"], m["id"])),
        "pairs": [{"channel_id": p["channel_id"], "channel": p["channel"], "model": p["model"],
                   "n": p["n"], "ok_count": p["ok_count"],
                   "verdict": ("reliable" if p["ok_count"] == p["n"] else
                               "flaky" if p["ok_count"] > 0 else "down"),
                   "success_lower": _round(ml.wilson_lower(p["ok_count"], p["n"]) * 100),
                   "time": _round(p.get("time"), 3),
                   "message": p.get("message", ""), "error_code": p.get("error_code")}
                  for p in pairs],
    }


def prune_candidates(audit: dict) -> dict:
    """Models that produced zero successes on a channel: candidates to remove
    from that channel's model list (dry run only — nothing is written)."""
    dead: dict[int, list[str]] = {}
    names: dict[int, str] = {}
    for p in audit["pairs"]:
        if p["ok_count"] == 0:
            dead.setdefault(p["channel_id"], []).append(p["model"])
            names[p["channel_id"]] = p["channel"]
    return {"schema": PRUNE_SCHEMA, "channels": [
        {"channel_id": cid, "name": names.get(cid, ""), "remove_models": sorted(ms)}
        for cid, ms in dead.items()
    ]}


def render_report(audit: dict) -> str:
    s = audit["summary"]
    lines = [f"# New API model-level health — {audit['base_url']}", "",
             f"_Generated {audit['generated_at']} · {s['channels']} channels "
             f"({s['channels_enabled']} enabled) · {s['pairs']} channel×model pairs tested_", "",
             "## Summary", "", "| | |", "| --- | --- |",
             f"| Channels | {s['channels']} |",
             f"| Enabled channels | {s['channels_enabled']} |",
             f"| Channel × model pairs | {s['pairs']} |",
             f"| **Alive** | **{s['alive']}** |",
             f"| Dead | {s['dead']} |",
             f"| Distinct models | {s['models']} |",
             f"| Models dead on every channel | {s['models_dead_everywhere']} |",
             f"| Models alive on only one channel | {s['models_only_one_channel']} |", ""]

    bad = sorted([c for c in audit["channels"] if c["dead"]], key=lambda c: -c["dead"])[:15]
    if bad:
        lines += ["## Channels with dead models", "",
                  "| channel | id | models | alive | dead |", "| --- | --- | --- | --- | --- |"]
        for c in bad:
            lines.append(f"| {c['name']} | {c['id']} | {c['models']} | {c['alive']} | {c['dead']} |")
        lines.append("")

    de = [m for m in audit["models"] if m["dead_everywhere"]]
    if de:
        lines += ["## Models dead on every channel", ""] + [f"- `{m['id']}`" for m in de] + [""]

    one = [m for m in audit["models"] if m["only_one_channel"]]
    if one:
        lines += ["## Models alive on only one channel", ""] + [f"- `{m['id']}`" for m in one] + [""]

    lines += ["## Method", "",
              "Each row is New API's own channel test for that exact model "
              "(`GET /api/channel/test/{id}?model=<model>`) — the same check the admin "
              "console runs. New API's periodic 渠道健康 test uses ONE test model per "
              "channel, so it cannot see a channel whose test model works while other "
              "models on it are dead.", ""]
    return "\n".join(lines)


def _write(path: str, text: str):
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="modellens-newapi",
        description="Model-level health audit for a New API gateway (via its admin API).")
    ap.add_argument("--base-url", default=os.environ.get("NEWAPI_BASE_URL", ""),
                    help="New API origin, e.g. http://localhost:3000")
    ap.add_argument("--token", default=os.environ.get("NEWAPI_ADMIN_TOKEN", ""),
                    help="New API admin access token")
    ap.add_argument("--out", default="newapi-report.md", help="markdown report path")
    ap.add_argument("--json", dest="json_path", default="newapi-report.json",
                    help="JSON audit path")
    ap.add_argument("--prune-out", default="", help="write dry-run prune candidates here")
    ap.add_argument("--passes", type=int, default=1, help="probes per pair (default 1)")
    ap.add_argument("--limit", type=int, default=0, help="max pairs to test (0 = all)")
    ap.add_argument("--channel-id", default="", help="only this channel id")
    ap.add_argument("--contains", default="", help="only models containing this substring")
    ap.add_argument("--include-disabled", action="store_true",
                    help="also test channels that are disabled (default: skip them)")
    ap.add_argument("--timeout", type=float, default=60.0, help="per-request timeout seconds")
    args = ap.parse_args(argv)

    base = args.base_url.rstrip("/")
    if not base:
        sys.stderr.write("modellens-newapi: --base-url is required (or NEWAPI_BASE_URL)\n")
        return 2

    client = NewAPIClient(base, token=args.token, timeout=args.timeout)
    try:
        channels = client.list_channels()
    except NewAPIError as exc:
        sys.stderr.write(f"modellens-newapi: {exc}\n")
        return 1
    if args.channel_id:
        channels = [c for c in channels if str(c.get("id")) == args.channel_id]
    if not args.include_disabled:
        channels = [c for c in channels if channel_enabled(c)]
    if args.contains:
        low = args.contains.lower()
        channels = [dict(c, models=",".join(m for m in channel_models(c) if low in m.lower()))
                    for c in channels]
        channels = [c for c in channels if channel_models(c)]

    if not channels:
        sys.stderr.write("modellens-newapi: no channels matched\n")
        return 1

    pairs = probe_pairs(client, channels, passes=max(1, args.passes),
                        limit=(args.limit or None))
    audit = build_audit(base, channels, pairs)
    _write(args.json_path, json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    _write(args.out, render_report(audit))
    if args.prune_out:
        _write(args.prune_out, json.dumps(prune_candidates(audit), ensure_ascii=False, indent=2) + "\n")
    s = audit["summary"]
    sys.stderr.write(
        f"modellens-newapi: {s['channels']} channels, {s['pairs']} pairs, "
        f"alive {s['alive']}, dead {s['dead']}, dead everywhere {s['models_dead_everywhere']} "
        f"-> {args.out}, {args.json_path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
