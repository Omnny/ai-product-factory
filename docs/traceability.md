# Traceability

Traceability means that every element can be followed from the concept down to code and tests, and back up again. In this factory, **links are written once, in the downstream item, pointing upstream**. The checker works out the reverse direction from those links, so the two directions can never disagree.

## ID scheme

| Prefix | Item | Defined in | Upstream link field | Allowed targets |
|---|---|---|---|---|
| `CON` | Concept goal (the factory's input; checked with the requirements gate) | `factory/concept/` | — | — |
| `UC` | Use case (actor goal with main and alternate flows) | `factory/requirements/` | `Source` | `CON` |
| `US` | User story (optional) | `factory/requirements/` | `Source` | `CON`, `UC` |
| `REQ` | Requirement (functional or non-functional) | `factory/requirements/` | `Source` | `CON`, `UC`, `US` |
| `SCN` | Concrete scenario: one path through a use case | `factory/requirements/` | `Covers` | `REQ` (required), `UC` |
| `EXT` | External actor or system | `factory/architecture/` | — | — |
| `ARCH` | Architecture component | `factory/architecture/` | `Satisfies` | `REQ` |
| `IF` | Interface between components or externals | `factory/architecture/` | `Between` (required), `Satisfies` (optional) | `ARCH`, `EXT` / `REQ` |
| `DES` | Design unit (module, class, function group) | `factory/design/` | `Refines`; optional `Dependencies` | `Refines`: `ARCH`, `IF` (at least one `ARCH`); `Dependencies`: live `DES`, `IF` |
| `UT` | Unit test case (Unit Testing ↔ Implementation) | `factory/verification/unit/` | `Verifies` | `DES` (the implemented unit) |
| `IT` | Integration test case (Integration Testing ↔ Design) | `factory/verification/integration/` | `Verifies` | `DES`, `IF` |
| `ST` | System test case (System Testing ↔ Architecture) | `factory/verification/system/` | `Verifies` | `ARCH`, `IF`, `SCN` |
| `AT` | Acceptance test case (Acceptance ↔ Requirements) | `factory/acceptance/` | `Verifies` | `REQ` |

Acceptance **verdicts** are not items. They are rows in the verdict table of `factory/acceptance/acceptance-report.md`, one per `CON` and `REQ`. Use exactly one table with the four headings below in this order. Escape literal pipes in cells with a backslash. HTML comments, fenced examples and archived reports cannot supply verdicts.

```markdown
| Item | Verdict | Evidence | Notes |
|---|---|---|---|
| CON-001 | accepted | AT-001, AT-002 | |
| REQ-001 | accepted | AT-001, ST-004 | AC1 ✓ AC2 ✓ |
| REQ-009 | waived | — | Q-012: human deferred to next increment |
```

These IDs are not part of the trace graph and the checker ignores them: `Q` (question), `DEC` (decision), `DEF` (defect), `CR` (change request).

### How the levels of the V link up

```
Requirements (CON → UC/US → REQ, SCN)   ◄── verified by ──  Acceptance (AT verifies REQ; verdict per CON/REQ)
Architecture (ARCH, IF, EXT)            ◄── verified by ──  System Testing (ST verifies ARCH, IF, SCN)
Design (DES)                            ◄── verified by ──  Integration Testing (IT verifies DES, IF)
Implementation (code @implements DES)   ◄── verified by ──  Unit Testing (UT verifies each implemented DES)
```

Scenarios are written at the requirements level and run at the system level. Each `SCN` describes one concrete path through a use case. System tests run that path end to end through the complete system as defined by the architecture.

### How the requirements-level items relate

Arrows point downstream ("is refined into" / "is verified by"). The links themselves are written in the downstream item.

```
CON ─► UC ─► US (optional) ─► REQ
 │      │                      ▲
 │      └──────────────────────┤   functional REQs from use case steps
 └─────────────────────────────┘   non-functional REQs and constraints

UC + REQ ─► SCN (one concrete path through a use case) ─► ST (system test)
REQ ─► AT (acceptance test of each acceptance criterion)
```

- A **use case** describes how an actor achieves a goal with the system: the main success flow plus its alternate and exception flows. It explains *why* requirements exist and gives them context.
- A **user story** (optional) is a short statement of user value ("As a … I want … so that …"). It is useful for planning and communication. Stories are never binding on their own.
- **Requirements** are the binding, testable "shall" statements. Functional requirements usually come from use case steps or stories (`Source: UC-###` and/or `US-###`). Non-functional requirements and constraints usually come straight from a concept goal (`Source: CON-###`).
- A **scenario** is one concrete path through a use case, with specific data (the main success flow, or one extension). It covers the use case and the requirements it exercises, and system tests verify it.

IDs use the form `PREFIX-NNN` (three or more digits), are unique across the repository, and are **never reused**. Before assigning work in parallel, the orchestrator scans existing and retired IDs, updates the counters in state to record the highest reserved numbers, and saves ID ranges that do not overlap for each work order, including DEC IDs. Agents use only their reserved ranges. If an agent uses up its range, it returns partial. Reservations remain in place when work is interrupted, and unused numbers are not recycled. A retired item keeps its ID, marked `(retired)` in its heading, until downstream links have been removed.

## Syntax

### Markdown items

An item starts with a level 2–4 heading that begins with its ID. Its link fields are list lines within that section. The section continues until the next heading of the same or higher level.

```markdown
### REQ-007: Reject expired sessions
- **Source:** UC-002
- **Type:** functional
- **Priority:** must
- **EARS:** unwanted
- **Statement:** If a request carries a session token older than 30 minutes, then the system shall reject it with error AUTH_EXPIRED.
- **Acceptance criteria:**
  1. A token aged 30:00 is accepted; a token aged 30:01 is rejected.
  2. The rejection response contains code AUTH_EXPIRED and no user data.
```

Link fields accept complete comma-separated IDs, with or without bold. Write `none` for an empty Dependencies list or omit it. Put explanatory prose outside link fields. Repeated Statement and EARS fields fail. Examples include `- **Satisfies:** REQ-001, REQ-004` or `- Satisfies: REQ-001`.

### Code

Put a comment containing `@implements DES-###` (one or more IDs) next to the module, class, or function that implements the design unit:

```python
# @implements DES-012
def is_session_expired(issued_at: datetime, now: datetime) -> bool:
```

Every non-empty source file under `src/` must contain at least one `@implements` tag. A file that legitimately has no design unit (generated code, framework glue) declares `@trace-exempt <reason>`, and the orchestrator reviews these exemptions.

### Tests

Each automated test carries `@test <ID>`, pointing to its test case in the matching specification:

```python
# @test UT-031
def test_token_at_exact_limit_is_not_expired():
```

The test *case* (in `factory/verification/<level>/` or `factory/acceptance/`) declares what it verifies. The test *code* only points to its case. UT tags must live under `tests/unit/`, IT tags under `tests/integration/`, ST tags under `tests/system/`, and AT tags under `tests/acceptance/`.

## What the checker enforces (cumulative by gate)

`python3 scripts/trace_check.py --gate <stage>`

| Gate | Checks added at this gate |
|---|---|
| `requirements` | At least one `CON` exists. No duplicate IDs. All links resolve to defined IDs of an allowed type. Every `CON` leads to at least one `REQ` (directly or through `UC`/`US`). Every `UC` has a `Source`, is refined into at least one `REQ` (directly or through `US`), and is covered by at least one `SCN`. Every `US` has a `Source` and at least one `REQ`. Every `REQ` has a `Source` and a `Statement` in valid EARS syntax with exactly one "shall", matching its declared `EARS` pattern ([`ears.md`](ears.md)). Every `SCN` covers at least one `REQ` |
| `architecture` | Every `REQ` is satisfied by at least one `ARCH`/`IF`. Every `ARCH` has `Satisfies`. Every `IF` has at least two distinct live endpoints including an `ARCH` |
| `design` | Every `ARCH` is refined by at least one `DES`. Every `DES` refines at least one `ARCH`. Each `IF` must have a realizing `DES` at an endpoint via `Refines` |
| `implementation` | Every `DES` is implemented by code. Every `@implements` tag resolves. No untagged source files |
| `unit` | Every `DES` (implemented unit) has a `UT` |
| `integration` | Every internal `IF` (between two components) has an `IT`. Every component with two or more `DES` has an `IT` verifying one of its units or interfaces |
| `system` | Every `ARCH` is exercised by an `ST`. Every external `IF` (involving an `EXT`) and every `SCN` has an `ST` |
| `acceptance` | Every `REQ` has an `AT`. Every `CON` and `REQ` has a verdict row that is `accepted` or `waived`. Accepted CON/REQ verdicts cite live, relevant test IDs in the Evidence cell. Accepted REQs cite an AT directly verifying that REQ. Duplicate verdicts, unrelated/non-test/retired evidence, and unknown cited IDs fail; Notes never supply evidence |

At every test level, each test case has a `Verifies` link and an automated test (`@test`). Every `@test` tag points to a live case and appears in the correct `tests/<level>/` directory. Comment tags establish traceability. The toolchain and orchestrator must separately prove that the tests were discovered and passed on the reported build.

Problems found at stages *beyond* the requested gate are reported as warnings, not errors.

Other modes:

- `--impact <ID> [<ID> ...]` follows refinement links and declared `Dependencies` to find downstream artifacts and callers. Unknown IDs or malformed graph edges return a nonzero exit and a null `minimum_suite`. Repair them before selecting tests. Missing downstream work is allowed. A changed interface seeds verification from its allocated requirements and component endpoints even before design exists. The JSON output contains `impact`, the artifacts that may need revision; `regression`, a conservative set of tests to run again, including component system tests and related acceptance tests; and `minimum_suite`. Extending verification to those tests does not automatically invalidate upstream specifications. Dependency impact across components and direct changes to the concept, requirements, architecture, or interfaces require the slow suite. Public or shared behavior and the accumulation budget may also require it. A suggestion to use the fast suite does not make evidence from higher levels current.
- `--matrix PATH` writes the full bidirectional matrix (default `factory/trace/matrix.md` at the `acceptance` gate). Use `--no-matrix` for read-only validation, including resume. Only the orchestrator generates the shared matrix during a run. Use a new path within the workspace outside source, tests, scripts, templates and factory inputs. Generation preserves unrelated files, edited matrices and older matrices without a digest. Review and move those aside or select a new path. Writes replace a generated file atomically.
- Select only one operation among `--gate`, `--impact` and `--baseline`.
- `--json` produces machine-readable output for automation.
- `--phase specify --gate <unit|integration|system|acceptance>` checks the inputs from the paired left-side stage and the requested test cases. It does not require code, automation, coverage, or verdicts. Other test levels do not block this check, and it does not generate an acceptance matrix.
- `--scope ARCH-001 [ARCH-002 ...]` provides an intermediate component check at design, implementation, or unit. Only missing downstream coverage outside the selected components is reported as a warning. Missing ownership or verification links remain errors. Shared interface realization is checked once all its component endpoints are in scope. Duplicate IDs, invalid tags, source files without traceability, and upstream errors still block the check. A global gate always uses the default execute mode without a scope restriction.
- `--baseline <commit> --paths <literal repository-relative paths> --json` compares committed, staged, unstaged, deleted or renamed, and non-ignored untracked files against Git. The check is read-only and reports failure if references or paths are missing. Store the exact owned paths with every baseline. Passing the trace check alone cannot establish that a baseline is unchanged.

## What traceability does not prove

The checker proves that a link *exists*. Whether that link is *correct* still needs review. For example, does `UT-031` actually test the boundary that `DES-012` specifies? That is why each gate also includes the consumer review and the checklists in [`quality-gates.md`](quality-gates.md).

## Dependency and verification edges

`Refines` defines derivation and ownership. A DES unit's `Dependencies` field declares the live DES units or interfaces it uses. Links to itself, retired dependencies, and invalid target types fail the check. These links help determine the impact on callers. They do not replace refinement links or verification coverage. Impact analysis terminates safely even when dependencies form a cycle, although that design still needs review.

The checker follows the derivation graph to verify that evidence IDs are relevant to a concept or requirement. It does not prove that assertions check the intended expected results, that every acceptance criterion is tested, or that the cited tests passed. Waivers still require explicit human decisions, which the orchestrator verifies. Reports record the tested revision, commands, counts, and source files included in coverage.

## Memory and regression references

`factory/memory.md` is a condensed summary of existing records. The Memory Agent cites their IDs, paths, revisions, and tests without defining new trace items or introducing a memory stage. The checker does not parse this summary as specifications or acceptance verdicts. Current stage artifacts remain authoritative even when memory contains an earlier version of an item.

A fixed bug links its original condition and confirmed cause to an automated regression guard in its defect record. Product regression tests use the existing UT/IT/ST/AT IDs and tags. Factory-tooling checks use executable test names and paths. Before/after results and source revisions are verified by the orchestrator, then summarized in memory; trace links alone do not prove that the regression ran or that the fix prevents the original failure.

## Source and automation inventory

The checker scans nonempty code under `src/` and code under `tests/`.
Use a standalone line comment starting with the tag, followed by one or
more complete IDs separated by commas or spaces. Put explanations on a
different line. Python uses the tokenizer and also accepts trailing comments.
Other languages use the configured line marker. This is a line convention,
so keep examples out of multiline strings. Check language-specific semantics
in the runner adapter. Generated code needs a reason on the same line as
`@trace-exempt`. An exemption does not remove the file from coverage.

Use the `inventory` in `trace_check --json` to review sources, tagged tests,
other test files, assets and exemption reasons. Dependency and build
directories in `SKIP_DIRS` are reserved for generated output. Test fixture
directories named `fixtures` and `__fixtures__`, documentation and data
files do not supply test tags. Unknown nonempty source types fail. For
additional code extensions or reviewed static assets the Architecture Agent
can provide `factory/architecture/trace-config.json` alongside the toolchain.

```json
{
  "comment_styles": {".custom": ";"},
  "assets": {"src/logo.svg": "Static artwork used by the header"}
}
```

Map a lowercase extension to a standalone line marker from `#`, `//`, `--`,
`;` or `%`. Assets require exact repository-relative paths and individual
reasons. Known code extensions cannot be reclassified as assets.

## Checking product test results

Trace output describes structural links. For each aggregate execution gate
G5–G8, run the product commands and check their machine-readable results
separately. For example, at G5 run the following from the workspace root.

```sh
python3 scripts/verify_run.py --gate unit --run reports/run.json --coverage reports/coverage.json
```

Use `unit`, `integration`, `system` or `acceptance`. Include the complete
set of invocations from unit through the chosen level, including slow unit
cases. Filter higher levels out of the combined export. Use the test
runner's discovery hook for `collected` and its execution events for
`results`. Retain all collected invocations, including ones with missing
tags, skips or failures. Generating either list from the specification or
from the other list defeats this check. Here is a minimal example for a
single unit case.

```json
{
  "collected": [
    {"id": "math.test_sum[positive]", "file": "tests/unit/test_math.py", "cases": ["UT-001"]}
  ],
  "results": [
    {"id": "math.test_sum[positive]", "status": "passed"}
  ]
}
```

Each invocation needs a unique ID. Parameterized invocations may share a
case. The adapter must obtain the case IDs from each actual test, including
parameter IDs when applicable. Every collected invocation must pass, and
each file/case pair in the trace model must be represented. Unexpected,
skipped, duplicated or missing invocations fail the check.

Supply the global unit coverage JSON from `coverage json` after measuring
with `--branch --source=src`, or normalize another tool's output to this
shape. Use repository-relative paths and integer counts.

```json
{
  "meta": {"branch_coverage": true},
  "files": {
    "src/math.py": {
      "summary": {"num_statements": 4, "covered_lines": 4, "num_branches": 2, "covered_branches": 2}
    }
  }
}
```

The check reads files without regenerating the matrix. It verifies complete
coverage counts for every inventoried source. The orchestrator must still
re-run the commands, check the adapter and original reports, confirm the
tested revision, review exclusions against decisions and apply the full
gate checklist. A normalized export alone cannot prove provenance or
assertion quality.
