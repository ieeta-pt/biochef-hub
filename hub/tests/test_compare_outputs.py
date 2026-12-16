"""Checks where compare-outputs takes its bundles from.

Run from hub/: python -m unittest tests.test_compare_outputs
"""

import json
import tempfile
import unittest
from pathlib import Path

from benchmarks import compare_outputs as co


class FakeClient:
    """Serves index.json for the tags it is given; any other tag is missing."""

    def __init__(self, indexes):
        self.indexes = indexes

    def _tag(self, target):
        return target.rsplit(":", 1)[1]

    def get_manifest(self, target):
        if self._tag(target) not in self.indexes:
            raise ValueError("manifest unknown")
        return {"layers": []}

    def pull(self, target, outdir):
        Path(outdir, "index.json").write_text(json.dumps(self.indexes[self._tag(target)]))


def catalogue(registry, packages):
    return {
        "version": "catalog-1",
        "generated_at": "2026-11-30T00:00:00Z",
        "packages": {
            package: {
                "id": package.removeprefix("biochef-plugins-"),
                "version": "1.0",
                "manifest_digest": digest,
                "digest_reference": f"{registry}/{package}@{digest}",
            }
            for package, digest in packages.items()
        },
    }


class ListBundlesTest(unittest.TestCase):
    def test_verified_catalogue_is_pulled_by_digest(self):
        client = FakeClient({"latest": catalogue("registry.example.org", {"biochef-plugins-a.b": "sha256:1"})})
        bundles, source = co.list_bundles(client, "registry.example.org")
        self.assertEqual([b[1] for b in bundles], ["registry.example.org/biochef-plugins-a.b@sha256:1"])
        self.assertEqual(source["index"], "biochef-plugins-index:latest")
        self.assertEqual(source["catalog_version"], "catalog-1")

    def test_old_index_is_refused_on_a_remote_registry(self):
        client = FakeClient({"index": {"biochef-plugins-a.b": {"name": "A"}}})
        with self.assertRaisesRegex(co.BundleSourceError, "no verified catalogue"):
            co.list_bundles(client, "registry.example.org")

    def test_loopback_registry_falls_back_to_the_local_index(self):
        client = FakeClient({"index": {"biochef-plugins-a.b": {"name": "A"}}})
        bundles, source = co.list_bundles(client, "localhost:5000")
        self.assertEqual([b[1] for b in bundles], ["localhost:5000/biochef-plugins-a.b:latest"])
        self.assertEqual(source["index"], "biochef-plugins-index:index")

    def test_entry_pointing_elsewhere_is_refused(self):
        client = FakeClient({"latest": catalogue("other.example.org", {"biochef-plugins-a.b": "sha256:1"})})
        with self.assertRaisesRegex(co.BundleSourceError, "points to"):
            co.list_bundles(client, "registry.example.org")


class ExistingDirectoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_directory_without_source_is_refused(self):
        with self.assertRaisesRegex(co.BundleSourceError, "no source.json"):
            co.check_existing(self.dir, "registry.example.org")

    def test_directory_from_another_registry_is_refused(self):
        (self.dir / "source.json").write_text(json.dumps({"registry": "localhost:5000"}))
        with self.assertRaisesRegex(co.BundleSourceError, "not registry.example.org"):
            co.check_existing(self.dir, "registry.example.org")

    def test_directory_from_the_same_registry_is_reused(self):
        (self.dir / "source.json").write_text(json.dumps({"registry": "registry.example.org"}))
        co.check_existing(self.dir, "registry.example.org")


if __name__ == "__main__":
    unittest.main()
