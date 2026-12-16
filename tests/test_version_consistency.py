"""Release hygiene: one version everywhere, and README badges that cannot lag.

Shields caches its dynamic PyPI version badge for six hours
(``cache-control: max-age=21600``), so after a release a live ``pypi/v/...``
badge kept showing the previous version. The version badge is therefore a
static ``badge/PyPI-v<version>`` URL: when the version changes, the URL changes
and no cache can serve the old value. This test fails if a bump forgets any
copy, so README-only changes can stay on main without needing a release — while
an actual release can never ship with a stale badge again.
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

BADGE_RE = re.compile(r"https://img\.shields\.io/badge/PyPI-v([0-9][0-9A-Za-z.]*)-[0-9a-fA-F]+")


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

    def test_readme_version_badges_are_static_and_current(self):
        version = ml.SERVER_VERSION
        for name in ("README.md", "README.zh-CN.md"):
            text = read(name)
            badges = BADGE_RE.findall(text)
            self.assertEqual(
                badges, [version],
                f"{name}: version badge must be badge/PyPI-v{version} (found {badges})")
            # A dynamic shields PyPI badge is cached for 6h and will show the
            # previous release right after a bump — never use it for the version.
            self.assertNotIn("img.shields.io/pypi/v/", text, name)


if __name__ == "__main__":
    unittest.main()
