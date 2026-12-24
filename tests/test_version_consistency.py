"""Release hygiene: one version everywhere, and README badges we control.

Every badge in the READMEs is an SVG served from our own GitHub Pages
(``make_badge.py`` builds them, ``pages.yml`` publishes them). Two reasons:

* ``img.shields.io`` is frequently slow or unreachable from mainland China, so a
  shields badge shows as a broken image — which looks like "the download count
  is missing";
* shields caches each badge (``cache-control: max-age=43200`` for PyPI
  downloads), so its number can lag by hours with no way to force a refresh.

This test keeps the READMEs off third-party badges and fails if a version bump
forgets one of the copies, so README-only changes can stay on main without a
release while an actual release can never ship with a stale badge.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import contextlib
import io
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import modellens as ml  # noqa: E402
import make_badge as mb  # noqa: E402

SITE_BADGES = "https://greatbeing.github.io/modellens/badges/"
EXPECTED_BADGES = (
    "version.svg", "downloads.svg", "tests.svg", "models-alive.svg",
    "python.svg", "dependencies.svg", "license.svg", "registry.svg",
    "website.svg", "magpie.svg",
)


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


class VersionConsistencyTest(unittest.TestCase):
    def test_one_version_across_package_metadata_and_changelog(self):
        version = ml.SERVER_VERSION
        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', read("pyproject.toml"))
        self.assertIsNotNone(m, "pyproject.toml has no [project] version")
        self.assertEqual(m.group(1), version)

        server = json.loads(read("server.json"))
        self.assertEqual(server["version"], version)
        self.assertEqual(server["packages"][0]["version"], version)

        m = re.search(r"(?m)^## (0\.\d+\.\d+)", read("CHANGELOG.md"))
        self.assertIsNotNone(m, "CHANGELOG.md has no released version heading")
        self.assertEqual(m.group(1), version)

    def test_make_badge_reads_the_same_version(self):
        # make_badge.py renders the version badge from SERVER_VERSION; if it
        # ever hard-codes a version instead, this catches it.
        source = read("make_badge.py")
        self.assertIn('line.startswith("SERVER_VERSION")', source)
        self.assertNotRegex(source, r'badge_svg\("PyPI",\s*"v\d')

    def test_readmes_use_self_hosted_badges_only(self):
        for name in ("README.md", "README.zh-CN.md"):
            text = read(name)
            self.assertNotIn("img.shields.io", text,
                             f"{name}: badges must be served from {SITE_BADGES} "
                             "(shields is blocked or slow in some networks)")
            self.assertNotIn("shields.io/endpoint", text, name)
            self.assertIn(SITE_BADGES + "version.svg", text, name)
            self.assertIn(SITE_BADGES + "downloads.svg", text, name)

    def test_every_referenced_badge_is_generated(self):
        # Every badge a README points at has to exist, or GitHub renders a
        # broken image — the failure mode this whole scheme replaces.
        referenced = set()
        for name in ("README.md", "README.zh-CN.md"):
            for url in re.findall(re.escape(SITE_BADGES) + r"([A-Za-z0-9._-]+)", read(name)):
                referenced.add(url)
        self.assertTrue(referenced)
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        with mock.patch.object(mb, "fetch_recent", return_value=None), \
             mock.patch.object(mb, "fetch_ci", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mb.main(["--out", out, "--root", ROOT]), 0)
        produced = set(os.listdir(os.path.join(out, "badges")))
        self.assertEqual(set(EXPECTED_BADGES) - produced, set())
        # Nothing the READMEs reference may be missing from the build.
        self.assertEqual(referenced - produced, set())

    def test_badge_metadata_degrades_honestly(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        with mock.patch.object(mb, "fetch_recent", return_value=None), \
             mock.patch.object(mb, "fetch_ci", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()):
            mb.main(["--out", out, "--root", ROOT])
        with open(os.path.join(out, "badges", "badges.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        self.assertEqual(meta["schema"], "modellens/badges@1")
        self.assertEqual(meta["version"], ml.SERVER_VERSION)
        self.assertEqual(meta["downloads_source"], "unavailable")
        self.assertEqual(meta["ci_source"], "unavailable")
        # An unknown state is written as text, never as a red error badge and
        # never as a missing file.
        with open(os.path.join(out, "badges", "tests.svg"), encoding="utf-8") as fh:
            self.assertIn(">unknown<", fh.read())

    def test_site_quotes_the_real_test_count(self):
        # The landing page says "N tests"; the number drifts silently unless
        # something checks it. Count the suite the same way CI runs it.
        tests_dir = os.path.join(ROOT, "tests")
        # `unittest discover -s tests` puts the start directory on sys.path;
        # without that the loader refuses a non-package directory.
        sys.path.insert(0, tests_dir)
        try:
            suite = unittest.TestLoader().discover(tests_dir, top_level_dir=tests_dir)
        finally:
            sys.path.remove(tests_dir)
        count = suite.countTestCases()
        self.assertGreater(count, 100)
        site = read(os.path.join("site", "index.html"))
        self.assertIn(f"{count} tests", site,
                      f"site/index.html should say '{count} tests'")


if __name__ == "__main__":
    unittest.main()


class PackagingConsistencyTest(unittest.TestCase):
    def test_every_runtime_module_is_in_py_modules(self):
        # `modellens doctor` imports modellens_doctor at runtime. The 0.11.0
        # audit found it missing from [tool.setuptools] py-modules, so the
        # installed wheel would raise ModuleNotFoundError.
        text = read("pyproject.toml")
        block = text.split("py-modules", 1)[1].split("]", 1)[0]
        for name in ("modellens", "modellens_analyze", "modellens_doctor",
                     "modellens_monitor", "modellens_proxy"):
            self.assertIn('"%s"' % name, block, name)
