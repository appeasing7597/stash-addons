"""Tests for scripts/build.py and the consistency of the repository: packages,
index.yml and CHANGELOG.md. Before a release, the index and changelog tests
fail until `python3 scripts/build.py --write-index` and a changelog entry are done.
"""

import io
import os
import re
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import build  # noqa: E402


class PackageTest(unittest.TestCase):
    def setUp(self):
        self.plugins = build.plugins()

    def test_plugins_are_found(self):
        self.assertIn("renamer", [p["id"] for p in self.plugins])

    def test_zip_is_deterministic(self):
        for plugin in self.plugins:
            self.assertEqual(build.build(plugin)["sha256"], build.build(plugin)["sha256"])

    def test_zip_contents(self):
        for plugin in self.plugins:
            with zipfile.ZipFile(io.BytesIO(build.build(plugin)["data"])) as archive:
                names = archive.namelist()
                self.assertIn(f"{plugin['id']}.yml", names)
                self.assertIn("LICENSE", names)
                self.assertFalse([n for n in names if "__pycache__" in n or n.endswith(".pyc") or n.startswith(".")], names)
                for info in archive.infolist():
                    self.assertEqual(info.external_attr >> 16, 0o100644, info.filename)
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                    self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))

    def test_manifest_exec_points_into_the_package(self):
        for plugin in self.plugins:
            with open(os.path.join(plugin["folder"], f"{plugin['id']}.yml"), encoding="utf-8") as handle:
                manifest = handle.read()
            for script in re.findall(r"\{pluginDir\}/([^\"\s]+)", manifest):
                self.assertTrue(os.path.isfile(os.path.join(plugin["folder"], script)), script)


class IndexTest(unittest.TestCase):
    def test_index_matches_the_packages(self):
        packages = [build.build(p) for p in build.plugins()]
        self.assertEqual(build.check_index(packages), [])

    def test_write_index_keeps_the_date_of_unchanged_packages(self):
        packages = [build.build(p) for p in build.plugins()]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build, "INDEX", os.path.join(tmp, "index.yml")):
            build.write_index(packages, now=datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
            build.write_index(packages, now=datetime(2031, 1, 1, tzinfo=timezone.utc))
            entries, _ = build.read_index()
            self.assertEqual(entries["renamer"]["date"], "2030-01-02 03:04:05")
            changed = [{**packages[0], "sha256": "0" * 64}]
            build.write_index(changed, now=datetime(2031, 1, 1, tzinfo=timezone.utc))
            self.assertEqual(build.read_index()[0]["renamer"]["date"], "2031-01-01 00:00:00")
            self.assertEqual(build.check_index(changed), [])
            self.assertTrue(build.check_index(packages))

    def test_release_url(self):
        plugin = {"id": "renamer", "version": "1.2.3"}
        self.assertEqual(build.release_url(plugin),
                         "https://github.com/appeasing7597/stash-addons/releases/download/renamer-v1.2.3/renamer-1.2.3.zip")


class ChangelogTest(unittest.TestCase):
    def test_every_plugin_version_has_an_entry(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as handle:
            headings = re.findall(r"^## (\S+) (\S+)", handle.read(), re.M)
        for plugin in build.plugins():
            self.assertIn((plugin["id"], plugin["version"]), headings)


if __name__ == "__main__":
    unittest.main()
