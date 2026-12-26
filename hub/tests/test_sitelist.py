"""Checks nodes' files, and builds and publishes the signed site list.

Run from hub/: python -m unittest tests.test_sitelist
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mirror.mirror import MirrorError
from sitelist import sitelist
from sitelist.sitelist import SITE_LIST_REPOSITORY, SiteListError, build, check, publish, sign, verify
from tests import test_mirror


# As `python -m node.keys export` of biochef-agent printed them.
SILO_A = {'certificate': 'sha256:a233d3ec10c48cc556b7c67f35716979a21a98e7ba7e841c3f51cb8527431db4',
 'datasets': [{'description': 'Made-up reads, for trying the platform.',
               'id': 'silo-a-reads',
               'title': 'Synthetic reads of silo A'}],
 'encryption_key': 'age1pwcfdqkzag0r4r0y60af9p007q3ql7xx8yydlhalpxnac3hvasys0dwn55',
 'encryption_key_fingerprint': 'sha256:72de3d891eae8bd146dd1ae82c8bd7a2360ef60d5d51c09c4f57bf85915032d7',
 'member_token': 'request',
 'member_token_scope': 'openid ga4gh_passport_v1',
 'node': 'Silo A',
 'signing_key': 'MCowBQYDK2VwAyEA9rCBtiCRPMSqeUc1eyyuOCot6BoHpoGxlImRnrdxLY4=',
 'v': 'biochef.node.v1'}
SILO_B = {'certificate': 'sha256:56c4393aeaa52514a38e375f8468f10dbbefcf7f2f79fb5c15a40d8cb6b917f5',
 'datasets': [],
 'encryption_key': 'age1zapnjlvvs5l3w9uq28dlqcyq26wl8rdfq6vz6xv2ztnq34zrsctq9x6ws7',
 'encryption_key_fingerprint': 'sha256:ef05f112eb2049b73d81b28f0b23e3898c7a43f050263e31d7f78e6f65f44bad',
 'member_token': 'none',
 'node': 'silo-b',
 'signing_key': 'MCowBQYDK2VwAyEAgtKbx+bSe9sw56wy0h0+eamwzptWlU2TT/psQkK6UkA=',
 'v': 'biochef.node.v1'}
EMPTY_KEY = "age1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq5cu47z"
NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


def pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


class SiteListTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.nodes = self.folder / "nodes"
        self.nodes.mkdir()
        self.put("silo-a.json", SILO_A)
        self.put("silo-b.json", SILO_B)
        self.key = self.new_key("key.pem", "public.pem")

    def put(self, name, document):
        (self.nodes / name).write_text(document if isinstance(document, str) else json.dumps(document))

    def new_key(self, private, public):
        key = Ed25519PrivateKey.generate()
        (self.folder / private).write_bytes(pem(key))
        (self.folder / public).write_bytes(key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        return key

    def refused(self, *messages):
        with self.assertRaises(SiteListError) as caught:
            check(self.nodes)
        for message in messages:
            self.assertIn(message, str(caught.exception))

    # The files

    def test_what_agents_export_is_taken_unchanged(self):
        a, b = check(self.nodes)
        for node, exported in ((a, SILO_A), (b, SILO_B)):
            self.assertEqual(node.entry, {name: value for name, value in exported.items()
                                          if name not in ("v", "encryption_key_fingerprint")})
        # What the node's own page showed for these keys.
        self.assertEqual(a.signing_fingerprint,
                         "ed25519:9a39930ac11e0b37a75975bb73b9d27d572e96a7ea2f2b2508f4e0bef17b7a87")
        self.assertEqual(a.encryption_fingerprint,
                         "x25519:3eecebef747d0a078707591478e1287c75086f56b82abb636b72f36d46b7baf1")

    def test_a_file_with_anything_wrong_is_refused(self):
        a_dataset = SILO_A["datasets"][0]
        for change, message in (
            ({"v": "biochef.node.v2"}, "v: "),
            ({"visa_value": "https://dac.example.org/1"}, "'visa_value' was unexpected"),
            ({"datasets": [{**a_dataset, "location": "/data"}]}, "'location' was unexpected"),
            ({"datasets": [{"id": "x"}]}, "'title' is a required property"),
            ({"datasets": [{**a_dataset, "title": "two\nlines"}]}, "one line of text"),
            ({"datasets": [a_dataset, a_dataset]}, "dataset silo-a-reads appears twice"),
            ({"node": ""}, "node: "),
            ({"node": "x" * 65}, "node: "),
            ({"node": " silo-a"}, "node: one line of text"),
            # Reads as silo-a, and is another name.
            ({"node": "silo\u202e-a"}, "node: one line of text"),
            ({"certificate": SILO_A["certificate"] + "\n"}, "certificate: "),
            ({"certificate": SILO_A["certificate"].upper()}, "certificate: "),
            ({"encryption_key": SILO_A["encryption_key"][:-1] + "q"}, "not an age X25519 recipient"),
            ({"encryption_key": EMPTY_KEY}, "not an age X25519 recipient"),
            ({"encryption_key": SILO_B["encryption_key"]}, "not the fingerprint of encryption_key"),
            ({"signing_key": "bm90IGEga2V5"}, "not an Ed25519 public key"),
            ({"signing_key": "not base64"}, "not an Ed25519 public key"),
            ({"member_token": "none"}, "member_token_scope: not with member_token none"),
            ({"member_token": "always"}, "member_token: "),
            ({"member_token_scope": "openid email"}, "'email' is not a scope nodes may ask for"),
        ):
            with self.subTest(change):
                self.put("silo-a.json", {**SILO_A, **change})
                self.refused("silo-a.json: ", message)

    def test_a_dataset_described_in_full_reaches_the_list_unchanged(self):
        described = {**SILO_A["datasets"][0], "data_type": "VCF", "references": ["GRCh38", "UCUM"],
                     "use_conditions": [{"label": "Only for research on rare diseases.", "code": "DUO:0000042"},
                                        {"label": "Name the node in what is published."}],
                     "size": {"unit": "people", "from": 100, "to": 1000}}
        self.put("silo-a.json", {**SILO_A, "datasets": [described]})
        a, _ = check(self.nodes)
        self.assertEqual(a.entry["datasets"], [described])
        self.assertEqual(a.warnings, ())
        raw, signature = sign(check(self.nodes), self.key, now=NOW)
        listed = verify(raw, signature, self.key.public_key(), now=NOW)["nodes"][0]["datasets"]
        self.assertEqual(listed, [described])
        self.assertEqual(json.loads(raw)["v"], "biochef.site-list.v1")

    def test_a_size_can_start_at_zero(self):
        dataset = {**SILO_A["datasets"][0], "data_type": "FASTQ",
                   "size": {"unit": "files", "from": 0, "to": 10}}
        self.put("silo-a.json", {**SILO_A, "datasets": [dataset]})
        self.assertEqual(check(self.nodes)[0].entry["datasets"], [dataset])

    def test_a_description_that_says_too_much_or_too_little_is_refused(self):
        a_dataset = {**SILO_A["datasets"][0], "data_type": "VCF"}
        size = {"unit": "people", "from": 100, "to": 1000}
        for change, message in (
            ({"data_type": "SPREADSHEET"}, "data_type 'SPREADSHEET' is not a BioChef type"),
            ({"data_type": "vcf"}, "data_type 'vcf' is not a BioChef type"),
            ({"size": {**size, "from": 137, "to": 412}}, "size runs between powers of ten"),
            ({"size": {**size, "from": 100, "to": 412}}, "size runs between powers of ten"),
            ({"size": {**size, "from": 1000, "to": 100}}, "size to is not larger than from"),
            ({"size": {**size, "from": 100, "to": 100}}, "size to is not larger than from"),
            ({"size": {**size, "from": 0, "to": 0}}, "size.to: "),
            ({"size": {**size, "from": 0, "to": 1}}, "size.to: "),
            ({"size": {**size, "from": -10}}, "size.from: "),
            ({"size": {**size, "from": 10.0}}, "size runs between powers of ten"),
            ({"size": {**size, "from": 0.0}}, "size runs between powers of ten"),
            ({"size": {**size, "to": 1000.0}}, "size runs between powers of ten"),
            ({"size": {**size, "from": True}}, "size.from: "),
            ({"size": {**size, "unit": "patients"}}, "size.unit: "),
            ({"size": {"unit": "people", "from": 100}}, "'to' is a required property"),
            ({"size": {**size, "exact": 137}}, "'exact' was unexpected"),
            ({"references": ["GRCh38"] * 9}, "references: "),
            ({"references": [" GRCh38"]}, "dataset silo-a-reads: one line of text"),
            ({"references": ["x" * 65]}, "references[0]: "),
            ({"use_conditions": [{"code": "DUO:0000042"}]}, "'label' is a required property"),
            ({"use_conditions": [{"label": "two\nlines"}]}, "dataset silo-a-reads: one line of text"),
            ({"use_conditions": [{"label": "ok", "code": "DUO:0000042 "}]}, "one line of text"),
            ({"use_conditions": [{"label": "ok", "url": "https://example.org"}]}, "'url' was unexpected"),
            ({"use_conditions": [{"label": "ok"}] * 9}, "use_conditions: "),
            ({"count": 137}, "'count' was unexpected"),
        ):
            with self.subTest(change):
                self.put("silo-a.json", {**SILO_A, "datasets": [{**a_dataset, **change}]})
                self.refused("silo-a.json: ", message)

    def test_a_list_is_read_without_the_rest_of_the_hub(self):
        # The studies registry's image has only this folder and its own.
        with tempfile.TemporaryDirectory() as alone:
            shutil.copytree(Path(sitelist.__file__).parent, Path(alone, "sitelist"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            read = subprocess.run([sys.executable, "-c", "from sitelist.sitelist import verify"],
                                  cwd=alone, env={**os.environ, "PYTHONPATH": alone},
                                  capture_output=True, text=True)
        self.assertEqual(read.returncode, 0, read.stderr)

    def test_a_file_from_before_still_passes_with_a_warning(self):
        a, b = check(self.nodes)
        self.assertEqual(a.warnings, ("dataset silo-a-reads has no data_type",))
        self.assertEqual(b.warnings, ())

    def test_a_scope_is_needed_outside_none(self):
        self.put("silo-a.json", {name: value for name, value in SILO_A.items() if name != "member_token_scope"})
        self.refused("silo-a.json: file: 'member_token_scope' is a required property")

    def test_a_name_that_appears_twice_in_the_json_is_refused(self):
        self.put("silo-a.json", json.dumps(SILO_A).replace("{", '{"node": "silo-z", ', 1))
        self.refused("node appears twice")

    def test_two_nodes_never_share_a_name_or_a_key(self):
        for name in ("certificate", "signing_key", "encryption_key"):
            with self.subTest(name):
                both = {**SILO_B, name: SILO_A[name]}
                if name == "encryption_key":
                    both["encryption_key_fingerprint"] = SILO_A["encryption_key_fingerprint"]
                self.put("silo-b.json", both)
                self.refused(f"silo-b.json: the same {name} as silo-a.json")
        self.put("silo-b.json", {**SILO_B, "node": "SILO A"})
        self.refused("silo-b.json: the same node as silo-a.json")

    def test_every_problem_is_said_at_once(self):
        self.put("silo-a.json", {**SILO_A, "v": "x", "extra": 1})
        self.put("silo-b.json", "{")
        self.refused("v: ", "'extra' was unexpected", "silo-b.json: not JSON")

    def test_a_file_that_is_not_a_nodes_stops_the_list(self):
        (self.nodes / "silo-b.json").rename(self.nodes / "silo-b.jsn")
        self.refused("silo-b.jsn: only the .json files of nodes belong here")
        (self.nodes / "silo-b.jsn").unlink()
        (self.nodes / "link.json").symlink_to(self.nodes / "silo-a.json")
        self.refused("link.json: only the .json files of nodes belong here")

    def test_an_empty_directory_makes_no_list(self):
        for path in self.nodes.iterdir():
            path.unlink()
        self.refused("an empty list would shut every node out")

    # The list

    def test_the_list_is_the_nodes_a_version_and_an_expiry(self):
        raw, signature = sign(check(self.nodes), self.key, days=10, now=NOW)
        document = verify(raw, signature, self.key.public_key(), now=NOW)
        self.assertEqual(document, {
            "v": "biochef.site-list.v1", "version": int(NOW.timestamp()), "expires_at": "2030-01-11T00:00:00Z",
            "nodes": [node.entry for node in check(self.nodes)]})
        self.assertNotIn("=", signature)
        later, _ = sign(check(self.nodes), self.key, now=NOW + timedelta(seconds=1))
        self.assertGreater(json.loads(later)["version"], document["version"])

    def test_a_list_that_was_changed_signed_by_another_or_over_is_refused(self):
        raw, signature = sign(check(self.nodes), self.key, days=10, now=NOW)
        public = self.key.public_key()
        for bytes_, sig, key, now, message in (
            (raw.replace(b"silo-b", b"silo-c"), signature, public, NOW, "not signed with this key"),
            (raw, signature, Ed25519PrivateKey.generate().public_key(), NOW, "not signed with this key"),
            (raw, "", public, NOW, "not signed with this key"),
            (raw, "é", public, NOW, "not signed with this key"),
            (raw, signature, public, NOW + timedelta(days=10), "expired at 2030-01-11"),
        ):
            with self.subTest(message), self.assertRaisesRegex(SiteListError, message):
                verify(bytes_, sig, key, now=now)

    def test_what_is_signed_with_the_key_and_is_no_list_is_refused(self):
        raw = b'{"version": 1, "expires_at": "2031-01-01T00:00:00Z", "nodes": []}'
        signature = base64.urlsafe_b64encode(self.key.sign(raw)).decode()
        with self.assertRaisesRegex(SiteListError, "not a site list"):
            verify(raw, signature, self.key.public_key(), now=NOW)

    def test_only_an_ed25519_key_signs_and_nothing_of_a_bad_one_is_said(self):
        (self.folder / "ec.pem").write_bytes(pem(ec.generate_private_key(ec.SECP256R1())))
        (self.folder / "junk.pem").write_text("SECRET")
        for name in ("ec.pem", "junk.pem"):
            with self.subTest(name), self.assertRaises(SiteListError) as caught:
                build(self.nodes, self.folder / "out", self.folder / name)
            self.assertEqual(str(caught.exception), "the signing key is not an unencrypted Ed25519 private key in PEM")
        self.assertFalse((self.folder / "out").exists())

    def test_a_bad_file_writes_no_list(self):
        self.put("silo-b.json", "{")
        with self.assertRaises(SiteListError):
            build(self.nodes, self.folder / "out", self.folder / "key.pem")
        self.assertFalse((self.folder / "out").exists())

    # The registry

    def registry(self):
        registry = test_mirror.FakeRegistry()
        self.addCleanup(registry.close)
        return registry

    def test_publishing_and_never_going_back(self):
        registry, out = self.registry(), self.folder / "out"
        version = build(self.nodes, out, self.folder / "key.pem")["version"]
        document, reference = publish(out, registry.address, self.folder / "public.pem")
        tags = registry.tags
        self.assertEqual(tags[SITE_LIST_REPOSITORY, "latest"], tags[SITE_LIST_REPOSITORY, str(version)])
        self.assertTrue(reference.endswith(tags[SITE_LIST_REPOSITORY, "latest"]))
        with self.assertRaisesRegex(SiteListError, f"already has version {version}"):
            publish(out, registry.address, self.folder / "public.pem")

    def test_a_list_signed_with_another_key_is_not_published(self):
        registry, out = self.registry(), self.folder / "out"
        self.new_key("other.pem", "other-public.pem")
        build(self.nodes, out, self.folder / "other.pem")
        with self.assertRaisesRegex(SiteListError, "not signed with this key"):
            publish(out, registry.address, self.folder / "public.pem")
        self.assertEqual(registry.writes, [])
        publish(out, registry.address, self.folder / "other-public.pem")
        build(self.nodes, out, self.folder / "key.pem")
        # Someone else's list in its place stops the job: a person has to look.
        with self.assertRaisesRegex(MirrorError, "not signed with this key"):
            publish(out, registry.address, self.folder / "public.pem")


if __name__ == "__main__":
    unittest.main()
