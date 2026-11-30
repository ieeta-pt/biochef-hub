import os
import json
import shutil
import hashlib
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import dotenv

from tests.test import test_tools
from publish.publish import get_oras_client

dotenv.load_dotenv()

CATALOG_PACKAGE = os.getenv("CATALOG_PACKAGE", "biochef-plugins")
SOURCE_FILE = "source.json"


class BundleSourceError(Exception):
    pass


def is_loopback(registry_url):
    parsed = urlparse(registry_url if "://" in registry_url else f"//{registry_url}")
    return parsed.hostname in {"localhost", "127.0.0.1"}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def read_index(client, registry_url, tag):
    """Pulls index.json from the index package, or returns None if the tag is missing."""
    target = f"{registry_url}/{CATALOG_PACKAGE}-index:{tag}"
    try:
        manifest = client.get_manifest(target)
    except Exception:
        return None, None
    with tempfile.TemporaryDirectory() as tmp:
        client.pull(target=target, outdir=tmp)
        path = Path(tmp) / "index.json"
        if not path.is_file():
            return None, None
        return json.loads(path.read_text()), manifest


def list_bundles(client, registry_url):
    """Returns the bundles to compare and a description of where they come from.

    The verified catalogue (tag "latest") lists every published operation with
    its manifest digest, and each bundle is pulled by that digest. A loopback
    registry filled by publish-local-index.py only has the older index (tag
    "index"), which names packages without digests; those are pulled by
    ":latest".
    """
    catalog, manifest = read_index(client, registry_url, "latest")
    if isinstance(catalog, dict) and isinstance(catalog.get("packages"), dict):
        bundles = []
        for package, entry in sorted(catalog["packages"].items()):
            reference = entry.get("digest_reference", "")
            expected = f"{registry_url}/{package}@{entry.get('manifest_digest')}"
            if reference != expected:
                raise BundleSourceError(
                    f"Catalogue entry {package} points to {reference!r}, expected {expected!r}"
                )
            bundles.append((package, reference, entry))
        source = {
            "registry": registry_url,
            "index": f"{CATALOG_PACKAGE}-index:latest",
            "catalog_version": catalog.get("version"),
            "catalog_generated_at": catalog.get("generated_at"),
            "operations": len(bundles),
        }
        return bundles, source

    if not is_loopback(registry_url):
        raise BundleSourceError(
            f"{registry_url} has no verified catalogue at {CATALOG_PACKAGE}-index:latest"
        )

    index, _ = read_index(client, registry_url, "index")
    if not isinstance(index, dict) or not index:
        raise BundleSourceError(
            f"{registry_url} has neither a verified catalogue nor a local index "
            f"({CATALOG_PACKAGE}-index:latest or :index)"
        )
    bundles = [(package, f"{registry_url}/{package}:latest", None) for package in sorted(index)]
    source = {
        "registry": registry_url,
        "index": f"{CATALOG_PACKAGE}-index:index",
        "catalog_version": None,
        "catalog_generated_at": None,
        "operations": len(bundles),
    }
    return bundles, source


def check_existing(output_dir, registry_url):
    source_path = output_dir / SOURCE_FILE
    if not source_path.is_file():
        raise BundleSourceError(
            f"{output_dir} exists but has no {SOURCE_FILE}, so where its bundles came from "
            f"is unknown. Remove it to download the bundles again."
        )
    source = json.loads(source_path.read_text())
    if source.get("registry") != registry_url:
        raise BundleSourceError(
            f"{output_dir} holds bundles from {source.get('registry')}, not {registry_url}. "
            f"Remove it, or use the registry it came from."
        )
    print(
        f"[INFO] Reusing {output_dir}: {source.get('operations')} operations from "
        f"{source.get('index')} on {source.get('registry')}"
        + (f", catalogue {source['catalog_version']}" if source.get("catalog_version") else "")
    )


def place_bundle(bundle_dir, output_dir, entry):
    with open(bundle_dir / "bundle.json") as f:
        bundle = json.load(f)

    tool_id = bundle["id"]
    bin_name = bundle["bin"]

    if entry is not None:
        if (tool_id, bundle["version"]) != (entry.get("id"), entry.get("version")):
            raise BundleSourceError(
                f"Bundle {tool_id}@{bundle['version']} does not match its catalogue entry "
                f"{entry.get('id')}@{entry.get('version')}"
            )
        wasm = (entry.get("runtime") or {}).get("wasm") or {}
        for name, key in ((f"{bin_name}.js", "js_digest"), (f"{bin_name}.wasm", "wasm_digest")):
            if wasm.get(key) and sha256_file(bundle_dir / name) != wasm[key]:
                raise BundleSourceError(f"{tool_id}: {name} does not match the catalogue digest")

    version_dir = output_dir / tool_id / bundle["version"]
    version_dir.mkdir(parents=True, exist_ok=True)

    for item in bundle_dir.iterdir():
        if item.name == "bundle.json":
            target = version_dir
        elif item.name == bin_name:
            target = version_dir / "runtime" / "native"
        elif item.name.startswith(bin_name + ".") and item.suffix in (".js", ".wasm"):
            target = version_dir / "runtime" / "wasm"
        elif item.name.startswith(bin_name + ".") and item.suffix == ".data":
            for runtime in ("native", "wasm"):
                target = version_dir / "runtime" / runtime
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target / item.name)
            continue
        else:
            target = version_dir

        target.mkdir(parents=True, exist_ok=True)
        shutil.move(str(item), target / item.name)

        if item.name == bin_name:
            (target / item.name).chmod((target / item.name).stat().st_mode | 0o111)


def download_bundles(registry_url, output_dir):
    client = get_oras_client(registry_url, login=False)
    bundles, source = list_bundles(client, registry_url)

    output_dir.mkdir(parents=True)
    print(f"[INFO] Downloading {len(bundles)} bundles from {source['index']} on {registry_url}")

    for package, reference, entry in bundles:
        bundle_dir = output_dir / f".download-{package}"
        client.pull(target=reference, outdir=str(bundle_dir))
        place_bundle(bundle_dir, output_dir, entry)
        shutil.rmtree(bundle_dir)

    # Written last, so an interrupted download is not mistaken for a complete one.
    (output_dir / SOURCE_FILE).write_text(json.dumps(source, indent=2) + "\n")


def compare_outputs(registry_url, output_dir="tool-bundles", seed=None):
    output_dir = Path(output_dir)

    if output_dir.exists():
        check_existing(output_dir, registry_url)
    else:
        download_bundles(registry_url, output_dir)

    failed, mismatched = test_tools(
        output_dir,
        empty_ok=False,
        seed=seed
    )

    return failed, mismatched
