"""Compares what a tool wrote natively with what it wrote as WebAssembly.

Some of what a tool writes is not part of its result: the time it ran, how
long it took, the directory it ran in. Those parts are taken out here, and only
for the comparison. Type detection and the rest of the test see the output as
the tool wrote it.

Each rule is as narrow as it can be, so that a change to the result still shows
up as a difference. A tool whose result really differs between the two builds
(ASTER, muscle align and super5, GTO, FastTree) has no rule here on purpose.
"""

import difflib
import os
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern
    replacement: str
    reason: str


def _rule(pattern, replacement, reason):
    return Rule(re.compile(pattern, re.MULTILINE), replacement, reason)


# Keyed by an operation id, or by the tool name before its first dot, which
# then covers every operation of that tool.
RULES = {
    "bcftools": [
        _rule(
            r"^(##bcftools[_/]\w+Command=.*); Date=[^\n]*$",
            r"\1",
            "bcftools records the time it ran after the command line in the VCF header (csq names it bcftools/csq)",
        ),
    ],
    "bcftools.gtcheck": [
        _rule(
            r"^(INFO\tTime required to process one record \.\. )[0-9.eE+-]+( seconds)$",
            r"\1\2",
            "gtcheck reports how long one record took",
        ),
    ],
    "edlib": [
        _rule(
            r"^(Cpu time of searching:) [0-9.eE+-]+$",
            r"\1",
            "edlib reports how long the search took",
        ),
    ],
    "muscle.disperse": [
        _rule(
            r"^(muscle \S*?\.)linux(?:32|64)\b",
            r"\1linux",
            "muscle names the platform it was built for in its version line",
        ),
        _rule(
            r"^(Started|Finished) [^\n]*$",
            r"\1",
            "muscle logs the time it started and finished",
        ),
        _rule(
            r"^(\d\d:\d\d) +(?:[0-9.]+[kMG]?b +)?(?=[0-9.]+%)",
            r"\1 ",
            "muscle logs the memory in use on each progress line, and WebAssembly reports none",
        ),
        _rule(
            r"^(Max memory) [^\n]*$",
            r"\1",
            "muscle logs the most memory it used",
        ),
        _rule(
            r"^(Elapsed time) \d+(?::\d\d)+$",
            r"\1",
            "muscle logs how long the run took",
        ),
    ],
}


def rules_for(operation_id):
    tool = (operation_id or "").split(".", 1)[0]
    rules = list(RULES.get(tool, [])) if tool != operation_id else []
    return rules + list(RULES.get(operation_id, []))


def _run_dirs(run_dir):
    if not run_dir:
        return []
    paths = {str(run_dir).rstrip("/"), os.path.realpath(run_dir).rstrip("/")}
    # The longest first, so a path is not half replaced by a shorter one.
    return sorted((p for p in paths if p), key=len, reverse=True)


def without_run_dir(text, run_dir):
    """Writes the directory of this run as "/", where the wasm build runs.

    Only the exact directory of this run is replaced, never any other path
    under /tmp, which may be part of the result.
    """
    for path in _run_dirs(run_dir):
        escaped = re.escape(path)
        text = re.sub(escaped + r"/", "/", text)
        text = re.sub(escaped + r"(?![\w.-])", "/", text)
    return text


def comparable(text, operation_id, run_dir=None):
    """Returns the output with the parts that are not its result taken out."""
    text = without_run_dir(text or "", run_dir)
    for rule in rules_for(operation_id):
        text = rule.pattern.sub(rule.replacement, text)
    return text


@dataclass(frozen=True)
class Difference:
    operation: str
    output: str
    diff_path: str
    diff: str
    only_in: str = None  # "native" or "wasm" when only that build wrote the output


def compare(operation_id, native_outputs, wasm_outputs,
            native_dir=None, wasm_dir=None, one_sided=True):
    """Yields (output name, unified diff, only_in) for each output that differs.

    An output that only one build wrote is a difference, unless one_sided is
    false, which the caller sets when a build failed: its missing outputs are
    then that failure, already reported, and not a difference. An output that
    neither build wrote, or wrote empty, is never a difference.
    """
    keys = set(native_outputs) | set(wasm_outputs) if one_sided else set(native_outputs) & set(wasm_outputs)
    for key in sorted(keys):
        in_native = key in native_outputs
        in_wasm = key in wasm_outputs
        native = comparable(native_outputs.get(key, ""), operation_id, native_dir)
        wasm = comparable(wasm_outputs.get(key, ""), operation_id, wasm_dir)
        if in_native and in_wasm and native == wasm:
            continue
        diff = "".join(difflib.unified_diff(
            native.splitlines(keepends=True),
            wasm.splitlines(keepends=True),
            fromfile="NATIVE" if in_native else "NATIVE (no output)",
            tofile="WASM" if in_wasm else "WASM (no output)",
            lineterm="\n",
        ))
        only_in = None if in_native and in_wasm else ("native" if in_native else "wasm")
        yield key, diff, only_in


DIFF_LINES = 20
LINE_WIDTH = 200


def excerpt(diff, lines=DIFF_LINES, width=LINE_WIDTH):
    all_lines = diff.splitlines()
    shown = [
        line if len(line) <= width else line[:width] + f"... ({len(line) - width} more characters)"
        for line in all_lines[:lines]
    ]
    if len(all_lines) > lines:
        shown.append(f"... ({len(all_lines) - lines} more lines)")
    return shown


def escape_data(text):
    """Escapes a GitHub Actions workflow command message."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(text):
    """Escapes a GitHub Actions workflow command property, such as its title."""
    return escape_data(text).replace(":", "%3A").replace(",", "%2C")


def describe(difference):
    where = {
        None: "differs between the native and wasm builds",
        "native": "was written only by the native build",
        "wasm": "was written only by the wasm build",
    }[difference.only_in]
    return f"{difference.operation}, output {difference.output}, {where}"


def report(differences, out=None, github_actions=None):
    """Prints each difference with the start of its diff.

    Under GitHub Actions it also writes one warning annotation per operation.
    It never fails anything.
    """
    if not differences:
        return
    out = out or print
    if github_actions is None:
        github_actions = os.environ.get("GITHUB_ACTIONS") == "true"

    out(f"\n[WARNING] {len(differences)} outputs differ between the native and wasm builds. "
        "This does not fail the run.")
    for difference in differences:
        out(f"  - {describe(difference)}: {difference.diff_path}")
        for line in excerpt(difference.diff):
            out(f"      {line}")

    if not github_actions:
        return
    by_operation = {}
    for difference in differences:
        by_operation.setdefault(difference.operation, []).append(difference)
    for operation, items in by_operation.items():
        lines = []
        for difference in items:
            lines.append(f"{describe(difference)}: {difference.diff_path}")
            lines.extend(excerpt(difference.diff))
        title = f"{operation}: native and wasm outputs differ"
        out(f"::warning title={escape_property(title)}::{escape_data(chr(10).join(lines))}")
