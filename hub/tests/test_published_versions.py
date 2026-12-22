"""Checks that a version already in the registry is never published again.

Run from hub/: python -m unittest tests.test_published_versions
"""

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
import yaml

import hub as hub_cli
from catalog import generate
from publish import publish


REGISTRY = "registry.example.org"
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


class Response:
    def __init__(self, status_code, digest=None):
        self.status_code = status_code
        self.headers = {"Docker-Content-Digest": digest} if digest else {}


class FakeRegistry:
    """Answers manifest lookups from a set of existing tags and records pushes."""

    prefix = "https"

    def __init__(self, existing=(), status=None, error=None):
        self.existing = set(existing)
        self.status = status
        self.error = error
        self.lookups = []
        self.pushes = []

    def do_request(self, url, method="GET", headers=None):
        self.lookups.append((method, url, headers))
        if self.error is not None:
            raise self.error
        if self.status is not None:
            return Response(self.status)
        reference = url.split("/v2/", 1)[1].replace("/manifests/", ":")
        return Response(200 if reference in self.existing else 404)

    def push(self, target, files, manifest_annotations):
        self.pushes.append(target)
        return Response(201, digest=DIGEST_A)


def write_bundles(root, identities):
    for operation_id, version in identities:
        bundle_dir = Path(root) / operation_id / version
        bundle_dir.mkdir(parents=True)
        for name in ("bundle.json", "build-evidence.json", "sbom.cdx.json"):
            (bundle_dir / name).write_text("{}")


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def publish_with(self, registry, identities, registry_url=REGISTRY, **kwargs):
        write_bundles(self.dir, identities)
        with mock.patch.object(publish, "get_oras_client", return_value=registry), \
                contextlib.redirect_stdout(io.StringIO()):
            return publish.publish_plugins(registry_url, self.dir, **kwargs)

    def test_a_new_version_is_published(self):
        registry = FakeRegistry()
        results = self.publish_with(registry, [("tool.run", "1.0-bc.1")])
        self.assertEqual(
            registry.pushes,
            [f"{REGISTRY}/biochef-plugins-tool.run:1.0-bc.1", f"{REGISTRY}/biochef-plugins-tool.run:latest"],
        )
        self.assertEqual([a["version"] for a in results["artifacts"]], ["1.0-bc.1"])
        method, url, headers = registry.lookups[0]
        self.assertEqual(method, "GET")
        self.assertEqual(url, f"https://{REGISTRY}/v2/biochef-plugins-tool.run/manifests/1.0-bc.1")
        self.assertIn("application/vnd.oci.image.manifest.v1+json", headers["Accept"])

    def test_a_published_version_is_refused(self):
        registry = FakeRegistry(existing={"biochef-plugins-tool.run:1.0-bc.1"})
        with self.assertRaisesRegex(publish.AlreadyPublishedError, r"-bc\.N") as caught:
            self.publish_with(registry, [("tool.run", "1.0-bc.1")])
        self.assertEqual(caught.exception.references, [f"{REGISTRY}/biochef-plugins-tool.run:1.0-bc.1"])
        self.assertEqual(registry.pushes, [])
        self.assertFalse((self.dir / "publish-results.json").exists())

    def test_one_published_version_of_three_stops_all_three(self):
        registry = FakeRegistry(existing={"biochef-plugins-b.run:2.0-bc.1"})
        with self.assertRaises(publish.AlreadyPublishedError) as caught:
            self.publish_with(registry, [("a.run", "1.0-bc.1"), ("b.run", "2.0-bc.1"), ("c.run", "3.0-bc.1")])
        self.assertEqual(caught.exception.references, [f"{REGISTRY}/biochef-plugins-b.run:2.0-bc.1"])
        self.assertEqual(len(registry.lookups), 3)
        self.assertEqual(registry.pushes, [])

    def test_a_registry_that_asks_for_credentials_is_not_taken_for_a_missing_tag(self):
        registry = FakeRegistry(status=401)
        with self.assertRaisesRegex(RuntimeError, "answered 401"):
            self.publish_with(registry, [("tool.run", "1.0-bc.1")])
        self.assertEqual(registry.pushes, [])

    def test_a_registry_error_is_not_taken_for_a_missing_tag(self):
        registry = FakeRegistry(status=500)
        with self.assertRaisesRegex(RuntimeError, "answered 500"):
            self.publish_with(registry, [("tool.run", "1.0-bc.1")])
        self.assertEqual(registry.pushes, [])

    def test_no_network_is_not_taken_for_a_missing_tag(self):
        registry = FakeRegistry(error=requests.ConnectionError("no route to host"))
        with self.assertRaisesRegex(RuntimeError, "no route to host"):
            self.publish_with(registry, [("tool.run", "1.0-bc.1")])
        self.assertEqual(registry.pushes, [])

    def test_skip_published_publishes_only_the_new_versions(self):
        registry = FakeRegistry(existing={"biochef-plugins-a.run:1.0-bc.1"})
        results = self.publish_with(
            registry, [("a.run", "1.0-bc.1"), ("b.run", "2.0-bc.1")], skip_published=True)
        self.assertEqual(
            registry.pushes,
            [f"{REGISTRY}/biochef-plugins-b.run:2.0-bc.1", f"{REGISTRY}/biochef-plugins-b.run:latest"],
        )
        self.assertEqual([a["operation_id"] for a in results["artifacts"]], ["b.run"])
        written = json.loads((self.dir / "publish-results.json").read_text())
        self.assertEqual([a["operation_id"] for a in written["artifacts"]], ["b.run"])

    def test_skip_published_with_every_version_published_fails(self):
        registry = FakeRegistry(existing={"biochef-plugins-a.run:1.0-bc.1", "biochef-plugins-b.run:2.0-bc.1"})
        with self.assertRaisesRegex(RuntimeError, "nothing to publish"):
            self.publish_with(
                registry, [("a.run", "1.0-bc.1"), ("b.run", "2.0-bc.1")], skip_published=True)
        self.assertEqual(registry.pushes, [])
        self.assertFalse((self.dir / "publish-results.json").exists())

    def test_a_loopback_registry_takes_the_same_version_again(self):
        registry = FakeRegistry(existing={"biochef-plugins-tool.run:1.0-bc.1"})
        registry.prefix = "http"
        self.publish_with(registry, [("tool.run", "1.0-bc.1")], registry_url="localhost:5000")
        self.assertEqual(registry.lookups, [])
        self.assertEqual(
            registry.pushes,
            ["localhost:5000/biochef-plugins-tool.run:1.0-bc.1", "localhost:5000/biochef-plugins-tool.run:latest"],
        )


def artifact(package_id, version, digest):
    package = f"biochef-plugins-{package_id}"
    return {
        "operation_id": package_id,
        "version": version,
        "package": package,
        "version_digest": digest,
        "digest_reference": f"{REGISTRY}/{package}@{digest}",
    }


class CatalogTest(unittest.TestCase):
    """Runs generate_sign_and_publish_catalog with its evidence checks stubbed out."""

    def run_catalog(self, previous, artifacts):
        self.published = published = []
        with tempfile.TemporaryDirectory() as registry_dir, contextlib.ExitStack() as stack:
            patch = lambda name, **kw: stack.enter_context(mock.patch.object(generate, name, **kw))
            patch("read_publish_results", return_value={"registry": REGISTRY, "artifacts": artifacts})
            patch("_read_json", return_value={"hub_commit": "0" * 40})
            patch("load_policy", return_value={"registry_prefix": f"{REGISTRY}/biochef-plugins-"})
            patch("sha256_hex", return_value="0" * 64)
            for name in (
                "_validate_verification_report",
                "_validate_verification_report_binding",
                "_validate_slsa_verification_report",
                "_validate_verified_artifact",
            ):
                patch(name)
            patch("_load_private_key", return_value=(mock.Mock(), {}))
            patch("_pull_verified_catalog", return_value={"sequence": 1, "packages": previous})
            patch("_verification_report_by_artifact",
                  return_value={f"{a['operation_id']}@{a['version']}": {"status": "passed"} for a in artifacts})
            patch("_slsa_report_by_subject", return_value={a["digest_reference"]: {"status": "passed"} for a in artifacts})
            patch("_catalog_entry", side_effect=lambda _p, a, *rest: {
                "package": a["package"], "version": a["version"], "manifest_digest": a["version_digest"]})
            patch("_signature_document", return_value={})

            def record(**kwargs):
                published.append(json.loads(Path(kwargs["catalog_path"]).read_text()))
                return {"digest_reference": "d", "latest_digest_reference": "l"}

            patch("_publish_catalog", side_effect=record)
            generate.generate_sign_and_publish_catalog(
                registry_dir=registry_dir,
                signing_policy_path="policy.json",
                slsa_verification_report_path="slsa.json",
                registry_url=REGISTRY,
                catalog_version="catalog-test",
            )
        return published

    def previous(self, version, digest):
        return {"biochef-plugins-tool.run": {
            "package": "biochef-plugins-tool.run", "version": version, "manifest_digest": digest}}

    def test_the_same_version_with_another_digest_is_refused_before_publishing(self):
        with self.assertRaisesRegex(generate.CatalogError, r"biochef-plugins-tool\.run:1\.0-bc\.1") as caught:
            self.run_catalog(self.previous("1.0-bc.1", DIGEST_A), [artifact("tool.run", "1.0-bc.1", DIGEST_B)])
        self.assertIn("-bc.N", str(caught.exception))
        self.assertEqual(self.published, [])

    def test_the_same_version_with_the_same_digest_passes(self):
        published = self.run_catalog(
            self.previous("1.0-bc.1", DIGEST_A), [artifact("tool.run", "1.0-bc.1", DIGEST_A)])
        self.assertEqual(published[0]["packages"]["biochef-plugins-tool.run"]["manifest_digest"], DIGEST_A)

    def test_a_new_version_replaces_the_entry(self):
        published = self.run_catalog(
            self.previous("1.0-bc.1", DIGEST_A), [artifact("tool.run", "1.0-bc.2", DIGEST_B)])
        entry = published[0]["packages"]["biochef-plugins-tool.run"]
        self.assertEqual((entry["version"], entry["manifest_digest"]), ("1.0-bc.2", DIGEST_B))


class CheckUnpublishedTest(unittest.TestCase):
    def run_check(self, registry, recipe):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "biochef.yaml"
            path.write_text(yaml.safe_dump(recipe))
            args = argparse.Namespace(paths=[str(path)], registry=REGISTRY, package_prefix="biochef-plugins-")
            output = io.StringIO()
            with mock.patch.object(publish, "get_oras_client", return_value=registry) as client, \
                    contextlib.redirect_stdout(output):
                try:
                    hub_cli.check_unpublished_cmd(args)
                    code = 0
                except SystemExit as exc:
                    code = exc.code
            client.assert_called_once_with(REGISTRY, login=False)
        return code, output.getvalue()

    RECIPE = {
        "id": "tool",
        "version": "1.0-bc.1",
        "operations": [{"id": "tool.a"}, {"id": "tool.b"}, {"id": "tool.c"}],
    }

    def test_a_recipe_with_one_published_operation_fails_and_names_it(self):
        registry = FakeRegistry(existing={"biochef-plugins-tool.b:1.0-bc.1"})
        code, output = self.run_check(registry, self.RECIPE)
        self.assertEqual(code, 1)
        self.assertIn(f"{REGISTRY}/biochef-plugins-tool.b:1.0-bc.1", output)
        self.assertNotIn("tool.a:", output)
        self.assertNotIn("tool.c:", output)
        self.assertEqual(
            [url.rsplit("/v2/", 1)[1] for _, url, _ in registry.lookups],
            [f"biochef-plugins-tool.{name}/manifests/1.0-bc.1" for name in "abc"],
        )

    def test_a_recipe_with_no_published_operation_passes(self):
        code, output = self.run_check(FakeRegistry(), self.RECIPE)
        self.assertEqual(code, 0)
        self.assertIn("None of the 3 version(s) is published yet", output)

    def test_a_registry_that_cannot_be_read_fails(self):
        with self.assertRaisesRegex(RuntimeError, "answered 500"):
            self.run_check(FakeRegistry(status=500), self.RECIPE)


if __name__ == "__main__":
    unittest.main()
