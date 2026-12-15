"""The Open WebUI Pipe that fronts a gateway with ModelLens health data.

Two things matter here and both are tested: the filtering rule (which models a
user may see) and the failure mode (an unreachable audit must not empty the
model picker).
"""
import asyncio
import importlib.util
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


def httpx_error():
    import httpx
    return httpx.ConnectError("unreachable")


if __name__ == "__main__":
    unittest.main()
