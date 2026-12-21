"""Copies a small signed catalog between registries and tars.

Run from hub/: python -m unittest tests.test_mirror
"""

import hashlib
import ipaddress
import json
import os
import re
import ssl
import tarfile
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from requests.adapters import HTTPAdapter

from catalog.generate import (
    CATALOG_MEDIA_TYPE,
    CATALOG_SIGNATURE_MEDIA_TYPE,
    OCI_MANIFEST_MEDIA_TYPE,
    _b64url,
    _signature_document,
)
from mirror.mirror import OCI_INDEX_MEDIA_TYPE, MirrorError, Registry, evidence_tag, mirror
from sitelist.sitelist import (
    SIGNATURE_FILE,
    SITE_LIST_FILE,
    SITE_LIST_MEDIA_TYPE,
    SITE_LIST_REPOSITORY,
    SITE_LIST_SIGNATURE_MEDIA_TYPE,
    sign,
)


PREFIX = "biochef-plugins-"
INDEX = f"{PREFIX}index"
PUBLISHED_AS = "registry.example.org"


def sha256(data):
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


class FakeRegistry:
    """The part of the distribution API the command uses, with the one rule that
    matters here: a manifest is refused until everything it names is there."""

    def __init__(self, referrers_api=False, blobs_at=None, tls=None, links=True):
        self.blobs, self.manifests, self.tags, self.writes = {}, {}, {}, []
        self.referrers_api, self.closed, self.fail_on = referrers_api, False, None
        self.blobs_at, self.asked, self.credentials = blobs_at, False, set()
        self.links, self.read, self.started, self.delay = links, [], [], 0
        registry = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version, disable_nagle_algorithm = "HTTP/1.1", True

            def log_message(self, *args):
                pass

            def answer(self, status, body=b"", **headers):
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def handle_any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                registry.asked = True
                registry.credentials.add(self.headers.get("Authorization"))
                registry.serve(self, self.command, urlsplit(self.path), body)

            do_GET = do_HEAD = do_POST = do_PUT = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if tls:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.address = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def serve(self, request, method, url, body):
        if self.closed:
            return request.answer(401)
        repository, kind, reference = re.fullmatch(
            r"/v2/(.+)/(manifests|blobs|referrers)/(.*)", url.path).groups()
        if kind == "referrers":
            if not self.referrers_api:
                return request.answer(404)
            found = [{"mediaType": media, "digest": digest, "size": len(raw)}
                     for (repo, digest), (raw, media) in self.manifests.items()
                     if repo == repository and (json.loads(raw).get("subject") or {}).get("digest") == reference]
            return request.answer(200, json.dumps({
                "schemaVersion": 2, "mediaType": OCI_INDEX_MEDIA_TYPE, "manifests": found}).encode())
        if method == "POST":
            wanted = parse_qs(url.query)
            origin, digest = (wanted.get(name, [None])[0] for name in ("from", "mount"))
            if self.links and (origin, digest) in self.blobs:
                self.blobs[repository, digest] = self.blobs[origin, digest]
                self.writes.append((repository, digest))
                return request.answer(201)
            self.started.append(repository)
            return request.answer(202, Location=f"/v2/{repository}/blobs/uploads/1?state=x")
        if method == "PUT" and kind == "blobs":
            digest = parse_qs(url.query)["digest"][0]
            if sha256(body) != digest or digest == self.fail_on:
                return request.answer(400)
            self.blobs[repository, digest] = body
            self.writes.append((repository, digest))
            return request.answer(201)
        if method == "PUT":
            document = json.loads(body)
            for part in [document.get("config"), *document.get("layers", [])]:
                if part and (repository, part["digest"]) not in self.blobs:
                    return request.answer(400)
            for part in document.get("manifests", []):
                if (repository, part["digest"]) not in self.manifests:
                    return request.answer(400)
            digest = self.put(repository, reference, body, request.headers["Content-Type"])
            self.writes.append((repository, reference))
            return request.answer(201, Docker_Content_Digest=digest)
        if kind == "blobs":
            if self.blobs_at:
                return request.answer(307, Location=f"{self.blobs_at}{url.path}")
            data = self.blobs.get((repository, reference))
            if method == "GET":
                self.read.append(reference)
                time.sleep(self.delay)
            return request.answer(200, data) if data is not None else request.answer(404)
        digest = reference if reference.startswith("sha256:") else self.tags.get((repository, reference))
        found = self.manifests.get((repository, digest))
        if found is None:
            return request.answer(404)
        return request.answer(200, found[0], Content_Type=found[1], Docker_Content_Digest=digest)

    def put(self, repository, reference, raw, media_type):
        digest = sha256(raw)
        self.manifests[repository, digest] = (raw, media_type)
        if not reference.startswith("sha256:"):
            self.tags[repository, reference] = digest
        return digest

    def blob(self, repository, data, media_type, title=None):
        self.blobs[repository, sha256(data)] = data
        descriptor = {"mediaType": media_type, "digest": sha256(data), "size": len(data)}
        return {**descriptor, "annotations": {"org.opencontainers.image.title": title}} if title else descriptor

    def artifact(self, repository, references, layers, subject=None):
        document = {
            "schemaVersion": 2, "mediaType": OCI_MANIFEST_MEDIA_TYPE,
            "config": self.blob(repository, b"{}", "application/vnd.oci.empty.v1+json"),
            "layers": [self.blob(repository, *layer) for layer in layers],
        }
        if subject:
            document["subject"] = {"mediaType": OCI_MANIFEST_MEDIA_TYPE, "digest": subject, "size": 1}
        raw = json.dumps(document).encode()
        for reference in references:
            self.put(repository, reference, raw, OCI_MANIFEST_MEDIA_TYPE)
        return sha256(raw)

    def attach(self, repository, subject, listed=True):
        """A signature and an attestation on a manifest, as cosign leaves them."""
        attached = [self.artifact(repository, ["sha256:"], [(f"{kind} of {subject}".encode(), "application/json")], subject)
                    for kind in ("signature", "provenance")]
        if listed:
            self.put(repository, evidence_tag(subject), json.dumps({
                "schemaVersion": 2, "mediaType": OCI_INDEX_MEDIA_TYPE,
                "manifests": [{"mediaType": OCI_MANIFEST_MEDIA_TYPE, "digest": digest, "size": 1}
                              for digest in attached]}).encode(), OCI_INDEX_MEDIA_TYPE)


class MirrorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.key, self.jwk = self.new_key("catalog.jwk")
        self.source = self.registry()
        self.target = self.registry()
        self.publish(self.source, sequence=2)

    def registry(self, **options):
        registry = FakeRegistry(**options)
        self.addCleanup(registry.close)
        return registry

    def new_key(self, name):
        key = ec.generate_private_key(ec.SECP256R1())
        numbers = key.public_key().public_numbers()
        jwk = {"kty": "EC", "crv": "P-256", "kid": "catalog-key",
               "x": _b64url(numbers.x.to_bytes(32, "big")), "y": _b64url(numbers.y.to_bytes(32, "big"))}
        (self.folder / name).write_text(json.dumps(jwk))
        return key, jwk

    def publish(self, registry, sequence, tools=("a.one", "a.two"), evidence=True, listed=True,
                reference="{registry}/{package}@{digest}"):
        packages = {}
        for tool in tools:
            package = PREFIX + tool
            digest = registry.artifact(package, ["1.0", "latest"], [
                (f"{tool} binary".encode(), "application/octet-stream"), (b"shared licence", "text/plain")])
            if evidence:
                registry.attach(package, digest, listed)
            packages[package] = {"manifest_digest": digest, "version": "1.0",
                                 "digest_reference": reference.format(
                                     registry=PUBLISHED_AS, package=package, digest=digest)}
        catalog = json.dumps({"registry": PUBLISHED_AS, "version": f"catalog-{sequence}",
                              "sequence": sequence, "packages": packages}).encode()
        signature = json.dumps(_signature_document(catalog, self.key, self.jwk)).encode()
        digest = registry.artifact(INDEX, [f"catalog-{sequence}", "latest"], [
            (catalog, CATALOG_MEDIA_TYPE, "index.json"), (signature, CATALOG_SIGNATURE_MEDIA_TYPE, "index.sig.json")])
        registry.attach(INDEX, digest, listed)

    def copy(self, source, target, jwk="catalog.jwk"):
        return mirror(source, target, self.folder / jwk, workers=4)

    def assert_same(self, target):
        self.assertEqual(target.blobs, self.source.blobs)
        self.assertEqual(target.manifests, self.source.manifests)
        self.assertEqual(target.tags, self.source.tags)

    def test_registry_to_registry_copies_every_byte_tag_and_signature(self):
        summary = self.copy(self.source.address, self.target.address)
        self.assert_same(self.target)
        self.assertEqual((summary.packages, summary.registry), (2, PUBLISHED_AS))

    def test_the_catalog_channel_is_written_last(self):
        self.copy(self.source.address, self.target.address)
        self.assertEqual(self.target.writes[-1], (INDEX, "latest"))

    def test_through_a_tar(self):
        tar = str(self.folder / "tools.tar")
        summary = self.copy(self.source.address, tar)
        self.assertEqual(summary.blobs, len({digest for _, digest in self.source.blobs}))
        self.copy(tar, self.target.address)
        self.assert_same(self.target)
        with tarfile.open(tar) as archive:
            names = archive.getnames()
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("oci-layout", names)

    def test_a_file_that_tools_share_is_read_once_and_linked(self):
        source, tools = self.registry(), [f"a.{number}" for number in range(6)]
        self.publish(source, sequence=2, tools=tools)
        source.delay = 0.02  # so that the workers all want the same file at the same time
        for links, reads in ((True, 1), (False, len(tools))):
            with self.subTest(links=links):
                target = self.registry(links=links)
                source.read.clear()
                summary = self.copy(source.address, target.address)
                self.assertEqual((target.blobs, target.manifests, target.tags),
                                 (source.blobs, source.manifests, source.tags))
                self.assertEqual(source.read.count(sha256(b"shared licence")), reads)
                self.assertEqual(len(target.started), summary.blobs)
        self.assertEqual(summary.blobs, len(source.blobs))

    def test_a_shared_file_that_fails_stops_the_copy(self):
        self.target.fail_on = sha256(b"shared licence")
        with self.assertRaisesRegex(MirrorError, "HTTP 400"):
            self.copy(self.source.address, self.target.address)
        self.assertNotIn((INDEX, "latest"), self.target.tags)

    def test_a_second_copy_writes_nothing(self):
        self.copy(self.source.address, self.target.address)
        self.target.writes.clear()
        summary = self.copy(self.source.address, self.target.address)
        self.assertEqual((self.target.writes, summary.manifests, summary.blobs), ([], 0, 0))

    def test_an_update_copies_only_what_is_new(self):
        self.copy(self.source.address, self.target.address)
        self.publish(self.source, sequence=3, tools=("a.one", "a.two", "b.new"))
        self.target.writes.clear()
        self.copy(self.source.address, self.target.address)
        self.assertEqual({repository for repository, _ in self.target.writes}, {PREFIX + "b.new", INDEX})
        self.assertEqual(self.target.tags[INDEX, "latest"], self.source.tags[INDEX, "latest"])

    def test_evidence_found_only_through_the_referrers_api_is_listed_under_the_tag(self):
        source = self.registry(referrers_api=True)
        self.publish(source, sequence=2, listed=False)
        self.copy(source.address, self.target.address)
        tool = PREFIX + "a.one"
        listed = self.target.tags[tool, evidence_tag(source.tags[tool, "latest"])]
        self.assertEqual(len(json.loads(self.target.manifests[tool, listed][0])["manifests"]), 2)

    def test_a_catalog_signed_with_another_key_is_refused(self):
        self.new_key("other.jwk")
        with self.assertRaisesRegex(MirrorError, "signature verification failed"):
            self.copy(self.source.address, self.target.address, "other.jwk")
        self.assertEqual(self.target.writes, [])

    def test_after_a_key_change_only_an_empty_registry_takes_the_catalog(self):
        self.copy(self.source.address, self.target.address)
        before, source, empty = self.target.tags[INDEX, "latest"], self.registry(), self.registry()
        self.key, self.jwk = self.new_key("new.jwk")
        self.publish(source, sequence=3)
        with self.assertRaisesRegex(MirrorError, "signature verification failed"):
            self.copy(source.address, self.target.address, "new.jwk")
        self.assertEqual(self.target.tags[INDEX, "latest"], before)
        self.copy(source.address, empty.address, "new.jwk")
        self.assertEqual(empty.tags, source.tags)

    def test_a_tool_whose_bytes_changed_is_refused(self):
        tool = PREFIX + "a.two"
        self.source.blobs[tool, sha256(b"a.two binary")] = b"something else"
        with self.assertRaisesRegex(MirrorError, "do not match the digest"):
            self.copy(self.source.address, self.target.address)
        self.assertNotIn((INDEX, "latest"), self.target.tags)

    def test_a_changed_tar_is_refused(self):
        tar = self.folder / "tools.tar"
        self.copy(self.source.address, str(tar))
        tar.write_bytes(tar.read_bytes().replace(b"a.two binary", b"a.two BINARY"))
        with self.assertRaisesRegex(MirrorError, "do not match the digest"):
            self.copy(str(tar), self.target.address)
        self.assertNotIn((INDEX, "latest"), self.target.tags)

    def test_a_manifest_changed_in_a_tar_is_refused(self):
        tar = self.folder / "tools.tar"
        self.copy(self.source.address, str(tar))
        # Only the tools' manifests name this type, so no blob changes.
        tar.write_bytes(tar.read_bytes().replace(b"application/octet-stream", b"application/octet-STREAM"))
        with self.assertRaisesRegex(MirrorError, "do not match the digest"):
            self.copy(str(tar), self.target.address)
        self.assertNotIn((INDEX, "latest"), self.target.tags)

    def test_a_catalog_entry_that_names_another_tool_is_refused(self):
        for reference in ("other.example.org/{package}@{digest}", "{registry}/other@{digest}",
                          "{registry}/{package}@sha256:" + "0" * 64):
            with self.subTest(reference):
                source = self.registry()
                self.publish(source, sequence=2, reference=reference)
                with self.assertRaisesRegex(MirrorError, "no consistent digest reference"):
                    self.copy(source.address, self.target.address)
                self.assertEqual(self.target.writes, [])

    def test_a_catalog_with_other_media_types_is_refused(self):
        raw, media_type = self.source.manifests[INDEX, self.source.tags[INDEX, "latest"]]
        for layer in range(2):
            with self.subTest(layer=layer):
                document = json.loads(raw)
                document["layers"][layer]["mediaType"] = "application/json"
                self.source.put(INDEX, "latest", json.dumps(document).encode(), media_type)
                with self.assertRaisesRegex(MirrorError, "is not a signed catalog"):
                    self.copy(self.source.address, self.target.address)

    def test_evidence_listed_without_a_digest_is_refused(self):
        tool = PREFIX + "a.one"
        tag = evidence_tag(self.source.tags[tool, "latest"])
        for descriptor in ({"digest": "latest"}, {}):
            with self.subTest(descriptor):
                self.source.put(tool, tag, json.dumps({"manifests": [descriptor]}).encode(), OCI_INDEX_MEDIA_TYPE)
                with self.assertRaisesRegex(MirrorError, "a descriptor has no sha256 digest"):
                    self.copy(self.source.address, self.target.address)
                self.assertNotIn((INDEX, "latest"), self.target.tags)

    def test_a_tool_without_signatures_is_refused(self):
        source = self.registry()
        self.publish(source, sequence=2, evidence=False)
        with self.assertRaisesRegex(MirrorError, "no signature to copy"):
            self.copy(source.address, self.target.address)
        self.assertNotIn((INDEX, "latest"), self.target.tags)

    def test_an_older_catalog_does_not_replace_a_newer_one(self):
        self.publish(self.target, sequence=5)
        with self.assertRaisesRegex(MirrorError, "already has a newer catalog, catalog-5"):
            self.copy(self.source.address, self.target.address)

    def test_a_copy_that_fails_keeps_the_previous_catalog_and_can_be_resumed(self):
        self.copy(self.source.address, self.target.address)
        before = self.target.tags[INDEX, "latest"]
        self.publish(self.source, sequence=3, tools=("a.one", "b.new"))
        self.target.fail_on = sha256(b"b.new binary")
        with self.assertRaises(MirrorError):
            self.copy(self.source.address, self.target.address)
        self.assertEqual(self.target.tags[INDEX, "latest"], before)
        self.target.fail_on = None
        self.copy(self.source.address, self.target.address)
        self.assertEqual(self.target.tags[INDEX, "latest"], self.source.tags[INDEX, "latest"])

    def test_a_tar_that_failed_leaves_no_file(self):
        self.source.blobs.pop((PREFIX + "a.two", sha256(b"a.two binary")))
        with self.assertRaises(MirrorError):
            self.copy(self.source.address, str(self.folder / "tools.tar"))
        self.assertEqual([path.name for path in self.folder.glob("tools*")], [])

    def test_a_tar_that_failed_leaves_the_one_that_was_there(self):
        tar = self.folder / "tools.tar"
        self.copy(self.source.address, str(tar))
        before = tar.read_bytes()
        self.source.blobs.pop((PREFIX + "a.two", sha256(b"a.two binary")))
        with self.assertRaises(MirrorError):
            self.copy(self.source.address, str(tar))
        self.assertEqual(tar.read_bytes(), before)

    def test_only_this_machine_is_read_over_plain_http(self):
        for address, base in (("registry.example.org", "https://registry.example.org"),
                              ("10.0.0.1:5000", "https://10.0.0.1:5000"),
                              ("127.0.0.1:5000", "http://127.0.0.1:5000"),
                              ("localhost", "http://localhost"),
                              ("http://silo-registry:5000", "http://silo-registry:5000")):
            with self.subTest(address):
                self.assertEqual(Registry(address).base, base)

    def test_an_address_that_is_not_a_registry_is_refused(self):
        for address in ("ftp://registry.example.org", "https://", "registry.example.org/tools"):
            with self.subTest(address), self.assertRaisesRegex(MirrorError, "is not a registry address"):
                Registry(address)

    def test_what_netrc_has_for_a_registry_is_never_sent(self):
        (self.folder / ".netrc").write_text("machine 127.0.0.1 login someone password secret\n")
        source = self.registry(blobs_at=f"http://{self.source.address}")
        source.manifests, source.tags = self.source.manifests, self.source.tags
        with mock.patch.dict(os.environ, {"NETRC": str(self.folder / ".netrc")}):
            self.copy(source.address, self.target.address)
        self.assert_same(self.target)
        for registry in (source, self.source, self.target):
            self.assertEqual(registry.credentials, {None})

    def test_proxies_are_used_as_the_environment_says_on_redirects_too(self):
        proxy, front = self.registry(), self.registry(blobs_at="http://blobs.example.org")
        for registry in (proxy, front):
            registry.manifests, registry.tags = self.source.manifests, self.source.tags
        proxy.blobs = self.source.blobs
        with mock.patch.dict(os.environ, {"http_proxy": f"http://{proxy.address}", "no_proxy": "127.0.0.1"}):
            self.copy(front.address, self.target.address)
            self.assert_same(self.target)
            self.assertEqual((proxy.writes, front.asked, proxy.asked), ([], True, True))

            proxy.blobs_at, other = f"http://{self.source.address}", self.registry()
            self.copy("http://registry.example.org", other.address)
            self.assert_same(other)

    def test_the_ca_file_of_the_environment_is_used(self):
        certificate = self.folder / "registry.pem"
        key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([])
        now = datetime.now(timezone.utc)
        certificate.write_bytes(
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), True)
            .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(certificate)
        address = f"https://{self.registry(tls=tls).address}"
        for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
            with self.subTest(name), mock.patch.dict(os.environ, {name: str(certificate)}):
                self.assertIsNone(Registry(address).manifest(INDEX, "latest"))
        registry = Registry(address)
        registry.session.mount(address, HTTPAdapter(max_retries=0))
        with self.assertRaisesRegex(MirrorError, "certificate verify failed"):
            registry.manifest(INDEX, "latest")

    def test_a_registry_that_wants_credentials_says_so(self):
        self.target.closed = True
        with self.assertRaisesRegex(MirrorError, "asks for credentials"):
            self.copy(self.source.address, self.target.address)

    def test_a_file_that_is_not_our_tar_is_refused(self):
        (self.folder / "other.tar").write_bytes(b"not a tar")
        with self.assertRaisesRegex(MirrorError, "not a tar written by this command"):
            self.copy(str(self.folder / "other.tar"), self.target.address)

    def list_sites(self, registry, days_ago=0, key=None):
        """A signed list of no nodes, which is enough here, and its version."""
        key = key or self.site_list_key
        raw, signature = sign([], key, now=datetime.now(timezone.utc) - timedelta(days=days_ago))
        version = str(json.loads(raw)["version"])
        registry.artifact(SITE_LIST_REPOSITORY, [version, "latest"], [
            (raw, SITE_LIST_MEDIA_TYPE, SITE_LIST_FILE),
            (signature.encode(), SITE_LIST_SIGNATURE_MEDIA_TYPE, SIGNATURE_FILE)])
        return int(version)

    @property
    def site_list_key(self):
        if not hasattr(self, "_site_list_key"):
            self._site_list_key = Ed25519PrivateKey.generate()
            (self.folder / "site-list.pem").write_bytes(self._site_list_key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        return self._site_list_key

    def copy_with_list(self, source, target):
        return mirror(source, target, self.folder / "catalog.jwk", workers=4,
                      site_list_key_path=self.folder / "site-list.pem")

    def test_the_site_list_is_copied_when_its_key_is_given(self):
        version = self.list_sites(self.source)
        tar = str(self.folder / "tools.tar")
        self.assertEqual(self.copy_with_list(self.source.address, tar).site_list, version)
        self.copy_with_list(tar, self.target.address)
        self.assert_same(self.target)
        self.target.writes.clear()
        self.copy_with_list(tar, self.target.address)
        self.assertEqual(self.target.writes, [])

    def test_without_its_key_the_site_list_stays_where_it_is(self):
        self.list_sites(self.source)
        self.assertIsNone(self.copy(self.source.address, self.target.address).site_list)
        self.assertNotIn((SITE_LIST_REPOSITORY, "latest"), self.target.tags)

    def test_a_site_list_nobody_would_take_stops_the_copy_before_it_starts(self):
        self.site_list_key
        for prepare, message in (
            (lambda: None, "has no site list"),
            (lambda: self.list_sites(self.source, key=Ed25519PrivateKey.generate()), "not signed with this key"),
            (lambda: self.list_sites(self.source, days_ago=31), "expired at"),
            (lambda: (self.list_sites(self.source, days_ago=2), self.list_sites(self.target, days_ago=1)),
             "already has a newer site list"),
        ):
            with self.subTest(message):
                prepare()
                with self.assertRaisesRegex(MirrorError, message):
                    self.copy_with_list(self.source.address, self.target.address)
                self.assertEqual(self.target.writes, [])

    def test_an_expired_list_at_the_target_is_replaced(self):
        self.list_sites(self.target, days_ago=40)
        version = self.list_sites(self.source)
        self.assertEqual(self.copy_with_list(self.source.address, self.target.address).site_list, version)
        self.assertEqual(self.target.tags[SITE_LIST_REPOSITORY, "latest"], self.source.tags[SITE_LIST_REPOSITORY, "latest"])

    def test_an_empty_source_is_refused(self):
        with self.assertRaisesRegex(MirrorError, "has no catalog"):
            self.copy(self.registry().address, self.target.address)


if __name__ == "__main__":
    unittest.main()
