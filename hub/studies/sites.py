"""The node keys a decision is checked against, from the signed site list in the registry.

The list is read as agents read it: its signature with the list's own public key, and
its expiry. With no list in date, no decision is taken; the coordinator tries again,
as agents wait when the list they hold expires.
"""

import base64
import threading
import time
from datetime import datetime, timezone

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from sitelist.sitelist import (
    SITE_LIST_MEDIA_TYPE,
    SITE_LIST_REPOSITORY,
    SITE_LIST_SIGNATURE_MEDIA_TYPE,
    SiteListError,
    load_public_key,
    verify,
)

MANIFEST = "application/vnd.oci.image.manifest.v1+json"
REFRESH_S = 300
TIMEOUT_S = 10
MAX_BYTES = 8 * 1024 * 1024


class NoSiteList(Exception):
    """No list that verifies and is in date."""


class SiteList:
    def __init__(self, registry: str, public_key_path, *, session=None, clock=time.monotonic):
        self.registry = registry.rstrip("/")
        self.key = load_public_key(public_key_path)
        self.http = session or requests.Session()
        self.clock = clock
        self._lock = threading.Lock()
        self._document: dict | None = None
        self._read_at = None

    def _get(self, path: str, accept: str) -> bytes:
        answer = self.http.get(f"{self.registry}/v2/{SITE_LIST_REPOSITORY}/{path}",
                               headers={"Accept": accept}, timeout=TIMEOUT_S, stream=True)
        answer.raise_for_status()
        data = answer.raw.read(MAX_BYTES + 1, decode_content=True)
        if len(data) > MAX_BYTES:
            raise NoSiteList("the site list is larger than it can be")
        return data

    def _fetch(self) -> dict:
        import json
        manifest = json.loads(self._get("manifests/latest", MANIFEST))
        layers = {layer.get("mediaType"): layer.get("digest") for layer in manifest.get("layers", [])}
        if SITE_LIST_MEDIA_TYPE not in layers or SITE_LIST_SIGNATURE_MEDIA_TYPE not in layers:
            raise NoSiteList("the registry's site list has no list or no signature")
        raw = self._get(f"blobs/{layers[SITE_LIST_MEDIA_TYPE]}", "*/*")
        signature = self._get(f"blobs/{layers[SITE_LIST_SIGNATURE_MEDIA_TYPE]}", "*/*")
        return verify(raw, signature.decode().strip(), self.key)

    def document(self, *, refresh: bool = False) -> dict:
        with self._lock:
            stale = self._read_at is None or self.clock() - self._read_at > REFRESH_S
            if refresh or stale or _expired(self._document):
                try:
                    fetched = self._fetch()
                except (requests.RequestException, ValueError, SiteListError, NoSiteList) as failure:
                    if self._document is None or _expired(self._document):
                        raise NoSiteList(str(failure)) from None
                else:
                    # Never an older list than the one held.
                    if self._document is None or fetched["version"] >= self._document["version"]:
                        self._document = fetched
                    self._read_at = self.clock()
            if self._document is None or _expired(self._document):
                raise NoSiteList("the site list held is expired")
            return self._document

    def node_key(self, name: str) -> Ed25519PublicKey | None:
        """The node's signing key, reading the list again once if the node is not on it."""
        for refresh in (False, True):
            for node in self.document(refresh=refresh)["nodes"]:
                if node["node"] == name:
                    return serialization.load_der_public_key(base64.b64decode(node["signing_key"]))
        return None


def _expired(document: dict | None) -> bool:
    if document is None:
        return True
    return datetime.fromisoformat(document["expires_at"]) <= datetime.now(timezone.utc)
