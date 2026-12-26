import argparse
import json
import os
import sys
import shlex

BUILD_FILE = ".build" # file containing the validation results
BUILD_DIR = "build" # directory where the builders should output the results
REGISTRY_DIR = "registry"

def get_valid_recipes():
    if os.path.exists(BUILD_FILE):
        with open(BUILD_FILE) as f:
            build_data = json.load(f)
            return build_data["paths"]
    else:
        print("No validated paths found. Run validation first.")
        return None

def validate_cmd(args):
    paths = args.paths
    if not paths:
        raise argparse.ArgumentError(None, "Path provided does not exist")
        
    from validate.validate import validate_recipe
    from utils.type_definitions import validate_type_examples
    import yaml

    type_example_failures = validate_type_examples()
    if type_example_failures:
        print("Type definition example validation failed:")
        for failure in type_example_failures:
            print(f"  - {failure}")
        raise ValueError("Type definition example validation failed")
    else:
        print("Type definition example validation successful")

    print(f"Validating files: {paths}")
    valid_paths = []
    for path in paths:
        with open(path) as f:
            if validate_recipe(yaml.safe_load(f)):
                print(f"Recipe validation successful: {path}")
                valid_paths.append(path)
            else:
                raise ValueError(f"Recipe validation failed: {path}")
            

    build_data = {
        "paths": valid_paths
    }
    with open(BUILD_FILE, "w") as f:
        json.dump(build_data, f)

def build_cmd(args):
    from builders.builder import build_plugins

    recipes = get_valid_recipes()
    if not recipes: return
    build_plugins(recipes, BUILD_DIR, REGISTRY_DIR)

def test_cmd(args):
    from tests.test import test_tools
    from utils.type_definitions import validate_type_examples

    type_example_failures = validate_type_examples()
    if type_example_failures:
        print("Type definition example validation failed:")
        for failure in type_example_failures:
            print(f"  - {failure}")
        raise RuntimeError(f"The following tests failed: {type_example_failures}")
    else:
        print("Type definition example validation successful")

    failed_tests, mismatched = test_tools(REGISTRY_DIR, seed=args.seed)
    
    if len(failed_tests) > 0:
        # Exits non-zero so the failure reaches CI. Without this the result was
        # printed and the command still succeeded, so a failing tool could not
        # stop anything.
        print(f"The following operations failed the tests: {failed_tests}")
        raise SystemExit(1)

    print("All tests passed")

def sbom_cmd(args):
    from sbom.generate import generate_sboms

    summary = generate_sboms(
        registry_dir=args.registry_dir,
    )
    print(f"SBOM generation complete: scanned={summary.scanned}, written={summary.written}")
    for output in summary.outputs:
        print(f"  - {output}")

def sbom_check_cmd(args):
    from sbom.check import check_registry

    summary = check_registry(
        registry_dir=args.registry_dir,
    )
    print(
        f"SBOM check complete: scanned={summary.scanned}, "
        f"failures={len(summary.failures)}"
    )
    for issue in summary.failures[:args.max_issues]:
        print(f"  [FAIL] {issue.bundle} {issue.code}: {issue.message}")
    remaining = len(summary.failures) - args.max_issues
    if remaining > 0:
        print(f"  ... {remaining} additional failures not shown")
    if summary.failed:
        sys.exit(1)

def publish_cmd(args):
    from publish.publish import publish_plugins

    registry_url = args.registry
    results = publish_plugins(registry_url, args.registry_dir, package_prefix=args.package_prefix)
    print(f"Published {len(results['artifacts'])} bundle(s)")
    for artifact in results["artifacts"]:
        print(f"  - {artifact['digest_reference']}")

def verify_attestations_cmd(args):
    from signing.verify import verify_published_artifacts, write_verification_report

    summary = verify_published_artifacts(
        registry_dir=args.registry_dir,
        publish_results_path=args.publish_results,
        policy_path=args.policy,
        cosign_bin=args.cosign,
        operation_id=args.operation_id,
        version=args.version,
        expected_hub_commit=args.expected_hub_commit,
    )
    print(f"Signing verification complete: scanned={summary.scanned}, failures={len(summary.failures)}")
    for issue in summary.failures[:args.max_issues]:
        print(f"  [FAIL] {issue.artifact} {issue.code}: {issue.message}")
    remaining = len(summary.failures) - args.max_issues
    if remaining > 0:
        print(f"  ... {remaining} additional issues not shown")
    if summary.failed:
        sys.exit(1)
    if args.report:
        write_verification_report(
            args.report,
            args.registry_dir,
            args.publish_results,
            args.policy,
            summary,
            args.expected_hub_commit,
        )
        print(f"Signing verification report written: {args.report}")

def sign_attest_cmd(args):
    from signing.sign import sign_and_attest_published_artifacts

    summary = sign_and_attest_published_artifacts(
        registry_dir=args.registry_dir,
        publish_results_path=args.publish_results,
        policy_path=args.policy,
        cosign_bin=args.cosign,
        max_attempts=args.max_attempts,
        retry_delay_seconds=args.retry_delay_seconds,
        expected_hub_commit=args.expected_hub_commit,
    )
    print(f"Signing and attestation complete: scanned={summary.scanned}, signed={summary.signed}, failures={len(summary.failures)}")
    for issue in summary.failures[:args.max_issues]:
        print(f"  [FAIL] {issue.artifact} {issue.code}: {issue.message}")
    remaining = len(summary.failures) - args.max_issues
    if remaining > 0:
        print(f"  ... {remaining} additional issues not shown")
    if summary.failed:
        sys.exit(1)

def publish_catalog_cmd(args):
    from catalog.generate import generate_sign_and_publish_catalog

    summary = generate_sign_and_publish_catalog(
        registry_dir=args.registry_dir,
        publish_results_path=args.publish_results,
        verification_report_path=args.verification_report,
        slsa_verification_report_path=args.slsa_verification_report,
        signing_policy_path=args.policy,
        registry_url=args.registry,
        package_prefix=args.package_prefix,
        catalog_version=args.catalog_version,
        channel=args.channel,
        sequence=args.sequence,
        private_jwk_path=args.private_jwk,
    )
    print(f"Verified catalog published: entries={summary.entries}")
    print(f"  catalog: {summary.catalog_path}")
    print(f"  signature: {summary.signature_path}")
    print(f"  digest: {summary.digest_reference}")
    print(f"  {args.channel}: {summary.latest_digest_reference}")

def monitor_registry_cmd(args):
    from monitor.registry import check_registry

    report = check_registry(
        registry_url=args.registry,
        package_prefix=args.package_prefix,
        policy_path=args.policy,
        public_jwk_path=args.catalog_public_jwk,
        channel=args.channel,
        closed_ports=[int(port) for port in args.closed_ports.split(",") if port.strip()],
        cosign_bin=args.cosign,
    )
    if args.report:
        with open(args.report, "w") as f:
            json.dump(report.as_dict(), f, indent=2)
            f.write("\n")
    print(
        f"Registry check complete: catalog={report.catalog_version} "
        f"sequence={report.catalog_sequence} packages={report.packages} "
        f"tags={report.tags_checked} signatures={report.signatures_checked} "
        f"failures={len(report.issues)}"
    )
    for issue in report.issues[:args.max_issues]:
        print(f"  [FAIL] {issue.subject} {issue.code}: {issue.message}")
    remaining = len(report.issues) - args.max_issues
    if remaining > 0:
        print(f"  ... {remaining} additional issues not shown")
    if report.failed:
        sys.exit(1)

def mirror_cmd(args):
    from mirror.mirror import MirrorError, mirror

    try:
        summary = mirror(
            source_address=args.source,
            target_address=args.target,
            public_jwk_path=args.catalog_public_jwk,
            package_prefix=args.package_prefix,
            channel=args.channel,
            workers=args.workers,
            site_list_key_path=args.site_list_public_key,
        )
    except MirrorError as exc:
        print(f"Not mirrored, {args.target} keeps the catalog it had: {exc}", file=sys.stderr)
        sys.exit(1)
    print(
        f"Mirrored {summary.version}: packages={summary.packages} "
        f"new manifests={summary.manifests} new blobs={summary.blobs} "
        f"({summary.copied_bytes / 1e6:.1f} MB)"
        + (f" site list={summary.site_list}" if summary.site_list else "")
    )
    print(f"Agents accept this copy only from a registry they reach as {summary.registry}")

def sitelist_cmd(args):
    from mirror.mirror import MirrorError
    from sitelist.sitelist import SiteListError, build, check, publish

    try:
        if args.sitelist_command == "check":
            for node in check(args.nodes):
                print(f"{node.entry['node']}")
                # As the node's own page shows them, for the reviewer to compare.
                for fingerprint in (node.signing_fingerprint, node.encryption_fingerprint, node.entry["certificate"]):
                    print(f"  {fingerprint}")
                print(f"  member token: {node.entry['member_token']}, datasets: "
                      f"{', '.join(dataset['id'] for dataset in node.entry['datasets']) or 'none'}")
                for warning in node.warnings:
                    print(f"  warning: {warning}")
            return
        if args.sitelist_command == "build":
            document = build(args.nodes, args.output, args.private_key, args.days)
            print(f"Site list {document['version']}: nodes={len(document['nodes'])} expires={document['expires_at']}")
            return
        document, reference = publish(args.directory, args.registry, args.public_key)
        print(f"Published site list {document['version']}: {reference}")
    except (SiteListError, MirrorError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)

def benchmark_execution_times_cmd(args):
    from benchmarks.execution_times import benchmark_execution_times
    import yaml

    with open(args.config) as f:
        benchmark_config = yaml.safe_load(f)

    results = benchmark_execution_times(
        benchmark_config=benchmark_config,
        output=args.output,
        registry_url=args.registry_url,
        headless=args.headless,
    )

    print(f"Benchmark complete: {len(results)} measurements")

def benchmark_template_cmd(args):
    from benchmarks.templates import generate_execution_times_template

    generate_execution_times_template(
        tool_repo=args.tool,
        registry_url=args.registry_url,
        output=args.output,
    )

def compare_outputs_cmd(args):
    from benchmarks.compare_outputs import BundleSourceError, compare_outputs

    try:
        failed_tests, mismatched = compare_outputs(args.registry_url, seed=args.seed)
    except BundleSourceError as err:
        print(f"[Error] {err}")
        raise SystemExit(1)
    
    if len(failed_tests) > 0:
        print(f"\nThe following {len(failed_tests)} operations failed the tests: {failed_tests}")

    if len(mismatched) > 0:
        print(f"\nThe following {len(mismatched)} operations had mismatched outputs: {mismatched}")
    else:
        print("\nAll tools had matching outputs")

def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("paths", nargs="+", default="biochef.yaml", help="Path to the files to validate")
    validate_parser.set_defaults(func=validate_cmd)

    build_parser = subparsers.add_parser("build")
    build_parser.set_defaults(func=build_cmd)

    test_parser = subparsers.add_parser("test")
    test_parser.add_argument("--seed", type=int, default=None, help="Random seed to be used for tests")
    test_parser.set_defaults(func=test_cmd)

    sbom_parser = subparsers.add_parser("sbom")
    sbom_parser.add_argument("--registry-dir", default=REGISTRY_DIR, help="Registry bundle directory to scan")
    sbom_parser.set_defaults(func=sbom_cmd)

    sbom_check_parser = subparsers.add_parser("sbom-check")
    sbom_check_parser.add_argument("--registry-dir", default=REGISTRY_DIR, help="Registry bundle directory to scan")
    sbom_check_parser.add_argument("--max-issues", type=int, default=20, help="Maximum failures to print")
    sbom_check_parser.set_defaults(func=sbom_check_cmd)

    publish_parser = subparsers.add_parser("publish")
    publish_parser.add_argument('--registry', required=True, help="URL of the registry to publish to")
    publish_parser.add_argument("--registry-dir", default=REGISTRY_DIR, help="Registry bundle directory to publish")
    publish_parser.add_argument("--package-prefix", default="biochef-plugins-", help="OCI package name prefix. Use a test-only prefix for sandbox registries.")
    publish_parser.set_defaults(func=publish_cmd)

    verify_parser = subparsers.add_parser("verify-attestations")
    verify_parser.add_argument("--registry-dir", default=REGISTRY_DIR, help="Registry bundle directory to scan")
    verify_parser.add_argument("--publish-results", help="Path to publish-results.json. Defaults to <registry-dir>/publish-results.json")
    verify_parser.add_argument("--policy", required=True, help="Signing verification policy JSON")
    verify_parser.add_argument("--cosign", default="cosign", help="Cosign executable to use")
    verify_parser.add_argument("--operation-id", help="Verify only one published operation id")
    verify_parser.add_argument("--version", help="Verify only one published operation version")
    verify_parser.add_argument("--report", help="Write a machine-readable verification report JSON")
    verify_parser.add_argument("--expected-hub-commit", required=True, help="Exact runner-resolved Hub workflow commit expected in build evidence")
    verify_parser.add_argument("--max-issues", type=int, default=20, help="Maximum failures to print")
    verify_parser.set_defaults(func=verify_attestations_cmd)

    sign_parser = subparsers.add_parser("sign-attest")
    sign_parser.add_argument("--registry-dir", default=REGISTRY_DIR, help="Registry bundle directory to scan")
    sign_parser.add_argument("--publish-results", help="Path to publish-results.json. Defaults to <registry-dir>/publish-results.json")
    sign_parser.add_argument("--policy", required=True, help="Signing verification policy JSON")
    sign_parser.add_argument("--cosign", default="cosign", help="Cosign executable to use")
    sign_parser.add_argument("--max-attempts", type=int, default=2, help="Maximum attempts for each Cosign write and verification operation")
    sign_parser.add_argument("--retry-delay-seconds", type=int, default=5, help="Base retry delay between attempts")
    sign_parser.add_argument("--expected-hub-commit", required=True, help="Exact runner-resolved Hub workflow commit expected in build evidence")
    sign_parser.add_argument("--max-issues", type=int, default=20, help="Maximum failures to print")
    sign_parser.set_defaults(func=sign_attest_cmd)

    catalog_parser = subparsers.add_parser("publish-catalog")
    catalog_parser.add_argument("--registry", required=True, help="URL of the registry to publish the verified catalog to")
    catalog_parser.add_argument("--registry-dir", default=REGISTRY_DIR, help="Registry bundle directory to scan")
    catalog_parser.add_argument("--publish-results", help="Path to publish-results.json. Defaults to <registry-dir>/publish-results.json")
    catalog_parser.add_argument("--verification-report", help="Path to signing-verification-report.json. Defaults to <registry-dir>/signing-verification-report.json")
    catalog_parser.add_argument("--slsa-verification-report", required=True, help="Path to the independently verified official SLSA report")
    catalog_parser.add_argument("--policy", required=True, help="Signing verification policy JSON")
    catalog_parser.add_argument("--package-prefix", default="biochef-plugins-", help="OCI package name prefix")
    catalog_parser.add_argument("--catalog-version", help="Immutable catalog tag. Defaults to catalog-<run id>-<sha> in GitHub Actions")
    catalog_parser.add_argument("--channel", default="latest", help="Mutable catalog channel tag")
    catalog_parser.add_argument("--sequence", type=int, help="Monotonic catalog sequence. Defaults to current Unix time")
    catalog_parser.add_argument("--private-jwk", help="Path to EC P-256 private JWK. Defaults to BIOCHEF_CATALOG_SIGNING_PRIVATE_JWK")
    catalog_parser.set_defaults(func=publish_catalog_cmd)

    monitor_parser = subparsers.add_parser("monitor-registry")
    monitor_parser.add_argument("--registry", required=True, help="Registry host to check, e.g. registry.biochef.app")
    monitor_parser.add_argument("--package-prefix", default="biochef-plugins-", help="OCI package name prefix")
    monitor_parser.add_argument("--policy", required=True, help="Signing verification policy JSON the catalog was published under")
    monitor_parser.add_argument("--catalog-public-jwk", required=True, help="Path to the catalog's EC P-256 public JWK")
    monitor_parser.add_argument("--channel", default="latest", help="Catalog channel tag to check")
    monitor_parser.add_argument("--closed-ports", default="", help="Comma-separated ports that must refuse connections from outside")
    monitor_parser.add_argument("--cosign", default="cosign", help="Cosign executable to use")
    monitor_parser.add_argument("--report", help="Write a machine-readable report JSON")
    monitor_parser.add_argument("--max-issues", type=int, default=50, help="Maximum failures to print")
    monitor_parser.set_defaults(func=monitor_registry_cmd)

    mirror_parser = subparsers.add_parser("mirror")
    mirror_parser.add_argument("--from", dest="source", required=True, help="Registry to read (registry.biochef.app, http://silo-registry:5000), or a .tar file this command wrote")
    mirror_parser.add_argument("--to", dest="target", required=True, help="Registry or .tar file to write")
    mirror_parser.add_argument("--catalog-public-jwk", required=True, help="Path to the catalog's EC P-256 public JWK")
    mirror_parser.add_argument("--package-prefix", default="biochef-plugins-", help="OCI package name prefix")
    mirror_parser.add_argument("--channel", default="latest", help="Catalog channel tag to copy")
    mirror_parser.add_argument("--site-list-public-key", help="Path to the site list's Ed25519 public key, in PEM. With it the site list is copied too")
    mirror_parser.add_argument("--workers", type=int, default=8, help="Tools copied at the same time")
    mirror_parser.set_defaults(func=mirror_cmd)

    sitelist_parser = subparsers.add_parser("sitelist")
    sitelist_subparsers = sitelist_parser.add_subparsers(dest="sitelist_command", required=True)
    sitelist_parser.set_defaults(func=sitelist_cmd)

    sitelist_check_parser = sitelist_subparsers.add_parser("check", help="Check the nodes' files and print their fingerprints")
    sitelist_check_parser.add_argument("nodes", help="Directory with one file per node, as its agent exports it")

    sitelist_build_parser = sitelist_subparsers.add_parser("build", help="Check the nodes' files and write the signed list")
    sitelist_build_parser.add_argument("nodes", help="Directory with one file per node, as its agent exports it")
    sitelist_build_parser.add_argument("--output", required=True, help="Directory to write site-list.json and site-list.sig to")
    sitelist_build_parser.add_argument("--private-key", help="Path to the list's Ed25519 private key, in PEM. Defaults to BIOCHEF_SITE_LIST_SIGNING_PRIVATE_KEY")
    sitelist_build_parser.add_argument("--days", type=int, default=30, help="Days until the list expires")

    sitelist_publish_parser = sitelist_subparsers.add_parser("publish", help="Push a list that build wrote to a registry")
    sitelist_publish_parser.add_argument("directory", help="Directory build wrote the list to")
    sitelist_publish_parser.add_argument("--registry", required=True, help="URL of the registry to publish to")
    sitelist_publish_parser.add_argument("--public-key", required=True, help="Path to the list's Ed25519 public key, in PEM")

    benchmark_parser = subparsers.add_parser("benchmark")
    benchmark_subparsers = benchmark_parser.add_subparsers(dest="benchmark_command", required=True)
    
    execution_times_parser = benchmark_subparsers.add_parser("execution-times")
    execution_times_subparsers = execution_times_parser.add_subparsers(
        dest="execution_times_command",
        required=True,
    )

    run_parser = execution_times_subparsers.add_parser("run")
    run_parser.add_argument("--config", required=True)
    run_parser.add_argument("--output", default="benchmark-results.csv")
    run_parser.add_argument("--registry-url", default="registry.biochef.app")
    run_parser.add_argument( "--headless", action=argparse.BooleanOptionalAction, default=True, help="Run browsers in headless mode",)
    run_parser.set_defaults(func=benchmark_execution_times_cmd)
    
    template_parser = execution_times_subparsers.add_parser("template")
    template_parser.add_argument("--tool", required=True)
    template_parser.add_argument("--registry-url", default="registry.biochef.app")
    template_parser.add_argument("--output", default="benchmark.yaml")
    template_parser.set_defaults(func=benchmark_template_cmd)

    compare_parser = benchmark_subparsers.add_parser("compare-outputs")
    compare_parser.add_argument("--registry-url", default="registry.biochef.app", help="OCI registry URL")
    compare_parser.add_argument("--seed", type=int, default=None, help="Random seed to be used for the comparison tests")
    compare_parser.set_defaults(func=compare_outputs_cmd)

    args = parser.parse_args()
    args.func(args)

if __name__ == "__main__":
    main()
