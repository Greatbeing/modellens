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
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import modellens as ml  # noqa: E402

SITE_BADGES = "https://greatbeing.github.io/modellens/badges/"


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


if __name__ == "__main__":
    unittest.main()
