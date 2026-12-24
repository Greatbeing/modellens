#!/usr/bin/env python3
"""modellens_monitor.py — keep model status current with an active probe.

`audit` answers "how healthy is this gateway right now" in one pass and stops.
This stays running: it probes the models that are due, lets the cadence adapt
to what it finds (a model that answers is re-checked sooner than one that is
down), and writes a live status file a person or another tool can read.

    modellens-monitor --config config.json --data history.json --status status.json

The probe is the same real completion `probe` uses — no synthetic health score.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import modellens as ml

STATUS_SCHEMA = "modellens/status@1"
STATE_ALIVE = "alive"
STATE_DOWN = "down"
STATE_UNKNOWN = "unknown"
KEEP_CATALOG_EVENTS = 100

# A failure that will not fix itself: the model was removed, needs a paid plan,
# the key lacks permission, or it refuses chat completions outright (image and
# embedding models answer 400 to a chat probe forever). Re-probing these every
# down_interval burns quota to learn nothing — on the gateways measured, 72% and
# 85% of the down models were in this group.
STRUCTURAL_STATUSES = frozenset({400, 402, 403, 404, 410})

# How often a model proven by real traffic is re-probed.
#
# The two halves of the tool read liveness differently. The monitor merges
# passive evidence into status.json, but ``modellens.build_ranking`` (which
# ``recommend`` and the proxy both score from) reads only the probe history
# store, and passive evidence is never appended there: it is a derived, bounded
# map of the newest sample per model, not a log of probes. So a traffic-proven
# model still needs a real probe row dated inside ``ml.STALE_AFTER_HOURS`` to
# stay routable. Against the old 24h default and a 6h bar, such a model had
# routable evidence for 6 hours out of every 24. Half the bar keeps it routable
# continuously, with a full interval of margin for a slow or stalled pass.
USAGE_INTERVAL = ml.STALE_AFTER_HOURS * 3600.0 / 2.0

# --probe deadline per model. The flat ml.PROBE_TIMEOUT (90 s) is what a hung
# model costs; on the local 1084-row history 27 timeout rows were 2340 s — a
# third of all probe time. A model that has answered in ~2 s does not need 90 s
# to tell us it is hung again. This is opt-in (--adaptive-timeout): a model
# can be slow-and-working (1.4 % of recorded successes were slower than a
# 3×p95 deadline), so by default the deadline stays 90 s and no classification
# can change. `adaptive_timeout()` only proposes a deadline; the caller opts in.
ADAPTIVE_TIMEOUT_FLOOR = 15.0
ADAPTIVE_TIMEOUT_FACTOR = 3.0
ADAPTIVE_TIMEOUT_DEFAULT = 30.0
ADAPTIVE_TIMEOUT_WINDOW = 50


def adaptive_timeout(rows: list[dict], floor: float = ADAPTIVE_TIMEOUT_FLOOR,
                     factor: float = ADAPTIVE_TIMEOUT_FACTOR,
                     default: float = ADAPTIVE_TIMEOUT_DEFAULT,
                     cap: float = ml.PROBE_TIMEOUT,
                     window: int = ADAPTIVE_TIMEOUT_WINDOW) -> float:
    """Probe deadline (seconds) for one model, from its own success history.

    Uses the 95th percentile of the last ``window`` successful latencies —
    scaled by ``factor`` with a floor — so a fast model gets a short deadline
    while a model that has legitimately taken 40 s keeps a long one. No
    success on record falls back to ``default``. Never above ``cap``.
    """
    lat = [r["latency_ms"] for r in rows
           if r.get("ok") and isinstance(r.get("latency_ms"), (int, float))
           and not isinstance(r.get("latency_ms"), bool)]
    if not lat:
        return float(default)
    lat = sorted(lat[-window:])
    p95 = lat[min(len(lat) - 1, int(round(len(lat) * 0.95)))]
    return max(float(floor), min(float(cap), factor * float(p95) / 1000.0))


def _now_iso(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


# Magpie's usage log records every served request. Reading it costs nothing: a
# model that just answered a real user request is proven alive without a probe.
# `err_type` values that name the HTTP status are used as-is; the rest are
# mapped so they land in the same failure buckets as active probes.
USAGE_STATUS_BY_ERR = {
    "arrearage": 402,
    "permission_error": 403,
    "authentication_error": 401,
    "not_found_error": 404,
    "rate_limit_error": 429,
    "insufficient_quota": 429,
    "invalid_request_error": 400,
    "overloaded_error": 503,
    "service_unavailable": 503,
}


def _usage_status(obj: dict) -> int | None:
    """HTTP-ish status for one usage entry, or None to ignore the entry."""
    etype = str(obj.get("err_type") or "").strip().lower()
    err = str(obj.get("err") or "").strip()
    stop = str(obj.get("stop") or "").lower()
    # A client cancellation says nothing about the model: neither alive nor dead.
    if "cancel" in etype or "cancel" in stop:
        return None
    try:
        status = int(obj.get("status"))
    except (TypeError, ValueError):
        status = None
    if not err and (status in (None, 200)):
        return 200
    # err_type is more specific than the status: Magpie reports an upstream
    # "Arrearage" as HTTP 400, but it is an account/payment problem, not a
    # request the model rejected. Map the type first, then fall back.
    if etype.isdigit():
        return int(etype)
    if etype in USAGE_STATUS_BY_ERR:
        return USAGE_STATUS_BY_ERR[etype]
    if status is not None and status >= 400:
        return status
    if "rate limit" in err.lower() or "quota" in err.lower():
        return 429
    return 500 if err else 200


def read_usage(path: str, offset: int, max_age_s: float, now: float,
               endpoint: str) -> tuple[dict, int]:
    """Tail a Magpie usage log into passive evidence, model -> latest sample.

    Returns the evidence map and the byte offset to resume from. Only the newest
    sample per model is kept, so the result is bounded by the catalogue size and
    the history store is never flooded with log rows.

    Probe traffic is not passive evidence. ModelLens's own active probes are
    ordinary HTTP requests to Magpie and appear in the same usage log
    (agent ``Python-urllib``); Magpie's own provider tests and model-list
    requests appear too (agent ``magpie`` / source ``probe``). Counting them
    would let a probe certify itself as "real traffic" and inflate coverage
    hundreds of times over. Those rows are skipped; everything a real client
    sent (dsh, claude, opencode, hermes, …) is still evidence.

    The catalogue id has to be reconstructed from what the log records.
    Measured on a 511-model gateway (61k rows): ``model`` alone matches **zero**
    catalogue ids because Magpie logs the bare served name, and ``req`` only
    matches when the client addressed the model directly — a request through a
    routing group logs ``req: "group/auto-…"``, so the group id would take the
    evidence and the model that actually answered would get none. ``provider``
    + ``model`` reconstructs the real id: it matched 10,414 rows where ``req``
    matched 5,177, and it recovered 24 catalogue ids that ``req`` alone missed.
    All three shapes are used, so a call counts for whatever ids it names.
    """
    evidence: dict[str, dict] = {}
    try:
        size = os.path.getsize(path)
    except OSError:
        return evidence, 0
    if offset > size:          # the log was rotated or truncated
        offset = 0
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            while True:
                raw = fh.readline()
                if not raw:
                    break
                offset = fh.tell()
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if is_synthetic_usage(obj):
                    continue
                ts = _parse_offset_ts(obj.get("t"))
                if ts is None or now - ts > max_age_s:
                    continue
                status = _usage_status(obj)
                if status is None:
                    continue
                # `req` is what the client asked for (a routing group or a
                # provider/model id); `provider` + `model` is what actually
                # served it, which is the id the catalogue lists even when the
                # client asked for a routing group. Only ids of the form the
                # catalogue uses ("provider/model" or "group/x") are kept; a
                # bare served name would never match and would just pad the
                # evidence map with phantom entries.
                req = str(obj.get("req") or "").strip()
                model = str(obj.get("model") or "").strip()
                provider = str(obj.get("provider") or "").strip()
                ids = {req} if "/" in req else set()
                if provider and model:
                    ids.add(provider + "/" + model)
                elif "/" in model:
                    # No provider recorded: the served name is the only thing
                    # that can name the model. Do not do this when a provider
                    # exists — a model whose own name contains a slash
                    # ("deepseek-ai/DeepSeek-V4.1-Flash-1214") would then be
                    # added without its provider prefix and never match the
                    # catalogue, padding the map with phantom ids.
                    ids.add(model)
                ok = status == 200
                for model in ids:
                    if not model:
                        continue
                    prev = evidence.get(model)
                    if prev is not None and prev["probed_ts"] >= ts:
                        continue
                    evidence[model] = {
                        "state": STATE_ALIVE if ok else STATE_DOWN,
                        "status": status,
                        "fail": None if ok else ml._failure_class({"status": status}),
                        "latency_ms": obj.get("ms") if ok else None,
                        "ttft_ms": obj.get("ttft_ms") if ok else None,
                        "probed_at": _now_iso(ts),
                        "probed_ts": ts,
                        "source": "usage",
                    }
    except OSError:
        pass
    return evidence, offset


# Magpie derives the log's `agent` field from the request's User-Agent, falling
# back to the executable name when there is none. That makes our own probes
# arrive under names that cannot be enumerated in advance: `Python-urllib`
# (urllib's default), `modellens` (our own UA since 0.2.19) and
# `simple-launcher-executable` (pip's console-script launcher, before 0.2.19).
# Matching a prefix, not just a fixed list, is what stops a probe from
# certifying itself as real traffic under a name nobody predicted.
SYNTHETIC_USAGE_AGENT_PREFIXES = ("modellens",)
SYNTHETIC_USAGE_AGENTS = frozenset({"python-urllib", "magpie", "simple-launcher-executable"})
SYNTHETIC_USAGE_SOURCES = frozenset({"probe", "search"})
SYNTHETIC_USAGE_KINDS = frozenset({"provider_test", "model_list", "api_detect", "auto_mode_check_inferred"})


def is_synthetic_usage(obj: dict) -> bool:
    """Rows in Magpie's usage log that ModelLens/Magpie generated themselves."""
    agent = str(obj.get("agent") or "").strip().lower()
    if agent in SYNTHETIC_USAGE_AGENTS or agent.startswith(SYNTHETIC_USAGE_AGENT_PREFIXES):
        return True
    source = str(obj.get("source") or "").strip().lower()
    if source in SYNTHETIC_USAGE_SOURCES:
        return True
    kind = str(obj.get("kind") or "").strip().lower()
    return kind in SYNTHETIC_USAGE_KINDS


def _parse_offset_ts(value) -> float | None:
    """Parse an ISO-8601 timestamp that carries an offset (usage log format)."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    if "." in text:
        head, _, tail = text.partition(".")
        i = 0
        while i < len(tail) and tail[i].isdigit():
            i += 1
        text = f"{head}.{tail[:i][:6]}{tail[i:]}"
    try:
        return datetime.datetime.fromisoformat(text).timestamp()
    except (ValueError, TypeError):
        return None


def merge_passive(states: dict, evidence: dict) -> dict:
    """Let a newer passive sample win over an older active probe, per model."""
    merged = dict(states)
    for model, ev in evidence.items():
        cur = merged.get(model)
        if cur is not None and (cur.get("probed_ts") or 0.0) >= ev["probed_ts"]:
            continue
        entry = dict(ev)
        if cur is not None:
            # Keep the last time it was seen working, across both sources.
            entry["last_ok_at"] = (ev["probed_at"] if ev["state"] == STATE_ALIVE
                                   else cur.get("last_ok_at"))
        else:
            entry["last_ok_at"] = ev["probed_at"] if ev["state"] == STATE_ALIVE else None
        merged[model] = entry
    return merged


def derive_states(rows: list[dict], endpoint: str) -> dict:
    """Fold probe rows into one current-state record per model.

    The newest row for a model decides its state. ``last_ok_at`` is kept
    separately: "when did it last work" is what shows a recovery even after a
    failure row has become the latest one.
    """
    states: dict[str, dict] = {}
    for row in sorted(rows, key=lambda r: r.get("probed_at") or ""):
        if row.get("endpoint") != endpoint:
            continue
        model = row.get("model")
        if not isinstance(model, str) or not model:
            continue
        ts = ml._parse_ts(row.get("probed_at"))
        ts_val = ts if ts is not None else 0.0
        prev = states.get(model)
        # A Cloudflare 1010 "browser's signature" rejection is about *our*
        # probe client, not the model. It must not overwrite a good state with
        # "down". Remember when the client was rejected so pick_due can back
        # off instead of retrying the same blocked ids every pass and starving
        # the rest of the catalogue.
        if ml.is_client_block(row):
            if ts is not None and (prev is None or ts > (prev.get("blocked_ts") or 0.0)):
                base = dict(prev) if prev is not None else {
                    "state": STATE_UNKNOWN, "probed_at": None, "probed_ts": None,
                    "last_ok_at": None}
                base["blocked_ts"] = ts
                base["blocked_at"] = row.get("probed_at")
                states[model] = base
            continue
        if prev is not None and ts_val < (prev.get("probed_ts") or 0.0):
            continue
        if row.get("error_type") == "non_chat":
            states[model] = {"state": STATE_UNKNOWN, "non_chat": True,
                             "probed_at": row.get("probed_at"), "probed_ts": ts,
                             "last_ok_at": (prev or {}).get("last_ok_at")}
            continue
        ok = bool(row.get("ok"))
        states[model] = {
            "state": STATE_ALIVE if ok else STATE_DOWN,
            "fail": None if ok else ml._failure_class(row),
            # The status code is what classifies a failure; the human-readable
            # `fail` string is for display and must not be parsed.
            "status": row.get("status"),
            "latency_ms": row.get("latency_ms") if ok else None,
            "probed_at": row.get("probed_at"),
            "last_ok_at": row.get("probed_at") if ok else (prev or {}).get("last_ok_at"),
            "probed_ts": ts,
        }
    return states


def is_structural_failure(st: dict | None) -> bool:
    """A down state that will not recover without a config or catalogue change."""
    if not st or st.get("state") != STATE_DOWN:
        return False
    try:
        return int(st.get("status")) in STRUCTURAL_STATUSES
    except (TypeError, ValueError):
        return False


def interval_for(st: dict | None, alive_interval: float, down_interval: float,
                 structural_interval: float,
                 usage_interval: float | None = None) -> float:
    """Seconds before this model is due again, by what the last evidence found.

    ``usage_interval`` applies to a state proven by real traffic: that traffic is
    itself the probe — if the model breaks, the next real request records the
    error in the log — so it needs active probing far less often than a model
    nobody is using.
    """
    if not st or st.get("state") == STATE_UNKNOWN:
        return 0.0
    if usage_interval is not None and st.get("source") == "usage":
        return usage_interval
    if st.get("state") == STATE_ALIVE:
        return alive_interval
    return structural_interval if is_structural_failure(st) else down_interval


def is_due(state: str, last_ts: float | None, now: float,
           alive_interval: float, down_interval: float) -> bool:
    """Whether a model is due for a probe now.

    Unknown models are always due. A model that answered is re-checked after
    ``alive_interval``; one that is down waits ``down_interval`` — the adaptive
    cadence that keeps a monitor from spending all its probes on dead entries.
    """
    if state == STATE_UNKNOWN or last_ts is None:
        return True
    interval = alive_interval if state == STATE_ALIVE else down_interval
    return now - last_ts >= interval


def pick_due(models: list[str], states: dict, now: float,
             alive_interval: float, down_interval: float,
             structural_interval: float | None = None,
             usage_interval: float | None = None,
             exclude: tuple[str, ...] = (),
             client_block_interval: float | None = None) -> list[tuple[str, str]]:
    """Due models, never-probed first, then oldest-probed first.

    With ``structural_interval`` set, a model whose last failure was structural
    (404/402/410/…) waits that long instead of ``down_interval``: it cannot
    recover by waiting, so probing it sooner only spends quota.

    ``exclude`` is a tuple of substrings; a model whose id contains any of them
    is never due. This is for a provider whose probes are slow or expensive
    right now ("stop probing opendesign-go") without removing it from the
    status: it stays listed, keeps the state it already has, and real traffic
    can still prove it.
    """
    structural_interval = down_interval if structural_interval is None else structural_interval
    client_block_interval = alive_interval if client_block_interval is None else client_block_interval
    out: list[tuple[str, str, float, int]] = []
    needles = tuple(str(x).lower() for x in exclude if x)
    for model in models:
        if needles and any(x in model.lower() for x in needles):
            continue
        st = states.get(model)
        if st and st.get("non_chat"):
            continue
        state = st["state"] if st else STATE_UNKNOWN
        last_ts = st.get("probed_ts") if st else None
        blocked_ts = st.get("blocked_ts") if st else None
        # Wait out a short backoff whenever the latest attempt was rejected by
        # our client. Without it, blocked ids stay "due" every pass and can
        # monopolise the batch, starving the rest of the catalogue.
        last_was_block = blocked_ts is not None and (last_ts is None or blocked_ts > last_ts)
        if last_was_block and now - blocked_ts < client_block_interval:
            continue
        retry = 1 if (state == STATE_UNKNOWN and last_was_block) else 0
        interval = interval_for(st, alive_interval, down_interval, structural_interval,
                                usage_interval)
        if state == STATE_UNKNOWN or last_ts is None or now - last_ts >= interval:
            out.append((model, state, last_ts if last_ts is not None else 0.0, retry))
    out.sort(key=lambda t: (0 if t[1] == STATE_UNKNOWN else 1, t[3], t[2], t[0]))
    return [(m, s) for m, s, _, _ in out]


def build_status(gateway: str, models: list[str], states: dict, now: float,
                 alive_interval: float, down_interval: float,
                 transitions: list[dict], version: str | None = None,
                 advertised: int | None = None,
                 catalog: dict | None = None,
                 structural_interval: float | None = None,
                 passive: dict | None = None,
                 usage_interval: float | None = None,
                 excluded: set | None = None,
                 client_block_interval: float | None = None) -> dict:
    """The live status document (schema modellens/status@1).

    ``advertised`` is the gateway's full catalog size; ``monitored`` is the
    subset this monitor watches (all of it unless --contains narrowed it). With
    a filter, reporting the filtered count as "advertised" would misstate the
    gateway.

    ``excluded`` holds model ids the caller asked not to probe. They stay in
    the document — dropping them would hide models the gateway still lists —
    but they carry ``probe: excluded`` and no ``next_due_at``, because no probe
    is actually scheduled for them. Passive evidence can still move them.
    """
    version = version or ml.SERVER_VERSION
    structural_interval = down_interval if structural_interval is None else structural_interval
    client_block_interval = alive_interval if client_block_interval is None else client_block_interval
    excluded = excluded or set()
    entries = []
    counts = {STATE_ALIVE: 0, STATE_DOWN: 0, STATE_UNKNOWN: 0}
    # Roll the same states up by provider (the id prefix) so a channel-level
    # outage — "qwencloud: 1 alive of 49" — is visible without reading 500 rows.
    providers: dict[str, dict] = {}
    structural_down = 0
    passive_alive = 0
    passive_down = 0
    for model in models:
        st = states.get(model)
        state = st["state"] if st else STATE_UNKNOWN
        counts[state] += 1
        provider = model.split("/", 1)[0] if "/" in model else model
        roll = providers.setdefault(provider, {
            "total": 0, "alive": 0, "down": 0, "unknown": 0,
            "structural_down": 0, "excluded": 0})
        roll["total"] += 1
        roll[state] += 1
        if model in excluded:
            roll["excluded"] += 1
        if is_structural_failure(st):
            structural_down += 1
            roll["structural_down"] += 1
        from_usage = bool(st) and st.get("source") == "usage"
        if from_usage:
            if state == STATE_ALIVE:
                passive_alive += 1
            elif state == STATE_DOWN:
                passive_down += 1
        entry = {
            "id": model,
            "state": state,
            "fail": st.get("fail") if st else None,
            "fail_status": st.get("status") if st else None,
            "evidence": "usage" if from_usage else (
                "probe" if st and state in (STATE_ALIVE, STATE_DOWN) else None),
            "latency_ms": st.get("latency_ms") if st else None,
            "probed_at": st.get("probed_at") if st else None,
            "last_ok_at": st.get("last_ok_at") if st else None,
        }
        if st and st.get("non_chat"):
            entry.update(probe="non_chat", next_due_at=None, evidence=None)
        elif model in excluded:
            # Say plainly that this model is not in the probe queue; a due time
            # in the past would read as "about to be checked".
            entry["probe"] = "excluded"
            entry["next_due_at"] = None
        elif state == STATE_UNKNOWN or not st or st.get("probed_ts") is None:
            retry_at = (st.get("blocked_ts") + client_block_interval
                        if st and st.get("blocked_ts") is not None else None)
            entry["next_due_at"] = _now_iso(max(now, retry_at) if retry_at is not None else now)
        else:
            interval = interval_for(st, alive_interval, down_interval, structural_interval,
                                    usage_interval)
            next_ts = st["probed_ts"] + interval
            blocked_ts = st.get("blocked_ts")
            if blocked_ts is not None and blocked_ts > (st.get("probed_ts") or 0.0):
                next_ts = max(next_ts, blocked_ts + client_block_interval)
            entry["next_due_at"] = _now_iso(next_ts)
        entries.append(entry)
    order = {STATE_ALIVE: 0, STATE_DOWN: 1, STATE_UNKNOWN: 2}
    entries.sort(key=lambda e: (order[e["state"]], e["id"]))
    total = len(models)
    out = {
        "schema": STATUS_SCHEMA,
        "gateway": gateway,
        "updated_at": _now_iso(now),
        "generated_by": f"modellens {version}",
        "intervals_s": {"alive": alive_interval, "down": down_interval,
                        "structural_down": structural_interval,
                        **({"usage": usage_interval} if usage_interval is not None else {})},
        "summary": {
            "advertised": total if advertised is None else advertised,
            "monitored": total,
            "alive": counts[STATE_ALIVE],
            "down": counts[STATE_DOWN],
            # Down models that will not recover by waiting: skip them longer.
            "structural_down": structural_down,
            # States proven by real traffic read from the gateway's own log, at
            # zero token cost. These never needed a probe.
            "passive_alive": passive_alive,
            "passive_down": passive_down,
            # Models the caller asked not to probe: still listed, no probe spent.
            "probe_excluded": sum(1 for m in models if m in excluded),
            "unknown": counts[STATE_UNKNOWN],
            "alive_pct": round(counts[STATE_ALIVE] / total * 100.0, 1) if total else 0.0,
        },
        "models": entries,
        "providers": dict(sorted(providers.items(),
                                  key=lambda kv: (-kv[1]["total"], kv[0]))),
        "transitions": list(transitions),
    }
    if catalog is not None:
        out["catalog"] = catalog
    if passive is not None:
        out["usage"] = passive
    return out


def render_status_md(status: dict) -> str:
    """The human view of the same document: what works now, what just changed."""
    s = status["summary"]
    structural = s.get("structural_down") or 0
    down_note = f"{s['down']} down"
    if structural:
        # Say why some models are not being re-checked often: it looks like
        # neglect otherwise.
        down_note += f" ({structural} can't recover without a change — checked rarely)"
    passive = s.get("passive_alive") or 0
    evidence_note = ""
    if passive:
        # These states came from the gateway's own traffic, so the reader knows
        # how much of the picture cost nothing to obtain.
        evidence_note = f" · {passive} proven by real traffic (no probe)"
    excluded_n = s.get("probe_excluded") or 0
    excluded_note = ""
    if excluded_n:
        excluded_note = f" · {excluded_n} excluded from probing"
    lines = [
        f"# ModelLens status — {status['gateway']}", "",
        f"_Updated {status['updated_at']} · {s['advertised']} models · "
        f"**{s['alive']} alive ({s['alive_pct']:.0f}%)** · "
        f"{down_note} · {s['unknown']} unknown{evidence_note}{excluded_note}_", "",
    ]
    providers = status.get("providers") or {}
    if providers:
        # Channel-level view: a whole provider going quiet is one line here
        # instead of fifty scattered rows further down.
        lines += ["## By provider", "",
                  "| provider | alive | down | unknown | excluded | total |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"]
        for name, p in providers.items():
            lines.append(f"| {name} | {p['alive']} | {p['down']} | {p['unknown']} "
                         f"| {p['excluded']} | {p['total']} |")
        lines.append("")
    transitions = status.get("transitions") or []
    if transitions:
        lines += ["## Recent changes", ""]
        for t in reversed(transitions[-20:]):
            verb = "went down" if t.get("to") == STATE_DOWN else "recovered"
            reason = f" ({t.get('fail')})" if t.get("fail") else ""
            lines.append(f"- {t.get('at')} — `{t.get('model')}` {verb}{reason}")
        lines.append("")
    catalog_changes = (status.get("catalog") or {}).get("changes") or []
    if catalog_changes:
        lines += ["## Catalog changes", ""]
        for c in reversed(catalog_changes[-20:]):
            verb = "new" if c.get("change") == "added" else "gone"
            lines.append(f"- {c.get('at')} — `{c.get('model')}` {verb}")
        lines.append("")
    alive = [m for m in status["models"] if m["state"] == STATE_ALIVE]
    down = [m for m in status["models"] if m["state"] == STATE_DOWN]
    unknown = [m for m in status["models"] if m["state"] == STATE_UNKNOWN]
    if alive:
        lines += ["## Alive", "", "| model | latency |", "| --- | --- |"]
        for m in alive:
            lat = m.get("latency_ms")
            lines.append(f"| `{m['id']}` | {f'{lat:.0f}ms' if lat is not None else '-'} |")
        lines.append("")
    if down:
        lines += ["## Down", "", "| model | reason |", "| --- | --- |"]
        for m in down:
            lines.append(f"| `{m['id']}` | {m.get('fail') or '-'} |")
        lines.append("")
    if unknown:
        lines += ["## Unknown", ""] + [f"- `{m['id']}`" for m in unknown] + [""]
    return "\n".join(lines).rstrip() + "\n"


def _atomic_write(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".modellens-status-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Monitor:
    """Probe due models, adapt the cadence, write status, report transitions."""

    def __init__(self, ctx: "ml.Context", ep: "ml.Endpoint", status_path: str, *,
                 alive_interval: float = 3600.0, down_interval: float = 21600.0,
                 structural_interval: float = 86400.0,
                 batch: int = 5, tick: float = 10.0, pace: float = 0.0,
                 discover_interval: float = 600.0, check_stream: bool = True,
                 check_tools: bool = False, contains: str = "", webhook: str = "",
                 keep_transitions: int = 100, now_fn=time.time,
                 sleep_fn=time.sleep, out=None, usage_log: str = "",
                 usage_max_age_s: float = 86400.0, usage_interval: float = USAGE_INTERVAL,
                 no_probe: tuple[str, ...] = (), status_interval: float = 300.0,
                 client_block_interval: float = 900.0,
                 concurrency: int = 1, adaptive_timeout: bool = False):
        self.ctx = ctx
        self.ep = ep
        self.status_path = status_path
        self.alive_interval = alive_interval
        self.down_interval = down_interval
        self.structural_interval = structural_interval
        self.client_block_interval = max(0.0, float(client_block_interval))
        self.batch = max(1, int(batch))
        self.tick = tick
        self.pace = pace
        self.discover_interval = discover_interval
        self.check_stream = check_stream
        self.check_tools = check_tools
        self.contains = (contains or "").lower()
        self.webhook = webhook
        self.keep_transitions = keep_transitions
        self.now_fn = now_fn
        self.sleep_fn = sleep_fn
        self.out = out if out is not None else sys.stderr
        self.usage_log = usage_log or ""
        self.usage_max_age_s = usage_max_age_s
        self.usage_interval = usage_interval
        # Substrings naming models never to probe. They stay in the status
        # (the gateway still lists them) and passive evidence still counts,
        # but no probe quota is spent on them.
        self.no_probe = tuple(x.strip().lower() for x in no_probe if x and x.strip())
        # A pass with nothing due changes nothing, so rewriting the status is
        # pure wear: on a 508-model gateway the JSON is ~180 KB and the markdown
        # ~25 KB, rewritten every --tick (10 s) = ~2.6 GB/day for identical
        # bytes. Skip identical writes, but still refresh once per
        # status_interval so the file stays a visible heartbeat.
        self.status_interval = max(0.0, float(status_interval))
        self._status_sig: str | None = None
        self._status_ts = 0.0
        prev = self._load_previous_status()
        self.transitions = [t for t in (prev.get("transitions") or [])
                            if isinstance(t, dict)][-self.keep_transitions:]
        prev_catalog = prev.get("catalog") if isinstance(prev.get("catalog"), dict) else {}
        self.catalog_events = [e for e in (prev_catalog.get("changes") or [])
                               if isinstance(e, dict)][-KEEP_CATALOG_EVENTS:]
        prev_ids = prev_catalog.get("ids")
        self._catalog_ids: set[str] | None = (
            {x for x in prev_ids if isinstance(x, str)} if isinstance(prev_ids, list) and prev_ids else None)
        self._models: list[str] | None = None
        self._models_at = 0.0
        self._advertised = 0
        # Passive evidence (zero tokens) from the gateway's own usage log.
        self._usage: dict[str, dict] = {}
        self._usage_offset = 0
        usage_prev = prev.get("usage") if isinstance(prev.get("usage"), dict) else {}
        self._usage_offset = int(usage_prev.get("offset") or 0)
        self._usage = self._restore_usage(usage_prev.get("evidence"))
        # Bounded concurrency: how many probes may be in flight at once. 1 is
        # the old serial loop (unchanged); 16 measured 9.3x on 11 models and
        # 14,927 probes/h on 24. The AIMD limit below only backs off when a
        # 429 disappears on a serial re-check (i.e. our concurrency caused it).
        self.concurrency = max(1, int(concurrency))
        self.adaptive_timeout = bool(adaptive_timeout)
        self._limit = self.concurrency
        self._clean_waves = 0
        # Threads share transitions/catalog lists and the log stream when
        # concurrency > 1.
        self._lock = threading.RLock()

    # -- helpers ---------------------------------------------------------
    def _log(self, message: str) -> None:
        try:
            with self._lock:
                self.out.write(f"modellens-monitor: {message}\n")
        except Exception:
            pass

    def _restore_usage(self, raw) -> dict:
        """Bring the previous run's passive evidence back from status.json.

        The byte offset says where the log was left, not what the rows before
        it proved: those states are derived and are not re-readable from the
        log's future. Without this a restart forgets everything real traffic
        had already proven, calls those models unknown, and probes them again
        — spending exactly the quota the passive path exists to save.
        Measured on the local gateway: one restart took traffic-proven states
        from 293 to 12.

        Anything malformed or older than ``--usage-max-age`` is dropped, so a
        stale or hand-edited document cannot smuggle in evidence.
        """
        if not isinstance(raw, dict):
            return {}
        now = self.now_fn()
        restored: dict[str, dict] = {}
        for model, ev in raw.items():
            if not isinstance(model, str) or not model or not isinstance(ev, dict):
                continue
            state = ev.get("state")
            ts = ev.get("probed_ts")
            if state not in (STATE_ALIVE, STATE_DOWN) or not isinstance(ts, (int, float)):
                continue
            if now - float(ts) > self.usage_max_age_s:
                continue
            entry = {k: ev.get(k) for k in
                     ("state", "status", "fail", "latency_ms", "ttft_ms", "probed_at")}
            entry["probed_ts"] = float(ts)
            entry["source"] = "usage"
            restored[model] = entry
        return restored

    def _prune_usage(self, now: float) -> None:
        """Drop traffic evidence that has aged past ``--usage-max-age``."""
        cutoff = now - self.usage_max_age_s
        for model in [m for m, ev in self._usage.items()
                      if float(ev.get("probed_ts") or 0.0) < cutoff]:
            del self._usage[model]

    @staticmethod
    def _status_signature(status: dict) -> str:
        """What actually changed, ignoring the clocks that move on every pass.

        ``updated_at`` and ``catalog.checked_at`` differ on every pass even
        when every model, count and evidence entry is identical, so comparing
        the rendered document directly would never find two passes equal.
        """
        doc = dict(status)
        doc.pop("updated_at", None)
        catalog = dict(doc.get("catalog") or {})
        catalog.pop("checked_at", None)
        doc["catalog"] = catalog
        # ``next_due_at`` is dropped from the per-model entries for the same
        # reason: for a never-probed model it is literally "now", so it moves
        # every pass while nothing about the model has changed. Whenever a
        # model really changes, its state, evidence, latency or ``probed_at``
        # changes with it, so nothing is lost.
        doc["models"] = [{k: v for k, v in m.items() if k != "next_due_at"}
                         for m in (doc.get("models") or [])]
        return json.dumps(doc, sort_keys=True, ensure_ascii=False)

    def _load_previous_status(self) -> dict:
        try:
            with open(self.status_path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def models(self, now: float) -> list[str]:
        """The gateway's advertised models, refreshed on discover_interval."""
        if (self._models is None or self._models_at == 0.0
                or now - self._models_at >= self.discover_interval):
            try:
                fresh = ml.discover_models(self.ep)
            except Exception as exc:  # network hiccup: keep the last known list
                fresh = []
                self._log(f"discover failed: {exc}")
            if fresh:
                self._advertised = len(fresh)
                if self._catalog_ids is not None:
                    added = sorted(set(fresh) - self._catalog_ids)
                    removed = sorted(self._catalog_ids - set(fresh))
                    if added or removed:
                        self._record_catalog_changes(added, removed, now)
                self._catalog_ids = set(fresh)
                if self.contains:
                    fresh = [m for m in fresh if self.contains in m.lower()]
                self._models = fresh
                self._models_at = now
            elif self._models is None:
                self._models = []
        return self._models

    def _record_catalog_changes(self, added: list[str], removed: list[str], now: float) -> None:
        """The gateway's /models catalog changed: record it and tell the webhook.

        A newly listed model is exactly the thing a monitor exists to catch:
        it has no evidence yet, so pick_due puts it first and it gets probed in
        the next batch. Removed models leave the monitored list on this same
        refresh.
        """
        at = _now_iso(now)
        for m in added:
            self.catalog_events.append({"at": at, "change": "added", "model": m})
        for m in removed:
            self.catalog_events.append({"at": at, "change": "removed", "model": m})
        if len(self.catalog_events) > KEEP_CATALOG_EVENTS:
            del self.catalog_events[:-KEEP_CATALOG_EVENTS]
        self._log(f"[catalog] +{len(added)} added, -{len(removed)} removed"
                  + (f": {', '.join(added[:5])}" if added else ""))
        if self.webhook:
            self._notify({"event": "catalog", "at": at,
                          "added": added, "removed": removed})
    # -- probing ---------------------------------------------------------
    def probe_one(self, model: str, old_state: str, timeout: float | None = None,
                  persist: bool = True, record: bool = True) -> dict:
        # The extra keyword is passed only when set, so existing callers/mocks
        # that patch probe_model with a 3-argument signature still work.
        if timeout is None:
            row = ml.probe_model(self.ep, model, check_stream=self.check_stream)
        else:
            row = ml.probe_model(self.ep, model, check_stream=self.check_stream,
                                 timeout=timeout)
        row["source"] = "monitor"
        if self.check_tools and row.get("ok"):
            row["tools_ok"] = (ml.probe_tools(self.ep, model) if timeout is None
                               else ml.probe_tools(self.ep, model, timeout=timeout))
        if persist:
            self.ctx.store.append([row])
        if row.get("error_type") == "non_chat" or ml.is_client_block(row):
            self._log(f"{self.ep.name}/{model}: no chat evidence ({row.get('error_type')})")
            return row
        new_state = STATE_ALIVE if row.get("ok") else STATE_DOWN
        tail = "" if new_state == STATE_ALIVE else f" ({ml._failure_class(row)})"
        self._log(f"{self.ep.name}/{model}: {new_state} {row.get('latency_ms')}ms{tail}")
        if record and old_state in (STATE_ALIVE, STATE_DOWN) and old_state != new_state:
            self._record_transition(model, old_state, new_state, row)
        return row

    def _record_transition(self, model: str, old: str, new: str, row: dict) -> None:
        t = {
            "at": row.get("probed_at") or _now_iso(),
            "model": model,
            "from": old,
            "to": new,
            "fail": None if new == STATE_ALIVE else ml._failure_class(row),
        }
        with self._lock:
            self.transitions.append(t)
            if len(self.transitions) > self.keep_transitions:
                del self.transitions[:-self.keep_transitions]
        self._log(f"[transition] {model}: {old} -> {new}"
                  + (f" ({t['fail']})" if t["fail"] else ""))
        if self.webhook:
            self._notify(t)

    def _notify(self, t: dict) -> None:
        payload = json.dumps({"gateway": self.ep.name, **t}).encode("utf-8")
        req = urllib.request.Request(
            self.webhook, data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
        except Exception as exc:  # a dead webhook must not stop the monitor
            self._log(f"webhook failed: {exc}")

    # -- one pass --------------------------------------------------------
    def run_once(self, now: float | None = None) -> int:
        """Probe up to ``batch`` due models, then write the status files."""
        now = self.now_fn() if now is None else now
        try:
            self.ctx.store.refresh()  # pick up rows the proxy or another writer added
        except Exception:
            pass
        if self.usage_log:
            fresh, self._usage_offset = read_usage(
                self.usage_log, self._usage_offset, self.usage_max_age_s, now, self.ep.name)
            if fresh:
                self._usage.update(fresh)
                self._log(f"[usage] {len(fresh)} models seen in the gateway log (no tokens)")
            self._prune_usage(now)
        states = merge_passive(derive_states(self.ctx.store.rows, self.ep.name), self._usage)
        models = self.models(now)
        due = pick_due(models, states, now, self.alive_interval, self.down_interval,
                       self.structural_interval, self.usage_interval,
                       exclude=self.no_probe,
                       client_block_interval=self.client_block_interval)
        slots = due[:self.batch]
        probed = self._probe_wave(slots) if slots else 0
        self.write_status(now)
        return probed

    def _timeouts_for(self, slots) -> dict:
        """Per-model deadlines, only when --adaptive-timeout is on."""
        if not self.adaptive_timeout:
            return {}
        grouped = self.ctx.store.grouped_snapshot()
        return {model: adaptive_timeout(grouped.get((self.ep.name, model), []))
                for model, _ in slots}

    def _probe_wave(self, slots) -> int:
        """Probe one pass's models. Up to ``--concurrency`` in flight at once.

        With concurrency 1 this is the old serial loop, unchanged. With more:

        * rows are persisted once per wave (one history rewrite instead of one
          per probe);
        * a 429 seen while several probes were in flight is re-checked serially.
          If that serial check succeeds, the 429 was caused by our own
          concurrency, not by the model's quota — the row is replaced and the
          AIMD limit is halved. A 429 that persists on the serial re-check is a
          genuine model state;
        * transitions are recorded once per model from the settled row, so a
          self-induced 429 cannot leak into the transition list.
        """
        timeouts = self._timeouts_for(slots)
        if self.concurrency <= 1 or len(slots) <= 1:
            rows = []
            for model, old_state in slots:
                rows.append(self.probe_one(model, old_state,
                                           timeout=timeouts.get(model), persist=False))
                if self.pace:
                    self.sleep_fn(self.pace)
            self.ctx.store.append(rows)
            return len(rows)

        from concurrent.futures import ThreadPoolExecutor
        limit = max(1, min(self._limit, self.concurrency))
        with ThreadPoolExecutor(max_workers=limit) as pool:
            futs = [pool.submit(self.probe_one, model, old_state,
                                timeouts.get(model), False, False)
                    for model, old_state in slots]
            rows = [f.result() for f in futs]

        old_by_model = {model: old_state for model, old_state in slots}
        suspects = [i for i, r in enumerate(rows) if r.get("status") == 429]
        self_caused = 0
        for i in suspects:
            model = rows[i].get("model")
            confirm = self.probe_one(model, old_by_model.get(model),
                                     timeout=timeouts.get(model), persist=False,
                                     record=False)
            if confirm.get("ok"):
                self_caused += 1
            rows[i] = confirm  # the settled row replaces the 429, one row per model
        if self_caused:
            self._limit = max(1, self._limit // 2)
            self._clean_waves = 0
            self._log(f"[concurrency] {self_caused} 429(s) vanished on serial "
                      f"re-check -> limit {self._limit}")
        elif not suspects:
            self._clean_waves += 1
            if self._clean_waves >= 3 and self._limit < self.concurrency:
                self._limit += 1
                self._clean_waves = 0
                self._log(f"[concurrency] clean waves -> limit {self._limit}")

        self.ctx.store.append(rows)
        for i, (model, old_state) in enumerate(slots):
            r = rows[i] if i < len(rows) else None
            if r is None or r.get("error_type") == "non_chat" or ml.is_client_block(r):
                continue
            new_state = STATE_ALIVE if r.get("ok") else STATE_DOWN
            if old_state in (STATE_ALIVE, STATE_DOWN) and old_state != new_state:
                self._record_transition(model, old_state, new_state, r)
        return len(rows)

    def write_status(self, now: float | None = None) -> dict:
        now = self.now_fn() if now is None else now
        models = self.models(now)
        states = merge_passive(derive_states(self.ctx.store.rows, self.ep.name), self._usage)
        catalog = {"checked_at": _now_iso(now), "total": self._advertised or len(models),
                   "ids": sorted(self._catalog_ids) if self._catalog_ids else [],
                   "changes": list(self.catalog_events)}
        passive = None
        if self.usage_log:
            passive = {"log": self.usage_log, "offset": self._usage_offset,
                       "max_age_s": self.usage_max_age_s,
                       "models": len(self._usage),
                       # The derived states, not just the offset: a restart has
                       # no way to re-read rows the offset already passed.
                       "evidence": self._usage}
        excluded = {m for m in models
                    if any(n in m.lower() for n in self.no_probe)}
        status = build_status(self.ep.name, models, states, now,
                              self.alive_interval, self.down_interval,
                              self.transitions,
                              advertised=self._advertised or None,
                              catalog=catalog,
                              structural_interval=self.structural_interval,
                              passive=passive,
                              usage_interval=self.usage_interval if self.usage_log else None,
                              excluded=excluded,
                              client_block_interval=self.client_block_interval)
        sig = self._status_signature(status)
        if (sig == self._status_sig and self.status_interval > 0
                and now - self._status_ts < self.status_interval):
            # Nothing changed and the file is still fresh enough to be read as
            # a heartbeat: rewriting identical bytes only wears the disk.
            return status
        self._status_sig = sig
        self._status_ts = now
        _atomic_write(self.status_path,
                      json.dumps(status, ensure_ascii=False, indent=2) + "\n")
        md_path = os.path.splitext(self.status_path)[0] + ".md"
        _atomic_write(md_path, render_status_md(status))
        return status

    def loop(self, max_iterations: int | None = None) -> None:
        iterations = 0
        while True:
            probed = self.run_once()
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                return
            # Work-conserving: only sleep when this pass found nothing due. If
            # probes ran, the queue may still hold work and the next pass
            # starts at once. The old unconditional sleep cost every busy
            # wave 10 s: measured peak 414 probes/h while the loop's own
            # ceiling was 421/h — i.e. it was sleeping while work waited.
            if probed == 0:
                self.sleep_fn(self.tick)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="modellens-monitor",
        description="Keep model status current: probe due models, write a live status file.")
    ap.add_argument("--version", action="version",
                    version=f"modellens-monitor {ml.SERVER_VERSION}")
    ap.add_argument("--config", default=os.environ.get("MODELLENS_CONFIG", ""),
                    help="path to config.json")
    ap.add_argument("--data", default=os.environ.get("MODELLENS_DATA", ""),
                    help="path to the probe history JSON")
    ap.add_argument("--endpoint", default="", help="endpoint name (default: first enabled)")
    ap.add_argument("--status", default="status.json",
                    help="status JSON to write; a .md sibling is written too")
    ap.add_argument("--alive-interval", type=float, default=14400.0,
                    help="seconds between probes for a model that answered (default 14400 = 4h; "
                         "freshness is rent paid in quota — real traffic and analyze cover the gap)")
    ap.add_argument("--down-interval", type=float, default=21600.0,
                    help="seconds between probes for a model that is down (default 21600)")
    ap.add_argument("--structural-interval", type=float, default=86400.0,
                    help="seconds between probes for a model whose last failure cannot "
                         "fix itself (400/402/403/404/410: removed, unpaid, no permission, "
                         "or refuses chat) — default 86400. Set equal to --down-interval "
                         "to probe every down model the same")
    ap.add_argument("--batch", type=int, default=5,
                    help="max models to probe per pass (default 5)")
    ap.add_argument("--concurrency", type=int, default=1,
                    help="how many probes may be in flight at once (default 1 = the serial "
                         "loop). With --concurrency N, set --batch >= N or a pass cannot "
                         "use them. Measured: 16 in flight -> 9.3x on 11 models, 14,927 "
                         "probes/h on 24 healthy models. A 429 seen while several probes "
                         "are in flight is re-checked serially before it is believed, and "
                         "the limit halves if it vanishes")
    ap.add_argument("--adaptive-timeout", action="store_true",
                    help="per-model probe deadline from that model's own success latencies "
                         "(3x p95, floor 15s, default 30s, cap 90s). Measured: 33%% of probe "
                         "time was 27 timeouts at the flat 90s deadline. Opt-in: a slow "
                         "success can be cut (1.4%% of recorded successes were slower than "
                         "such a deadline), so the default deadline stays 90s")
    ap.add_argument("--client-block-interval", type=float, default=900.0,
                    help="seconds before retrying a model whose last attempt was rejected "
                         "by the probe client (default 900); prevents blocked ids from "
                         "starving the rest of the catalogue")
    ap.add_argument("--tick", type=float, default=10.0,
                    help="seconds to sleep between passes (default 10)")
    ap.add_argument("--pace", type=float, default=0.0,
                    help="seconds to sleep between probes inside a pass (default 0)")
    ap.add_argument("--discover-interval", type=float, default=600.0,
                    help="seconds between /models refreshes (default 600)")
    ap.add_argument("--once", action="store_true",
                    help="probe up to --batch due models, write status, exit")
    ap.add_argument("--stream", action="store_true",
                    help="also run the streaming/TTFT probe (doubles requests per probe; "
                         "off by default — TTFT evidence comes cheaper from the usage log)")
    ap.add_argument("--no-stream", action="store_true",
                    help="kept for compatibility; streaming probe is off unless --stream")
    ap.add_argument("--check-tools", action="store_true",
                    help="also test function calling on models that answered")
    ap.add_argument("--contains", default="", help="only monitor models matching this substring")
    ap.add_argument("--no-probe", action="append", default=[], metavar="SUBSTR",
                    help="never probe model ids containing this substring (repeatable). They stay "
                         "in the status and real traffic still proves them, but no probe quota "
                         "is spent — for a provider whose probes are slow or expensive right now")
    ap.add_argument("--status-interval", type=float, default=300.0,
                    help="rewrite status.json/status.md at least this often (default 300s). "
                         "An unchanged pass is not rewritten, so a 500-model status is not "
                         "re-serialised every --tick for identical bytes")
    ap.add_argument("--webhook", default="",
                    help="POST a JSON transition to this URL on up/down changes")
    ap.add_argument("--usage-log", default="",
                    help="Magpie usage log (usage.jsonl): every served request it holds is "
                         "evidence a model is alive, read at zero token cost, so those models "
                         "are never probed")
    ap.add_argument("--usage-max-age", type=float, default=86400.0,
                    help="ignore usage entries older than this many seconds (default 86400)")
    ap.add_argument("--usage-interval", type=float, default=USAGE_INTERVAL,
                    help="seconds between probes for a model that real traffic has "
                         f"already proven (default {USAGE_INTERVAL:.0f}): its traffic is "
                         "the probe. Keep this below modellens.STALE_AFTER_HOURS "
                         "(6h), or a traffic-proven model loses routable evidence "
                         "between probes")
    args = ap.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    ctx = ml.Context(args.config, args.data)
    enabled = [e for e in ctx.endpoints if e.enabled]
    if not enabled:
        sys.stderr.write("modellens-monitor: no enabled endpoints in config\n")
        return 2
    if args.endpoint:
        ep = next((e for e in enabled if e.name == args.endpoint), None)
        if ep is None:
            sys.stderr.write(f"modellens-monitor: unknown endpoint: {args.endpoint}\n")
            return 2
    else:
        ep = enabled[0]

    mon = Monitor(
        ctx, ep, args.status,
        alive_interval=args.alive_interval, down_interval=args.down_interval,
        structural_interval=args.structural_interval,
        batch=args.batch, tick=args.tick, pace=args.pace,
        discover_interval=args.discover_interval,
        check_stream=args.stream and not args.no_stream, check_tools=args.check_tools,
        contains=args.contains, webhook=args.webhook,
        usage_log=args.usage_log, usage_max_age_s=args.usage_max_age,
        usage_interval=args.usage_interval, no_probe=tuple(args.no_probe),
        status_interval=args.status_interval,
        client_block_interval=args.client_block_interval,
        concurrency=args.concurrency, adaptive_timeout=args.adaptive_timeout)
    sys.stderr.write(
        f"modellens-monitor: {ep.name} — alive every {args.alive_interval:g}s, "
        f"down every {args.down_interval:g}s, batch {args.batch}\n")
    # ``recommend`` and the proxy score only the probe history, so a model whose
    # newest probe row is older than this bar is unroutable no matter what
    # status.json says. An interval at or above the bar therefore leaves a
    # working model out of routing between probes — say so at startup instead
    # of letting the two disagree silently.
    bar = ml.STALE_AFTER_HOURS * 3600.0
    if args.alive_interval >= bar or (args.usage_log and args.usage_interval >= bar):
        sys.stderr.write(
            "modellens-monitor: warning — an interval at or above "
            f"{ml.STALE_AFTER_HOURS:g}h leaves a working model unroutable between "
            "probes (recommend and the proxy only score probe rows)\n")
    if args.usage_log:
        sys.stderr.write(f"modellens-monitor: passive evidence from {args.usage_log}\n")
    if args.no_probe:
        sys.stderr.write("modellens-monitor: never probing ids containing "
                         f"{', '.join(args.no_probe)}\n")
    if args.once:
        mon.run_once()
        return 0
    try:
        mon.loop()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
