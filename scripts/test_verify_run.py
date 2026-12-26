"""Runner reconciliation tests. Trace tags alone never supply runner observations."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import trace_check
import verify_run
from test_trace_check import VALID


class RunEvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, text in VALID.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        self.run_data = {"collected": [], "results": []}
        for name, path, case in [
            ("parse[1]", "tests/unit/test_units.py", "UT-001"),
            ("parse[2]", "tests/unit/test_units.py", "UT-001"),
            ("add", "tests/unit/test_units.py", "UT-002"),
            ("wire", "tests/integration/test_int.py", "IT-001"),
            ("cli", "tests/system/test_sys.py", "ST-001"),
            ("sum", "tests/acceptance/test_acc.py", "AT-001"),
        ]:
            self.run_data["collected"].append({"id": name, "file": path, "cases": [case]})
            self.run_data["results"].append({"id": name, "status": "passed"})
        self.coverage = {
            "meta": {"branch_coverage": True},
            "files": {path: {"summary": {"covered_lines": 2, "num_statements": 2,
                                         "covered_branches": 2, "num_branches": 2}}
                      for path in ("src/calc.py", "src/cli.py")},
        }

    def verify(self, gate="acceptance", error=None):
        (self.root / "run.json").write_text(json.dumps(self.run_data))
        (self.root / "coverage.json").write_text(json.dumps(self.coverage))
        log = io.StringIO()
        with redirect_stdout(log):
            code = verify_run.main(["--root", str(self.root), "--gate", gate,
                                    "--run", "run.json", "--coverage", "coverage.json"])
        result = json.loads(log.getvalue())
        self.assertEqual((code, result["pass"]), (int(error is not None), error is None), result)
        if error:
            self.assertIn(error, "\n".join(result["errors"]))
        self.assertFalse((self.root / "factory/trace/matrix.md").exists())

    def test_cumulative_levels_and_parameterized_cases(self):
        for gate in ("acceptance", "system", "integration", "unit"):
            self.verify(gate)
            self.run_data["collected"].pop()
            self.run_data["results"].pop()

    def test_comment_only_fixture_has_zero_actual_collection(self):
        self.assertFalse(trace_check.check(trace_check.load(self.root)))
        self.run_data = {"collected": [], "results": []}
        for level in trace_check.TEST_DIRS.values():
            suite = unittest.TestLoader().discover(str(self.root / "tests" / level))
            self.assertEqual(suite.countTestCases(), 0)
        self.verify(error="Uncollected: AT-001")

    def test_every_parameter_must_pass(self):
        for status in ("failed", "skipped", "pending", None):
            with self.subTest(status=status):
                self.run_data["results"][0]["status"] = status
                self.verify(error="parse[1]")

    def test_missing_and_extra_outcomes(self):
        result = self.run_data["results"].pop()
        self.verify(error="missing result")
        self.run_data["results"].append({**result, "id": "unexpected"})
        self.verify(error="Result without discovery")

    def test_untagged_and_mismatched_test_files(self):
        first = self.run_data["collected"][0]
        first["cases"] = []
        self.verify(error="missing or invalid file/case mapping")
        first.update(cases=["UT-001"], file="tests/unit/other.py")
        self.verify(error="unexpected case or file")

    def test_duplicate_invocation_and_case_ids(self):
        first = self.run_data["collected"][0]
        self.run_data["collected"].append(first)
        self.verify(error="duplicate collected ID")
        self.run_data["collected"].pop()
        first["cases"].append("UT-001")
        self.verify(error="invalid file/case mapping")
        self.run_data["results"].append(self.run_data["results"][0])
        self.verify(error="duplicate results ID")

    def test_missing_or_incomplete_coverage(self):
        summary = self.coverage["files"]["src/cli.py"]["summary"]
        summary.update(covered_lines=99999, num_statements=100000)
        self.verify(error="line coverage 99999/100000")
        summary.update(covered_lines=100000, covered_branches=1)
        self.verify(error="branch coverage 1/2")
        del self.coverage["files"]["src/cli.py"]
        self.verify(error="Missing coverage for src/cli.py")
        self.coverage["meta"]["branch_coverage"] = False
        self.verify(error="Branch coverage was not enabled")

    def test_malformed_data_and_empty_denominator(self):
        for entry in self.coverage["files"].values():
            entry["summary"].update(covered_lines=0, num_statements=0)
        self.verify(error="No fully covered executable statements")
        self.coverage["files"]["src/cli.py"]["summary"]["num_branches"] = -1
        self.verify(error="invalid branch counts")
        self.run_data = {"collected": {}}
        self.verify(error="invalid collected list")

    def test_current_trace_is_required(self):
        (self.root / "src/calc.py").unlink()
        self.verify(error="no implementing code")
        (self.root / "tests/acceptance/test_acc.py").unlink()
        self.verify(error="No automation for AT-001")
