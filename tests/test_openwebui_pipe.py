"""The Open WebUI Pipe that fronts a gateway with ModelLens health data.

Two things matter here and both are tested: the filtering rule (which models a
user may see) and the failure mode (an unreachable audit must not empty the
model picker).
"""
import asyncio
from contextlib import redirect_stdout
import importlib.util
import io
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "integrations", "openwebui"))

# ModelLens itself is zero-dependency, so CI installs nothing. The Open WebUI
# Pipe needs httpx and pydantic (Open WebUI provides them); skip rather than
# fail when they are absent, instead of making the whole suite require them.
HAVE_DEPS = all(importlib.util.find_spec(name) for name in ("httpx", "pydantic"))
if HAVE_DEPS:
    import modellens_gateway as gateway  # noqa: E402

requires_deps = unittest.skipUnless(
    HAVE_DEPS, "httpx and pydantic are Open WebUI's dependencies, not ModelLens'")


def audit(*rows):
    return {"schema": "modellens/audit@1", "gateway": "gw",
            "models": [{"id": i, "verdict": v, "probes": 2, "ok": 2 if v != "down" else 0}
                       for i, v in rows]}


@requires_deps
class HealthIndexTest(unittest.TestCase):
    def test_builds_a_map_by_model_id(self):
        index = gateway.health_index(audit(("a/one", "reliable"), ("a/two", "down")))
        self.assertEqual(set(index), {"a/one", "a/two"})
        self.assertEqual(index["a/two"]["verdict"], "down")

    def test_malformed_input_yields_empty_index(self):
        for bad in (None, {}, {"models": "nope"}, {"models": [1, None, {"no_id": 1}]},
                    [1, 2, 3], "text"):
            self.assertEqual(gateway.health_index(bad), {}, bad)


@requires_deps
class PickVisibleTest(unittest.TestCase):
    MODELS = ["a/one", "a/two", "a/three", "a/unknown"]
    INDEX = {"a/one": {"id": "a/one", "verdict": "reliable"},
             "a/two": {"id": "a/two", "verdict": "down"},
             "a/three": {"id": "a/three", "verdict": "flaky"}}

    def ids(self, **kwargs):
        return [m["id"] for m in gateway.pick_visible(self.MODELS, self.INDEX, **kwargs)]

    def test_down_models_are_dropped(self):
        self.assertNotIn("a/two", self.ids())

    def test_unmeasured_models_stay_by_default(self):
        # Not measured is not the same as known broken.
        self.assertIn("a/unknown", self.ids())

    def test_hide_unknown_is_opt_in(self):
        self.assertNotIn("a/unknown", self.ids(hide_unknown=True))

    def test_flaky_is_kept_unless_only_reliable(self):
        self.assertIn("a/three", self.ids())
        self.assertNotIn("a/three", self.ids(only_reliable=True))

    def test_only_reliable_keeps_reliable_and_unknown(self):
        visible = self.ids(only_reliable=True)
        self.assertIn("a/one", visible)
        self.assertIn("a/unknown", visible)

    def test_show_verdict_annotates_the_name(self):
        rows = {m["id"]: m["name"] for m in
                gateway.pick_visible(self.MODELS, self.INDEX, show_verdict=True)}
        self.assertEqual(rows["a/one"], "a/one (reliable)")
        self.assertEqual(rows["a/unknown"], "a/unknown")

    def test_entries_have_id_and_name(self):
        for entry in gateway.pick_visible(self.MODELS, self.INDEX):
            self.assertIn("id", entry)
            self.assertIn("name", entry)

    def test_blocked_models_are_dropped_but_unknown_models_stay(self):
        index = {"a/blocked": {"id": "a/blocked", "verdict": "blocked"}}
        visible = gateway.pick_visible(["a/blocked", "a/unknown"], index)
        self.assertEqual([m["id"] for m in visible], ["a/unknown"])

    def test_empty_audit_lists_everything(self):
        visible = gateway.pick_visible(self.MODELS, {})
        self.assertEqual([m["id"] for m in visible], self.MODELS)


@requires_deps
class FailOpenTest(unittest.TestCase):
    """An audit that cannot be fetched must never hide the user's models."""

    def test_unreachable_audit_lists_every_model(self):
        pipe = gateway.Pipe()
        pipe.valves.MODELLENS_AUDIT_URL = "https://example.invalid/audit.json"

        async def models():
            return ["a/one", "a/two"]

        async def boom():
            raise httpx_error()

        with mock.patch.object(pipe, "_fetch_models", models), \
             mock.patch.object(pipe, "_fetch_audit", boom):
            visible = asyncio.run(pipe.pipes())
        self.assertEqual([m["id"] for m in visible], ["a/one", "a/two"])

    def test_fail_open_overrides_require_and_hide_unknown(self):
        for failure in ("unreachable", "malformed"):
            pipe = gateway.Pipe()
            pipe.valves.REQUIRE_CHECKS = "stream,tools"
            pipe.valves.HIDE_UNKNOWN = True

            async def models():
                return ["a/one", "a/two"]

            async def failed(failure=failure):
                if failure == "unreachable":
                    raise httpx_error()
                return {"schema": "modellens/audit@1", "models": []}

            with mock.patch.object(pipe, "_fetch_models", models), \
                 mock.patch.object(pipe, "_fetch_audit", failed):
                visible = asyncio.run(pipe.pipes())
            self.assertEqual([m["id"] for m in visible], ["a/one", "a/two"], failure)

    def test_audit_applies_when_it_loads(self):
        pipe = gateway.Pipe()

        async def models():
            return ["a/one", "a/two"]

        async def ok():
            return audit(("a/one", "reliable"), ("a/two", "down"))

        with mock.patch.object(pipe, "_fetch_models", models), \
             mock.patch.object(pipe, "_fetch_audit", ok):
            visible = asyncio.run(pipe.pipes())
        self.assertEqual([m["id"] for m in visible], ["a/one"])

    def test_snapshot_is_cached(self):
        pipe = gateway.Pipe()
        calls = []

        async def models():
            calls.append(1)
            return ["a/one"]

        async def ok():
            return audit(("a/one", "reliable"))

        with mock.patch.object(pipe, "_fetch_models", models), \
             mock.patch.object(pipe, "_fetch_audit", ok):
            asyncio.run(pipe.pipes())
            asyncio.run(pipe.pipes())
        self.assertEqual(len(calls), 1)


def new_audit(*rows):
    return {"schema": "modellens/audit@1", "gateway": "gw", "models": list(rows)}


@requires_deps
class RequireChecksTest(unittest.TestCase):
    MODELS = ["a/new-ok", "a/new-fail", "a/old-ok", "a/old-no", "a/unknown", "a/nonchat"]

    def setUp(self):
        self.index = gateway.health_index(new_audit(
            {"id": "a/new-ok", "verdict": "reliable", "ok": 2, "probes": 2,
             "checks": {"chat": {"last": True}, "stream": {"last": True}}},
            {"id": "a/new-fail", "verdict": "reliable", "ok": 2, "probes": 2,
             "checks": {"chat": {"last": True}, "stream": {"last": False}}},
            {"id": "a/old-ok", "verdict": "reliable", "ok": 2, "probes": 2,
             "stream_ok": True},
            {"id": "a/old-no", "verdict": "flaky", "ok": 1, "probes": 2,
             "stream_ok": None},
            {"id": "a/nonchat", "verdict": "non_chat", "ok": 0, "probes": 0},
        ))

    def ids(self, **kwargs):
        return [m["id"] for m in gateway.pick_visible(self.MODELS, self.index, **kwargs)]

    def test_parse_require_normalizes_and_rejects_unknown(self):
        self.assertEqual(gateway.parse_require(None), ())
        self.assertEqual(gateway.parse_require(" Stream , TOOLS,stream "), ("stream", "tools"))
        self.assertEqual(gateway.parse_require(["Stream,json", "json"]), ("stream", "json"))
        self.assertEqual(gateway.parse_require(("stream",)), ("stream",))
        self.assertEqual(gateway.parse_require({"STREAM"}), ("stream",))
        for bad in ("bogus", "stream,nope", ["stream", "nope"], ["stream", 1],
                    ("stream", None), {"stream": True}, 5, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                gateway.parse_require(bad)

    def test_check_passed_new_and_legacy_semantics(self):
        new = {"ok": 2, "checks": {"chat": {"last": True}, "stream": {"last": False},
                                   "tools": {"last": None}, "json": {"last": 1}}}
        self.assertTrue(gateway.check_passed(new, "chat"))
        self.assertFalse(gateway.check_passed(new, "stream"))
        self.assertFalse(gateway.check_passed(new, "tools"))
        self.assertFalse(gateway.check_passed(new, "json"))
        old = {"ok": 2, "stream_ok": True, "tools_ok": 0, "json_ok": None}
        self.assertTrue(gateway.check_passed(old, "chat"))
        self.assertTrue(gateway.check_passed(old, "stream"))
        self.assertFalse(gateway.check_passed(old, "tools"))
        self.assertFalse(gateway.check_passed(old, "json"))
        self.assertFalse(gateway.check_passed({"ok": 0}, "chat"))
        self.assertFalse(gateway.check_passed({"stream_ok": 1}, "stream"))
        # Malformed checks falls back to legacy fields instead of crashing.
        self.assertTrue(gateway.check_passed({"checks": "broken", "stream_ok": True}, "stream"))
        self.assertTrue(gateway.check_passed({"checks": {"stream": {"tested": 1}},
                                              "stream_ok": True}, "stream"))

    def test_require_filters_new_and_legacy_rows_and_unknown_ids(self):
        self.assertEqual(self.ids(require="stream"), ["a/new-ok", "a/old-ok"])
        self.assertEqual(self.ids(require=["STREAM", "json"]), [])
        self.assertEqual(self.ids(require=""), self.ids())
        self.assertNotIn("a/nonchat", self.ids())
        self.assertNotIn("a/unknown", self.ids(require="stream"))
        self.assertIn("a/unknown", self.ids())

    def test_pick_visible_rejects_unknown_require(self):
        with self.assertRaises(ValueError):
            gateway.pick_visible(self.MODELS, self.index, require="bogus")


@requires_deps
class PipesRequireConfigTest(unittest.TestCase):
    def run_pipes(self, require_checks):
        pipe = gateway.Pipe()
        pipe.valves.REQUIRE_CHECKS = require_checks

        async def models():
            return ["a/one", "a/two", "a/unknown"]

        async def audit_doc():
            return new_audit(
                {"id": "a/one", "verdict": "reliable", "ok": 2, "probes": 2,
                 "checks": {"chat": {"last": True}, "stream": {"last": True}}},
                {"id": "a/two", "verdict": "reliable", "ok": 2, "probes": 2,
                 "checks": {"chat": {"last": True}, "stream": {"last": False}}},
            )

        out = io.StringIO()
        with mock.patch.object(pipe, "_fetch_models", models), \
             mock.patch.object(pipe, "_fetch_audit", audit_doc), \
             redirect_stdout(out):
            visible = asyncio.run(pipe.pipes())
        return [m["id"] for m in visible], out.getvalue()

    def test_valid_require_config_filters_models(self):
        ids, out = self.run_pipes("STREAM")
        self.assertEqual(ids, ["a/one"])
        self.assertNotIn("ignoring", out)

    def test_invalid_require_config_fails_open_with_warning(self):
        ids, out = self.run_pipes("stream,bogus")
        self.assertEqual(ids, ["a/one", "a/two", "a/unknown"])
        self.assertIn("ignoring invalid REQUIRE_CHECKS (fail open)", out)
        self.assertIn("unknown check", out)


def httpx_error():
    import httpx
    return httpx.ConnectError("unreachable")


if __name__ == "__main__":
    unittest.main()
