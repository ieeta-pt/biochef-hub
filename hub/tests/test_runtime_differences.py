"""Checks how a difference between the native and wasm outputs is reported.

Run from hub/: python -m unittest tests.test_runtime_differences
"""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import hub as hub_cli
from tests import runtime_compare as rc
from tests import test as hub_test


def make_bundle(root, operation_id, parameters=None, outputs=None):
    version_dir = Path(root) / operation_id / "1.0"
    version_dir.mkdir(parents=True)
    bundle = {
        "id": operation_id,
        "name": operation_id,
        "bin": "tool",
        "runtime": {"native": {}, "wasm": {}},
        "parameters": parameters or [],
        "io": {
            "inputs": [],
            "outputs": outputs or [{"name": "out", "mode": "stdout", "types": ["TEXT"]}],
        },
    }
    (version_dir / "bundle.json").write_text(json.dumps(bundle))
    return version_dir, bundle


class InTempDir(unittest.TestCase):
    """test_tools writes its reports under ./reports, so each test runs in a temp dir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        self.registry = self.root / "registry"
        self.registry.mkdir()


class FakeRuns:
    """Stands in for test_tool_outputs, returning what each build wrote."""

    def __init__(self, native, wasm, native_dir="/tmp/tmpnative", wasm_dir="/tmp/tmpwasm"):
        self.runs = {"native": (native, native_dir), "wasm": (wasm, wasm_dir)}

    def __call__(self, version_dir, bundle, runtime, example_param_values, empty_ok=True):
        outputs, run_dir = self.runs[runtime]
        if outputs == "raises":
            raise TypeError("cannot unpack non-iterable bool object")
        if isinstance(outputs, tuple):
            ok, outputs = outputs
            return ok, outputs, run_dir
        return True, outputs, run_dir


class TestToolsDifferencesTest(InTempDir):
    def run_tools(self, native, wasm, operation_id="x.op", **dirs):
        registry = self.registry / operation_id
        make_bundle(registry, operation_id)
        with mock.patch.object(hub_test, "test_tool_outputs", FakeRuns(native, wasm, **dirs)):
            return hub_test.test_tools(registry, seed=1)

    def test_a_difference_in_one_output_is_listed_with_its_diff(self):
        failed, mismatched = self.run_tools({"out": "10\n"}, {"out": "11\n"})
        self.assertEqual(failed, [])
        self.assertEqual(len(mismatched), 1)
        difference = mismatched[0]
        self.assertEqual((difference.operation, difference.output, difference.only_in), ("x.op", "out", None))
        self.assertTrue(Path(difference.diff_path).is_file())
        self.assertIn("-10", Path(difference.diff_path).read_text())
        self.assertIn("+11", Path(difference.diff_path).read_text())

    def test_two_outputs_of_one_operation_are_listed_apart(self):
        _, mismatched = self.run_tools({"a": "1\n", "b": "2\n"}, {"a": "3\n", "b": "4\n"})
        self.assertEqual([(d.operation, d.output) for d in mismatched], [("x.op", "a"), ("x.op", "b")])
        self.assertEqual(len({d.diff_path for d in mismatched}), 2)

    def test_equal_outputs_are_not_listed(self):
        _, mismatched = self.run_tools({"out": "same\n"}, {"out": "same\n"})
        self.assertEqual(mismatched, [])

    def test_an_output_only_one_build_wrote_is_a_difference(self):
        _, mismatched = self.run_tools({"out": "result\n"}, {})
        self.assertEqual([(d.output, d.only_in) for d in mismatched], [("out", "native")])
        self.assertIn("+++ WASM (no output)", mismatched[0].diff)
        _, mismatched = self.run_tools({}, {"out": "result\n"}, operation_id="y.op")
        self.assertEqual([(d.output, d.only_in) for d in mismatched], [("out", "wasm")])

    def test_an_output_empty_in_both_builds_is_not_a_difference(self):
        # An empty output is never kept in a build's outputs.
        _, mismatched = self.run_tools({}, {})
        self.assertEqual(mismatched, [])

    def test_a_build_that_failed_is_not_compared(self):
        failed, mismatched = self.run_tools({"out": "result\n"}, "raises")
        self.assertEqual(failed, ["x.op (wasm)"])
        self.assertEqual(mismatched, [])

    def test_a_build_that_failed_with_outputs_is_compared_only_where_both_wrote(self):
        failed, mismatched = self.run_tools(
            {"out": "1\n", "log": "x\n"}, (False, {"out": "2\n"}))
        self.assertEqual(failed, ["x.op (wasm)"])
        self.assertEqual([d.output for d in mismatched], ["out"])

    def test_a_wasm_build_that_cannot_run_here_is_not_compared(self):
        _, mismatched = self.run_tools({"out": "result\n"}, None)
        self.assertEqual(mismatched, [])

    def test_the_directory_of_the_run_is_not_a_difference(self):
        _, mismatched = self.run_tools(
            {"out": "UR:file:///tmp/tmpabcd/input_in.txt\n# \t /tmp/tmpabcd\n"},
            {"out": "UR:file:///input_in.txt\n# \t /\n"},
            native_dir="/tmp/tmpabcd")
        self.assertEqual(mismatched, [])

    def test_the_diff_written_is_the_one_compared(self):
        _, mismatched = self.run_tools(
            {"out": "/tmp/tmpabcd/a\nresult 1\n"}, {"out": "/a\nresult 2\n"}, native_dir="/tmp/tmpabcd")
        text = Path(mismatched[0].diff_path).read_text()
        self.assertNotIn("/tmp/tmpabcd", text)
        self.assertIn("-result 1", text)


class RunDirectoryTest(unittest.TestCase):
    def test_only_the_directory_of_the_run_is_replaced(self):
        native = "/tmp/tmpabcd/in.txt\n/tmp/tmpother/in.txt\n/tmp/tmpabcdef/in.txt\n"
        self.assertEqual(
            rc.comparable(native, "x.op", "/tmp/tmpabcd"),
            "/in.txt\n/tmp/tmpother/in.txt\n/tmp/tmpabcdef/in.txt\n",
        )

    def test_another_tmp_path_still_differs(self):
        diffs = list(rc.compare("x.op", {"out": "/tmp/tmpother/in.txt\n"}, {"out": "/in.txt\n"},
                                native_dir="/tmp/tmpabcd"))
        self.assertEqual(len(diffs), 1)


def differs(operation_id, native, wasm):
    return list(rc.compare(operation_id, {"out": native}, {"out": wasm}))


class ToolRulesTest(unittest.TestCase):
    def test_bcftools_date(self):
        header = "##bcftools_annotateCommand=annotate -o out.txt input_in.txt; Date=Tue Dec 22 11:06:{} 2026\n"
        body = "seq\t10\t.\tC\tA\n"
        self.assertEqual(differs("bcftools.annotate", header.format("19") + body, header.format("20") + body), [])
        changed = header.replace("-o out.txt", "-x INFO -o out.txt")
        self.assertEqual(len(differs("bcftools.annotate", header.format("19") + body, changed.format("20") + body)), 1)

    def test_bcftools_csq_date(self):
        header = "##bcftools/csqCommand=csq -p a -o out.txt input_in.txt; Date=Tue Dec 22 11:09:{} 2026\n"
        self.assertEqual(differs("bcftools.csq", header.format("07"), header.format("08")), [])
        changed = header.replace("-p a", "-p m")
        self.assertEqual(len(differs("bcftools.csq", header.format("07"), changed.format("08"))), 1)

    def test_bcftools_date_only_at_the_end_of_a_command_line(self):
        line = "##source=tool; Date=Tue Dec 22 11:06:{} 2026\n"
        self.assertEqual(len(differs("bcftools.view", line.format("19"), line.format("20"))), 1)

    def test_bcftools_gtcheck_time(self):
        template = "INFO\tTime required to process one record .. {} seconds\nINFO\tsites-compared\t{}\n"
        self.assertEqual(differs("bcftools.gtcheck", template.format("0.001151", 1), template.format("0.002000", 1)), [])
        self.assertEqual(len(differs("bcftools.gtcheck", template.format("0.001151", 1), template.format("0.002000", 2))), 1)

    def test_bcftools_gtcheck_time_is_not_taken_out_elsewhere(self):
        line = "INFO\tTime required to process one record .. {} seconds\n"
        self.assertEqual(len(differs("bcftools.view", line.format("0.1"), line.format("0.2"))), 1)

    def test_edlib_cpu_time(self):
        template = "#0: {}  1  [ (?, 97) ]\n\nCpu time of searching: {}\n"
        self.assertEqual(differs("edlib.align", template.format(0, "0.000695"), template.format(0, "0.003269")), [])
        self.assertEqual(len(differs("edlib.align", template.format(0, "0.000695"), template.format(1, "0.003269"))), 1)

    def test_muscle_disperse_platform_time_and_memory(self):
        native = (
            "muscle 5.3.linux64 [2cf9d33] built Nov 11 2024 00:59:52\n"
            "Started Tue Dec 22 11:04:32 2026\n"
            "00:00 298Mb   100.0% Pairwise dists\n"
            "@disperse file=input_in.txt D_LP={} D_Cols=0\n"
            "Finished Tue Dec 22 11:04:32 2026\n"
            "Max memory 298Mb\n"
        )
        wasm = (
            "muscle 5.3.linux32 [2cf9d33] built Nov 11 2024 00:59:52\n"
            "Started Tue Dec 22 11:04:33 2026\n"
            "00:00  100.0% Pairwise dists\n"
            "@disperse file=input_in.txt D_LP={} D_Cols=0\n"
            "Finished Tue Dec 22 11:04:33 2026\n"
            "Max memory 0.0b\n"
        )
        self.assertEqual(differs("muscle.disperse", native.format(0), wasm.format(0)), [])
        self.assertEqual(len(differs("muscle.disperse", native.format(0), wasm.format(1))), 1)

    def test_muscle_disperse_elapsed_time(self):
        template = (
            "@disperse file=input_in.txt D_LP={} D_Cols=0\n"
            "Finished Tue Dec 22 11:04:32 2026\n"
            "Elapsed time {}\n"
        )
        self.assertEqual(differs("muscle.disperse", template.format(0, "00:00"), template.format(0, "01:07")), [])
        self.assertEqual(len(differs("muscle.disperse", template.format(0, "00:00"), template.format(1, "01:07"))), 1)

    def test_muscle_rules_do_not_reach_muscle_align(self):
        self.assertEqual(len(differs("muscle.align", "Max memory 298Mb\n", "Max memory 0.0b\n")), 1)

    def test_tools_whose_result_differs_have_no_rule(self):
        for operation_id in ("aster.astral", "muscle.align", "muscle.super5",
                             "gto.genomic.gen.random.dna", "fasttree.build"):
            self.assertEqual(rc.rules_for(operation_id), [], operation_id)

    def test_every_rule_has_a_reason(self):
        for rules in rc.RULES.values():
            for rule in rules:
                self.assertTrue(rule.reason)


class SeedTest(InTempDir):
    def run_native(self, parameters):
        version_dir, bundle = make_bundle(self.registry, "x.op", parameters=parameters)
        native = version_dir / "runtime" / "native"
        native.mkdir(parents=True)
        tool = native / "tool"
        tool.write_text('#!/bin/sh\necho args "$@"\n')
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        ok, outputs, _ = hub_test.test_tool_outputs(
            version_dir, bundle, "native", {"string": "abc", "integer": 4, "float": 1.5})
        self.assertTrue(ok)
        argv = outputs["out"].split()
        self.assertEqual(argv[0], "args")
        return argv[1:]

    def test_seed_and_random_seed_get_the_example_integer(self):
        argv = self.run_native([
            {"name": "seed", "type": "integer", "flag": "-s"},
            {"name": "random_seed", "type": "integer", "flag": "-z"},
        ])
        self.assertEqual(argv, ["-s", "4", "-z", "4"])

    def test_a_seed_in_the_flag_form_gets_it_too(self):
        argv = self.run_native([{"name": "seed", "type": "integer", "flag": "--seed="}])
        self.assertEqual(argv, ["--seed=4"])

    def test_a_string_seed_is_left_out(self):
        argv = self.run_native([{"name": "seed", "type": "string", "flag": "--seed="}])
        self.assertEqual(argv, [])

    def test_a_seed_with_a_default_is_left_to_it(self):
        argv = self.run_native([{"name": "seed", "type": "integer", "flag": "-s", "default": 11}])
        self.assertEqual(argv, [])

    def test_other_optional_parameters_are_still_left_out(self):
        argv = self.run_native([
            {"name": "threads", "type": "integer", "flag": "-t"},
            {"name": "end_seed_pen", "type": "integer", "flag": "--end-seed-pen"},
        ])
        self.assertEqual(argv, [])


class WasmThatCannotRunTest(InTempDir):
    def run_wasm(self, returned):
        version_dir, bundle = make_bundle(self.registry, "x.op")
        wasm = version_dir / "runtime" / "wasm"
        wasm.mkdir(parents=True)
        (wasm / "tool.js").write_text("")
        with mock.patch.object(hub_test, "run_wasm_tool", return_value=returned):
            return hub_test.test_tool_outputs(
                version_dir, bundle, "wasm", {"string": "abc", "integer": 4, "float": 1.5})

    def test_a_build_without_node_support_has_nothing_to_compare(self):
        ok, outputs, _ = self.run_wasm(hub_test.NOT_RUN)
        self.assertTrue(ok)
        self.assertIsNone(outputs)

    def test_a_build_that_ran_has_its_outputs(self):
        ok, outputs, _ = self.run_wasm(("result\n", ""))
        self.assertTrue(ok)
        self.assertEqual(outputs, {"out": "result\n"})

    def test_an_empty_output_that_ran_is_still_compared(self):
        ok, outputs, _ = self.run_wasm(("", ""))
        self.assertEqual(outputs, {})


class ReportTest(unittest.TestCase):
    def difference(self, operation="x.op", output="out", diff="-a\n+b\n", only_in=None):
        return rc.Difference(operation=operation, output=output,
                             diff_path=f"reports/{operation}_{output}.diff", diff=diff, only_in=only_in)

    def lines(self, differences, github_actions):
        out = []
        rc.report(differences, out=out.append, github_actions=github_actions)
        return out

    def test_nothing_is_printed_without_differences(self):
        self.assertEqual(self.lines([], True), [])

    def test_each_output_is_printed_with_its_diff_path_and_start(self):
        lines = self.lines([self.difference(), self.difference(output="log", only_in="wasm")], False)
        text = "\n".join(lines)
        self.assertIn("2 outputs differ", text)
        self.assertIn("x.op, output out, differs between the native and wasm builds: reports/x.op_out.diff", text)
        self.assertIn("x.op, output log, was written only by the wasm build", text)
        self.assertIn("      -a", lines)
        self.assertFalse(any(line.startswith("::warning") for line in lines))

    def test_a_long_diff_is_cut(self):
        diff = "".join(f"+{'x' * 500}\n" if i == 0 else f"+{i}\n" for i in range(30))
        lines = self.lines([self.difference(diff=diff)], False)
        self.assertIn("      ... (10 more lines)", lines)
        self.assertIn("      +19", lines)
        self.assertNotIn("      +20", lines)
        self.assertTrue(any("(301 more characters)" in line for line in lines))
        self.assertFalse(any(len(line) > 300 for line in lines))

    def test_one_warning_per_operation_under_github_actions(self):
        lines = self.lines([self.difference(), self.difference(output="log"),
                            self.difference(operation="y.op")], True)
        warnings = [line for line in lines if line.startswith("::warning")]
        self.assertEqual(len(warnings), 2)

    def test_the_warning_escapes_what_the_tool_wrote(self):
        diff = "-100% done\n+50%0A done\r\n"
        lines = self.lines([self.difference(operation="x.op", diff=diff)], True)
        warning = [line for line in lines if line.startswith("::warning")][0]
        self.assertEqual(warning.count("\n"), 0)
        self.assertNotIn("\r", warning)
        message = warning.split("::", 2)[2]
        self.assertIn("-100%25 done%0A+50%250A done", message)
        title = warning.split("::", 2)[1]
        self.assertEqual(title, "warning title=x.op%3A native and wasm outputs differ")

    def test_github_actions_is_read_from_the_environment(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            lines = self.lines([self.difference()], None)
        self.assertTrue(any(line.startswith("::warning") for line in lines))


class ExitCodeTest(unittest.TestCase):
    def mismatched(self):
        return [rc.Difference("x.op", "out", "reports/x.op_out.diff", "-a\n+b\n")]

    def test_hub_test_succeeds_with_differences(self):
        printed = []
        with mock.patch("utils.type_definitions.validate_type_examples", return_value=[]), \
                mock.patch.object(hub_test, "test_tools", return_value=([], self.mismatched())), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(map(str, a)))):
            hub_cli.test_cmd(SimpleNamespace(seed=1))
        self.assertIn("All tests passed, and 1 outputs differ between the native and wasm builds, "
                      "which does not fail the tests", printed)
        self.assertNotIn("All tests passed", printed)
        self.assertTrue(any("x.op, output out" in line for line in printed))

    def test_hub_test_succeeds_without_differences(self):
        printed = []
        with mock.patch("utils.type_definitions.validate_type_examples", return_value=[]), \
                mock.patch.object(hub_test, "test_tools", return_value=([], [])), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(map(str, a)))):
            hub_cli.test_cmd(SimpleNamespace(seed=1))
        self.assertIn("All tests passed", printed)

    def test_hub_test_still_fails_on_a_failed_operation(self):
        with mock.patch("utils.type_definitions.validate_type_examples", return_value=[]), \
                mock.patch.object(hub_test, "test_tools", return_value=(["x.op"], self.mismatched())), \
                mock.patch("builtins.print"):
            with self.assertRaises(SystemExit) as raised:
                hub_cli.test_cmd(SimpleNamespace(seed=1))
        self.assertEqual(raised.exception.code, 1)

    def test_compare_outputs_succeeds_with_differences(self):
        printed = []
        with mock.patch("benchmarks.compare_outputs.compare_outputs", return_value=([], self.mismatched())), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(map(str, a)))):
            hub_cli.compare_outputs_cmd(SimpleNamespace(registry_url="registry.example.org", seed=1))
        self.assertIn("\n1 outputs of 1 operations differ between the native and wasm builds, "
                      "which does not fail this command", printed)
        self.assertTrue(any("x.op, output out" in line for line in printed))


if __name__ == "__main__":
    unittest.main()
