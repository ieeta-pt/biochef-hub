"""The site list: which nodes exist, and the keys each one has.

Each node sends one file, which its agent writes (`python -m node.keys export`).
`check` reads a directory of them, `build` makes one list of them and signs it,
and `publish` puts the list in the registry beside the catalog.

Agents take a list only if its signature is right for the bytes they received,
its version is not older than the one they hold, and it has not expired. So the
list is signed as bytes, and travels with its signature as a separate file.

Building needs the signing key and no registry, publishing the registry and no
signing key, so neither job has to hold both.
"""

import base64
import binascii
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jsonschema
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey


NODE_SCHEMA = "biochef.node.v1"
SITE_LIST_SCHEMA = "biochef.site-list.v1"
SITE_LIST_REPOSITORY = "biochef-site-list"
SITE_LIST_MEDIA_TYPE = "application/vnd.biochef.site-list+json"
SITE_LIST_SIGNATURE_MEDIA_TYPE = "application/vnd.biochef.site-list-signature"
SITE_LIST_FILE = "site-list.json"
SIGNATURE_FILE = "site-list.sig"
CHANNEL = "latest"
DEFAULT_DAYS = 30

BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
DIGEST = r"^sha256:[0-9a-f]{64}\Z"
SIZE_UNITS = ["people", "samples", "records", "files"]
SCOPES = {"openid", "offline_access", "ga4gh_passport_v1"}
"""What a node may ask of a member's token. Any other scope is a change here first."""

NODE_FILE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["v", "node", "encryption_key", "encryption_key_fingerprint", "signing_key",
                 "certificate", "member_token", "datasets"],
    "properties": {
        "v": {"const": NODE_SCHEMA},
        "node": {"type": "string", "minLength": 1, "maxLength": 64},
        "encryption_key": {"type": "string", "pattern": rf"^age1[{BECH32}]{{58}}\Z"},
        "encryption_key_fingerprint": {"type": "string", "pattern": DIGEST},
        "signing_key": {"type": "string", "maxLength": 128},
        "certificate": {"type": "string", "pattern": DIGEST},
        "member_token": {"enum": ["none", "request", "own"]},
        "member_token_scope": {"type": "string"},
        "datasets": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "title"],
                "properties": {
                    "id": {"type": "string", "pattern": r"^[A-Za-z0-9._:-]{1,128}\Z"},
                    "title": {"type": "string", "minLength": 1, "maxLength": 200},
                    "description": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "data_type": {"type": "string", "maxLength": 64},
                    "references": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {"type": "string", "minLength": 1, "maxLength": 64},
                    },
                    "use_conditions": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["label"],
                            "properties": {
                                "label": {"type": "string", "minLength": 1, "maxLength": 300},
                                "code": {"type": "string", "minLength": 1, "maxLength": 64},
                            },
                        },
                    },
                    "size": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["unit", "from", "to"],
                        "properties": {
                            "unit": {"enum": SIZE_UNITS},
                            "from": {"type": "integer", "minimum": 0},
                            # From 0 to 1 says almost as much as an exact number.
                            "to": {"type": "integer", "minimum": 10},
                        },
                    },
                },
            },
        },
    },
    "if": {"properties": {"member_token": {"const": "none"}}},
    "then": {"not": {"required": ["member_token_scope"]}},
    "else": {"required": ["member_token_scope"]},
}
"""The file an agent exports. Strict, so nothing private gets in by accident."""


class SiteListError(RuntimeError):
    pass


@dataclass(frozen=True)
class Node:
    entry: dict[str, Any]
    """What the list says about it."""
    signing_fingerprint: str
    encryption_fingerprint: str
    """As the node's own page shows them, for the reviewer to compare."""
    warnings: tuple[str, ...] = ()
    """What `check` says of a file it still takes."""


def _types() -> set[str]:
    # Not at the top: the studies registry's image has this module and not utils/, because
    # it reads a signed list and never a node's file.
    from utils.type_definitions import get_type_definitions
    return {type_def["id"] for type_def in get_type_definitions()}


def _power_of_ten(number: Any, or_zero: bool = False) -> bool:
    # JSON Schema takes 10.0 for an integer, and the list would carry it as a float.
    if type(number) is not int:
        return False
    return number == 0 and or_zero or str(number) == "1" + "0" * (len(str(number)) - 1)


def _fingerprint(kind: str, key: Any) -> str:
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return f"{kind}:{hashlib.sha256(raw).hexdigest()}"


def _encryption_key(recipient: str) -> X25519PublicKey:
    """The key in an age recipient: bech32 of its 32 bytes, with the prefix `age`."""
    words = [BECH32.index(char) for char in recipient.removeprefix("age1")]
    state = 1
    # The prefix as bech32 expands it, then the data and its checksum.
    for value in [*(ord(char) >> 5 for char in "age"), 0, *(ord(char) & 31 for char in "age"), *words]:
        top = state >> 25
        state = (state & 0x1FFFFFF) << 5 ^ value
        for bit, constant in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            if top >> bit & 1:
                state ^= constant
    number = 0
    for word in words[:-6]:
        number = number << 5 | word
    if state != 1 or number & 0b1111:
        raise ValueError
    key = X25519PublicKey.from_public_bytes((number >> 4).to_bytes(32, "big"))
    # Refuses the few keys that give everyone the same secret.
    X25519PrivateKey.generate().exchange(key)
    return key


def _signing_key(value: str) -> Ed25519PublicKey:
    key = serialization.load_der_public_key(base64.b64decode(value, validate=True))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if base64.b64encode(der).decode() != value:
        raise ValueError
    return key


def _no_repeated_names(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON lets a name appear twice, and a reviewer may read the other one."""
    names = [name for name, _ in pairs]
    repeated = {name for name in names if names.count(name) > 1}
    if repeated:
        raise ValueError(f"{', '.join(sorted(repeated))} appears twice")
    return dict(pairs)


def _read_node(path: Path) -> Node:
    """One node's file, or a SiteListError with everything wrong in it."""
    if path.is_symlink() or not path.is_file() or path.suffix != ".json":
        raise SiteListError("only the .json files of nodes belong here")
    try:
        document = json.loads(path.read_bytes(), object_pairs_hook=_no_repeated_names)
    except ValueError as exc:
        raise SiteListError(f"not JSON: {exc}") from exc
    problems = [
        # What jsonschema says of a `not` is the whole schema.
        "member_token_scope: not with member_token none" if error.validator == "not"
        else f"{error.json_path.removeprefix('$').removeprefix('.') or 'file'}: {error.message}"
        for error in jsonschema.Draft202012Validator(NODE_FILE).iter_errors(document)
    ]
    if problems:
        raise SiteListError("; ".join(problems))

    texts = [("node", document["node"])]
    warnings = []
    for dataset in document["datasets"]:
        where = f"dataset {dataset['id']}"
        texts += [(where, dataset[name]) for name in ("title", "description") if name in dataset]
        texts += [(where, text) for text in dataset.get("references", [])]
        texts += [(where, condition[name]) for condition in dataset.get("use_conditions", [])
                  for name in ("label", "code") if name in condition]
        if "data_type" not in dataset:
            warnings.append(f"{where} has no data_type")
        elif dataset["data_type"] not in _types():
            problems.append(f"{where}: data_type {dataset['data_type']!r} is not a BioChef type")
        size = dataset.get("size")
        if size is not None:
            # An exact number can say that one person is in the data.
            if not _power_of_ten(size["from"], or_zero=True) or not _power_of_ten(size["to"]):
                problems.append(f"{where}: size runs between powers of ten, as from 100 to 1000")
            if size["to"] <= size["from"]:
                problems.append(f"{where}: size to is not larger than from")
    problems += [f"{where}: one line of text, with no space around it"
                 for where, text in texts if not text.isprintable() or text != text.strip()]
    ids = [dataset["id"] for dataset in document["datasets"]]
    problems += [f"dataset {name} appears twice" for name in sorted({name for name in ids if ids.count(name) > 1})]
    unknown = set(document.get("member_token_scope", "openid").split(" ")) - SCOPES
    if unknown:
        problems.append(f"member_token_scope: {', '.join(sorted(map(repr, unknown)))} is not a scope nodes may ask for")
    encryption_key = signing_key = None
    try:
        encryption_key = _encryption_key(document["encryption_key"])
    except ValueError:
        problems.append("encryption_key: not an age X25519 recipient")
    try:
        signing_key = _signing_key(document["signing_key"])
    except (ValueError, binascii.Error, UnsupportedAlgorithm):
        problems.append("signing_key: not an Ed25519 public key")
    of_the_key = f"sha256:{hashlib.sha256(document['encryption_key'].encode()).hexdigest()}"
    if document["encryption_key_fingerprint"] != of_the_key:
        problems.append("encryption_key_fingerprint: not the fingerprint of encryption_key")
    if problems:
        raise SiteListError("; ".join(problems))

    entry = {name: value for name, value in document.items() if name not in ("v", "encryption_key_fingerprint")}
    return Node(entry, _fingerprint("ed25519", signing_key), _fingerprint("x25519", encryption_key),
                tuple(warnings))


def check(directory: str | Path) -> list[Node]:
    """Every node in the directory, by name. Or one SiteListError with every problem.

    A file that cannot be used stops everything: leaving it out would drop a node
    from the list without anyone asking for it.
    """
    try:
        paths = sorted(Path(directory).iterdir())
    except OSError as exc:
        raise SiteListError(f"{directory}: {exc.strerror}") from exc
    nodes: dict[str, Node] = {}
    problems = []
    for path in paths:
        try:
            nodes[path.name] = _read_node(path)
        except SiteListError as exc:
            problems.append(f"{path.name}: {exc}")
    for name in ("node", "certificate", "signing_key", "encryption_key"):
        seen: dict[str, str] = {}
        for file, node in nodes.items():
            # Two names that differ only in capitals are one name to a reader.
            first = seen.setdefault(node.entry[name].casefold() if name == "node" else node.entry[name], file)
            if first != file:
                problems.append(f"{file}: the same {name} as {first}")
    if not paths:
        problems.append(f"{directory} has no nodes, and an empty list would shut every node out")
    if problems:
        raise SiteListError("\n".join(problems))
    return sorted(nodes.values(), key=lambda node: node.entry["node"])


def load_private_key(path: str | Path | None) -> Ed25519PrivateKey:
    """The list's signing key, in PEM, from a file or BIOCHEF_SITE_LIST_SIGNING_PRIVATE_KEY."""
    pem = os.getenv("BIOCHEF_SITE_LIST_SIGNING_PRIVATE_KEY", "").encode()
    if path:
        try:
            pem = Path(path).read_bytes()
        except OSError as exc:
            raise SiteListError(f"{path}: {exc.strerror}") from exc
    if not pem:
        raise SiteListError("a signing key is required: --private-key, or BIOCHEF_SITE_LIST_SIGNING_PRIVATE_KEY")
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        # Nothing of what the parser says about a private key goes in a log.
        key = None
    if not isinstance(key, Ed25519PrivateKey):
        raise SiteListError("the signing key is not an unencrypted Ed25519 private key in PEM")
    return key


def load_public_key(path: str | Path) -> Ed25519PublicKey:
    try:
        key = serialization.load_pem_public_key(Path(path).read_bytes())
    except (OSError, ValueError, UnsupportedAlgorithm) as exc:
        raise SiteListError(f"{path} is not a public key in PEM: {exc}") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise SiteListError(f"{path} is not an Ed25519 public key")
    return key


def sign(nodes: list[Node], key: Ed25519PrivateKey, days: int = DEFAULT_DAYS,
         now: datetime | None = None) -> tuple[bytes, str]:
    """The list and its signature. The version is the time, so a later list is always newer."""
    if days < 1:
        raise SiteListError("a list lasts at least one day")
    now = now or datetime.now(timezone.utc)
    raw = json.dumps({
        "v": SITE_LIST_SCHEMA,
        "version": int(now.timestamp()),
        "expires_at": (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "nodes": [node.entry for node in nodes],
    }, indent=2, ensure_ascii=False).encode() + b"\n"
    return raw, base64.urlsafe_b64encode(key.sign(raw)).rstrip(b"=").decode()


def verify(raw: bytes, signature: str, key: Ed25519PublicKey, now: datetime | None = None,
           allow_expired: bool = False) -> dict[str, Any]:
    """The list, if it is signed with this key and has not expired."""
    try:
        key.verify(base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)), raw)
    except (InvalidSignature, ValueError) as exc:
        raise SiteListError("the site list is not signed with this key") from exc
    try:
        document = json.loads(raw)
        expires_at = datetime.fromisoformat(document["expires_at"])
        if document["v"] != SITE_LIST_SCHEMA or not isinstance(document["version"], int):
            raise ValueError
        expired = expires_at <= (now or datetime.now(timezone.utc))
    except (ValueError, KeyError, TypeError) as exc:
        raise SiteListError("the signed document is not a site list") from exc
    if expired and not allow_expired:
        raise SiteListError(f"the site list expired at {document['expires_at']}")
    return document


def build(directory: str | Path, output: str | Path, private_key_path: str | Path | None = None,
          days: int = DEFAULT_DAYS) -> dict[str, Any]:
    """Check the nodes and write the signed list to `output`."""
    key = load_private_key(private_key_path)
    raw, signature = sign(check(directory), key, days)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    (output / SITE_LIST_FILE).write_bytes(raw)
    (output / SIGNATURE_FILE).write_text(signature)
    return verify(raw, signature, key.public_key())


def publish(directory: str | Path, registry_url: str, public_key_path: str | Path) -> tuple[dict[str, Any], str]:
    """Push a list that `build` wrote. Refused unless it is newer than the published one."""
    from mirror.mirror import Registry, read_signed_site_list
    from publish.publish import RegistryFile, get_oras_client, response_manifest_digest

    key = load_public_key(public_key_path)
    directory = Path(directory)
    try:
        raw, signature = (directory / SITE_LIST_FILE).read_bytes(), (directory / SIGNATURE_FILE).read_text()
    except OSError as exc:
        raise SiteListError(f"{exc.filename}: {exc.strerror}") from exc
    document = verify(raw, signature, key)
    # An expired one still says which version came last.
    present = read_signed_site_list(Registry(registry_url), key, allow_expired=True)
    if present is not None and present[1]["version"] >= document["version"]:
        raise SiteListError(f"{registry_url} already has version {present[1]['version']}, "
                            f"which is not older than {document['version']}")

    client = get_oras_client(registry_url)
    files = [RegistryFile(directory / SITE_LIST_FILE, SITE_LIST_MEDIA_TYPE),
             RegistryFile(directory / SIGNATURE_FILE, SITE_LIST_SIGNATURE_MEDIA_TYPE)]
    annotations = {"org.opencontainers.image.title": "BioChef site list"}
    digests = set()
    for tag in (str(document["version"]), CHANNEL):
        target = f"{registry_url}/{SITE_LIST_REPOSITORY}:{tag}"
        digests.add(response_manifest_digest(
            # ORAS otherwise takes only files under the current directory.
            client.push(target=target, files=files, manifest_annotations=annotations,
                        disable_path_validation=True), target))
    if len(digests) != 1:
        raise SiteListError("the registry returned different manifests for the version and the channel tags")
    return document, f"{registry_url}/{SITE_LIST_REPOSITORY}@{digests.pop()}"
