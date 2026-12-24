#!/usr/bin/env python3
"""
ModelLens — multi-provider model quality, visible.

An MCP server (stdio transport, JSON-RPC 2.0) that turns any OpenAI-compatible
gateway into an observable, rankable set of models: it discovers what a provider
actually serves, probes what works right now (latency, success, streaming, tool
calling), keeps the history, and answers "which model should I use?".

Zero third-party dependencies: Python 3.9+ standard library only.

Tools
-----
  list_models   what each endpoint advertises
  probe         probe models now (latency / success / streaming / tools)
  ranking       quality ranking built from real call history
  recommend     best model for a task profile (fast | cheap | capable)
  report        the whole picture as markdown

Usage
-----
  python3 modellens.py [--config config.json] [--data history.json]

config.json:
  {"endpoints": [{"name": "magpie", "base_url": "http://127.0.0.1:3425/v1"}]}
"""
from __future__ import annotations

import argparse
import calendar
import contextlib
import hashlib
import json
import math
import os
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from statistics import median

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "modellens"
SERVER_VERSION = "0.11.2"

# Every request ModelLens makes carries this. Magpie derives its usage-log
# `agent` field from the User-Agent (or, with none, from the executable name),
# so our probes otherwise arrive under names we cannot predict
# (`Python-urllib`, `ModelLens-Monitor`, `Simple-Launcher-Executable`) and the
# passive-evidence filter cannot tell our traffic from a real client's.
CLIENT_USER_AGENT = f"modellens/{SERVER_VERSION}"

# How hard a probe pushes a model: enough to expose broken routing, cheap enough
# to run often. A probe is a real request, so it costs a few tokens.
PROBE_PROMPT = "Reply with exactly: OK"
PROBE_MAX_TOKENS = 512
# Every probe request's output cap lives here so request_plan() reserves the
# same numbers probe_model()/probe_tools()/probe_json() actually send.
STREAM_PROBE_MAX_TOKENS = 32
JSON_PROBE_MAX_TOKENS = 64
TOOLS_PROBE_MAX_TOKENS = 256
PROBE_TIMEOUT = 90

# A gateway backed by Cloudflare can reject the *probe client* with HTTP 403
# "The site owner has blocked access based on your browser's signature"
# (Cloudflare Error 1010). That is a TLS/HTTP fingerprint judgement on the
# caller, not an auth or permission problem with the model: the very same
# request succeeds with a normal User-Agent and from real clients. Recorded
# as a model failure it falsely marks the whole provider dead and, because
# 403 is structural, hides it for 24 hours.
CLIENT_BLOCK_MARKERS = (
    "browser's signature",
    "browser's tls signature",
    "error 1010",
)


def is_client_block(row: dict) -> bool:
    """True when the gateway rejected our probe client, not the model."""
    if row.get("error_type") == "client_blocked":
        return True
    if row.get("status") not in (403, "403"):
        return False
    text = str(row.get("error") or "").lower()
    return any(marker in text for marker in CLIENT_BLOCK_MARKERS)
# A per-read socket timeout is not a deadline: a gateway that sends an SSE
# keep-alive every 30s resets it forever, and the audit hangs mid-catalog
# (observed on a real 359-model run, stuck 18+ minutes on one model). This caps
# the whole streaming probe in wall-clock time.
PROBE_SSE_DEADLINE_S = 45
PROBE_WORKERS_DEFAULT = 1  # sequential by default: concurrent probes can self-induce 429s
PROBE_WORKERS_MAX = 16     # hard ceiling: workers=500 would be a thread storm
PROBE_MAX_LIMIT = 200      # ceiling for probe limit; a negative would slice backwards
RANKING_DEFAULT_LIMIT = 20
LIST_MODELS_MAX_LIMIT = 1000

# Scoring weights for the 0-100 quality score.
W_SUCCESS = 50.0
W_LATENCY = 30.0
W_CANCEL = 20.0
LATENCY_REFERENCE_MS = 8000.0  # a median at or above this scores 0 on latency
MIN_EVIDENCE = 5  # fewer probes than this is flagged low_evidence
WILSON_Z = 1.96   # 95% confidence


def wilson_lower(successes: int, n: int, z: float = WILSON_Z) -> float:
    """Lower bound of the Wilson score interval, in [0, 1].

    Scoring on this instead of the raw rate means one lucky probe (1/1) cannot
    outrank a model that succeeded 40 times out of 40.
    """
    if n <= 0:
        return 0.0
    p = successes / n
    z2 = z * z
    centre = p + z2 / (2 * n)
    margin = z * math.sqrt((p * (1 - p) + z2 / (4 * n)) / n)
    return max(0.0, (centre - margin) / (1 + z2 / n))
FAST_MIN_SUCCESS = 90.0  # 'fast' only routes to models at or above this success rate
STALE_AFTER_HOURS = 6.0  # evidence older than this is too old to route on:
# the probe cron runs every 2h, so 6h is three missed cycles. A model that was
# healthy this morning can be quota-blocked by noon on a free tier.


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _classify_network_error(exc: Exception) -> tuple[str, str]:
    """Map a network exception to (error_type, message) for the history row.

    urllib wraps most transport failures in URLError with a .reason; the
    concrete reason class says *why* the request died (timeout vs refused vs
    DNS vs TLS), so history records the cause instead of a bare "status 0".
    """
    reason = getattr(exc, "reason", None)
    if reason is None:
        reason = exc
    msg = str(reason) or str(exc)
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in msg.lower():
        return "timeout", msg
    if isinstance(reason, ConnectionRefusedError):
        return "conn_refused", msg
    if isinstance(reason, ConnectionResetError):
        return "conn_reset", msg
    if isinstance(reason, ConnectionError):
        return "conn_error", msg
    if isinstance(reason, socket.gaierror):
        return "dns_error", msg
    if isinstance(reason, ssl.SSLError):
        return "ssl_error", msg
    return "network_error", msg


def _network_error_body(exc: Exception) -> dict:
    """Body shape returned when a transport-level error swallowed the request."""
    etype, msg = _classify_network_error(exc)
    return {"__error__": {"type": etype, "message": msg[:300]}}


def _post(url: str, payload: dict, timeout: float, headers: dict | None = None) -> tuple[int, dict, float]:
    body = json.dumps(payload).encode()
    hdrs = {"Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": CLIENT_USER_AGENT}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    started = time.monotonic()  # monotonic: NTP jumps must not make latency negative
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, _maybe_json(raw), (time.monotonic() - started) * 1000.0
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, _maybe_json(raw), (time.monotonic() - started) * 1000.0
    except Exception as exc:
        return 0, _network_error_body(exc), (time.monotonic() - started) * 1000.0


def _get(url: str, timeout: float, headers: dict | None = None) -> tuple[int, dict, float]:
    hdrs = {"Accept": "application/json", "User-Agent": CLIENT_USER_AGENT}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, _maybe_json(raw), (time.monotonic() - started) * 1000.0
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, _maybe_json(raw), (time.monotonic() - started) * 1000.0
    except Exception as exc:
        return 0, _network_error_body(exc), (time.monotonic() - started) * 1000.0


def _maybe_json(raw: str):
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw[:500]}


# --------------------------------------------------------------------------
# Endpoint / model discovery
# --------------------------------------------------------------------------

class Endpoint:
    def __init__(self, cfg: dict):
        self.name = cfg.get("name") or cfg.get("base_url", "endpoint")
        self.base_url = cfg["base_url"].rstrip("/")
        self.api_key = cfg.get("api_key") or cfg.get("apiKey") or ""
        self.enabled = cfg.get("enabled", True)
        self.models_filter = cfg.get("models") or []
        # Manual truth for what probes cannot measure (json mode, vision, context
        # window). The proxy gates on capabilities, and guessing would either
        # block a working model or route a request that must fail.
        caps = cfg.get("capabilities")
        self.capabilities = caps if isinstance(caps, dict) else {}

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    @property
    def models_url(self) -> str:
        return f"{self.base_url}/models"

    def headers(self) -> dict:
        # A gateway that listens on localhost usually accepts any key; sending a
        # placeholder keeps providers that require a header happy.
        return {"Authorization": f"Bearer {self.api_key or 'modellens'}"}


def _parse_pricing(item: dict) -> dict:
    """Best-effort read of per-million-token pricing from a /models entry.

    Providers disagree on the field name and shape. Anything we cannot read is
    reported as None so `cheap` can fall back honestly instead of guessing.
    """
    raw = item.get("priced") or item.get("pricing") or {}
    if not isinstance(raw, dict):
        return {"input": None, "output": None}

    def num(v):
        try:
            f = float(v)
            return f if f >= 0 else None
        except (TypeError, ValueError):
            return None

    return {"input": num(raw.get("input")), "output": num(raw.get("output"))}


def _parse_cap_meta(item: dict) -> dict:
    """Best-effort context window / vision flags from a /models entry.

    Providers disagree about both the field names and whether they publish them
    at all, so every value is Optional: unknown must stay unknown rather than
    becoming a false "no" that gates a capable model out of routing.
    """
    ctx = None
    for key in ("context_length", "context_window", "max_context_length",
                "max_model_len", "max_input_tokens"):
        v = item.get(key)
        if isinstance(v, (int, float)) and v > 0:
            ctx = int(v)
            break
    if ctx is None:
        top = item.get("top_provider")
        if isinstance(top, dict) and isinstance(top.get("context_length"), (int, float)):
            ctx = int(top["context_length"]) or None
    vision = None
    arch = item.get("architecture")
    if isinstance(arch, dict):
        mods = arch.get("input_modalities")
        if isinstance(mods, list):
            vision = any(str(m).lower() in ("image", "vision") for m in mods)
    if vision is None:
        for key in ("supports_vision", "vision"):
            if isinstance(item.get(key), bool):
                vision = item[key]
                break
    return {"context_length": ctx, "vision": vision}


# --------------------------------------------------------------------------
# Model type: chat / embedding / image / audio / video / unknown
# --------------------------------------------------------------------------
# Aggregating gateways mix every modality into one /models list. Probing an
# embedding or video model with /chat/completions always fails, and the old
# report filed that next to genuinely dead chat models. Classification is
# deliberately conservative: metadata first, then strong name signals, and
# anything ambiguous stays "unknown" (still probed) rather than guessed.
# A wrong non-chat label would silently hide a working chat model, which is
# worse than one wasted probe.

MODEL_TYPES = ("chat", "embedding", "image", "audio", "video", "unknown")
NON_CHAT_TYPES = frozenset({"embedding", "image", "audio", "video"})

# Strong name signals only. Bare "vision"/"vl"/"multimodal" are chat models
# that accept images, never image generators, so they must not appear here.
_NAME_TYPE_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = tuple(
    (kind, re.compile(pat)) for kind, pat in (
        ("embedding",
         r"embed|bge[-_/]|(^|[-_/])e5[-_/]|gte[-_/]|voyage|jina[-_/].*embed"
         r"|nomic|mxbai|arctic-embed|text-embedding|multilingual-e5"),
        ("video",
         r"(^|[-_/])sora|veo[-_/0-9]|(^|[-_/])kling|runway|gen[-_]?[34]([-_/]|$)|(^|[-_/])pika|luma"
         r"|dream-machine|hailuo|minimax-video|wan[-_]?2|wanx|seedance"
         r"|hunyuan-video|cogvideo|mochi|ltx-video|video[-_/]?(gen|generation)"
         r"|[-_/]video($|[-_/])|text-to-video|image-to-video|t2v|i2v"),
        ("image",
         r"dall[-_]?e|gpt-image|imagen|flux|stable-diffusion|sdxl|sd3"
         r"|midjourney|ideogram|recraft|seedream|cogview|kolors|qwen-image"
         r"|hunyuan-image|image[-_/]?(gen|generation|edit)|text-to-image"
         r"|[-_/]image($|[-_/])|z-image|hidream|playground-v|aura[-_]?flow"),
        ("audio",
         r"whisper|[-_/]tts($|[-_/])|text-to-speech|speech[-_/]?(synthesis|recognition)"
         r"|transcri|parakeet|sensevoice|cosyvoice|kokoro|f5-tts|elevenlabs"
         r"|musicgen|(^|[-_/])suno|(^|[-_/])udio|voice[-_/]?clone|asr($|[-_/])|[-_/]asr"
         r"|audio[-_/]?(gen|generation|transcription)|gpt-4o-mini-tts"),
    ))

# Error-body signals: a 400 that names the right endpoint or modality is
# evidence, not a failure. Checked only on failed chat probes.
_ERROR_TYPE_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = tuple(
    (kind, re.compile(pat)) for kind, pat in (
        ("embedding", r"/embeddings|embedding model|not.*chat.*embedding"),
        ("video", r"/videos|video (generation|model)|text-to-video|image-to-video"),
        ("image", r"/images|image (generation|model)|text-to-image|dall"),
        ("audio", r"/audio|audio (model|transcription)|text-to-speech|speech model|whisper"),
    ))


def _type_from_metadata(item: dict) -> str | None:
    """Type from /models metadata, or None when the gateway does not say."""
    arch = item.get("architecture")
    if isinstance(arch, dict):
        modality = str(arch.get("modality") or "").lower()
        if "->" in modality:  # OpenRouter shape: "text+image->text"
            out = modality.split("->", 1)[1]
            for kind in ("embedding", "video", "image", "audio"):
                if kind in out:
                    return kind
            if "text" in out:
                return "chat"
        outs = arch.get("output_modalities")
        if isinstance(outs, list) and outs:
            lowered = [str(o).lower() for o in outs]
            for kind in ("embedding", "video", "image", "audio"):
                if kind in lowered:
                    return kind
            if "text" in lowered:
                return "chat"
    for key in ("modality", "type", "model_type", "task"):
        v = str(item.get(key) or "").lower()
        if v in MODEL_TYPES and v != "unknown":
            return v
        if "embed" in v:
            return "embedding"
        if "video" in v:
            return "video"
        if "image" in v and "text" not in v:
            return "image"
        if any(w in v for w in ("audio", "speech", "tts", "transcri")):
            return "audio"
        if v in ("chat", "text-generation", "conversational"):
            return "chat"
    return None


def classify_model_type(model: str, item: dict | None = None) -> tuple[str, str]:
    """(type, source) for a model id; source is metadata|name|unknown.

    Unknown is a real answer: the model still gets a chat probe, and a
    successful probe is what earns it the "chat" label.
    """
    if isinstance(item, dict):
        kind = _type_from_metadata(item)
        if kind:
            return kind, "metadata"
    name = (model or "").lower()
    # Chat families with audio/image in the name are still chat endpoints;
    # only the dedicated generation lines above may claim them.
    if "audio-preview" in name or "realtime" in name:
        return "unknown", "unknown"
    for kind, pat in _NAME_TYPE_PATTERNS:
        if pat.search(name):
            return kind, "name"
    return "unknown", "unknown"


def _type_from_error(text: str) -> str | None:
    """Non-chat type named by a failed probe's error body, if any."""
    lowered = (text or "").lower()
    if not lowered:
        return None
    for kind, pat in _ERROR_TYPE_PATTERNS:
        if pat.search(lowered):
            return kind
    if "does not support chat" in lowered or "not a chat model" in lowered:
        return "unknown"  # non-chat, but the gateway did not say which kind
    return None


def discover_models_detailed(ep: Endpoint, timeout: float = 20) -> list[dict]:
    """Advertised models with best-effort metadata.

    [{id, pricing, context_length, vision, type, type_source}] — extra keys are Optional and
    do not change the shape existing callers rely on. The proxy passes a short
    timeout: it rebuilds its routing table in the background and must not hang
    a request behind a slow /models.
    """
    status, body, _ = _get(ep.models_url, timeout=timeout, headers=ep.headers())
    if status != 200 or not isinstance(body, dict):
        return []
    data = body.get("data")
    if not isinstance(data, list):
        return []
    found: list[dict] = []
    seen: set[str] = set()
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            mid = str(item["id"])
            pricing = _parse_pricing(item)
            meta = _parse_cap_meta(item)
            kind, kind_source = classify_model_type(mid, item)
        elif isinstance(item, str):
            mid = item
            pricing = {"input": None, "output": None}
            meta = {"context_length": None, "vision": None}
            kind, kind_source = classify_model_type(mid)
        else:
            continue
        if mid in seen:
            continue
        if ep.models_filter and not any(f in mid for f in ep.models_filter):
            continue
        seen.add(mid)
        found.append({"id": mid, "pricing": pricing, **meta,
                      "type": kind, "type_source": kind_source})
    found.sort(key=lambda d: d["id"])
    return found


def discover_models(ep: Endpoint) -> list[str]:
    return [d["id"] for d in discover_models_detailed(ep)]


def _discover_with_pricing(ep):
    """Return (model ids, pricing by id). Best effort: plain discovery fallback."""
    try:
        detailed = discover_models_detailed(ep)
    except Exception:
        detailed = None
    if detailed:
        return [d["id"] for d in detailed], {d["id"]: d.get("pricing") for d in detailed}
    return discover_models(ep), {}


# --------------------------------------------------------------------------
# Probing
# --------------------------------------------------------------------------

def _want_json(args: dict) -> bool:
    """Machine-readable output requested?

    ``format`` accepts "json" (the documented switch); ``json`` accepts the
    boolean MCP clients send. Both are honoured so `--json` on the CLI and
    `{"json": true}` over MCP reach the same code path.
    """
    if (args.get("format") or "").strip().lower() == "json":
        return True
    return _parse_bool(args.get("json"))


def _parse_bool(val, default: bool = False) -> bool:
    """Booleans as MCP clients actually send them.

    The tool schema declares strings, so clients pass true / "true" / "1" /
    "false" / "0". bool("false") is True in Python — parse explicitly instead.
    Unknown strings fall back to the default.
    """
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "y", "on"):
        return True
    if s in ("0", "false", "no", "n", "off"):
        return False
    return default


def _clamp_int(val, default: int, lo: int, hi: int) -> int:
    """Coerce a tool argument to an int clamped to [lo, hi].

    -5 would become a Python negative slice and 50000 workers a thread storm,
    so both clamp; unparseable values (None, "", "abc") fall back to default.
    """
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _required_checks(value) -> set[str]:
    """Parse `require`: comma-separated text or a list of check names."""
    if value is None:
        return set()
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("require must list check names as strings")
            raw.extend(item.split(","))
    else:
        raise ValueError("require must be comma-separated check names")
    names = {part.strip().lower() for part in raw if part.strip()}
    unknown = names - set(CHECKS)
    if unknown:
        raise ValueError("unknown check(s): " + ", ".join(sorted(unknown))
                         + " (use " + ", ".join(CHECKS) + ")")
    return names


def _min_samples(value) -> int:
    """Positive integer sample floor; accepts an int or an ASCII digit string."""
    if value is None or value == "":
        return 1
    if isinstance(value, bool):
        raise ValueError("min_samples must be a positive integer")
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        n = int(value.strip())
    else:
        raise ValueError("min_samples must be a positive integer")
    if n < 1:
        raise ValueError("min_samples must be a positive integer")
    return n


def _is_valid_chat_response(body) -> tuple[bool, str]:
    """Strictly validate an OpenAI-compatible chat response.

    HTTP 200 lies in three common ways: gateways (OneAPI/NewAPI/OpenRouter)
    wrap an upstream error as {"error": ...} with status 200, they return
    choices: [], and non-JSON pages (502 HTML, empty bodies) come back wrapped
    as {"raw": ...} by _maybe_json — which isinstance(body, dict) would accept.
    """
    if not isinstance(body, dict):
        return False, "non_json"
    if "error" in body and body["error"]:
        return False, "body_error"
    if set(body.keys()) == {"raw"} or not body:
        return False, "non_json_raw"
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return False, "empty_choices"
    first = choices[0]
    if not isinstance(first, dict):
        return False, "invalid_choice"
    if first.get("finish_reason") == "error":
        return False, "finish_error"
    msg = first.get("message") or {}
    if not isinstance(msg, dict):
        return False, "invalid_message"
    has_payload = bool(
        (isinstance(msg.get("content"), str) and msg["content"].strip())
        or (isinstance(msg.get("reasoning_content"), str) and msg["reasoning_content"].strip())
        or msg.get("tool_calls")
    )
    return (True, "") if has_payload else (False, "empty_content")


def _failure_message(status: int, body, reason: str) -> tuple[str, str | None]:
    """Human error text + transport error_type for a failed probe."""
    if isinstance(body, dict):
        net = body.get("__error__")
        if isinstance(net, dict):
            return (f"{net.get('type')}: {net.get('message')}")[:300], str(net.get("type"))
        err = body.get("error")
        if isinstance(err, dict):
            m = str(err.get("message") or err.get("code") or "")
            if m:
                return m[:300], None
        elif err:
            return str(err)[:300], None
    if status == 200:
        return f"HTTP 200 without a valid completion ({reason or 'invalid body'})", None
    return f"HTTP {status}", None


def _open_stream(ep: Endpoint, model: str, timeout: float | None = None):
    """Open a stream:true chat completion. Returns (status, resp|None, ms, err).

    err is None on success; on failure it is {"type": ..., "message": ...} or a
    short text. Separated from the SSE loop so tests can stub the transport.
    """
    tmo = PROBE_TIMEOUT if timeout is None else timeout
    payload = {"model": model,
               "messages": [{"role": "user", "content": PROBE_PROMPT}],
               "max_tokens": STREAM_PROBE_MAX_TOKENS,
               "stream": True}
    req = urllib.request.Request(
        ep.chat_url, data=json.dumps(payload).encode("utf-8"),
        headers={**ep.headers(), "Content-Type": "application/json",
                 "Accept": "text/event-stream",
                 "User-Agent": CLIENT_USER_AGENT},
        method="POST")
    started = time.monotonic()
    try:
        resp = urllib.request.urlopen(req, timeout=tmo)
        return resp.status, resp, (time.monotonic() - started) * 1000.0, None
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            raw = ""
        return exc.code, None, (time.monotonic() - started) * 1000.0, raw or f"HTTP {exc.code}"
    except Exception as exc:
        etype, msg = _classify_network_error(exc)
        return 0, None, (time.monotonic() - started) * 1000.0, {"type": etype, "message": msg}


def _probe_stream_sse(ep: Endpoint, model: str, timeout: float | None = None) -> dict:
    """Streaming probe: validate SSE blocks, measure TTFT and total latency.

    stream_ok means HTTP 200 AND at least one delta chunk carrying real output
    AND no error block inside the stream. The stream probe caps output at
    STREAM_PROBE_MAX_TOKENS and reads to its end so a trailing error or abort is
    not mistaken for success; `complete` records a proper finish_reason/[DONE].
    """
    out = {"ok": False, "status": 0, "ttft_ms": None, "latency_ms": None, "error": None}
    if timeout is None:
        status, resp, open_ms, err = _open_stream(ep, model)
    else:
        status, resp, open_ms, err = _open_stream(ep, model, timeout=timeout)
    out["status"] = status
    if resp is None:
        out["latency_ms"] = round(open_ms, 1)
        if isinstance(err, dict):
            out["error"] = f"{err.get('type')}: {err.get('message')}"[:300]
        else:
            out["error"] = str(err or f"HTTP {status}")[:300]
        return out
    t0 = time.monotonic()
    ttft_ms = None
    chunks = 0
    completed = False
    timed_out = False
    try:
        for raw_line in resp:
            if time.monotonic() - t0 > PROBE_SSE_DEADLINE_S:
                # Keep-alives can extend a per-read timeout indefinitely; only
                # wall-clock time can end a stream that never delivers a token.
                timed_out = True
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                completed = True
                break
            try:
                ev = json.loads(data_str)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("error"):
                e = ev["error"]
                out["error"] = ((e.get("message") if isinstance(e, dict) else str(e))
                                or "stream error")[:200]
                break
            choices = ev.get("choices") if isinstance(ev, dict) else None
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                finish = choices[0].get("finish_reason")
                if finish in ("error", "content_filter"):
                    out["error"] = f"stream ended with {finish}"
                    break
                if finish in ("stop", "length", "tool_calls", "function_call"):
                    completed = True
            delta = (choices[0].get("delta")
                     if isinstance(choices, list) and choices
                     and isinstance(choices[0], dict) else None) or {}
            content = delta.get("content")
            reasoning = delta.get("reasoning_content")
            has_token = ((isinstance(content, str) and content.strip())
                         or (isinstance(reasoning, str) and reasoning.strip())
                         or delta.get("tool_calls"))
            if has_token:
                if ttft_ms is None:
                    # From request start, not from headers: many gateways hold
                    # the headers until the first token, and timing from
                    # headers then reported TTFT as ~0ms.
                    ttft_ms = open_ms + (time.monotonic() - t0) * 1000.0
                chunks += 1
        out["latency_ms"] = round(open_ms + (time.monotonic() - t0) * 1000.0, 1)
        if chunks > 0 and not timed_out and not out["error"]:
            out["ok"] = True
            out["complete"] = completed
            out["ttft_ms"] = round(ttft_ms, 1)
        elif timed_out:
            out["error"] = f"stream stalled past {PROBE_SSE_DEADLINE_S}s"
        elif not out["error"]:
            out["error"] = "no token chunk received (gateway may not stream)"
    except Exception as exc:
        etype, _ = _classify_network_error(exc)
        out["error"] = f"stream aborted ({etype})"
    finally:
        try:
            resp.close()
        except Exception:
            pass
    return out


def probe_model(ep: Endpoint, model: str, check_stream: bool = True,
                timeout: float | None = None) -> dict:
    """Run one real request. Cancelled/failed/timeout are all recorded.

    ``timeout`` is the per-request deadline in seconds (``None`` = PROBE_TIMEOUT).
    The monitor derives it per model from that model's own successful latencies:
    a model that normally answers in ~2 s needs a far shorter deadline than the
    flat 90 s that let a handful of hung models eat a third of all probe time.
    """
    tmo = PROBE_TIMEOUT if timeout is None else timeout
    out: dict = {
        "model": model,
        "endpoint": ep.name,
        "ok": False,
        "status": 0,
        "latency_ms": None,
        "stream_ok": None,
        "tools_ok": None,
        "error": None,
        "error_type": None,
        "type": "unknown",
        "probed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    kind, kind_source = classify_model_type(model)
    out["type"] = kind
    if kind in NON_CHAT_TYPES:
        # A chat probe against an embedding/image/audio/video model can only
        # fail; recording that as "down" was the bug. Skip the request and
        # label it, so reports can count it separately from dead chat models.
        out["error"] = f"non-chat model ({kind}, by {kind_source}); chat probe skipped"
        out["error_type"] = "non_chat"
        return out

    status, body, ms = _post(
        ep.chat_url,
        {"model": model,
         "messages": [{"role": "user", "content": PROBE_PROMPT}],
         "max_tokens": PROBE_MAX_TOKENS,
         "stream": False},
        timeout=tmo,
        headers=ep.headers(),
    )
    out["status"] = status
    out["latency_ms"] = round(ms, 1)

    valid, reason = _is_valid_chat_response(body)
    if status == 200 and valid:
        out["ok"] = True
        out["type"] = "chat"  # proven by a real completion, not guessed
        msg = body["choices"][0].get("message") or {}
        content = msg.get("content")
        out["visible_ok"] = isinstance(content, str) and bool(content.strip())
        out["exact_ok"] = isinstance(content, str) and content.strip() == "OK"
        out["reply"] = (content or "")[:80] if isinstance(content, str) else None
    else:
        text, etype = _failure_message(status, body, reason)
        out["error"] = text
        out["error_type"] = etype
        if is_client_block(out):
            out["error_type"] = "client_blocked"
        if status in (400, 404, 422):
            named = _type_from_error(text)
            if named in NON_CHAT_TYPES:
                out["type"] = named
                out["error_type"] = "non_chat"
                out["error"] = f"non-chat model ({named}, per gateway error): {text}"[:300]

    if check_stream and out["ok"]:
        if timeout is None:
            sres = _probe_stream_sse(ep, model)
        else:
            sres = _probe_stream_sse(ep, model, timeout=tmo)
        out["stream_ok"] = sres["ok"]
        out["complete_ok"] = sres.get("complete") if sres["ok"] else False
        out["ttft_ms"] = sres["ttft_ms"]
        if not sres["ok"]:
            out["stream_error"] = sres["error"]

    return out


def probe_tools(ep: Endpoint, model: str, timeout: float | None = None) -> bool | None:
    tool = {
        "type": "function",
        "function": {
            "name": "modellens_ping",
            "description": "Return the word pong.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    }
    status, body, _ = _post(
        ep.chat_url,
        {"model": model,
         "messages": [{"role": "user", "content": "Call modellens_ping."}],
         "tools": [tool],
         "max_tokens": TOOLS_PROBE_MAX_TOKENS,
         "stream": False},
        timeout=PROBE_TIMEOUT if timeout is None else timeout,
        headers=ep.headers(),
    )
    if status != 200:
        return None
    valid, _reason = _is_valid_chat_response(body)
    if not valid:
        return None
    msg = body["choices"][0].get("message") or {}
    calls = msg.get("tool_calls") or []
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        return False
    fn = calls[0].get("function")
    if not isinstance(fn, dict) or fn.get("name") != "modellens_ping":
        return False
    try:
        return isinstance(fn.get("arguments"), str) and json.loads(fn["arguments"]) == {}
    except ValueError:
        return False


def probe_json(ep: Endpoint, model: str, timeout: float | None = None) -> bool | None:
    status, body, _ = _post(ep.chat_url, {
        "model": model, "stream": False, "max_tokens": JSON_PROBE_MAX_TOKENS,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": 'Return exactly this JSON object: {"ping":"pong"}'}],
    }, timeout=PROBE_TIMEOUT if timeout is None else timeout, headers=ep.headers())
    if status != 200:
        return None
    if not _is_valid_chat_response(body)[0]:
        return False
    try:
        return json.loads(body["choices"][0]["message"].get("content")) == {"ping": "pong"}
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------
# History store
# --------------------------------------------------------------------------

class Store:
    """JSON store of probe results, bounded to the last N rows per model.

    Safe with several threads AND several processes writing the same file (the
    MCP server and the CLI batch both open one):

    * an RLock for threads, plus an advisory file lock for processes — the
      read-modify-write in append() would otherwise lose a whole probe batch
      when two writers interleave (each reloads, each extends, last one wins);
    * change detection by CONTENT HASH, not mtime: a restored backup, `rsync -t`
      or a coarse filesystem can leave mtime equal or older, and `mtime >` then
      never notices a foreign write;
    * a UNIQUE temp file + fsync + os.replace (a fixed ".tmp" name races two
      concurrent saves: one moves a half-written or already-moved file);
    * on Windows os.replace raises PermissionError while ANY other process holds
      the file open, so the rename retries for ~1 s;
    * a corrupt file is copied aside instead of being overwritten.
    """

    def __init__(self, path: str, keep: int = 200):
        self.path = path
        self.keep = keep
        self.rows: list[dict] = []
        self._lock = threading.RLock()
        self._hash: str | None = None   # sha256 of the bytes we last read/wrote
        self._unsaved: list[dict] = []  # added since the last successful write
        # append() writes only the new rows here instead of rewriting the
        # whole file (79.5 ms per probe at 1084 rows, and linear in history).
        self.journal_path = (path + ".journal") if path else ""
        self._journal_off = 0
        self._load()

    # -- reading ---------------------------------------------------------
    def _read_bytes(self) -> bytes | None:
        if not self.path:
            return None
        try:
            with open(self.path, "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            return None
        # Other read errors must propagate: treating a busy file as missing
        # would allow the next save to replace another writer's history.

    def _load_from(self, raw: bytes | None) -> None:
        if not raw:
            self.rows, self._hash = [], None
            return
        try:
            data = json.loads(raw.decode("utf-8"))
            rows = data.get("rows") if isinstance(data, dict) else data
            self.rows = list(rows or []) if isinstance(rows, (list, type(None))) else []
        except Exception:
            self._keep_corrupt(raw)
            self.rows = []
        self._hash = hashlib.sha256(raw).hexdigest()

    def _keep_corrupt(self, raw: bytes) -> None:
        """Copy an unreadable history aside so a later save cannot destroy it."""
        if not self.path:
            return
        target = f"{self.path}.corrupt-{int(time.time())}"
        try:
            with open(target, "xb") as fh:
                fh.write(raw)
            sys.stderr.write(f"modellens: unreadable history; kept a copy at {target}\n")
        except OSError:
            pass

    def _load(self) -> None:
        self._load_from(self._read_bytes())
        self._journal_off = 0
        self._apply_journal()

    def _reload_if_changed(self) -> bool:
        changed = False
        raw = self._read_bytes()
        if raw is not None and hashlib.sha256(raw).hexdigest() != self._hash:
            self._load_from(raw)
            self._journal_off = 0
            changed = True
        return self._apply_journal() or changed

    def _apply_journal(self) -> bool:
        """Read rows appended since the last full write (see append()).

        Only complete lines are consumed: a writer may be mid-line when a
        reader looks, and the partial line is re-read next time. A journal
        that shrank means another writer compacted it, so the whole file is
        reloaded first.
        """
        if not self.journal_path:
            return False
        try:
            size = os.path.getsize(self.journal_path)
        except OSError:
            return False
        if size < self._journal_off:        # compacted or truncated elsewhere
            self._load_from(self._read_bytes())
            self._journal_off = 0
        if size == self._journal_off:
            return False
        try:
            with open(self.journal_path, "rb") as fh:
                fh.seek(self._journal_off)
                raw = fh.read()
        except OSError:
            return False
        end = raw.rfind(b"\n")
        if end < 0:
            return False
        block = raw[:end + 1]
        new_rows = []
        for line in block.splitlines():
            try:
                obj = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(obj, dict):
                new_rows.append(obj)
        self._journal_off += len(block)
        if not new_rows:
            return False
        self.rows.extend(new_rows)
        self._trim()
        return True

    # -- cross-process lock ----------------------------------------------
    @contextlib.contextmanager
    def _file_lock(self):
        if not self.path:
            yield
            return
        lock_path = self.path + ".lock"
        os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
        fh = open(lock_path, "a+b")
        try:
            # Windows byte-range locks can extend beyond EOF. Writing an
            # initial byte here would itself race another process's lock.
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                # LK_LOCK retries once per SECOND on Windows, so a contended
                # save stalls in 1 s steps. Poll with LK_NBLCK instead.
                deadline = time.monotonic() + 30.0
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.005)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    # -- writing ---------------------------------------------------------
    def _payload(self) -> bytes:
        return json.dumps({"version": 1, "rows": self.rows},
                          ensure_ascii=False).encode("utf-8")

    def _write(self, payload: bytes) -> None:
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".modellens-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            self._replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        if os.name != "nt":             # make the rename itself durable
            try:
                dfd = os.open(d, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass

    @staticmethod
    def _replace(tmp: str, path: str, attempts: int = 100) -> None:
        """os.replace with a ~1 s retry.

        On POSIX the rename is atomic and never fails this way. On Windows it
        raises PermissionError while any process holds a handle on the target
        (readers do not share delete), and an antivirus/indexer can hold it for
        a few milliseconds, so retry instead of failing the whole probe batch.
        """
        last = None
        for i in range(attempts):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last = exc
                if i == attempts - 1:
                    break
                time.sleep(0.01)
        raise last if last else OSError(f"could not replace {path}")

    # -- public API ------------------------------------------------------
    def add(self, rows: list[dict]) -> None:
        """Buffer rows in memory (call save() to persist)."""
        with self._lock:
            self.rows.extend(rows)
            self._unsaved.extend(rows)
            self._trim()

    def save(self) -> None:
        """Persist buffer + anything a concurrent writer added meanwhile."""
        if not self.path:
            self._unsaved = []
            return
        with self._lock, self._file_lock():
            if self._reload_if_changed():
                # Someone else wrote while we held unsaved rows: merge instead
                # of clobbering. Their rows are in self.rows, ours are re-applied.
                self.rows.extend(self._unsaved)
                self._trim()
            payload = self._payload()
            self._write(payload)
            self._hash = hashlib.sha256(payload).hexdigest()
            self._unsaved = []
            self._clear_journal()

    def append(self, rows: list[dict]) -> None:
        """add + persist, writing only the new rows to the journal.

        The classic save() rewrites the whole history (O(history): 79.5 ms at
        1084 rows and linear, so 101,800 rows — the keep=200 cap — would be
        over a second per probe). A probe wave only adds a few rows, so it
        goes to a JSONL journal instead: O(new rows). save() still does a
        full write and compacts the journal back into the one file.
        """
        self.add(rows)
        self._save_journal()

    def _save_journal(self) -> None:
        if not self.path:
            self._unsaved = []
            return
        with self._lock, self._file_lock():
            if self._reload_if_changed():
                self.rows.extend(self._unsaved)
                self._trim()
            if self._unsaved:
                self._append_journal(self._unsaved)
                self._unsaved = []

    def _append_journal(self, rows: list[dict]) -> None:
        if not self.journal_path:
            return
        block = b"".join(json.dumps(r, ensure_ascii=False).encode("utf-8") + b"\n"
                         for r in rows)
        with open(self.journal_path, "ab") as fh:
            fh.write(block)
            fh.flush()
            os.fsync(fh.fileno())
        self._journal_off = os.path.getsize(self.journal_path)

    def _clear_journal(self) -> None:
        """The full file now holds the journal's rows; drop the journal."""
        if not self.journal_path:
            return
        try:
            os.remove(self.journal_path)
        except FileNotFoundError:
            pass
        except OSError:
            try:
                with open(self.journal_path, "wb"):
                    pass
            except OSError:
                pass
        self._journal_off = 0

    def refresh(self) -> bool:
        """Pick up rows another process wrote (CLI batch, another MCP server).

        A long-running server keeps its rows in memory; without this it would
        only ever see its own writes. Returns True when the file had changed.
        """
        if not self.path:
            return False
        with self._lock:
            return self._reload_if_changed()

    def _trim(self) -> None:
        """Keep the newest `keep` rows per (endpoint, model), preserving order.

        Selected by POSITION, not by re-sorting on probed_at: rows without a
        timestamp (imported history, hand-edited files) all compare equal, so
        sorting a newest-first bucket left the
        bucket permanently in reverse and every later trim evicted the middle
        of the history — 10 rows with keep=2 collapsed to [newest, oldest].
        """
        keep_idx: dict[tuple, list[int]] = {}
        for idx in range(len(self.rows) - 1, -1, -1):
            row = self.rows[idx]
            # A tuple, not "endpoint/model": an OpenRouter-style id
            # ("openai/gpt-4o") encodes exactly like endpoint "openai" + model
            # "gpt-4o", so a string key would trim two models as one.
            key = (row.get("endpoint"), row.get("model"))
            bucket = keep_idx.setdefault(key, [])
            if len(bucket) < self.keep:
                bucket.append(idx)
        kept = {i for bucket in keep_idx.values() for i in bucket}
        if len(kept) != len(self.rows):
            self.rows = [r for i, r in enumerate(self.rows) if i in kept]

    def grouped_snapshot(self):
        """One consistent O(history) pass per ranking/table, not one per model."""
        with self._lock:
            rows = list(self.rows)
        grouped = {}
        for r in rows:
            grouped.setdefault((r.get('endpoint'), r.get('model')), []).append(r)
        return grouped

    def for_model(self, endpoint: str, model: str) -> list[dict]:
        with self._lock:               # snapshot: callers must not mutate state
            return [r for r in self.rows
                    if r.get("endpoint") == endpoint and r.get("model") == model]


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------

def _parse_ts(value) -> float | None:
    """Parse a probe 'probed_at' ISO-8601 UTC timestamp to epoch seconds.

    Returns None for missing or unparseable values: age unknown means
    "not proven stale", never "stale by default".
    """
    if not isinstance(value, str):
        return None
    try:
        return calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, TypeError):
        return None


def _format_age(age_hours: float | None) -> str:
    """Short human age for a table column: '12m' / '3h' / '2d' / '-'.

    Takes raw (unrounded) hours so minutes land on real minutes, not on the
    6-minute grid a pre-rounded 0.1h value would impose (1m/6m/12m/...).
    """
    if age_hours is None:
        return "-"
    minutes = age_hours * 60.0
    if minutes < 60:
        return f"{max(1, round(minutes))}m"
    if age_hours < 48:
        return f"{age_hours:.0f}h"
    return f"{age_hours / 24:.0f}d"


def score_model(rows: list[dict], now: float | None = None) -> dict:
    rows = [r for r in rows if r.get("error_type") != "non_chat" and not is_client_block(r)]
    if now is None:
        now = time.time()
    attempts = len(rows)
    oks = [r for r in rows if r.get("ok")]
    failures = attempts - len(oks)
    cancelled = len([r for r in rows if not r.get("ok") and r.get("status") in (0, 499)])
    # bool is an int subclass: a latency_ms of True would corrupt the median.
    latencies = [r["latency_ms"] for r in oks
                 if isinstance(r["latency_ms"], (int, float))
                 and not isinstance(r["latency_ms"], bool)]

    success_rate = (len(oks) / attempts * 100.0) if attempts else 0.0
    cancel_rate = (cancelled / attempts * 100.0) if attempts else 0.0
    med = median(latencies) if latencies else None

    # Freshness of the evidence: the newest probe in these rows. Raw seconds —
    # do NOT round first, or _format_age can only ever show 6-minute steps.
    last_ts = last_ok_ts = None
    for r in rows:
        ts = _parse_ts(r.get("probed_at"))
        if ts is not None and (last_ts is None or ts > last_ts):
            last_ts = ts
        if r.get("ok") and ts is not None and (last_ok_ts is None or ts > last_ok_ts):
            last_ok_ts = ts
    # A failed attempt cannot refresh an earlier success. Legacy times may be unknown.
    success_age = max(0.0, now - last_ok_ts) / 3600 if last_ok_ts is not None else None
    last_success = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last_ok_ts))
                    if last_ok_ts is not None else None)
    age_hours = (max(0.0, now - last_ts) / 3600.0
                 if last_ts is not None else None)
    last_probed_at = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last_ts))
                      if last_ts is not None else None)

    if attempts == 0:
        verdict = "untested"
    elif success_rate == 0 and all(r.get("status") == 404 for r in rows):
        verdict = "dead"
    elif success_rate == 0 and all(r.get("status") == 429 for r in rows):
        verdict = "quota_blocked"
    elif success_rate == 0 and all(r.get("status") in (401, 403) for r in rows):
        verdict = "auth_error"  # a key/permission problem, not a flaky model
    elif cancel_rate >= 30:
        verdict = "unreliable"
    elif success_rate >= 95 and med is not None and med < 3000:
        verdict = "healthy"  # med == 0 must read as fast, and None as unmeasured
    elif success_rate == 0:
        verdict = "failing"  # real failures (500/502/503/timeout), not mixed health
    else:
        verdict = "mixed"

    if (attempts and success_rate > 0 and verdict in ("healthy", "mixed")
            and success_age is not None and success_age > STALE_AFTER_HOURS):
        # Old evidence is not bad evidence — it is no evidence about *now*.
        # Failure verdicts (dead/quota_blocked/auth_error/unreliable/failing)
        # are kept: they say what the last probe found, and the age column
        # says how long ago.
        verdict = "stale"

    if attempts == 0 or success_rate == 0:
        # No evidence, or only failures: nothing to recommend. Keeping this at 0
        # stops a dead or quota-blocked model outranking a merely mediocre one.
        return {
            "attempts": attempts, "ok": 0, "failed": attempts,
            "cancelled": cancelled,
            "success_rate": 0.0, "cancel_rate": round(cancel_rate, 1),
            "success_lower_bound": 0.0, "low_evidence": attempts < MIN_EVIDENCE,
            "median_latency_ms": None, "p95_latency_ms": None,
            "score": 0.0, "verdict": verdict,
            "last_probed_at": last_probed_at, "age_hours": age_hours,
            "last_success_at": last_success, "success_age_hours": success_age,
        }

    # Unknown latency (ok rows with no latency recorded) earns no latency
    # credit — honest, and it also keeps None out of the arithmetic.
    latency_score = (0.0 if med is None
                     else max(0.0, min(1.0, 1.0 - (med / LATENCY_REFERENCE_MS))) * 100.0)
    # Success is scored on the Wilson lower bound, so sample size counts:
    # thin evidence scores lower until more probes confirm it.
    success_evidence = wilson_lower(len(oks), attempts) * 100.0
    score = (success_evidence * W_SUCCESS + latency_score * W_LATENCY
             + max(0.0, 100.0 - cancel_rate * 2.0) * W_CANCEL) / (
        W_SUCCESS + W_LATENCY + W_CANCEL)

    return {
        "attempts": attempts,
        "ok": len(oks),
        "failed": failures,
        "cancelled": cancelled,
        "success_rate": round(success_rate, 1),
        # Lower bound of the 95% Wilson interval: 1/1 ok is ~21%, 20/20 is ~84%.
        "success_lower_bound": round(wilson_lower(len(oks), attempts) * 100.0, 1),
        "low_evidence": attempts < MIN_EVIDENCE,
        "cancel_rate": round(cancel_rate, 1),
        "median_latency_ms": round(med, 1) if med is not None else None,
        "p95_latency_ms": round(
            sorted(latencies)[max(0, math.ceil(len(latencies) * 0.95) - 1)], 1)
            if len(latencies) >= 20 else None,
        "score": round(score, 1),
        "verdict": verdict,
        "last_probed_at": last_probed_at,
        "last_success_at": last_success, "success_age_hours": success_age,
        "age_hours": age_hours,
    }


def build_ranking(store: Store, endpoints: list[Endpoint], now: float | None = None) -> list[dict]:
    store.refresh()  # rankings must include rows another process wrote meanwhile
    if now is None:
        now = time.time()
    # Keyed by the (endpoint, model) TUPLE: "endpoint/model" is ambiguous once
    # a model id contains a slash (openrouter "openai/gpt-4o" vs endpoint
    # "openai" + model "gpt-4o" would collide and one model would vanish).
    models: dict[tuple, dict] = {}
    for ep in endpoints:
        if not ep.enabled:
            continue
        for info in discover_models_detailed(ep):
            mid = info["id"]
            models[(ep.name, mid)] = {
                "endpoint": ep.name, "model": mid,
                "id": f"{ep.name}/{mid}",   # display label, never a key
                "pricing": info["pricing"],
            }
    out = []
    history = store.grouped_snapshot()
    for key, info in models.items():
        stats = score_model(history.get(key, []), now=now)
        out.append({**info, **stats})
    out.sort(key=lambda r: (-r["score"], r["id"]))
    return out


PROFILE_HINTS = {
    "fast": f"lowest median latency among models with success rate >= {FAST_MIN_SUCCESS:.0f}%",
    "cheap": "zero-priced models when the endpoint advertises pricing; otherwise "
             "reliability then latency (true per-token cost is not collected)",
    "capable": "highest operational score (success, speed, stability), then lowest latency",
}


def _zero_priced(row: dict) -> bool:
    p = row.get("pricing") or {}
    return p.get("input") == 0 and p.get("output") == 0


ROUTABLE_VERDICTS = ("healthy", "mixed", "unreliable")


def routing_exclusion(row: dict) -> str | None:
    verdict = row.get("verdict")
    if verdict not in ROUTABLE_VERDICTS:
        return f"verdict:{verdict}"
    if row.get("score", 0) <= 0:
        return "no_positive_score"
    age = row.get("success_age_hours")
    if age is not None and age > STALE_AFTER_HOURS:
        return "verdict:stale"
    return None


def usable_for_routing(ranking: list[dict]) -> list[dict]:
    return [r for r in ranking if routing_exclusion(r) is None]


def order_for_profile(rows: list[dict], profile: str) -> tuple[list[dict], str | None]:
    """Order routing candidates for a profile; second value is an honest note.

    Shared by recommend() (what to suggest) and the proxy (what to route to), so
    the two can never disagree about which model is "fastest" or "cheapest".
    Returns ([], note) when nothing meets the profile's bar.
    """
    profile = (profile or "capable").lower()
    if profile == "fast":
        ok = [r for r in rows if r.get("success_rate", 0) >= FAST_MIN_SUCCESS]
        if not ok:
            return [], f"no model meets the {FAST_MIN_SUCCESS:.0f}% success bar for 'fast'"
        return sorted(ok, key=lambda r: _latency_key(r)), None
    if profile == "cheap":
        free = [r for r in rows if _zero_priced(r)]
        if free:
            return (sorted(free, key=lambda r: (-r.get("success_rate", 0), _latency_key(r))),
                    "zero-priced models (endpoint advertises $0 input/output)")
        return (sorted(rows, key=lambda r: (-r.get("success_rate", 0), _latency_key(r))),
                "no zero-priced model advertised; fell back to reliability then "
                "latency - true per-token cost is not collected")
    return sorted(rows, key=lambda r: (-r.get("score", 0), _latency_key(r))), None


def _latency_key(row: dict):
    lat = row.get("median_latency_ms")
    return (0, lat) if lat is not None else (1, 0.0)


def recommend(ranking: list[dict], profile: str) -> dict:
    profile = (profile or "capable").lower()
    criteria = PROFILE_HINTS.get(profile, PROFILE_HINTS["capable"])
    usable = usable_for_routing(ranking)
    if not usable:
        if any(routing_exclusion(r) == "verdict:stale" for r in ranking):
            return {"profile": profile, "criteria": criteria, "picks": [],
                    "note": f"all models with a passing score are stale "
                            f"(no success in the last {STALE_AFTER_HOURS:.0f}h) — "
                            f"probe again for a fresh recommendation"}
        return {"profile": profile, "criteria": criteria, "picks": [],
                "note": "no model has a passing score yet"}

    ordered, note = order_for_profile(usable, profile)
    if not ordered:
        return {"profile": profile, "criteria": criteria, "picks": [], "note": note}

    return {
        "profile": profile,
        "criteria": criteria,
        "note": note,
        "picks": [
            {"rank": i + 1, "id": r["id"], "score": r["score"],
             "median_latency_ms": r["median_latency_ms"],
             "success_rate": r["success_rate"], "verdict": r["verdict"],
             "attempts": r["attempts"], "age_hours": r.get("age_hours"),
             "success_age_hours": r.get("success_age_hours"),
             "low_evidence": r.get("low_evidence", r["attempts"] < MIN_EVIDENCE)}
            for i, r in enumerate(ordered[:5])
        ],
    }


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

class Context:
    def __init__(self, config_path: str, data_path: str):
        self.config_path = config_path
        self.data_path = data_path
        self.endpoints = load_config(config_path)
        self.store = Store(data_path)


ENDPOINT_PRESETS: dict = {
    # Vendor presets are convenience only: they prefill name/base_url/api-key-env
    # and nothing else. They receive no scoring, ranking or routing preference,
    # and any OpenAI-compatible gateway can be added without one (plain entry).
    # Keep the list vendor-neutral: add well-known gateways together, not one
    # partner at a time (see the vendor-neutrality note in README).
    "opendesign-go": {
        "name": "opendesign-go",
        "base_url": "https://amr-link.open-design.ai/v1",
        "api_key_env": "OPENDESIGN_API_KEY",
    },
    "openrouter": {
        "name": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
    },
    "siliconflow": {
        "name": "siliconflow",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key_env": "SILICONFLOW_API_KEY",
    },
    "deepinfra": {
        "name": "deepinfra",
        "base_url": "https://api.deepinfra.com/v1/openai",
        "api_key_env": "DEEPINFRA_API_KEY",
    },
    "groq": {
        "name": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY",
    },
}


def _resolve_endpoint_entry(entry: dict) -> dict:
    """Expand an optional named provider preset without altering plain entries."""
    preset_name = (entry.get("preset") or "").strip().lower()
    merged = dict(ENDPOINT_PRESETS[preset_name]) if preset_name in ENDPOINT_PRESETS else {}
    merged.update(entry)
    if not (merged.get("api_key") or merged.get("apiKey")):
        env_name = (merged.get("api_key_env") or "").strip()
        if env_name:
            env_val = os.environ.get(env_name, "").strip()
            if env_val:
                merged["api_key"] = env_val
    return merged


def load_config(path: str) -> list[Endpoint]:
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        sys.stderr.write(f"modellens: cannot read config {path}: {exc}\n")
        return []
    raw = data.get("endpoints") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return []
    endpoints = []
    for e in raw:
        if not isinstance(e, dict):
            continue
        resolved = _resolve_endpoint_entry(e)
        if resolved.get("base_url"):
            endpoints.append(Endpoint(resolved))
    return endpoints


def _discovery_failure(ep: Endpoint) -> str | None:
    """Why did /models yield nothing? A wrong key must not read as 'no models'.

    Telling a partner their gateway advertises nothing when their key is simply
    rejected is the kind of first impression that ends a partnership.
    """
    status, body, _ = _get(ep.models_url, timeout=20, headers=ep.headers())
    if status in (401, 403):
        return (f"authentication failed (HTTP {status}) for {ep.name}: the API key is "
                "missing or rejected. Set api_key / the preset's *_API_KEY variable.")
    if status == 404:
        return (f"{ep.models_url} returned 404 for {ep.name}: is this an OpenAI-compatible "
                "gateway (base_url usually ends in /v1)?")
    if status != 200:
        return f"/models returned HTTP {status} for {ep.name}; the gateway is unreachable or unhealthy."
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, list) and not data:
        return f"{ep.name} returned an empty model list: the gateway is up but advertises nothing."
    return None


def tool_list_models(ctx: Context, args: dict) -> str:
    pattern = (args.get("contains") or "").strip().lower()
    limit = _clamp_int(args.get("limit"), 0, 0, LIST_MODELS_MAX_LIMIT)
    lines = []
    for ep in ctx.endpoints:
        if not ep.enabled:
            continue
        found = discover_models_detailed(ep)
        if pattern:
            found = [d for d in found if pattern in d["id"].lower()]
        if not found and not pattern:
            why = _discovery_failure(ep)
            if why:
                lines.append(f"## {ep.name}  ({ep.base_url}) — unavailable\n\n{why}\n")
                continue
        lines.append(f"## {ep.name}  ({ep.base_url}) — {len(found)} models")
        for d in found[:limit or len(found)]:
            lines.append(f"- {d['id']}  [{d['type']}]")
        lines.append("")
    if not lines:
        return "No endpoints configured or reachable. Add one to config.json."
    return "\n".join(lines).rstrip()


PROBE_HARD_DEADLINE_S = PROBE_TIMEOUT + PROBE_SSE_DEADLINE_S + 20


def _probe_one(ep: Endpoint, model: str, check_tools: bool, check_stream: bool = True) -> dict:
    # Belt and braces: per-read timeouts bound a stalled socket, but a gateway
    # that drips bytes resets them. One stuck model used to stall a whole
    # catalog audit, so every probe also runs against a wall-clock deadline.
    box: dict = {}

    def work():
        try:
            box["row"] = probe_model(ep, model, check_stream=check_stream)
        except BaseException as exc:  # noqa: BLE001 - surfaced as a row, never raised
            box["exc"] = exc

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(PROBE_HARD_DEADLINE_S)
    if th.is_alive():
        row = {"model": model, "endpoint": ep.name, "ok": False, "status": 0,
               "latency_ms": (PROBE_HARD_DEADLINE_S * 1000.0),
               "stream_ok": None, "tools_ok": None,
               "error": f"probe exceeded {PROBE_HARD_DEADLINE_S}s (no response)",
               "error_type": "timeout",
               "probed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    elif "exc" in box:
        raise box["exc"]
    else:
        row = box["row"]
    if check_tools and row["ok"]:
        row["tools_ok"] = probe_tools(ep, model)
    mark = "ok" if row["ok"] else f"FAIL({row['status']})"
    extra = f" tools={'yes' if row.get('tools_ok') else 'no'}" if check_tools else ""
    stream_extra = ""
    if row.get("stream_ok") is not None:
        stream_extra = f" stream={'yes' if row['stream_ok'] else 'no'}"
        if row.get("ttft_ms") is not None:
            stream_extra += f" ttft={row['ttft_ms']:.0f}ms"
    print(f"  {ep.name}/{model}: {mark} {row['latency_ms']}ms{stream_extra}{extra}",
          file=sys.stderr)
    return row


class BudgetError(ValueError):
    pass


# Rough prompt-side token allowance per probe check (the output caps below are
# the exact requested caps). Used only for the USD estimate; it is a bound, not
# a bill.
COST_PROMPT_TOKENS = {"chat": 8, "stream": 8, "tools": 200, "json": 16}


def _spend_file():
    return os.environ.get("MODELLENS_SPEND_FILE") or os.path.join(
        os.path.expanduser("~"), ".config", "modellens", "spend.json")


def _spent_today():
    try:
        with open(_spend_file(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0.0
    if data.get("date") != time.strftime("%Y-%m-%d"):
        return 0.0
    try:
        return max(0.0, float(data.get("spent_usd") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def record_spend(amount):
    """Add today's estimated probe spend to the local ledger (MODELLENS_SPEND_FILE)."""
    if not amount or amount <= 0:
        return
    path = _spend_file()
    day = time.strftime("%Y-%m-%d")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    spent = float(data.get("spent_usd") or 0.0) if data.get("date") == day else 0.0
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"date": day, "spent_usd": round(spent + amount, 6)}, fh)


def _estimate_cost(prices, passes, stream, tools, check_json):
    """USD upper-bound estimate from advertised pricing; None if any price is unknown."""
    if not prices:
        return None
    total = 0.0
    for p in prices:
        if not p or p.get("input") is None or p.get("output") is None:
            return None
        i, o = float(p["input"]), float(p["output"])
        total += COST_PROMPT_TOKENS["chat"] * i + PROBE_MAX_TOKENS * o
        if stream:
            total += COST_PROMPT_TOKENS["stream"] * i + STREAM_PROBE_MAX_TOKENS * o
        if tools:
            total += COST_PROMPT_TOKENS["tools"] * i + TOOLS_PROBE_MAX_TOKENS * o
        if check_json:
            total += COST_PROMPT_TOKENS["json"] * i + JSON_PROBE_MAX_TOKENS * o
    return total * passes / 1_000_000.0


def request_plan(args, count, passes, stream, tools, prices=None):
    """Reserve complete passes before starting any worker, even on timeout."""
    attempts = count * passes
    checks = {"chat": PROBE_MAX_TOKENS,
              "stream": STREAM_PROBE_MAX_TOKENS if stream else 0,
              "tools": TOOLS_PROBE_MAX_TOKENS if tools else 0,
              "json": JSON_PROBE_MAX_TOKENS if _parse_bool(args.get("check_json")) else 0}
    requests = {k: attempts if v else 0 for k, v in checks.items()}
    totals = {"max_requests": sum(requests.values()),
              "max_output_tokens": attempts * sum(checks.values())}
    cost = _estimate_cost(prices, passes, stream, tools, _parse_bool(args.get("check_json")))
    limits = {}
    for key in totals:
        if key in args:
            value = args[key]
            if type(value) not in (str, int) or not str(value).isascii() or not str(value).isdigit():
                raise BudgetError(f"{key} must be a non-negative integer")
            limits[key] = int(value)
    for key in ("max_cost", "daily_budget"):
        if key in args and args[key] is not None:
            try:
                value = float(args[key])
            except (TypeError, ValueError):
                raise BudgetError(f"{key} must be a non-negative number (USD)")
            if not math.isfinite(value) or value < 0:
                raise BudgetError(f"{key} must be a non-negative number (USD)")
            limits[key] = value
    daily = None
    if "daily_budget" in limits:
        spent = _spent_today()
        daily = {"limit": limits["daily_budget"], "spent_today": round(spent, 6),
                 "remaining": round(limits["daily_budget"] - spent, 6)}
    exceeded = []
    for key in limits:
        if key == "max_cost":
            if cost is None or cost > limits[key]:
                exceeded.append(key)
        elif key == "daily_budget":
            if cost is None or cost > daily["remaining"]:
                exceeded.append(key)
        elif totals[key] > limits[key]:
            exceeded.append(key)
    plan = {"schema": "modellens/plan@1", "models": count, "passes": passes,
            "calls": requests, **totals, "limits": limits, "exceeded": exceeded,
            "cost_usd": round(cost, 6) if cost is not None else None,
            "cost_known": cost is not None, "allowed": not exceeded}
    if daily is not None:
        plan["daily_budget"] = daily
    return plan


def plan_or_stop(args, plan):
    if "plan" in args and str(args["plan"]).strip().lower() not in ("true", "false", "1", "0"):
        raise BudgetError("plan must be true or false")
    if _parse_bool(args.get("plan")):
        return json.dumps(plan, indent=2)
    if not plan["allowed"]:
        parts = []
        for k in plan["exceeded"]:
            if k in ("max_cost", "daily_budget") and plan.get("cost_usd") is None:
                parts.append(f"{k}: price unknown (limit {plan['limits'][k]})")
            elif k == "daily_budget":
                parts.append(f"daily_budget needs {plan['cost_usd']}, limit {plan['limits'][k]} "
                             f"(spent today {plan['daily_budget']['spent_today']})")
            elif k == "max_cost":
                parts.append(f"max_cost needs {plan['cost_usd']}, limit {plan['limits'][k]}")
            else:
                parts.append(f"{k} needs {plan[k]}, limit {plan['limits'][k]}")
        raise BudgetError("No completions sent. Budget exceeded: " + ", ".join(parts))


def checked_probe(ep, model, tools, stream, check_json):
    row = _probe_one(ep, model, tools, stream)
    if check_json and row.get("ok"):
        row["json_ok"] = probe_json(ep, model)
    return row


def tool_probe(ctx: Context, args: dict) -> str:
    endpoint = (args.get("endpoint") or "").strip()
    model = (args.get("model") or "").strip()
    contains = (args.get("contains") or "").strip().lower()
    limit = _clamp_int(args.get("limit"), 20, 1, PROBE_MAX_LIMIT)
    check_tools = _parse_bool(args.get("check_tools"))
    check_stream = _parse_bool(args.get("check_stream"), default=True)
    workers = _clamp_int(args.get("workers"), PROBE_WORKERS_DEFAULT, 1, PROBE_WORKERS_MAX)

    targets: list[tuple[Endpoint, str]] = []
    prices: list = []
    for ep in ctx.endpoints:
        if not ep.enabled:
            continue
        if endpoint and endpoint != ep.name:
            continue
        models, price_by_id = _discover_with_pricing(ep)
        if model:
            models = [model] if model in models else []
        elif contains:
            models = [m for m in models if contains in m.lower()]
        chosen = models[:limit]
        targets.extend((ep, m) for m in chosen)
        prices.extend(price_by_id.get(m) for m in chosen)

    if not targets:
        return "No models matched. Check endpoint name / model / contains."

    plan = request_plan(args, len(targets), 1, check_stream, check_tools, prices)
    preview = plan_or_stop(args, plan)
    if preview:
        return preview

    def run(target):
        return checked_probe(*target, check_tools, check_stream, _parse_bool(args.get("check_json")))

    if workers > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(run, targets))
    else:
        results = [run(t) for t in targets]

    # One atomic append: merge what other processes wrote meanwhile, add these
    # rows, and persist. add()+save() as two calls would leave a window where a
    # concurrent writer's batch can be clobbered.
    ctx.store.append(results)
    if "daily_budget" in args and plan.get("cost_usd") is not None:
        record_spend(plan["cost_usd"])

    ok = sum(1 for r in results if r["ok"])
    lines = [f"Probed {len(results)} models: {ok} ok, {len(results) - ok} failed.", ""]
    for r in sorted(results, key=lambda x: (not x["ok"],
                                            x["latency_ms"] if x["latency_ms"] is not None else 1e12)):
        line = f"- {r['endpoint']}/{r['model']}: " + (
            f"ok {r['latency_ms']}ms" if r["ok"] else f"FAIL http={r['status']} {r['error']}")
        if r.get("stream_ok") is not None:
            line += f" stream={'yes' if r['stream_ok'] else 'no'}"
            if r.get("ttft_ms") is not None:
                line += f" ttft={r['ttft_ms']:.0f}ms"
        if r.get("tools_ok") is not None:
            line += f" tools={'yes' if r['tools_ok'] else 'no'}"
        if _parse_bool(args.get("check_json")):
            line += " json=" + {True: "yes", False: "no", None: "unknown"}[r.get("json_ok")]
        lines.append(line)
    return "\n".join(lines)


def tool_ranking(ctx: Context, args: dict) -> str:
    ranking = build_ranking(ctx.store, ctx.endpoints)
    if not ranking:
        return "No models discovered. Run probe first."
    limit = _clamp_int(args.get("limit"), RANKING_DEFAULT_LIMIT, 1, 200)
    show_all = _parse_bool(args.get("all"))

    tested = [r for r in ranking if r["attempts"] > 0]
    untested = [r for r in ranking if r["attempts"] == 0]
    tested.sort(key=lambda r: (-r["score"], r["id"]))

    lines = [f"{'model':58s} {'score':>6} {'succ':>6} {'cancel':>7} {'median':>9} {'n':>4}  {'age':>5}  verdict"]
    for r in tested[:limit]:
        med = f"{r['median_latency_ms']:.0f}ms" if r["median_latency_ms"] is not None else "-"
        lines.append(f"{r['id']:58s} {r['score']:6.1f} {r['success_rate']:5.1f}% "
                     f"{r['cancel_rate']:6.1f}% {med:>9} {r['attempts']:4d}  "
                     f"{_format_age(r.get('age_hours')):>5}  {r['verdict']}")
    if show_all:
        lines.append("")
        lines.append(f"## Untested ({len(untested)})")
        for r in untested[:limit]:
            lines.append(f"- {r['id']}")
    else:
        lines.append("")
        lines.append(f"({len(untested)} more untested — pass all=true to list them)")
    stale = [r for r in ranking if r["verdict"] == "stale"]
    if stale:
        lines.append(f"({len(stale)} stale — no success in the last "
                     f"{STALE_AFTER_HOURS:.0f}h, never recommended)")
    return "\n".join(lines)


def tool_recommend(ctx: Context, args: dict) -> str:
    now = time.time()
    ranking = build_ranking(ctx.store, ctx.endpoints, now=now)
    required = _required_checks(args.get('require'))
    minimum = _min_samples(args.get('min_samples', 1))
    if required or minimum > 1:
        history = ctx.store.grouped_snapshot()
        def matches(row):
            checks = capability_evidence(history.get((row['endpoint'], row['model']), []))
            for name in required | {'chat'}:
                item = checks[name]
                ts = _parse_ts(item['at'])
                if (item['tested'] < minimum or item['last'] is not True or ts is None
                        or not 0 <= now - ts <= STALE_AFTER_HOURS * 3600):
                    return False
            return True
        ranking = [r for r in ranking if matches(r)]
        if not ranking:
            return 'No verified candidate: check required capabilities, freshness and sample count.'
    res = recommend(ranking, args.get("profile") or "capable")
    if not res["picks"]:
        return res["note"]
    header = f"Profile: {res['profile']}  ({res['criteria']})"
    if required or minimum > 1:
        header += (f"  [verified: {', '.join(sorted(required | {'chat'}))}; "
                   f"min samples {minimum}; latest pass fresh]")
    lines = [header, ""]
    for p in res["picks"]:
        med = f"{p['median_latency_ms']:.0f}ms" if p["median_latency_ms"] is not None else "-"
        age = _format_age(p.get("age_hours"))
        success_age = p.get("success_age_hours")
        last_ok = _format_age(success_age) + " ago" if success_age is not None else "unknown"
        warning = ", low_evidence" if p["low_evidence"] else ""
        lines.append(f"{p['rank']}. {p['id']} — score {p['score']}, "
                     f"success {p['success_rate']}%, median {med}, {p['verdict']} "
                     f"(n={p['attempts']}{warning}, probed {age} ago, last success {last_ok})")
    if res.get("note"):
        lines += ["", res["note"]]
    return "\n".join(lines)


REPORT_JSON_SCHEMA = "modellens/report@1"


def build_report_json(ctx: "Context", ranking: list[dict]) -> dict:
    """Ranking as data: what `report` prints, minus the prose."""
    verdicts: dict[str, int] = {}
    for r in ranking:
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    return {
        "schema": REPORT_JSON_SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "version": SERVER_VERSION,
        "endpoints": [{"name": e.name, "base_url": e.base_url}
                      for e in ctx.endpoints if e.enabled],
        "probes": len(ctx.store.rows),
        "verdicts": verdicts,
        "models": ranking,
    }


def tool_report(ctx: Context, args: dict) -> str:
    ranking = build_ranking(ctx.store, ctx.endpoints)
    if _want_json(args):
        return json.dumps(build_report_json(ctx, ranking), ensure_ascii=False, indent=2)
    if not ranking:
        return "No models discovered yet."
    total = len(ranking)
    verdicts: dict[str, int] = {}
    for r in ranking:
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1

    lines = ["# ModelLens report", ""]
    lines.append(f"- endpoints: {len([e for e in ctx.endpoints if e.enabled])}")
    lines.append(f"- models discovered: {total}")
    lines.append(f"- probes recorded: {len(ctx.store.rows)}")
    lines.append(f"- generated by: modellens {SERVER_VERSION}")
    lines.append("")
    lines.append("## Verdicts")
    for k in ("healthy", "mixed", "unreliable", "quota_blocked",
              "auth_error", "failing", "dead", "stale", "untested"):
        if verdicts.get(k):
            lines.append(f"- {k}: {verdicts[k]}")

    # Only models with evidence can be ranked. An untested model scores 0, and
    # padding "Top 15" with zeros from untested rows reads as a ranking of them.
    tested = [r for r in ranking if r.get("attempts", 0) > 0]
    untested_n = total - len(tested)
    top = tested[:15]
    thin = [r for r in top if r.get("low_evidence")]
    if thin:
        # A leaderboard of one-probe rows looks authoritative and is not. Say so
        # in the report itself, so a shared/auto-generated page cannot mislead.
        lines.append("")
        lines.append(f"> ⚠ Evidence: {len(thin)} of the top {len(top)} models have fewer than "
                     f"{MIN_EVIDENCE} probes (marked `*`). Their scores are a snapshot, "
                     f"not a proven ranking — probe more before relying on them.")

    lines.append("")
    lines.append(f"## Top {len(top)} by score" if tested else "## No tested models yet")
    if not tested:
        lines.append("")
        lines.append(f"All {total} discovered models are untested. Run `probe` first.")
        return "\n".join(lines)
    lines.append("")
    lines.append("| model | score | success | cancel | median | n | verdict | age |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in top:
        med = f"{r['median_latency_ms']:.0f}ms" if r["median_latency_ms"] is not None else "-"
        mark = " *" if r.get("low_evidence") else ""
        lines.append(f"| {r['id']}{mark} | {r['score']} | {r['success_rate']}% "
                     f"| {r['cancel_rate']}% | {med} | {r['attempts']} | {r['verdict']} | "
                     f"{_format_age(r.get('age_hours'))} |")
    if thin:
        lines.append("")
        lines.append(f"`*` fewer than {MIN_EVIDENCE} probes — low_evidence")
    if untested_n:
        lines.append("")
        lines.append(f"({untested_n} discovered models are untested and not ranked here.)")
    return "\n".join(lines)


AUDIT_DEFAULT_LIMIT = 100


def _pct(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile; None for no data."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(len(s) * q) - 1)]


def _failure_class(row: dict) -> str:
    if is_client_block(row):
        return "client blocked (403, probe client rejected — not a model fault)"
    status = row.get("status")
    if status == 404:
        return "not found (404)"
    if status == 410:
        return "removed (410, model gone)"
    if status == 402:
        return "payment required (402, plan needed)"
    if status == 429:
        return "quota / rate limit (429)"
    if status in (401, 403):
        return f"auth ({status})"
    if status in (0, 499):
        return "timeout / cancelled"
    if isinstance(status, int) and status >= 500:
        return f"server error ({status})"
    if status == 200:
        return "bad response (200 but unusable)"
    if status == 400:
        return "bad request (400, model rejects the call)"
    return f"other ({status})"


def _num(v) -> bool:
    """True for a real number (bool is an int subclass; exclude it)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


CHECKS = ("chat", "visible", "exact", "stream", "complete", "tools", "json")


def capability_evidence(rows):
    evidence = {}
    for name in CHECKS:
        field = "ok" if name == "chat" else name + "_ok"
        known = [r for r in rows if isinstance(r.get(field), bool)
                 and r.get("error_type") != "non_chat" and not is_client_block(r)]
        latest = max(reversed(known), key=lambda r: _parse_ts(r.get("probed_at")) or 0, default={})
        evidence[name] = {"tested": len(known), "passed": sum(r[field] for r in known),
                          "last": latest.get(field), "at": latest.get("probed_at")}
    return evidence


def _audit_models(rows: list[dict]) -> list[dict]:
    """Fold probe rows (one or many per model) into one record per model."""
    by_model: dict[str, list[dict]] = {}
    for r in rows:
        by_model.setdefault(r.get("model") or "", []).append(r)
    out = []
    for model, rs in by_model.items():
        n = len(rs)
        # A client-side rejection (for example Cloudflare 1010) says nothing
        # about the model. Keep the raw row count, but fold success and failure
        # from actual chat attempts only; blocked-only models get no verdict.
        chat_rows = [r for r in rs
                     if r.get("error_type") != "non_chat" and not is_client_block(r)]
        chat_n = len(chat_rows)
        oks = [r for r in chat_rows if r.get("ok")]
        k = len(oks)
        fails: dict[str, int] = {}
        for r in chat_rows:
            if not r.get("ok"):
                c = _failure_class(r)
                fails[c] = fails.get(c, 0) + 1
        main_fail = sorted(fails.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if fails else None
        stream_known = [r for r in oks if r.get("stream_ok") is not None]
        tools_known = [r for r in oks if r.get("tools_ok") is not None]
        types = [r.get("type") for r in rs if r.get("type") in MODEL_TYPES]
        kind = ("chat" if k else
                next((t for t in types if t in NON_CHAT_TYPES), None)
                or ("unknown" if chat_n == 0 else (types[0] if types else "unknown")))
        out.append({
            "model": model, "n": n, "chat_n": chat_n, "ok": k, "type": kind,
            "checks": capability_evidence(rs),
            "lats": [r["latency_ms"] for r in oks if _num(r.get("latency_ms"))],
            "ttfts": [r["ttft_ms"] for r in oks if _num(r.get("ttft_ms"))],
            "stream_ok": sum(1 for r in stream_known if r["stream_ok"]),
            "stream_n": len(stream_known),
            "tools_ok": sum(1 for r in tools_known if r["tools_ok"]),
            "tools_n": len(tools_known),
            "fail": main_fail,
            "lower": wilson_lower(k, chat_n) * 100.0,
        })
    return out


def _audit_groups(models: list[dict]) -> dict:
    """Partition folded audit rows without counting client blocks as failures."""
    non_chat = [m for m in models if m["type"] in NON_CHAT_TYPES and m["ok"] == 0]
    chat = [m for m in models if m not in non_chat]
    evaluated = [m for m in chat if m["checks"]["chat"]["tested"] > 0]
    blocked = [m for m in chat if m["checks"]["chat"]["tested"] == 0]
    return {
        "non_chat": non_chat,
        "evaluated": evaluated,
        "blocked": blocked,
        "working": [m for m in evaluated if m["ok"] > 0],
        "reliable": [m for m in evaluated
                     if m["ok"] > 0 and m["ok"] == m["checks"]["chat"]["tested"]],
        "flaky": [m for m in evaluated
                  if 0 < m["ok"] < m["checks"]["chat"]["tested"]],
        "down": [m for m in evaluated if m["ok"] == 0],
    }


def build_audit(endpoint: str, advertised: int, rows: list[dict],
                generated_at: str | None = None, workers: int = 1) -> str:
    """Markdown health report for ONE gateway, from this run's probes only.

    Pure function of its inputs so it can be tested without a network. Rows may
    hold several probes per model (``passes`` > 1): they are folded per model,
    so a report can rest on real evidence instead of one lucky request.
    ``workers`` is how many probes ran at once; the report says so, because a
    gateway that rate-limits under concurrency looks flaky through no fault
    of its models.
    """
    if generated_at is None:
        generated_at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    models = _audit_models(rows)
    groups = _audit_groups(models)
    non_chat, probed_models, blocked = groups["non_chat"], groups["evaluated"], groups["blocked"]
    probed = len(probed_models)
    passes = max((m["n"] for m in probed_models + blocked), default=0)
    working, reliable, flaky, down = (groups["working"], groups["reliable"],
                                      groups["flaky"], groups["down"])
    medians = [median(m["lats"]) for m in working if m["lats"]]
    ttft_medians = [median(m["ttfts"]) for m in working if m["ttfts"]]
    thin = [m for m in probed_models if m["n"] < MIN_EVIDENCE]

    def ms(v):
        return "-" if v is None else (f"{v / 1000:.1f}s" if v >= 10000 else f"{v:.0f}ms")

    def share(n, d):
        return f"{n}/{d} ({n / d * 100:.0f}%)" if d else "0/0"

    lines = [f"# Gateway audit: {endpoint}", "",
             f"_Generated {generated_at} by [ModelLens](https://github.com/Greatbeing/modellens) "
             f"— {passes} real completion{'s' if passes > 1 else ''} per model, "
             f"{workers} at a time, measured from where this ran._", "",
             "## Summary", "",
             "| | |", "| --- | --- |",
             f"| Models advertised | {advertised} |",
             f"| Models probed | {probed} |",
             f"| Probes per model | {passes} |",
             f"| **Answered at least once** | **{share(len(working), probed)}** |"]
    if non_chat:
        by_kind = ", ".join(f"{k} {sum(1 for m in non_chat if m['type'] == k)}"
                            for k in sorted({m["type"] for m in non_chat}))
        lines.append(f"| Non-chat, not probed | {len(non_chat)} ({by_kind}) |")
    if blocked:
        lines.append(f"| Probed, but blocked by the client | {len(blocked)} (no model evidence) |")
    if probed + len(blocked) + len(non_chat) < advertised:
        lines.append(f"| Not probed (limit) | {advertised - probed - len(blocked) - len(non_chat)} |")
    if passes > 1:
        lines.append(f"| Answered every pass | {share(len(reliable), probed)} |")
        if flaky:
            lines.append(f"| Answered some passes only | {share(len(flaky), probed)} |")
        lines.append(f"| Never answered | {share(len(down), probed)} |")
    lines.append(f"| Latency p50 / p90 / max | {ms(_pct(medians, 0.5))} / {ms(_pct(medians, 0.9))} "
                 f"/ {ms(max(medians) if medians else None)} |")
    if ttft_medians:
        lines.append(f"| Time to first token p50 | {ms(_pct(ttft_medians, 0.5))} |")
    stream_n = sum(m["stream_n"] for m in working)
    if stream_n:
        lines.append(f"| Streaming works | {share(sum(m['stream_ok'] for m in working), stream_n)} |")
    tools_n = sum(m["tools_n"] for m in working)
    if tools_n:
        lines.append(f"| Tool calling works | {share(sum(m['tools_ok'] for m in working), tools_n)} |")

    for check in ("visible", "exact", "complete", "json"):
        evidence = [m["checks"][check] for m in working]
        tested = sum(e["tested"] for e in evidence)
        if tested:
            lines.append(f"| {check} checks passed | {share(sum(e['passed'] for e in evidence), tested)} |")

    if thin:
        lines += ["", f"> ⚠ Evidence: {len(thin)} of {probed} models have fewer than {MIN_EVIDENCE} "
                      "probes (marked `*`). Treat their rows as a snapshot, not a verdict."]

    if down or flaky:
        fails: dict[str, int] = {}
        for m in probed_models:
            if m["fail"]:
                fails[m["fail"]] = fails.get(m["fail"], 0) + 1
        lines += ["", "## Why models failed", "", "| reason | models |", "| --- | --- |"]
        for k, n in sorted(fails.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"| {k} | {n} |")
        if workers > 1 and any("429" in k for k in fails):
            # Measured, not guessed: the same models that were flaky at 4 workers
            # came back 5/5 and seconds faster when probed one at a time.
            lines += ["", f"> ⚠ The 429s above may be this audit's own doing — it ran {workers} "
                          "probes at a time and likely hit the gateway's rate limit. Rerun with "
                          "`workers=1` before publishing a verdict."]

    def sort_key(m):
        med = median(m["lats"]) if m["lats"] else None
        return (-m["lower"], med if med is not None else 1e12, m["model"])

    def result(m):
        verdict = _audit_verdict(m)
        if verdict == "non_chat":
            return f"non-chat ({m['type']})"
        if verdict == "blocked":
            return "blocked by client (no model evidence)"
        if verdict == "down":
            return f"down: {m['fail']}"
        if m["n"] == 1:
            return "ok"
        if m["ok"] == m["n"]:
            return "reliable"
        return "flaky"

    lines += ["", "## Every model probed", "",
              "| model | type | result | ok | full reply | first token | stream | tools |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    yn = {True: "yes", False: "no", None: "-"}
    for m in sorted(models, key=sort_key):
        med = median(m["lats"]) if m["lats"] else None
        ttft = median(m["ttfts"]) if m["ttfts"] else None
        stream = yn.get(m["stream_ok"] > 0, "-") if m["stream_n"] else "-"
        tools = yn.get(m["tools_ok"] > 0, "-") if m["tools_n"] else "-"
        lines.append(f"| `{m['model']}`{' *' if m['n'] < MIN_EVIDENCE else ''} | {m['type']} "
                     f"| {result(m)} | {m['ok']}/{m['n']} | {ms(med)} | {ms(ttft)} "
                     f"| {stream} | {tools} |")
    if thin:
        lines += ["", f"`*` fewer than {MIN_EVIDENCE} probes — a snapshot, not a verdict."]
    if passes > 1:
        lines += ["", "Models are ordered by how certain their success rate is (95% lower "
                      "bound), then by median latency — a model that answered every pass "
                      "ranks above one that skipped some, however fast."]
    else:
        lines += ["", "> One probe per model is a snapshot, not a verdict: rerun the audit, or keep "
                      "ModelLens probing, before drawing conclusions about a single model."]
    # Latency and TTFT come from two different requests, so the first can be the
    # smaller number; unlabelled, a reader takes it for a broken measurement.
    lines += ["", "_\"full reply\" is the time to a complete non-streaming answer; "
                  "\"first token\" is measured in a separate streaming request, so it can "
                  "exceed it._"]
    if workers > 1:
        lines += ["", f"> Ran {workers} probes at a time. A gateway that rate-limits under "
                      "concurrency shows 429s here that a sequential run would not: rerun with "
                      "`workers=1` before blaming a model for being flaky."]
    return "\n".join(lines)


AUDIT_JSON_SCHEMA = "modellens/audit@1"


def _audit_verdict(m: dict) -> str:
    """One word a consumer can branch on, matching the report's result column."""
    if m.get("type") in NON_CHAT_TYPES and m["ok"] == 0:
        return "non_chat"
    tested = (m.get("checks") or {}).get("chat", {}).get("tested") or 0
    if tested == 0:
        # Requests were made, but every one was rejected by the probe client
        # (not by the model), so there is no model evidence either way.
        return "blocked"
    if m["ok"] == 0:
        return "down"
    if m["ok"] == tested:
        return "reliable"
    return "flaky"


def build_audit_json(endpoint: str, advertised: int, rows: list[dict],
                     generated_at: str | None = None, workers: int = 1) -> dict:
    """The same measurement as build_audit(), as data instead of prose.

    This is the artifact other projects consume — a router hook, a model-picker
    filter or a dataset needs the numbers, not a markdown table. ``schema``,
    the key names and the verdict vocabulary are the contract: changing them
    breaks consumers, so bump the schema tag if they must move.
    """
    if generated_at is None:
        generated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    models = _audit_models(rows)
    groups = _audit_groups(models)
    non_chat, evaluated, blocked = groups["non_chat"], groups["evaluated"], groups["blocked"]
    probed = len(evaluated)
    passes = max((m["n"] for m in evaluated + blocked), default=0)
    working, reliable, flaky, down = (groups["working"], groups["reliable"],
                                      groups["flaky"], groups["down"])
    medians = [median(m["lats"]) for m in working if m["lats"]]
    ttft_medians = [median(m["ttfts"]) for m in working if m["ttfts"]]
    stream_known = sum(m["stream_n"] for m in working)
    tools_known = sum(m["tools_n"] for m in working)

    def num(v):
        return None if v is None else round(float(v), 1)

    fails: dict[str, int] = {}
    for m in evaluated:
        if m["fail"]:
            fails[m["fail"]] = fails.get(m["fail"], 0) + 1

    out_models = []
    for m in sorted(models, key=lambda x: (-x["lower"], x["model"])):
        out_models.append({
            "id": m["model"],
            "type": m["type"],
            "verdict": _audit_verdict(m),
            "checks": m["checks"],
            "probes": m["n"],
            "ok": m["ok"],
            # 95% Wilson lower bound on success: the number to sort a router by.
            "success_lower": num(m["lower"]),
            "median_ms": num(median(m["lats"]) if m["lats"] else None),
            "ttft_ms": num(median(m["ttfts"]) if m["ttfts"] else None),
            "stream_ok": (m["stream_ok"] > 0) if m["stream_n"] else None,
            "tools_ok": (m["tools_ok"] > 0) if m["tools_n"] else None,
            "fail": m["fail"],
            "low_evidence": m["n"] < MIN_EVIDENCE,
        })

    return {
        "schema": AUDIT_JSON_SCHEMA,
        "gateway": endpoint,
        "generated_at": generated_at,
        "workers": workers,
        "summary": {
            "advertised": advertised,
            "probed": probed,
            "passes": passes,
            "alive": len(working),
            "alive_pct": num(len(working) / probed * 100.0) if probed else 0.0,
            "reliable": len(reliable),
            "flaky": len(flaky),
            "never": len(down),
            "non_chat": len(non_chat),
            "blocked": len(blocked),
            "latency_ms": {"p50": num(_pct(medians, 0.5)),
                           "p90": num(_pct(medians, 0.9)),
                           "max": num(max(medians)) if medians else None},
            "ttft_ms": {"p50": num(_pct(ttft_medians, 0.5))},
            "stream": {"ok": sum(m["stream_ok"] for m in working), "known": stream_known},
            "tools": {"ok": sum(m["tools_ok"] for m in working), "known": tools_known},
        },
        "failures": [{"reason": k, "models": n}
                     for k, n in sorted(fails.items(), key=lambda kv: (-kv[1], kv[0]))],
        "models": out_models,
    }


AUDIT_MAX_PASSES = 10


def tool_audit(ctx: Context, args: dict) -> str:
    endpoint = (args.get("endpoint") or "").strip()
    enabled = [ep for ep in ctx.endpoints if ep.enabled]
    if not endpoint:
        if len(enabled) != 1:
            return ("audit needs endpoint=<name> (configured: "
                    + ", ".join(ep.name for ep in enabled) + ")")
        endpoint = enabled[0].name
    ep = next((e for e in enabled if e.name == endpoint), None)
    if ep is None:
        return f"unknown or disabled endpoint: {endpoint}"
    limit = _clamp_int(args.get("limit"), AUDIT_DEFAULT_LIMIT, 1, PROBE_MAX_LIMIT)
    workers = _clamp_int(args.get("workers"), PROBE_WORKERS_DEFAULT, 1, PROBE_WORKERS_MAX)
    passes = _clamp_int(args.get("passes"), 1, 1, AUDIT_MAX_PASSES)
    check_tools = _parse_bool(args.get("check_tools"))
    check_stream = _parse_bool(args.get("check_stream"), default=True)
    contains = (args.get("contains") or "").strip().lower()

    models, price_by_id = _discover_with_pricing(ep)
    catalog_size = len(models)
    if contains:
        models = [m for m in models if contains in m.lower()]
    if not models:
        why = _discovery_failure(ep) or f"{endpoint} advertises no models."
        if _want_json(args):
            # A consumer must get JSON even when the run could not start, or it
            # parses a prose sentence as data.
            return json.dumps({"schema": AUDIT_JSON_SCHEMA, "gateway": endpoint,
                               "error": why}, ensure_ascii=False, indent=2)
        return why
    advertised = len(models)
    targets = models[:limit]
    prices = [price_by_id.get(m) for m in targets]
    plan = request_plan(args, len(targets), passes, check_stream, check_tools, prices)
    scope = {"catalog_size": catalog_size, "matched": advertised, "selected": len(targets),
             "filter": contains, "sampling": "catalog_order"}
    preview = plan_or_stop(args, {**plan, "scope": scope})
    if preview:
        return preview

    def run(model):
        return checked_probe(ep, model, check_tools, check_stream, _parse_bool(args.get("check_json")))

    rows: list[dict] = []
    # Passes are interleaved: every model gets its first probe before any gets
    # a second, so a rate-limit burst or a gateway hiccup lands on one pass, not
    # on the tail of the list.
    for _ in range(passes):
        if workers > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=workers) as ex:
                rows.extend(ex.map(run, targets))
        else:
            rows.extend(run(m) for m in targets)
    ctx.store.append(rows)  # the audit is evidence too: ranking and the proxy reuse it
    if "daily_budget" in args and plan.get("cost_usd") is not None:
        record_spend(plan["cost_usd"])
    if _want_json(args):
        return json.dumps(dict(build_audit_json(endpoint, advertised, rows, workers=workers),
                               scope=scope, plan=plan),
                          ensure_ascii=False, indent=2)
    return build_audit(endpoint, advertised, rows, workers=workers)


def tool_analyze(ctx: Context, args: dict) -> str:
    """Mine the gateway usage log: evidence from calls already paid for.

    Zero tokens, local file only. This is the cheapest evidence there is —
    failure attribution, waste bill, routing regret, demand map and speed
    evidence (TTFT / decode / goodput) from real traffic. Probes are for
    what logs cannot see (models never routed to), not a substitute.
    """
    from modellens_analyze import analyze as _analyze, load_rows, render_markdown
    path = str(args.get("path") or os.environ.get(
        "MODELLENS_USAGE_LOG", "~/.config/magpie/usage.jsonl"))
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        raise ValueError(
            f"no usage log at {path}; pass path=... or set MODELLENS_USAGE_LOG. "
            "Without a log, use audit/probe — but know they spend tokens.")
    rows, _bad = load_rows(path)
    since = args.get("since_hours")
    if since:
        cutoff = time.time() - float(since) * 3600
        rows = [r for r in rows if r["ts"] is None or r["ts"] >= cutoff]
    rep = _analyze(rows, top=15)
    if str(args.get("format") or "").lower() == "json":
        return json.dumps(rep, ensure_ascii=False, indent=2)
    return render_markdown(rep)


TOOLS = [
    ("list_models",
     "List the models each configured endpoint advertises (GET {base_url}/models). "
     "Read-only network call to your own configured endpoints — no inference, no token cost. "
     "Use this FIRST, before probe/ranking, to see what is available. "
     "Returns model ids grouped by endpoint name; empty list if an endpoint is unreachable.",
     {"contains": "optional substring filter (matches model id)",
      "limit": "optional max models per endpoint"},
     tool_list_models),
    ("probe",
     "Probe models by sending REAL chat-completion requests; measures latency, success rate, "
     "streaming and tool calling. Side effects: consumes upstream tokens/quota and hits the "
     "network (open-world) — every probe is a real, billed completion. "
     "Use to measure what works RIGHT NOW, then call ranking. "
     "Returns per-model probe rows (ok, latency_ms, status, stream_ok, tools_ok).",
     {"endpoint": "optional endpoint name to restrict probing to",
      "model": "probe exactly this model id",
      "contains": "substring filter on model id",
      "limit": "max models to probe (default 20)",
      "check_tools": "also test function calling (slower)",
      "check_stream": "also test streaming and measure time-to-first-token (default on)",
      "workers": "parallel probe workers (default 1 = sequential; >1 is faster but "
                 "can self-induce 429s that misread model quality)"},
     tool_probe),
    ("ranking",
     "Return the quality ranking computed from RECORDED probe history (read-only scoring; "
     "also does a live read-only GET of each endpoint's /models list — no inference, no new "
     "probes, no token cost). Ordered best-first by score = success 50% + median latency 30% + "
     "cancellation 20%. Use after probe to see the ranked table; use recommend for a routing "
     "pick. Rows include model, score, success%, cancel%, median latency, verdict.",
     {"limit": "rows to show (default 20)",
      "all": "also list untested models (true/false)"},
     tool_ranking),
    ("recommend",
     "Return the best model(s) for a task profile: 'fast' (lowest latency among models with "
     ">=90% success), 'cheap' (zero-priced when the endpoint advertises pricing, else a "
     "reliability fallback), or 'capable' (highest score). Read-only: scores from recorded "
     "history plus a live read-only /models GET; omit profile to use the default. Use when you "
     "need ONE model to route to right now.",
     {"profile": "fast | cheap | capable (optional, default = capable)",
      "require": "comma-separated checks: " + ", ".join(CHECKS),
      "min_samples": "minimum known observations per required check; latest must pass and be fresh"},
     tool_recommend),
    ("report",
    "Return the whole picture as a markdown report: endpoints, verdict counts, top models by "
    "score, and the full per-model table. Read-only scoring plus live read-only /models "
    "discovery (no inference, no token cost). Use to inspect or share overall gateway health "
    "(e.g. paste into a STATUS.md). Set format=json for the machine-readable equivalent "
    "(schema modellens/report@1) that other tools can consume.",
    {"format": "output format: markdown (default) or json"},
    tool_report),
    ("analyze",
     "Mine the gateway usage log (Magpie usage.jsonl) for evidence from calls ALREADY "
     "PAID FOR: failure attribution (whose fault — model, provider account, quota, "
     "client), waste bill, routing regret, demand map, and speed evidence (TTFT, "
     "decode tok/s, goodput) from real traffic. ZERO tokens, local file only, "
     "read-only. Use this FIRST before probe/audit: probes spend quota to learn what "
     "the log may already know; probe only the gaps (models with no traffic).",
     {"path": "usage log path (default ~/.config/magpie/usage.jsonl or $MODELLENS_USAGE_LOG)",
      "since_hours": "only rows from the last N hours",
      "format": "output format: markdown (default) or json (schema modellens/analyze@1)"},
     tool_analyze),
    ("audit",
     "Health-check ONE gateway end to end: discover every model it advertises, probe each "
     "once with a REAL completion, and return a shareable markdown report — how many "
     "advertised models actually work, latency p50/p90, streaming and tool-call support, and "
    "why the rest failed. Up to four billed calls per model per pass; use plan=true first. "
    "Results are also recorded as probe history.",
    {"endpoint": "endpoint name to audit (optional when only one is configured)",
    "format": "output format: markdown (default) or json (schema modellens/audit@1)",
      "limit": f"max models to probe (default {AUDIT_DEFAULT_LIMIT})",
      "passes": f"probes per model, interleaved (1-{AUDIT_MAX_PASSES}, default 1). "
                f"Use >= {MIN_EVIDENCE} for a report you intend to publish",
      "contains": "substring filter on model id",
      "check_tools": "also test function calling (slower)",
      "check_stream": "also test streaming / TTFT (default on)",
      "workers": "parallel probe workers (default 1)"},
     tool_audit),
]

for _name, _, _spec, _fn in TOOLS:
    if _name in ("audit", "probe"):
        _spec.update(plan="true: discovery and upper bounds only; no completions",
                     max_requests="reject the entire run above this many completion calls",
                     max_output_tokens="limit the sum of requested output token caps",
                     max_cost="reject the run above this estimated USD cost (advertised pricing; price unknown -> refused)",
                     daily_budget="reject the run when today's estimated spend plus this run exceeds this USD (ledger MODELLENS_SPEND_FILE)",
                     check_json="true: also verify a JSON object response")

# MCP tool annotations (MCP spec 2025-06-18): tell agents the side-effect profile of each tool.
TOOL_ANNOTATIONS = {
    "analyze":     {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": False},
    "list_models": {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
    "probe":       {"readOnlyHint": False, "destructiveHint": False,
                    "idempotentHint": False, "openWorldHint": True},
    # ranking/recommend/report score from recorded history but still GET each
    # endpoint's advertised /models list, so they are read-only yet open-world
    # (no inference, no token cost, no writes).
    "ranking":     {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
    "recommend":   {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
    "report":      {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
    "audit":       {"readOnlyHint": False, "destructiveHint": False,
                    "idempotentHint": False, "openWorldHint": True},
}


# --------------------------------------------------------------------------
# MCP server (stdio, newline-delimited JSON-RPC)
# --------------------------------------------------------------------------

def handle(ctx: Context, msg) -> dict | None:
    if not isinstance(msg, dict):
        # Valid JSON but not an object (array, string, number): there is no
        # method to dispatch. Without this guard, msg.get("id") below raises
        # AttributeError and the stdio server dies on a stray "[]".
        return err(None, -32600, "invalid request: JSON-RPC message must be an object")
    method = msg.get("method")
    msg_id = msg.get("id")

    if method == "initialize":
        return ok(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": "ModelLens: discover, probe, rank and recommend models "
                            "across OpenAI-compatible endpoints.",
        })
    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return ok(msg_id, {})
    if method == "tools/list":
        return ok(msg_id, {"tools": [
            {"name": n, "description": d,
             "annotations": TOOL_ANNOTATIONS.get(n),
             "inputSchema": {
                 "type": "object",
                 "properties": {k: {"type": "string", "description": v}
                                for k, v in spec.items()},
                 "required": [],
             }}
            for n, d, spec, _ in TOOLS
        ]})
    if method == "tools/call":
        params = msg.get("params")
        if not isinstance(params, dict):
            params = {}
        name = params.get("name")
        if not isinstance(name, str):
            return err(msg_id, -32602, "missing tool name")
        args = params.get("arguments")
        if not isinstance(args, dict):
            args = {}
        for n, _, _, fn in TOOLS:
            if n == name:
                try:
                    text = fn(ctx, args)
                except Exception as exc:
                    return ok(msg_id, {"content": [{"type": "text",
                                                     "text": f"tool error: {exc}"}],
                                      "isError": True})
                return ok(msg_id, {"content": [{"type": "text", "text": text}]})
        return err(msg_id, -32602, f"unknown tool: {name}")
    if method in ("resources/list", "prompts/list"):
        return ok(msg_id, {method.split("/")[0]: []})
    if msg_id is not None:
        return err(msg_id, -32601, f"method not found: {method}")
    return None


def ok(msg_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def err(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def serve(ctx: Context) -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            sys.stderr.write("modellens: ignoring non-JSON line\n")
            continue
        try:
            resp = handle(ctx, msg)
        except Exception as exc:
            # handle() rejects non-object messages itself, so this is a last
            # resort; err(None, ...) is safe whatever the line contained.
            resp = err(None, -32603, f"internal error: {exc}")
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def run_once(ctx: Context, tool: str, args: dict) -> int:
    for name, _, _, fn in TOOLS:
        if name == tool:
            try:
                print(fn(ctx, args))
            except ValueError as exc:
                print(f"modellens: {exc}", file=sys.stderr)
                return 2
            return 0
    sys.stderr.write(f"modellens: unknown tool: {tool} "
                     f"(one of {', '.join(n for n, _, _, _ in TOOLS)})\n")
    return 2


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    if len(sys.argv) > 1 and sys.argv[1] == "analyze":
        # Evidence from calls already paid for: mine the gateway usage log
        # (failure attribution, waste bill, routing regret, demand map).
        # Zero tokens; see modellens_analyze.py.
        try:
            from modellens_analyze import main as analyze_main
        except ModuleNotFoundError:
            print("Analyze requires the full package or source checkout.", file=sys.stderr)
            return 2
        return analyze_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "checkup":
        # The usage-first pipeline: log -> state -> attribution -> picks -> compare.
        try:
            from modellens_analyze import checkup_main
        except ModuleNotFoundError:
            print("checkup requires the full package or source checkout.", file=sys.stderr)
            return 2
        return checkup_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "magpie":
        # Simplified adapter for Magpie users: zero config, reads Magpie's own usage.jsonl.
        try:
            from modellens_analyze import magpie_main
        except ModuleNotFoundError:
            print("magpie adapter requires the full package or source checkout.", file=sys.stderr)
            return 2
        return magpie_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "doctor":
        # Plain-language Gateway Health Report from an audit snapshot (zero tokens).
        from modellens_doctor import doctor_main
        return doctor_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] in ("verify", "demo", "diff", "explain"):
        try:
            from modellens_checks import offline_main
        except ModuleNotFoundError:
            print("Offline reports require the full package or source checkout.", file=sys.stderr)
            return 2
        return offline_main(sys.argv[1:])
    argv = sys.argv[1:]
    if argv and argv[0] in ("audit", "probe", "recommend"):
        argv = ["--once", *argv]
    ap = argparse.ArgumentParser(description="ModelLens MCP server. Commands: analyze (mine usage log, zero tokens), checkup, magpie, demo, verify, explain, diff (offline), doctor (health report); audit, probe, recommend (gateway).")
    ap.add_argument("--version", action="version",
                    version=f"modellens {SERVER_VERSION}")
    ap.add_argument("--config", default=os.environ.get("MODELLENS_CONFIG", ""),
                    help="path to config.json")
    ap.add_argument("--data", default=os.environ.get("MODELLENS_DATA", ""),
                    help="path to the probe history JSON")
    ap.add_argument("--once", metavar="TOOL",
                    help="run one tool against the CLI and exit "
                         f"({', '.join(n for n, _, _, _ in TOOLS)})")
    # Arguments for --once. The README has documented `--once probe --limit 20`
    # since the first release while argparse rejected it, so the advertised
    # command failed with "unrecognized arguments".
    ap.add_argument("--limit", metavar="N", help="max models / rows (tool default applies)")
    ap.add_argument("--workers", metavar="N",
                    help=f"parallel probe workers (1-{PROBE_WORKERS_MAX}, default 1)")
    ap.add_argument("--contains", metavar="S", help="substring filter on model id")
    ap.add_argument("--model", metavar="M", help="probe exactly this model id")
    ap.add_argument("--endpoint", metavar="E", help="restrict to one endpoint name")
    ap.add_argument("--passes", metavar="N", type=int,
                    help=f"audit: probes per model (1-{AUDIT_MAX_PASSES}, default 1)")
    ap.add_argument("--check-tools", action="store_true", help="also test function calling")
    ap.add_argument("--check-json", action="store_true", help="also verify JSON object mode")
    ap.add_argument("--plan", action="store_true", help="audit/probe: discovery only, show upper bounds")
    ap.add_argument("--max-requests", type=int, help="reject runs above this many completion calls")
    ap.add_argument("--max-output-tokens", type=int, help="limit sum of requested output caps")
    ap.add_argument("--max-cost", type=float,
                    help="reject runs whose estimated USD cost exceeds this (advertised pricing; price unknown -> refused)")
    ap.add_argument("--daily-budget", type=float,
                    help="reject runs when today's estimated spend would exceed this USD (ledger: MODELLENS_SPEND_FILE, default ~/.config/modellens/spend.json)")
    ap.add_argument("--no-stream", action="store_true",
                    help="skip the streaming/TTFT probe")
    ap.add_argument("--profile", metavar="P",
                    help="recommend profile: fast | cheap | capable")
    ap.add_argument('--require', help='recommend: ' + ', '.join(CHECKS))
    ap.add_argument('--min-samples', type=int, help='recommend: minimum evidence per check')
    ap.add_argument("--all", action="store_true",
                    help="ranking: also list untested models")
    ap.add_argument("--json", action="store_true",
                    help="emit machine-readable JSON instead of markdown "
                         "(audit, report) — the schema other tools consume")
    args = ap.parse_args(argv)
    if (args.require is not None or args.min_samples is not None) and args.once != 'recommend':
        ap.error('requirements require recommend or an offline command')
    if args.once not in ("audit", "probe") and (args.plan or args.check_json or
            args.max_requests is not None or args.max_output_tokens is not None or
            args.max_cost is not None or args.daily_budget is not None):
        ap.error("plan, check-json and budgets require audit or probe")

    if args.config and not os.path.exists(args.config):
        sys.stderr.write(f"modellens: config not found: {args.config}\n")
    ctx = Context(args.config, args.data)
    if not ctx.endpoints:
        sys.stderr.write("modellens: no endpoints configured; "
                         "write config.json or set MODELLENS_CONFIG\n")
    if args.once:
        tool_args: dict = {}
        for key in ("limit", "workers", "contains", "model", "endpoint", "profile", "passes", "require", "min_samples"):
            val = getattr(args, key)
            if val is not None:
                tool_args[key] = val
        if args.check_tools:
            tool_args["check_tools"] = True
        if args.no_stream:
            tool_args["check_stream"] = False
        if args.all:
            tool_args["all"] = True
        if args.json:
            tool_args["format"] = "json"
        for key in ("max_requests", "max_output_tokens", "max_cost", "daily_budget", "plan", "check_json"):
            value = getattr(args, key)
            if value is not None and value is not False:
                tool_args[key] = value
        try:
            return run_once(ctx, args.once, tool_args)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    return serve(ctx)


if __name__ == "__main__":
    raise SystemExit(main())
