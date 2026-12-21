"""Copy the signed catalog, everything an agent needs to verify the tools it
lists, and the signed site list, to another registry or to a tar.

Nothing is signed again and nothing is rebuilt: every manifest and blob is
written with the bytes the source served, so each digest, signature and
attestation is the one the publisher made. The signatures of the catalog and of
the site list are checked with their pinned keys before anything is copied, and
every byte against its digest on the way.

The same walk serves the three uses, because a tar answers the same questions a
registry does: registry to registry, registry to tar, tar to registry.
"""

import hashlib
import io
import json
import os
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.utils import get_environ_proxies
from urllib3.util.retry import Retry

from builders.container import is_sha256_digest
from catalog.generate import (
    CATALOG_MEDIA_TYPE,
    CATALOG_SIGNATURE_MEDIA_TYPE,
    OCI_MANIFEST_MEDIA_TYPE,
    CatalogError,
    _verify_catalog_signature,
)
from monitor.registry import MANIFEST_ACCEPT, MonitorError, load_public_jwk
from sitelist.sitelist import (
    CHANNEL as SITE_LIST_CHANNEL,
    SIGNATURE_FILE,
    SITE_LIST_FILE,
    SITE_LIST_MEDIA_TYPE,
    SITE_LIST_REPOSITORY,
    SITE_LIST_SIGNATURE_MEDIA_TYPE,
    SiteListError,
    load_public_key,
    verify,
)


OCI_INDEX_MEDIA_TYPE = "application/vnd.oci.image.index.v1+json"
REF_NAME = "org.opencontainers.image.ref.name"
TITLE = "org.opencontainers.image.title"
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
TIMEOUT_SECONDS = 60


class MirrorError(RuntimeError):
    pass


def sha256(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def evidence_tag(digest: str) -> str:
    """The tag under which a registry without the referrers API lists what is
    attached to a manifest (OCI distribution 1.1, referrers tag schema)."""
    return digest.replace(":", "-", 1)


@dataclass(frozen=True)
class Manifest:
    raw: bytes
    media_type: str

    @property
    def digest(self) -> str:
        return sha256(self.raw)

    @property
    def document(self) -> dict[str, Any]:
        try:
            document = json.loads(self.raw)
        except ValueError as exc:
            raise MirrorError(f"{self.digest}: manifest is not JSON") from exc
        if not isinstance(document, dict):
            raise MirrorError(f"{self.digest}: manifest is not a JSON object")
        return document


@dataclass
class MirrorSummary:
    registry: str
    version: str
    sequence: int
    packages: int = 0
    manifests: int = 0
    blobs: int = 0
    copied_bytes: int = 0
    site_list: int | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, *, manifests: int = 0, blobs: int = 0, size: int = 0) -> None:
        with self._lock:
            self.manifests += manifests
            self.blobs += blobs
            self.copied_bytes += size

    def add_package(self) -> None:
        with self._lock:
            self.packages += 1


class Session(requests.Session):
    """Takes the proxies and the CA file from the environment, but no credentials:
    with trust_env on, requests sends what ~/.netrc has for a host, and again for
    the host it is redirected to."""

    def __init__(self):
        super().__init__()
        self.trust_env = False
        self.verify = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE") or True

    def merge_environment_settings(self, url, proxies, *settings):
        return super().merge_environment_settings(url, {**get_environ_proxies(url), **(proxies or {})}, *settings)

    def rebuild_proxies(self, prepared_request, proxies):
        return super().rebuild_proxies(prepared_request, get_environ_proxies(prepared_request.url))


class Registry:
    """A registry read and written without credentials.

    The address is a host, read over HTTPS, or over plain HTTP when it is this
    machine. A registry on a private network with no certificate is named with
    its scheme: http://silo-registry:5000.
    """

    def __init__(self, address: str, workers: int = 8):
        if "://" not in address:
            host = urlsplit(f"//{address}").hostname
            address = f"{'http' if host in LOOPBACK_HOSTS else 'https'}://{address}"
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path.strip("/"):
            raise MirrorError(f"{address} is not a registry address or a .tar file")
        self.name = parts.netloc
        self.base = f"{parts.scheme}://{parts.netloc}"
        self.session = Session()
        # Reads only: an upload that failed half way is started again by running
        # the command again, which skips what is already there.
        retry = Retry(total=5, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=("GET", "HEAD"), raise_on_status=False)
        self.session.mount(self.base, HTTPAdapter(max_retries=retry, pool_maxsize=workers))
        self.holders: dict[str, str] = {}  # a repository that has each blob, as this copy found out
        self.turns: dict[str, threading.Lock] = {}
        self.uploads: dict[tuple[str, str], requests.Response] = {}

    def _call(self, method: str, url: str, expected: tuple[int, ...], what: str, **kwargs) -> requests.Response:
        try:
            response = self.session.request(method, urljoin(self.base, url), timeout=TIMEOUT_SECONDS, **kwargs)
        except requests.RequestException as exc:
            raise MirrorError(f"{self.name}: {what}: {exc}") from exc
        if response.status_code in (401, 403) and response.status_code not in expected:
            raise MirrorError(f"{self.name}: {what}: the registry asks for credentials, which mirror does not send")
        if response.status_code not in expected:
            raise MirrorError(f"{self.name}: {what}: HTTP {response.status_code}")
        return response

    def manifest(self, repository: str, reference: str) -> Manifest | None:
        response = self._call("GET", f"/v2/{repository}/manifests/{reference}", (200, 404),
                              f"reading {repository}:{reference}", headers={"Accept": MANIFEST_ACCEPT})
        if response.status_code == 404:
            return None
        media_type = response.headers.get("Content-Type", "").split(";")[0] or OCI_MANIFEST_MEDIA_TYPE
        return Manifest(response.content, media_type)

    def referrers(self, repository: str, digest: str) -> Manifest | None:
        """What is attached to a manifest, from the referrers API. None when the
        registry has no such API, or nothing to say through it."""
        response = self._call("GET", f"/v2/{repository}/referrers/{digest}", (200, 400, 404, 405),
                              f"reading what is attached to {repository}@{digest}",
                              headers={"Accept": OCI_INDEX_MEDIA_TYPE})
        if response.status_code != 200:
            return None
        found = Manifest(response.content, OCI_INDEX_MEDIA_TYPE)
        return found if found.document.get("manifests") else None

    def blob(self, repository: str, digest: str) -> bytes:
        return self._call("GET", f"/v2/{repository}/blobs/{digest}", (200,),
                          f"reading {repository}@{digest}").content

    def has_manifest(self, repository: str, reference: str, digest: str) -> bool:
        response = self._call("HEAD", f"/v2/{repository}/manifests/{reference}", (200, 404),
                              f"looking for {repository}:{reference}", headers={"Accept": MANIFEST_ACCEPT})
        return response.status_code == 200 and response.headers.get("Docker-Content-Digest") == digest

    def turn(self, digest: str) -> Any:
        """Held until some repository has the blob: tools share files, so the first
        worker to need one brings it, and the others wait and link it."""
        return nullcontext() if digest in self.holders else self.turns.setdefault(digest, threading.Lock())

    def wants_blob(self, repository: str, digest: str) -> bool:
        """False when the repository has the blob, or could link it from another one."""
        if self._call("HEAD", f"/v2/{repository}/blobs/{digest}", (200, 404),
                      f"looking for {repository}@{digest}").status_code == 404:
            holder = self.holders.get(digest)
            if holder is None:
                return True
            answer = self._call("POST", f"/v2/{repository}/blobs/uploads/?mount={digest}&from={holder}",
                                (201, 202), f"linking {repository}@{digest}")
            if answer.status_code == 202:
                # It does not link, and has started an upload for put_blob instead.
                self.uploads[repository, digest] = answer
                return True
        self.holders.setdefault(digest, repository)
        return False

    def put_blob(self, repository: str, digest: str, data: bytes) -> None:
        what = f"writing {repository}@{digest}"
        started = (self.uploads.pop((repository, digest), None)
                   or self._call("POST", f"/v2/{repository}/blobs/uploads/", (202,), what))
        location = started.headers.get("Location")
        if not location:
            raise MirrorError(f"{self.name}: {what}: the registry did not say where to upload")
        separator = "&" if urlsplit(location).query else "?"
        self._call("PUT", f"{location}{separator}digest={digest}", (201,), what, data=data,
                   headers={"Content-Type": "application/octet-stream"})
        self.holders.setdefault(digest, repository)

    def put_manifest(self, repository: str, reference: str, manifest: Manifest) -> None:
        self._call("PUT", f"/v2/{repository}/manifests/{reference}", (201,),
                   f"writing {repository}:{reference}", data=manifest.raw,
                   headers={"Content-Type": manifest.media_type})

    def close(self) -> None:
        self.session.close()

    def abandon(self) -> None:
        self.session.close()


class TarReader:
    """A tar written by TarWriter: an OCI image layout whose references carry the
    repository as well as the tag. Members are read by name and never extracted."""

    def __init__(self, path: str | Path):
        self.name = str(path)
        self.lock = threading.Lock()
        try:
            self.tar = tarfile.open(path, "r:")
            self.members = {member.name: member for member in self.tar.getmembers() if member.isfile()}
            index = json.loads(self._read("index.json"))
            self.references = {
                descriptor["annotations"][REF_NAME]: descriptor["digest"]
                for descriptor in index["manifests"]
            }
        except (OSError, tarfile.TarError, ValueError, KeyError, TypeError) as exc:
            raise MirrorError(f"{path} is not a tar written by this command: {exc}") from exc

    def _read(self, name: str) -> bytes:
        member = self.members.get(name)
        if member is None:
            raise MirrorError(f"{self.name}: {name} is missing")
        with self.lock:
            return self.tar.extractfile(member).read()

    def manifest(self, repository: str, reference: str) -> Manifest | None:
        digest = reference if is_sha256_digest(reference) else self.references.get(f"{repository}:{reference}")
        if digest is None or not is_sha256_digest(digest):
            return None
        raw = self.blob(repository, digest)
        manifest = Manifest(raw, OCI_MANIFEST_MEDIA_TYPE)
        kind = OCI_INDEX_MEDIA_TYPE if "manifests" in manifest.document else OCI_MANIFEST_MEDIA_TYPE
        return Manifest(raw, manifest.document.get("mediaType") or kind)

    def referrers(self, repository: str, digest: str) -> Manifest | None:
        return None

    def blob(self, repository: str, digest: str) -> bytes:
        return self._read(f"blobs/{digest.replace(':', '/', 1)}")

    def close(self) -> None:
        self.tar.close()


class TarWriter:
    """Written beside its final name and moved there once complete, so a copy
    that stopped half way never looks like one that finished."""

    def __init__(self, path: str | Path):
        self.name = str(path)
        self.path = Path(path)
        self.partial = self.path.with_name(self.path.name + ".partial")
        self.lock = threading.Lock()
        self.claimed: set[str] = set()
        self.written: set[str] = set()
        self.references: dict[str, dict[str, Any]] = {}
        try:
            self.tar = tarfile.open(self.partial, "w")
        except OSError as exc:
            raise MirrorError(f"{path} cannot be written: {exc}") from exc

    def _add(self, name: str, data: bytes) -> None:
        member = tarfile.TarInfo(name)
        member.size, member.mode = len(data), 0o644
        self.tar.addfile(member, io.BytesIO(data))

    def manifest(self, repository: str, reference: str) -> Manifest | None:
        return None

    def has_manifest(self, repository: str, reference: str, digest: str) -> bool:
        with self.lock:
            return (digest in self.written if is_sha256_digest(reference)
                    else self.references.get(f"{repository}:{reference}", {}).get("digest") == digest)

    def turn(self, digest: str) -> Any:
        return nullcontext()

    def wants_blob(self, repository: str, digest: str) -> bool:
        """Once per digest: tools share files, and whoever asks first brings it.
        If that one fails, the whole tar is abandoned."""
        with self.lock:
            first = digest not in self.claimed
            self.claimed.add(digest)
            return first

    def put_blob(self, repository: str, digest: str, data: bytes) -> None:
        with self.lock:
            if digest not in self.written:
                self._add(f"blobs/{digest.replace(':', '/', 1)}", data)
                self.written.add(digest)

    def put_manifest(self, repository: str, reference: str, manifest: Manifest) -> None:
        self.put_blob(repository, manifest.digest, manifest.raw)
        if not is_sha256_digest(reference):
            name = f"{repository}:{reference}"
            with self.lock:
                self.references[name] = {
                    "mediaType": manifest.media_type,
                    "digest": manifest.digest,
                    "size": len(manifest.raw),
                    "annotations": {REF_NAME: name},
                }

    def close(self) -> None:
        index = {
            "schemaVersion": 2,
            "mediaType": OCI_INDEX_MEDIA_TYPE,
            "manifests": [self.references[name] for name in sorted(self.references)],
        }
        self._add("oci-layout", json.dumps({"imageLayoutVersion": "1.0.0"}).encode())
        self._add("index.json", json.dumps(index).encode())
        self.tar.close()
        os.replace(self.partial, self.path)

    def abandon(self) -> None:
        self.tar.close()
        self.partial.unlink(missing_ok=True)


def is_tar(address: str) -> bool:
    return "://" not in address and address.endswith(".tar")


def _read_signed(side: Any, repository: str, channel: str, what: str,
                 files: tuple[tuple[str, str], ...]) -> tuple[Manifest, list[bytes]] | None:
    """A document and its signature, published as two files of one manifest."""
    manifest = side.manifest(repository, channel)
    if manifest is None:
        return None
    layers = {(layer.get("annotations") or {}).get(TITLE): layer
              for layer in manifest.document.get("layers") or []}
    parts = []
    for title, media_type in files:
        layer = layers.get(title)
        if not layer or layer.get("mediaType") != media_type:
            raise MirrorError(f"{side.name}: {repository}:{channel} is not a signed {what}")
        parts.append(_checked_blob(side, repository, layer["digest"]))
    return manifest, parts


def read_signed_catalog(side: Any, repository: str, channel: str, public_key: Any,
                        public_jwk: dict[str, Any]) -> tuple[Manifest, dict[str, Any]] | None:
    """The catalog a registry or a tar serves, if it is signed with the pinned key."""
    found = _read_signed(side, repository, channel, "catalog", (
        ("index.json", CATALOG_MEDIA_TYPE), ("index.sig.json", CATALOG_SIGNATURE_MEDIA_TYPE)))
    if found is None:
        return None
    try:
        return found[0], _verify_catalog_signature(*found[1], public_key, public_jwk)
    except CatalogError as exc:
        raise MirrorError(f"{side.name}: {exc}") from exc


def read_signed_site_list(side: Any, public_key: Any,
                          allow_expired: bool = False) -> tuple[Manifest, dict[str, Any]] | None:
    """The site list a registry or a tar serves, if it is signed with the pinned key."""
    found = _read_signed(side, SITE_LIST_REPOSITORY, SITE_LIST_CHANNEL, "site list", (
        (SITE_LIST_FILE, SITE_LIST_MEDIA_TYPE), (SIGNATURE_FILE, SITE_LIST_SIGNATURE_MEDIA_TYPE)))
    if found is None:
        return None
    raw, signature = found[1]
    try:
        return found[0], verify(raw, signature.decode("ascii", "replace"), public_key,
                                allow_expired=allow_expired)
    except SiteListError as exc:
        raise MirrorError(f"{side.name}: {exc}") from exc


def _checked_blob(source: Any, repository: str, digest: Any) -> bytes:
    if not is_sha256_digest(digest):
        raise MirrorError(f"{source.name}: {repository}: a descriptor has no sha256 digest")
    data = source.blob(repository, digest)
    if sha256(data) != digest:
        raise MirrorError(f"{source.name}: {repository}@{digest}: the bytes do not match the digest")
    return data


def _copy_manifest(source: Any, target: Any, repository: str, digest: str, summary: MirrorSummary) -> Manifest | None:
    """One manifest with its config and layers, the manifest last. None when the
    target has it already, and so has everything it names."""
    if target.has_manifest(repository, digest, digest):
        return None
    manifest = source.manifest(repository, digest)
    if manifest is None:
        raise MirrorError(f"{source.name}: {repository}@{digest} is missing")
    if manifest.digest != digest:
        raise MirrorError(f"{source.name}: {repository}@{digest}: the bytes do not match the digest")
    document = manifest.document
    for descriptor in [document.get("config"), *(document.get("layers") or [])]:
        if not descriptor:
            continue
        with target.turn(descriptor.get("digest")):
            if target.wants_blob(repository, descriptor.get("digest")):
                data = _checked_blob(source, repository, descriptor.get("digest"))
                target.put_blob(repository, descriptor["digest"], data)
                summary.add(blobs=1, size=len(data))
    target.put_manifest(repository, digest, manifest)
    summary.add(manifests=1, size=len(manifest.raw))
    return manifest


def _copy_evidence(source: Any, target: Any, repository: str, digest: str, summary: MirrorSummary) -> None:
    """The signatures and attestations attached to a manifest.

    They are listed under a tag as well, whatever the target supports, so an
    agent finds them on a registry with or without the referrers API.
    """
    tag = evidence_tag(digest)
    attached = source.manifest(repository, tag) or source.referrers(repository, digest)
    descriptors = attached.document.get("manifests") if attached else None
    if not descriptors:
        raise MirrorError(f"{source.name}: {repository}@{digest} has no signature to copy")
    for descriptor in descriptors:
        if not is_sha256_digest(descriptor.get("digest")):
            raise MirrorError(f"{source.name}: {repository}:{tag}: a descriptor has no sha256 digest")
        _copy_manifest(source, target, repository, descriptor["digest"], summary)
    _tag(target, repository, tag, attached, summary)


def _tag(target: Any, repository: str, tag: str, manifest: Manifest, summary: MirrorSummary) -> None:
    if not target.has_manifest(repository, tag, manifest.digest):
        target.put_manifest(repository, tag, manifest)
        summary.add(manifests=1)


def _copy_tagged(source: Any, target: Any, repository: str, digest: str, tags: tuple[str, ...],
                 summary: MirrorSummary) -> None:
    manifest = _copy_manifest(source, target, repository, digest, summary)
    _copy_evidence(source, target, repository, digest, summary)
    for tag in tags:
        if target.has_manifest(repository, tag, digest):
            continue
        manifest = manifest or source.manifest(repository, digest)
        target.put_manifest(repository, tag, manifest)


def mirror(source_address: str, target_address: str, public_jwk_path: str | Path,
           package_prefix: str = "biochef-plugins-", channel: str = "latest",
           workers: int = 8, site_list_key_path: str | Path | None = None) -> MirrorSummary:
    try:
        public_key, public_jwk = load_public_jwk(public_jwk_path)
        site_list_key = load_public_key(site_list_key_path) if site_list_key_path else None
    except (MonitorError, SiteListError) as exc:
        raise MirrorError(str(exc)) from exc
    source = TarReader(source_address) if is_tar(source_address) else Registry(source_address, workers)
    try:
        target = TarWriter(target_address) if is_tar(target_address) else Registry(target_address, workers)
        try:
            summary = _mirror(source, target, public_key, public_jwk, package_prefix, channel, workers,
                              site_list_key)
            target.close()
            return summary
        except BaseException:
            target.abandon()
            raise
    finally:
        source.close()


def _mirror(source: Any, target: Any, public_key: Any, public_jwk: dict[str, Any],
            package_prefix: str, channel: str, workers: int, site_list_key: Any) -> MirrorSummary:
    repository = f"{package_prefix}index"
    found = read_signed_catalog(source, repository, channel, public_key, public_jwk)
    if found is None:
        raise MirrorError(f"{source.name} has no catalog at {repository}:{channel}")
    manifest, catalog = found
    summary = MirrorSummary(catalog["registry"], catalog["version"], catalog["sequence"])

    # An agent refuses a catalog older than the last one it accepted, so going
    # back here would stop every node that reads this registry.
    present = read_signed_catalog(target, repository, channel, public_key, public_jwk)
    if present is not None and present[1]["sequence"] > catalog["sequence"]:
        raise MirrorError(f"{target.name} already has a newer catalog, {present[1]['version']}")
    site_list = _newer_site_list(source, target, site_list_key) if site_list_key else None

    def copy(item: tuple[str, dict[str, Any]]) -> None:
        package, entry = item
        digest = entry.get("manifest_digest")
        if entry.get("digest_reference") != f"{catalog['registry']}/{package}@{digest}" or not is_sha256_digest(digest):
            raise MirrorError(f"{package}: the catalog entry has no consistent digest reference")
        _copy_tagged(source, target, package, digest, (entry["version"], "latest"), summary)
        summary.add_package()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(copy, item) for item in sorted(catalog["packages"].items())]
        try:
            for job in jobs:
                job.result()
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise

    # The channel goes last: until every tool is there, whoever reads this
    # registry keeps the catalog it had.
    _copy_tagged(source, target, repository, manifest.digest, (catalog["version"], channel), summary)
    if site_list:
        listed, document = site_list
        _copy_manifest(source, target, SITE_LIST_REPOSITORY, listed.digest, summary)
        for tag in (str(document["version"]), SITE_LIST_CHANNEL):
            _tag(target, SITE_LIST_REPOSITORY, tag, listed, summary)
        summary.site_list = document["version"]
    return summary


def _newer_site_list(source: Any, target: Any, key: Any) -> tuple[Manifest, dict[str, Any]]:
    found = read_signed_site_list(source, key)
    if found is None:
        raise MirrorError(f"{source.name} has no site list at {SITE_LIST_REPOSITORY}:{SITE_LIST_CHANNEL}")
    # As with the catalog: agents refuse to go back, and an expired list still counts.
    present = read_signed_site_list(target, key, allow_expired=True)
    if present is not None and present[1]["version"] > found[1]["version"]:
        raise MirrorError(f"{target.name} already has a newer site list, {present[1]['version']}")
    return found
