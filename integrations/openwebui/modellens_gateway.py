"""
title: ModelLens Gateway
author: Greatbeing
author_url: https://github.com/Greatbeing/modellens
funding_url: https://github.com/Greatbeing/modellens
version: 1.0.0
license: MIT
description: Proxy an OpenAI-compatible gateway but list only the models a ModelLens audit measured as alive.
"""

# Model gateways advertise models that do not answer: the id is in /v1/models,
# the chat completion returns 404/402/429 or nothing. Open WebUI trusts that
# list, so the picker offers models that cannot reply.
#
# This Pipe is the documented way to front an OpenAI-compatible provider: it
# returns its own model list from `pipes()` and forwards `pipe()` to the real
# gateway. ModelLens' measured health decides which entries survive.
#
# Design rule: FAIL OPEN. If the audit is missing, unreachable or unreadable,
# every model stays visible. A model picker that empties itself because an
# external JSON file is down is worse than one showing a dead model.

import json
import time
from typing import Optional

import httpx
from pydantic import BaseModel, Field


CHECKS = ("chat", "visible", "exact", "stream", "complete", "tools", "json")


def parse_require(value):
    """Normalize configured check names; reject typos instead of hiding all."""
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
        raise ValueError("unknown check(s): " + ", ".join(unknown)
                         + " (use " + ", ".join(CHECKS) + ")")
    return names


def check_passed(row, name):
    """New audits use checks.<name>.last; old audits use boolean/count fields."""
    checks = row.get("checks")
    if isinstance(checks, dict):
        item = checks.get(name)
        if isinstance(item, dict) and "last" in item:
            return item.get("last") is True
    if name == "chat":
        return bool(row.get("ok"))
    return row.get(name + "_ok") is True


def health_index(audit: Optional[dict]) -> dict:
    """Map model id -> its audit row. Anything malformed yields {} (fail open)."""
    if not isinstance(audit, dict):
        return {}
    models = audit.get("models")
    if not isinstance(models, list):
        return {}
    index = {}
    for row in models:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            index[row["id"]] = row
    return index


def pick_visible(model_ids, index, hide_unknown=False, only_reliable=False,
                 show_verdict=False, require=()):
    """Which advertised models to offer, given measured health.

    - verdict "down" is dropped: it answered zero probes in the audit.
    - verdict "blocked" / "non_chat" is dropped: no usable chat evidence.
    - a model the audit never saw is kept unless hide_unknown is set: absence
      of evidence is not evidence of failure.
    - `only_reliable` drops "flaky" too, for users who want no surprises.
    """
    required = parse_require(require)
    visible = []
    for model_id in model_ids:
        row = index.get(model_id)
        if row is None:
            if hide_unknown or required:
                continue
            visible.append({"id": model_id, "name": model_id})
            continue
        verdict = row.get("verdict")
        if verdict in ("down", "non_chat", "blocked"):
            continue
        if required and not all(check_passed(row, key) for key in set(required) | {"chat"}):
            continue
        if only_reliable and verdict != "reliable":
            continue
        name = model_id
        if show_verdict and verdict:
            name = f"{model_id} ({verdict})"
        visible.append({"id": model_id, "name": name})
    return visible


class Pipe:
    class Valves(BaseModel):
        BASE_URL: str = Field(
            default="http://127.0.0.1:3425/v1",
            description="OpenAI-compatible base URL of the gateway to proxy.",
        )
        API_KEY: str = Field(
            default="",
            description="API key for the gateway (empty for a local one).",
        )
        MODELLENS_AUDIT_URL: str = Field(
            default="https://greatbeing.github.io/modellens/api/magpie.json",
            description=(
                "ModelLens audit to filter by: an http(s) URL, or a local path "
                "to an audit JSON (modellens/audit@1). Leave empty to list "
                "every model the gateway advertises."
            ),
        )
        HIDE_UNKNOWN: bool = Field(
            default=False,
            description=(
                "Hide models the audit has never seen. Off by default: not "
                "measured is not the same as known broken."
            ),
        )
        ONLY_RELIABLE: bool = Field(
            default=False,
            description=(
                "Also hide 'flaky' models — those that failed at least one of "
                "the audit's probes. On by default is too aggressive: a "
                "free-tier model that rate-limited once still works."
            ),
        )
        REQUIRE_CHECKS: str = Field(default='', description='Required audit checks, e.g. stream,tools. Invalid names are ignored with a warning (fail open).')
        SHOW_VERDICT: bool = Field(
            default=False,
            description="Append the measured verdict to each model name.",
        )
        CACHE_TTL_S: int = Field(
            default=900,
            description="Seconds to cache the model list and the audit.",
        )
        REQUEST_TIMEOUT_S: int = Field(
            default=600,
            description="Timeout for one chat completion.",
        )

    def __init__(self):
        self.valves = self.Valves()
        self._cache = {}
        self._cache_at = 0.0
        self.name = "ModelLens"

    # -- data sources ---------------------------------------------------
    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.valves.API_KEY:
            headers["Authorization"] = f"Bearer {self.valves.API_KEY}"
        return headers

    async def _fetch_models(self) -> list:
        url = self.valves.BASE_URL.rstrip("/") + "/models"
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(url, headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return []
        return [d["id"] for d in data
                if isinstance(d, dict) and isinstance(d.get("id"), str)]

    async def _fetch_audit(self) -> Optional[dict]:
        source = (self.valves.MODELLENS_AUDIT_URL or "").strip()
        if not source:
            return None
        if source.startswith("http://") or source.startswith("https://"):
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(source)
                response.raise_for_status()
                return response.json()
        with open(source, "r", encoding="utf-8") as handle:
            return json.load(handle)

    async def _snapshot(self):
        """(model ids, health index), cached. Any failure fails open."""
        now = time.monotonic()
        if self._cache and now - self._cache_at < self.valves.CACHE_TTL_S:
            return self._cache
        model_ids = await self._fetch_models()
        try:
            audit = await self._fetch_audit()
        except Exception as exc:  # noqa: BLE001 - fail open, never hide the list
            print(f"ModelLens: audit unavailable, listing every model: {exc}")
            audit = None
        index = health_index(audit)
        self._cache = (model_ids, index)
        self._cache_at = now
        return self._cache

    # -- hooks ----------------------------------------------------------
    async def pipes(self):
        model_ids, index = await self._snapshot()
        try:
            required = parse_require(self.valves.REQUIRE_CHECKS)
        except ValueError as exc:
            print(f"ModelLens: ignoring invalid REQUIRE_CHECKS (fail open): {exc}")
            required = ()
        if not index:
            # The audit was unreachable, malformed or had no models. Fail open:
            # show every advertised model, even when REQUIRE_CHECKS or
            # HIDE_UNKNOWN would otherwise hide unmeasured ids.
            return [{"id": model_id, "name": model_id} for model_id in model_ids]
        return pick_visible(
            model_ids, index,
            hide_unknown=self.valves.HIDE_UNKNOWN,
            only_reliable=self.valves.ONLY_RELIABLE,
            show_verdict=self.valves.SHOW_VERDICT,
            require=required,
        )

    async def pipe(self, body: dict, __user__: Optional[dict] = None, __request__=None):
        body = dict(body)
        model = body.get("model") or ""
        # Open WebUI prefixes our models with the function id ("<id>.<model>").
        body["model"] = model.split(".", 1)[1] if "." in model else model
        url = self.valves.BASE_URL.rstrip("/") + "/chat/completions"
        timeout = httpx.Timeout(self.valves.REQUEST_TIMEOUT_S, connect=30)

        if body.get("stream"):
            return self._stream(url, body, timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, json=body, headers=self._headers())
            if response.status_code >= 400:
                raise Exception(
                    f"{response.status_code}: {response.text[:500]}"
                )
            return response.json()

    async def _stream(self, url: str, body: dict, timeout):
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, json=body,
                                     headers=self._headers()) as response:
                if response.status_code >= 400:
                    text = (await response.aread()).decode("utf-8", "replace")
                    raise Exception(f"{response.status_code}: {text[:500]}")
                async for line in response.aiter_lines():
                    if line:
                        yield line
