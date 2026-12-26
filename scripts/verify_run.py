"""Reconcile product runner discovery, execution and coverage with the trace model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import trace_check


def rows(data: dict, key: str) -> dict[str, dict]:
    """Keep parameterized invocations distinct and never overwrite duplicates."""
    records = data.get(key)
    if not isinstance(records, list):
        raise TypeError(f"Missing or invalid {key} list")
    result = {}
    for record in records:
        name = record.get("id") if isinstance(record, dict) else None
        if not isinstance(name, str) or not name.strip() or name in result:
            raise ValueError(f"Missing or duplicate {key} ID: {name!r}")
        result[name] = record
    return result


def check_runs(model: trace_check.Model, gate: str, data: dict) -> list[str]:
    """Match every collected invocation to its actual outcome and live, file-specific tags."""
    errors = []
    if not isinstance(data, dict):
        raise TypeError("Expected a run object")
    collected = rows(data, "collected")
    outcomes = rows(data, "results")
    expected = set()
    for prefix, level in trace_check.TEST_DIRS.items():
        cases = model.live(prefix)
        if not cases:
            errors.append(f"No {level} cases")
        for case in cases:
            if not model.tests.get(case.id):
                errors.append(f"No automation for {case.id}")
            expected.update((path, case.id) for path in model.tests.get(case.id, []))
        if level == gate:
            break

    observed = set()
    for name, record in collected.items():
        path, cases = record.get("file"), record.get("cases")
        if (not isinstance(path, str) or not isinstance(cases, list) or not cases
                or not all(isinstance(case, str) for case in cases) or len(cases) != len(set(cases))):
            errors.append(f"{name}: missing or invalid file/case mapping")
            continue
        for case in cases:
            if (path, case) not in expected:
                errors.append(f"{name}: unexpected case or file: {case} in {path}")
            observed.add((path, case))
        status = outcomes.get(name, {}).get("status")
        if status != "passed":
            errors.append(f"{name}: {status or 'missing result'}")
    errors.extend(f"Uncollected: {case} in {path}" for path, case in sorted(expected - observed))
    errors.extend(f"Result without discovery: {name}" for name in sorted(outcomes.keys() - collected.keys()))
    return errors


def check_coverage(model: trace_check.Model, data: dict) -> list[str]:
    """Use unrounded counts from a coverage.py-compatible JSON report."""
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        raise TypeError("Expected coverage files keyed by repository-relative path")
    meta = data.get("meta")
    if not isinstance(meta, dict) or meta.get("branch_coverage") is not True:
        raise ValueError("Branch coverage was not enabled")
    errors = []
    statements = 0
    for path in model.source_files:
        entry = data["files"].get(path)
        counts = entry.get("summary") if isinstance(entry, dict) else None
        if not isinstance(counts, dict):
            errors.append(f"Missing coverage for {path}")
            continue
        for metric, total, hit in (("line", "num_statements", "covered_lines"),
                                   ("branch", "num_branches", "covered_branches")):
            n, covered = counts.get(total), counts.get(hit)
            if type(n) is not int or type(covered) is not int or not 0 <= covered <= n:
                errors.append(f"{path}: invalid {metric} counts")
            elif covered != n:
                errors.append(f"{path}: {metric} coverage {covered}/{n}")
            elif metric == "line":
                statements += n
    if not statements:
        errors.append("No fully covered executable statements")
    return errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--gate", choices=list(trace_check.TEST_DIRS.values()), required=True)
    parser.add_argument("--run", type=Path, required=True, help="combined discovery and result JSON through the gate")
    parser.add_argument("--coverage", type=Path, required=True, help="unit branch coverage JSON")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        model = trace_check.load(root)
        issues = trace_check.check(model, args.gate)
        blocking, _ = trace_check.partition_issues(issues, args.gate)
        errors = [issue.render() for issue in blocking]
        errors.extend(check_runs(model, args.gate, json.loads((root / args.run).read_text(encoding="utf-8"))))
        errors.extend(check_coverage(model, json.loads((root / args.coverage).read_text(encoding="utf-8"))))
    except (TypeError, ValueError, OSError) as exc:
        errors = [str(exc)]
    print(json.dumps({"gate": args.gate, "pass": not errors, "errors": errors}, indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
