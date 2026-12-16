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
import json
import os
import sys
import tempfile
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


def _now_iso(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


def derive_states(rows: list[dict], endpoint: str) -> dict:
    """Fold probe rows into one current-state record per model.

    The newest row for a model decides its state. ``last_ok_at`` is kept
    separately: "when did it last work" is what shows a recovery even after a
    failure row has become the latest one.
    """
    states: dict[str, dict] = {}
    for row in rows:
        if row.get("endpoint") != endpoint:
            continue
        model = row.get("model")
        if not isinstance(model, str) or not model:
            continue
        ts = ml._parse_ts(row.get("probed_at"))
        ts_val = ts if ts is not None else 0.0
        prev = states.get(model)
        if prev is not None and ts_val < (prev.get("probed_ts") or 0.0):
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
                 structural_interval: float) -> float:
    """Seconds before this model is due again, by what the last probe found."""
    if not st or st.get("state") == STATE_UNKNOWN:
        return 0.0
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
             structural_interval: float | None = None) -> list[tuple[str, str]]:
    """Due models, never-probed first, then oldest-probed first.

    With ``structural_interval`` set, a model whose last failure was structural
    (404/402/410/…) waits that long instead of ``down_interval``: it cannot
    recover by waiting, so probing it sooner only spends quota.
    """
    structural_interval = down_interval if structural_interval is None else structural_interval
    out: list[tuple[str, str, float]] = []
    for model in models:
        st = states.get(model)
        state = st["state"] if st else STATE_UNKNOWN
        last_ts = st.get("probed_ts") if st else None
        interval = interval_for(st, alive_interval, down_interval, structural_interval)
        if state == STATE_UNKNOWN or last_ts is None or now - last_ts >= interval:
            out.append((model, state, last_ts if last_ts is not None else 0.0))
    out.sort(key=lambda t: (0 if t[1] == STATE_UNKNOWN else 1, t[2], t[0]))
    return [(m, s) for m, s, _ in out]


def build_status(gateway: str, models: list[str], states: dict, now: float,
                 alive_interval: float, down_interval: float,
                 transitions: list[dict], version: str | None = None,
                 advertised: int | None = None,
                 catalog: dict | None = None,
                 structural_interval: float | None = None) -> dict:
    """The live status document (schema modellens/status@1).

    ``advertised`` is the gateway's full catalog size; ``monitored`` is the
    subset this monitor watches (all of it unless --contains narrowed it). With
    a filter, reporting the filtered count as "advertised" would misstate the
    gateway.
    """
    version = version or ml.SERVER_VERSION
    structural_interval = down_interval if structural_interval is None else structural_interval
    entries = []
    counts = {STATE_ALIVE: 0, STATE_DOWN: 0, STATE_UNKNOWN: 0}
    structural_down = 0
    for model in models:
        st = states.get(model)
        state = st["state"] if st else STATE_UNKNOWN
        counts[state] += 1
        if is_structural_failure(st):
            structural_down += 1
        entry = {
            "id": model,
            "state": state,
            "fail": st.get("fail") if st else None,
            "fail_status": st.get("status") if st else None,
            "latency_ms": st.get("latency_ms") if st else None,
            "probed_at": st.get("probed_at") if st else None,
            "last_ok_at": st.get("last_ok_at") if st else None,
        }
        if state == STATE_UNKNOWN or not st or st.get("probed_ts") is None:
            entry["next_due_at"] = _now_iso(now)
        else:
            interval = interval_for(st, alive_interval, down_interval, structural_interval)
            entry["next_due_at"] = _now_iso(st["probed_ts"] + interval)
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
                        "structural_down": structural_interval},
        "summary": {
            "advertised": total if advertised is None else advertised,
            "monitored": total,
            "alive": counts[STATE_ALIVE],
            "down": counts[STATE_DOWN],
            # Down models that will not recover by waiting: skip them longer.
            "structural_down": structural_down,
            "unknown": counts[STATE_UNKNOWN],
            "alive_pct": round(counts[STATE_ALIVE] / total * 100.0, 1) if total else 0.0,
        },
        "models": entries,
        "transitions": list(transitions),
    }
    if catalog is not None:
        out["catalog"] = catalog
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
    lines = [
        f"# ModelLens status — {status['gateway']}", "",
        f"_Updated {status['updated_at']} · {s['advertised']} models · "
        f"**{s['alive']} alive ({s['alive_pct']:.0f}%)** · "
        f"{down_note} · {s['unknown']} unknown_", "",
    ]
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
                 sleep_fn=time.sleep, out=None):
        self.ctx = ctx
        self.ep = ep
        self.status_path = status_path
        self.alive_interval = alive_interval
        self.down_interval = down_interval
        self.structural_interval = structural_interval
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

    # -- helpers ---------------------------------------------------------
    def _log(self, message: str) -> None:
        try:
            self.out.write(f"modellens-monitor: {message}\n")
        except Exception:
            pass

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
    def probe_one(self, model: str, old_state: str) -> dict:
        row = ml.probe_model(self.ep, model, check_stream=self.check_stream)
        row["source"] = "monitor"
        if self.check_tools and row.get("ok"):
            row["tools_ok"] = ml.probe_tools(self.ep, model)
        self.ctx.store.append([row])
        new_state = STATE_ALIVE if row.get("ok") else STATE_DOWN
        tail = "" if new_state == STATE_ALIVE else f" ({ml._failure_class(row)})"
        self._log(f"{self.ep.name}/{model}: {new_state} {row.get('latency_ms')}ms{tail}")
        if old_state in (STATE_ALIVE, STATE_DOWN) and old_state != new_state:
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
        states = derive_states(self.ctx.store.rows, self.ep.name)
        models = self.models(now)
        due = pick_due(models, states, now, self.alive_interval, self.down_interval,
                       self.structural_interval)
        probed = 0
        for model, old_state in due[:self.batch]:
            self.probe_one(model, old_state)
            probed += 1
            if self.pace:
                self.sleep_fn(self.pace)
        self.write_status(now)
        return probed

    def write_status(self, now: float | None = None) -> dict:
        now = self.now_fn() if now is None else now
        models = self.models(now)
        states = derive_states(self.ctx.store.rows, self.ep.name)
        catalog = {"checked_at": _now_iso(now), "total": self._advertised or len(models),
                   "ids": sorted(self._catalog_ids) if self._catalog_ids else [],
                   "changes": list(self.catalog_events)}
        status = build_status(self.ep.name, models, states, now,
                              self.alive_interval, self.down_interval,
                              self.transitions,
                              advertised=self._advertised or None,
                              catalog=catalog,
                              structural_interval=self.structural_interval)
        _atomic_write(self.status_path,
                      json.dumps(status, ensure_ascii=False, indent=2) + "\n")
        md_path = os.path.splitext(self.status_path)[0] + ".md"
        _atomic_write(md_path, render_status_md(status))
        return status

    def loop(self, max_iterations: int | None = None) -> None:
        iterations = 0
        while True:
            self.run_once()
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                return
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
    ap.add_argument("--alive-interval", type=float, default=3600.0,
                    help="seconds between probes for a model that answered (default 3600)")
    ap.add_argument("--down-interval", type=float, default=21600.0,
                    help="seconds between probes for a model that is down (default 21600)")
    ap.add_argument("--structural-interval", type=float, default=86400.0,
                    help="seconds between probes for a model whose last failure cannot "
                         "fix itself (400/402/403/404/410: removed, unpaid, no permission, "
                         "or refuses chat) — default 86400. Set equal to --down-interval "
                         "to probe every down model the same")
    ap.add_argument("--batch", type=int, default=5,
                    help="max models to probe per pass (default 5)")
    ap.add_argument("--tick", type=float, default=10.0,
                    help="seconds to sleep between passes (default 10)")
    ap.add_argument("--pace", type=float, default=0.0,
                    help="seconds to sleep between probes inside a pass (default 0)")
    ap.add_argument("--discover-interval", type=float, default=600.0,
                    help="seconds between /models refreshes (default 600)")
    ap.add_argument("--once", action="store_true",
                    help="probe up to --batch due models, write status, exit")
    ap.add_argument("--no-stream", action="store_true",
                    help="skip the streaming/TTFT probe (halves requests per probe)")
    ap.add_argument("--check-tools", action="store_true",
                    help="also test function calling on models that answered")
    ap.add_argument("--contains", default="", help="only monitor models matching this substring")
    ap.add_argument("--webhook", default="",
                    help="POST a JSON transition to this URL on up/down changes")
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
        check_stream=not args.no_stream, check_tools=args.check_tools,
        contains=args.contains, webhook=args.webhook)
    sys.stderr.write(
        f"modellens-monitor: {ep.name} — alive every {args.alive_interval:g}s, "
        f"down every {args.down_interval:g}s, batch {args.batch}\n")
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
