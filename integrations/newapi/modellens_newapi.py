#!/usr/bin/env python3
"""modellens-newapi — model-level health audit for a New API gateway.

New API's own 渠道健康 tests ONE model per channel: `channel.TestModel`, else
the channel's first model, else gpt-4o-mini. One model passing says nothing
about the other models on the same channel — on a real gateway 46 models shared
a channel with one alive. This walks every channel × every model the channel
claims and calls New API's own channel-test endpoint for each cell:

    GET {base}/api/channel/test/{channel_id}?model={model}

By default it is read-only: GET endpoints only (list channels, test one model).
With ``--apply-prune`` (which requires a second same-gateway audit via
``--confirm-audit`` and a backup), explicit model-level failures confirmed in
both audits are removed from the channel's model list via
``PUT /api/channel/``; ambiguous failures stay for review. ``--restore`` verifies
the gateway and channel model lists before putting the backup back. Requires a
New API admin access token (the same credential the admin console uses). See
README.md in this directory.

    modellens-newapi --base-url http://localhost:3000 --token $NEWAPI_ADMIN_TOKEN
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

try:
    import modellens as ml
except ImportError:  # running from a checkout without pip install
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    import modellens as ml

AUDIT_SCHEMA = "modellens/newapi-audit@1"
PRUNE_SCHEMA = "modellens/newapi-prune@1"
APPLY_SCHEMA = "modellens/newapi-apply@1"
BACKUP_SCHEMA = "modellens/newapi-prune-backup@1"
RESTORE_SCHEMA = "modellens/newapi-restore@1"


class NewAPIError(Exception):
    """A request to the New API admin API failed."""


class NewAPIClient:
    """Minimal client for the New API admin API (channel list + channel test)."""

    def __init__(self, base_url: str, token: str = "", timeout: float = 60.0,
                 user_id: str | int = ""):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = timeout
        self.user_id = str(user_id or "").strip()

    def _headers(self) -> dict:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        # New API releases before 1.0 required this alongside a dashboard access
        # token. Newer releases ignore it, so optional keeps both working.
        if self.user_id:
            headers["New-Api-User"] = self.user_id
        return headers

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        headers = self._headers()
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

    def _put(self, path: str, payload: dict) -> dict:
        url = self.base_url + path
        data = json.dumps(payload).encode("utf-8")
        headers = self._headers()
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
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

    def get_channel(self, channel_id: int) -> dict | None:
        """One channel as New API returns it (GET /api/channel/{id})."""
        body = self._get(f"/api/channel/{int(channel_id)}")
        if body.get("success") is False:
            return None
        data = body.get("data")
        return data if isinstance(data, dict) else None

    def update_channel_models(self, channel_id: int, models: list[str]) -> dict:
        """Replace one channel's model list through New API's admin API.

        The body is ONLY ``{"id": ..., "models": "a,b,c"}``. New API's update
        handler treats unknown/extra fields as sensitive and uses GORM's
        non-zero-field update, so a minimal body cannot touch the channel's key,
        base URL, settings or anything else — only the model list changes.
        """
        body = self._put("/api/channel/", {"id": int(channel_id), "models": ",".join(models)})
        if body.get("success") is False:
            raise NewAPIError("update channel: " + str(body.get("message") or "failed"))
        return body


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


def explicit_removal(result):
    """Whether a failed channel test explicitly says the model is gone.

    New API wraps upstream HTTP errors as e.g. ``bad response status code 404,
    message: The model `x` does not exist..., body: ...`` and, when the provider
    supplies one, passes its error code through (usually ``model_not_found``).
    Generic 404, permissions, billing, rate limits and transient errors stay
    review-only. A single 429, timeout or outage must never confirm deletion.
    """
    if not isinstance(result, dict) or result.get("ok"):
        return False
    raw_code = result.get("error_code")
    if raw_code is None:
        code = ""
    elif isinstance(raw_code, (str, int)) and not isinstance(raw_code, bool):
        code = str(raw_code).strip().lower()
    else:
        return False
    message = str(result.get("message") or "").strip().lower()
    ambiguous = ("rate limit", "too many requests", "429", "timeout", "timed out",
                 "deadline", "overloaded", "unauthorized", "forbidden",
                 "permission denied", "quota", "billing", "payment required")
    if any(marker in message for marker in ambiguous):
        return False
    if code in ("model_not_found", "model_removed"):
        return True
    if code and code not in ("404", "410", "bad_response_status_code"):
        return False
    if not message:
        return False
    explicit = ("model not found", "model removed", "model_not_found", "model_removed",
                "no such model", "does not exist or you do not have access")
    return (any(marker in message for marker in explicit)
            or bool(re.search(r"\bmodel\b.{0,160}\bdoes not exist\b", message)))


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
    for _ in range(passes):
        for pair in pairs:
            r = client.test_channel_model(pair["channel_id"], pair["model"])
            key = (pair["channel_id"], pair["model"])
            hit = next((x for x in results if (x["channel_id"], x["model"]) == key), None)
            if hit is None:
                hit = {"channel_id": pair["channel_id"], "channel": pair["channel"],
                       "model": pair["model"], "ok_count": 0, "n": 0,
                        "time": None, "message": "", "error_code": None, "removed_count": 0}
                results.append(hit)
            hit["n"] += 1
            hit["removed_count"] += int(explicit_removal(r))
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
                   "removed_count": p.get("removed_count", 0),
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


def confirmed_prune(audit, previous):
    """Require the same explicit model-level failure across two windows."""
    if (not isinstance(previous, dict) or previous.get('schema') != AUDIT_SCHEMA
            or previous.get('base_url') != audit['base_url']):
        raise ValueError('confirmation must be a New API audit of this gateway')
    before, now = (ml._parse_ts(d.get('generated_at')) for d in (previous, audit))
    if before is None or now is None or not 3600 <= now - before <= 7 * 86400:
        raise ValueError('confirmation must be 1 hour to 7 days older')

    def verified(doc):
        healthy = {p['channel_id'] for p in doc['pairs'] if p['ok_count'] > 0}
        return {(p['channel_id'], p['channel'], p['model']) for p in doc['pairs']
                if p['channel_id'] in healthy and p['ok_count'] == 0
                and p['n'] > 0 and p.get('removed_count') == p['n']}

    eligible = verified(previous) & verified(audit)
    result = prune_candidates({'pairs': [p for p in audit['pairs'] if
                               (p['channel_id'], p['channel'], p['model']) in eligible]})
    result.update(confirmed=True, base_url=audit['base_url'])
    return result


def apply_prune(client: NewAPIClient, prune: dict, *, dry_run: bool = True,
                backup_path: str = "", allow_empty: bool = False,
                stamp: str | None = None) -> dict:
    """Remove the prune candidates from each channel's model list.

    ``dry_run`` (default) reports what would change without writing anything.
    When applying, the current channel list is re-read first and only ids still
    present are removed — a model added after the audit is untouched. A backup
    of the old lists is written BEFORE the first update, so ``--restore`` can
    undo it.
    """
    if not dry_run and (prune.get('confirmed') is not True or
                        prune.get('base_url') != client.base_url or not backup_path):
        raise ValueError('applying requires a confirmed plan and backup path')
    stamp = stamp or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    fresh: dict[int, dict] = {}
    for ch in client.list_channels():
        if isinstance(ch, dict) and isinstance(ch.get("id"), int):
            fresh[ch["id"]] = ch

    plans: list[dict] = []
    for entry in prune.get("channels", []):
        cid = entry.get("channel_id")
        ch = fresh.get(cid)
        if ch is None or ch.get('name') != entry.get('name') or not channel_enabled(ch):
            plans.append({"channel_id": cid, "name": entry.get("name") or "",
                          "status": "skip", "reason": "channel not found"})
            continue
        current = channel_models(ch)
        dead = [m for m in entry.get("remove_models", []) if m in current]
        if not dead:
            plans.append({"channel_id": cid, "name": ch.get("name") or "",
                          "status": "skip", "reason": "models already changed since the audit"})
            continue
        after = [m for m in current if m not in dead]
        if not after and not allow_empty:
            plans.append({"channel_id": cid, "name": ch.get("name") or "",
                          "status": "skip",
                          "reason": "would empty the channel's model list "
                                    "(use --allow-empty-channel to allow)"})
            continue
        plans.append({"channel_id": cid, "name": ch.get("name") or "",
                      "status": "planned", "before": current, "after": after,
                      "remove": dead})

    report = {"schema": APPLY_SCHEMA, "generated_at": stamp,
              "dry_run": bool(dry_run), "channels": plans}
    if dry_run:
        return report

    backup = {"schema": BACKUP_SCHEMA, "generated_at": stamp, "base_url": client.base_url,
              "channels": [{"channel_id": p["channel_id"], "name": p["name"],
                            "before": p["before"], "after": p["after"]}
                           for p in plans if p["status"] == "planned"]}
    if backup_path and backup["channels"]:
        with open(backup_path, 'x', encoding='utf-8') as fh:
            json.dump(backup, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
    for p in plans:
        if p["status"] != "planned":
            continue
        try:
            live = client.get_channel(p['channel_id'])
            if (not live or live.get('name') != p['name'] or not channel_enabled(live)
                    or channel_models(live) != p['before']):
                raise NewAPIError('channel changed since backup')
            client.update_channel_models(p["channel_id"], p["after"])
            got = client.get_channel(p["channel_id"])
            if got is None or channel_models(got) != p["after"]:
                p["status"] = "failed"
                p["reason"] = "verification failed: channel models differ after update"
            else:
                p["status"] = "applied"
        except NewAPIError as exc:
            p["status"] = "failed"
            p["reason"] = str(exc)
    report["applied"] = sum(1 for p in plans if p["status"] == "applied")
    report["failed"] = sum(1 for p in plans if p["status"] == "failed")
    report["backup"] = backup_path or None
    return report


def restore_prune(client: NewAPIClient, backup: dict) -> dict:
    """Put the model lists from an apply-prune backup back."""
    if not isinstance(backup, dict) or backup.get('schema') != BACKUP_SCHEMA:
        raise NewAPIError('not a prune backup')
    if backup.get('base_url') != client.base_url:
        raise NewAPIError('backup belongs to another gateway or lacks gateway identity')
    entries = backup.get('channels')
    if not isinstance(entries, list) or not entries:
        raise NewAPIError('backup has no channel entries')
    for entry in entries:
        if (not isinstance(entry, dict) or type(entry.get('channel_id')) is not int
                or not isinstance(entry.get('name'), str) or not entry['name']
                or not isinstance(entry.get('before'), list)
                or not all(isinstance(m, str) for m in entry['before'])
                or not isinstance(entry.get('after'), list)
                or not all(isinstance(m, str) for m in entry['after'])):
            raise NewAPIError('invalid backup channel entry')
    out = []
    for entry in entries:
        cid = entry["channel_id"]
        before = entry["before"]
        after = entry["after"]
        try:
            current = client.get_channel(cid)
            if (not current or current.get('name') != entry['name'] or
                    channel_models(current) not in (after, before)):
                raise NewAPIError('channel changed since prune; review manually')
            client.update_channel_models(cid, list(before))
            got = client.get_channel(cid)
            ok = got is not None and channel_models(got) == list(before)
            out.append({"channel_id": cid, "name": entry["name"],
                        "status": "restored" if ok else "failed",
                        "reason": None if ok else "verification failed: channel models differ"})
        except NewAPIError as exc:
            out.append({"channel_id": cid, "name": entry["name"],
                        "status": "failed", "reason": str(exc)})
    return {"schema": RESTORE_SCHEMA, "channels": out,
            "restored": sum(1 for p in out if p["status"] == "restored"),
            "failed": sum(1 for p in out if p["status"] == "failed")}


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
    ap.add_argument("--user-id", default=os.environ.get("NEWAPI_USER_ID", ""),
                    help="dashboard user id sent as New-Api-User for older New API versions "
                         "(or NEWAPI_USER_ID); newer versions ignore it")
    ap.add_argument("--out", default="newapi-report.md", help="markdown report path")
    ap.add_argument("--json", dest="json_path", default="newapi-report.json",
                    help="JSON audit path")
    ap.add_argument("--prune-out", default="", help="write dry-run prune candidates here")
    ap.add_argument('--confirm-audit', help='same-gateway audit 1 hour to 7 days older')
    ap.add_argument("--passes", type=int, default=1, help="probes per pair (default 1)")
    ap.add_argument("--limit", type=int, default=0, help="max pairs to test (0 = all)")
    ap.add_argument("--channel-id", default="", help="only this channel id")
    ap.add_argument("--contains", default="", help="only models containing this substring")
    ap.add_argument("--include-disabled", action="store_true",
                    help="also test channels that are disabled (default: skip them)")
    ap.add_argument("--timeout", type=float, default=60.0, help="per-request timeout seconds")
    ap.add_argument("--apply-prune", action="store_true",
                    help="after the audit, REMOVE the dead models from each channel's model "
                         "list via New API's admin API (a backup is written first; without "
                         "this flag nothing is written)")
    ap.add_argument("--backup-out", default="",
                    help="rollback backup path for --apply-prune "
                         "(default: alongside --json as <name>.backup.json)")
    ap.add_argument("--allow-empty-channel", action="store_true",
                    help="let --apply-prune empty a channel whose every model is dead "
                         "(default: skip that channel)")
    ap.add_argument("--restore", default="",
                    help="restore channel model lists from a backup written by --apply-prune, "
                         "then exit (does not probe)")
    args = ap.parse_args(argv)

    base = args.base_url.rstrip("/")
    if not base:
        sys.stderr.write("modellens-newapi: --base-url is required (or NEWAPI_BASE_URL)\n")
        return 2

    previous = None
    if args.apply_prune and (not args.confirm_audit or args.restore):
        sys.stderr.write('modellens-newapi: --apply-prune requires --confirm-audit and no --restore\n')
        return 2
    if args.confirm_audit:
        try:
            with open(args.confirm_audit, encoding='utf-8-sig') as f:
                previous = json.load(f)
            paths = [args.confirm_audit, args.json_path, args.out, args.prune_out,
                     args.backup_out or os.path.splitext(args.json_path)[0] + '.backup.json',
                     os.path.splitext(args.json_path)[0] + '.apply.json']
            canonical = [os.path.normcase(os.path.realpath(p)) for p in paths if p]
            if len(set(canonical)) != len(canonical) or not isinstance(previous, dict):
                raise ValueError('use distinct input and output paths and a valid audit')
        except (OSError, ValueError) as exc:
            sys.stderr.write(f'modellens-newapi: {exc}\n')
            return 2
    client = NewAPIClient(base, token=args.token, timeout=args.timeout, user_id=args.user_id)

    if args.restore:
        try:
            with open(args.restore, encoding="utf-8") as fh:
                backup = json.load(fh)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"modellens-newapi: cannot read backup: {exc}\n")
            return 2
        if not isinstance(backup, dict) or backup.get("schema") != BACKUP_SCHEMA:
            sys.stderr.write("modellens-newapi: not a prune backup file\n")
            return 2
        try:
            result = restore_prune(client, backup)
        except NewAPIError as exc:
            sys.stderr.write(f"modellens-newapi: restore failed: {exc}\n")
            return 1
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        sys.stderr.write(
            f"modellens-newapi: restored {result['restored']} channels, "
            f"{result['failed']} failed\n")
        return 0 if result["failed"] == 0 else 1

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
    try:
        plan = confirmed_prune(audit, previous) if previous is not None else prune_candidates(audit)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        sys.stderr.write(f'modellens-newapi: invalid confirmation: {exc}\n')
        return 2
    _write(args.json_path, json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    _write(args.out, render_report(audit))
    if args.prune_out:
        _write(args.prune_out, json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    if args.apply_prune:
        # Re-read channels inside apply_prune, so only ids still present are removed.
        backup_path = args.backup_out or (os.path.splitext(args.json_path)[0] + ".backup.json")
        try:
            result = apply_prune(client, plan, dry_run=False, backup_path=backup_path,
                                 allow_empty=args.allow_empty_channel)
        except (OSError, NewAPIError, ValueError) as exc:
            sys.stderr.write(f'modellens-newapi: apply stopped: {exc}\n')
            return 1
        apply_path = os.path.splitext(args.json_path)[0] + ".apply.json"
        _write(apply_path, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        sys.stderr.write(
            f"modellens-newapi: applied prune: {result.get('applied', 0)} channels updated, "
            f"{result.get('failed', 0)} failed; backup -> {backup_path}; "
            f"report -> {apply_path}\n")
        if result.get("failed"):
            return 1
    s = audit["summary"]
    sys.stderr.write(
        f"modellens-newapi: {s['channels']} channels, {s['pairs']} pairs, "
        f"alive {s['alive']}, dead {s['dead']}, dead everywhere {s['models_dead_everywhere']} "
        f"-> {args.out}, {args.json_path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
