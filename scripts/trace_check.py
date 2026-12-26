#!/usr/bin/env python3
"""V-model traceability checker for the AI Product Factory.

Builds the trace graph from inline IDs in factory artifacts, `@implements` tags in
src/, and `@test` tags in tests/, then enforces the rules in docs/traceability.md.

Usage:
  trace_check.py --gate <stage>            check rules up to <stage> (later stages -> warnings)
                                           stages: requirements architecture design implementation
                                                   unit integration system acceptance
  trace_check.py --impact ID [ID ...]      list everything downstream of the given IDs
  trace_check.py --gate unit --phase specify --scope ARCH-001
  trace_check.py --baseline REF --paths src factory/design --json
  trace_check.py --gate acceptance --matrix factory/trace/matrix.md
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import tokenize
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

# The eight V-model stages, in V order: left side top-down, then right side bottom-up.
# Pairs: requirements <-> acceptance, architecture <-> system, design <-> integration, implementation <-> unit.
GATES = ["requirements", "architecture", "design", "implementation", "unit", "integration", "system", "acceptance"]

# prefix -> (stage, directory under factory/, {link field: allowed target prefixes})
# CON items live in the concept (the factory's input) and are checked with the requirements stage.
TYPES: dict[str, tuple[str, str, dict[str, set[str]]]] = {
    "CON": ("requirements", "concept", {}),
    "UC": ("requirements", "requirements", {"Source": {"CON"}}),
    "US": ("requirements", "requirements", {"Source": {"CON", "UC"}}),
    "REQ": ("requirements", "requirements", {"Source": {"CON", "UC", "US"}}),
    "SCN": ("requirements", "requirements", {"Covers": {"REQ", "UC"}}),
    "EXT": ("architecture", "architecture", {}),
    "ARCH": ("architecture", "architecture", {"Satisfies": {"REQ"}}),
    "IF": ("architecture", "architecture", {"Between": {"ARCH", "EXT"}, "Satisfies": {"REQ"}}),
    "DES": ("design", "design", {"Refines": {"ARCH", "IF"}, "Dependencies": {"DES", "IF"}}),
    "UT": ("unit", "verification/unit", {"Verifies": {"DES"}}),
    "IT": ("integration", "verification/integration", {"Verifies": {"DES", "IF"}}),
    "ST": ("system", "verification/system", {"Verifies": {"ARCH", "IF", "SCN"}}),
    "AT": ("acceptance", "acceptance", {"Verifies": {"REQ"}}),
}
LINK_FIELDS = {f for _, _, links in TYPES.values() for f in links}
TEST_DIRS = {"UT": "unit", "IT": "integration", "ST": "system", "AT": "acceptance"}
ACCEPTING_VERDICTS = {"accepted", "waived"}
VERDICTS = ACCEPTING_VERDICTS | {"rejected"}
REPORT = "factory/acceptance/acceptance-report.md"
VERDICT_HEADER = ["Item", "Verdict", "Evidence", "Notes"]

CODE_EXTS = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".kts",
    ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".scala", ".sh", ".sql",
    ".mts", ".cts", ".vue", ".svelte", ".dart", ".m", ".ex", ".exs", ".lua",
}
SKIP_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".git"}

ID_RE = re.compile(r"\b([A-Z]+-\d{3,})\b")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
ITEM_HEADING_RE = re.compile(r"^([A-Z]+-\d{3,})\b(.*)$")
FIELD_RE = re.compile(r"^\s*[-*]\s+\**\s*([A-Za-z]+)\s*\**\s*:\s*\**\s*(.*)$")
TAG_LIST = re.compile(r"[A-Z]+-\d{3,}(?:(?:\s*,\s*|\s+)[A-Z]+-\d{3,})*")
COMMENT_STYLES = dict.fromkeys(CODE_EXTS, "//")
COMMENT_STYLES.update(dict.fromkeys((".py", ".rb", ".sh", ".ex", ".exs"), "#"))
COMMENT_STYLES.update({".sql": "--", ".lua": "--"})

# EARS: [Where <feature>,] [While <state>,] [When <trigger>, | If <condition>, then] the <system> shall <response>
EARS_RE = re.compile(
    r"^(?:Where\s+(?P<where>.+?),\s+)?"
    r"(?:While\s+(?P<while>.+?),\s+)?"
    r"(?:When\s+(?P<when>.+?),\s+|If\s+(?P<if>.+?),\s+then\s+)?"
    r"(?P<system>the\s+.+?)\s+shall\s+(?P<response>\S.*)$",
    re.IGNORECASE,
)
EARS_PATTERNS = ("ubiquitous", "event-driven", "state-driven", "unwanted", "optional", "complex")
SHALL_RE = re.compile(r"\bshall\b", re.IGNORECASE)


def ears_pattern(statement: str) -> tuple[str | None, str | None]:
    """Classify an EARS statement. Returns (pattern, None) or (None, problem)."""
    text = statement.strip().strip("`*_ ").rstrip(".").strip()
    shalls = len(SHALL_RE.findall(text))
    if shalls != 1:
        return None, f"must contain exactly one 'shall' (found {shalls})"
    m = EARS_RE.match(text)
    if not m:
        if re.match(r"^If\b", text, re.IGNORECASE) and not re.search(r",\s+then\s+", text, re.IGNORECASE):
            return None, "unwanted-behavior statements need ', then the <system> shall ...'"
        return None, ("does not match EARS ([Where <feature>,] [While <state>,] "
                      "[When <trigger>, | If <condition>, then] the <system> shall <response>)")
    clauses = [k for k in ("where", "while", "when", "if") if m.group(k)]
    if len(clauses) > 1:
        return "complex", None
    return {"where": "optional", "while": "state-driven", "when": "event-driven", "if": "unwanted"}.get(
        clauses[0] if clauses else "", "ubiquitous"
    ), None


@dataclass
class Item:
    id: str
    title: str
    path: str
    line: int
    retired: bool = False
    links: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def prefix(self) -> str:
        return self.id.split("-")[0]


@dataclass
class Issue:
    stage: str
    message: str
    where: str = ""
    subject: str = ""  # Coverage obligation; used to scope intermediate component checks.

    def render(self) -> str:
        return f"[{self.stage}] {self.message}" + (f"  ({self.where})" if self.where else "")


@dataclass
class Model:
    root: Path
    items: dict[str, Item] = field(default_factory=dict)
    link_errors: list[Issue] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    duplicates: list[tuple[str, str]] = field(default_factory=list)
    implements: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))  # id -> files
    tests: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))  # id -> files
    orphan_files: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    exempt_files: dict[str, str] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    unclassified_tests: list[str] = field(default_factory=list)
    # CON/REQ id -> [(verdict, evidence ids, location)] from verdict tables in factory/acceptance/
    verdicts: dict[str, list[tuple[str, list[str], str]]] = field(default_factory=lambda: defaultdict(list))

    def children(self, include_dependencies: bool = False) -> dict[str, list[tuple[str, str]]]:
        """Reverse edges: upstream id -> [(downstream id, field)]."""
        rev: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for item in self.items.values():
            for fld, targets in item.links.items():
                if fld == "Dependencies" and not include_dependencies:
                    continue
                for t in targets:
                    rev[t].append((item.id, fld))
        return rev

    def live(self, prefix: str) -> list[Item]:
        return sorted(
            (i for i in self.items.values() if i.prefix == prefix and not i.retired), key=lambda i: i.id
        )


# --------------------------------------------------------------------------- parsing


def rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def visible_lines(path: Path):
    """Keep original line numbers. Neither examples nor HTML comments supply evidence."""
    fence = None
    in_comment = False
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
            continue
        if not in_comment:
            marker = re.match(r"^\s*(`{3,}|~{3,})", line)
            if marker:
                fence = marker.group(1)
                yield lineno, ""
                continue
        visible = []
        while line:
            if in_comment:
                _, end, line = line.partition("-->")
                in_comment = not end
            else:
                part, start, line = line.partition("<!--")
                visible.append(part)
                in_comment = bool(start)
        yield lineno, " ".join(visible)


def read_verdicts(model: Model, lines: list[tuple[int, str]]) -> None:
    header_seen = False
    state = "outside"
    for lineno, line in lines:
        row = line.strip()
        loc = f"{REPORT}:{lineno}"
        if not row.startswith("|"):
            state = "outside"
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", row[1:].removesuffix("|"))]
        if cells[:2] == VERDICT_HEADER[:2]:
            if cells != VERDICT_HEADER or header_seen:
                model.issues.append(Issue("acceptance", "Invalid or duplicate verdict table header", loc))
            header_seen = True
            state = "separator"
        elif state == "separator":
            if len(cells) != 4 or not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                model.issues.append(Issue("acceptance", "Invalid verdict table separator", loc))
            state = "rows"
        elif state == "rows":
            item_id = cells[0].strip("*")
            if len(cells) != 4 or not re.fullmatch(r"(?:CON|REQ)-\d{3,}", item_id):
                model.issues.append(Issue("acceptance", "Invalid verdict row (expected four cells)", loc))
                continue
            model.verdicts[item_id].append((cells[1].strip("*").lower(), ID_RE.findall(cells[2]), loc))


def parse_markdown(model: Model, path: Path) -> None:
    current: Item | None = None
    current_level = 0
    lines = list(visible_lines(path))
    if rel(model.root, path) == REPORT and not path.is_symlink():
        read_verdicts(model, lines)
    for lineno, line in lines:
        heading = HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            text = heading.group(2).strip()
            item_match = ITEM_HEADING_RE.match(text)
            if item_match and 2 <= level <= 4 and item_match.group(1).split("-")[0] in TYPES:
                item_id = item_match.group(1)
                title = item_match.group(2).lstrip(":—- ").strip()
                current = Item(item_id, title, rel(model.root, path), lineno, retired="(retired)" in title.lower())
                current_level = level
                if item_id in model.items:
                    model.duplicates.append((item_id, f"{current.path}:{lineno}"))
                else:
                    model.items[item_id] = current
                continue
            if current and level <= current_level:
                current = None
            continue

        if current is None:
            continue
        fld = FIELD_RE.match(line)
        if not fld:
            continue
        name, value = fld.group(1), fld.group(2)
        loc = f"{current.path}:{lineno}"
        stage = TYPES[current.prefix][0]
        if name in LINK_FIELDS:
            if name == "Dependencies" and value.strip().lower() == "none":
                continue
            for token in value.split(","):
                target = token.strip().strip("*")
                if not ID_RE.fullmatch(target):
                    model.link_errors.append(Issue(stage, f"{current.id} malformed {name} ID: {token!r}", loc))
                elif target not in current.links[name]:
                    current.links[name].append(target)
        elif name in {"EARS", "Statement"} and name in current.fields:
            model.issues.append(Issue(stage, f"Duplicate {name} for {current.id}", loc))
        else:
            current.fields.setdefault(name, value.strip())


def iter_files(base: Path, *, include_hidden: bool = False):
    if not base.is_dir():
        return
    for path in sorted(base.rglob("*")):
        parts = path.relative_to(base).parts
        if not path.is_file() or path.name in {".gitkeep", ".DS_Store"}:
            continue
        if any(part in SKIP_DIRS for part in parts[:-1]):
            continue
        if include_hidden or not any(part.startswith(".") for part in parts):
            yield path


def trace_config(model: Model) -> dict[str, str]:
    path = model.root / "factory/architecture/trace-config.json"
    if not path.exists():
        return COMMENT_STYLES
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or set(config) - {"assets", "comment_styles"}:
            raise ValueError("expected an object with assets and/or comment_styles")
        extra = config.get("comment_styles", {})
        assets = config.get("assets", {})
        if not isinstance(extra, dict) or not isinstance(assets, dict):
            raise ValueError("assets and comment_styles must be objects")
        styles = COMMENT_STYLES.copy()
        for ext, marker in extra.items():
            if (not re.fullmatch(r"\.[a-z0-9]+", ext) or ext in styles
                    or ext in {".md", ".txt", ".rst"} or marker not in ("#", "//", "--", ";", "%")):
                raise ValueError(f"invalid extension or comment style: {ext}")
            styles[ext] = marker
        for name, reason in assets.items():
            file = Path(name)
            if (not name.startswith("src/") or ".." in file.parts or file.as_posix() != name
                    or file.suffix.lower() in styles or not isinstance(reason, str) or not reason.strip()):
                raise ValueError(f"expected a non-code asset path and reason: {name}")
        model.assets = assets
        return styles
    except (OSError, ValueError) as exc:
        model.issues.append(Issue("architecture", f"Invalid trace configuration: {exc}", rel(model.root, path)))
        return COMMENT_STYLES


def comments(text: str, suffix: str, marker: str):
    if suffix == ".py":
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                yield token.start[0], token.string[1:].strip()
        return
    # For other toolchains only standalone line comments are supported.
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith(marker):
            yield number, stripped[len(marker):].strip()


def scan_code(model: Model, styles: dict[str, str], source: bool) -> None:
    base = model.root / ("src" if source else "tests")
    tag = "@implements" if source else "@test"
    table = model.implements if source else model.tests
    for path in iter_files(base, include_hidden=True):
        name = rel(model.root, path)
        parts = path.relative_to(base).parts
        stage = "implementation" if source else (parts[0] if parts[0] in TEST_DIRS.values() else "unit")
        suffix = path.suffix.lower()
        if not source and (suffix not in styles or {"fixtures", "__fixtures__"}.intersection(parts[:-1])):
            model.unclassified_tests.append(name)
            continue
        if source and name in model.assets:
            continue
        if path.is_symlink():
            model.issues.append(Issue(stage, "Use a regular file for traceable code", name))
            continue
        if suffix not in styles:
            if path.stat().st_size:
                model.issues.append(Issue(stage, "Unclassified source file. Declare a comment style or asset", name))
            continue
        ids = set()
        try:
            text = path.read_text(encoding="utf-8")
            if not text.strip():
                continue
            if source:
                model.source_files.append(name)
            for number, comment in comments(text, suffix, styles[suffix]):
                if source and re.match(r"@trace-exempt\b", comment):
                    reason = re.fullmatch(r"@trace-exempt\s+(.+)", comment)
                    if reason:
                        model.exempt_files[name] = reason[1]
                    else:
                        model.issues.append(Issue(stage, f"Missing exemption reason on line {number}", name))
                if not comment.startswith(tag):
                    continue
                value = comment[len(tag):]
                if not value.startswith((" ", "\t")) or not TAG_LIST.fullmatch(value.strip()):
                    model.issues.append(Issue(stage, f"Malformed {tag} on line {number}", name))
                    continue
                ids.update(ID_RE.findall(value))
        except (OSError, UnicodeError, tokenize.TokenError, SyntaxError) as exc:
            model.issues.append(Issue(stage, f"Cannot scan tags: {exc}", name))
            continue
        for item_id in sorted(ids):
            table[item_id].append(name)
        if source and not ids and name not in model.exempt_files:
            model.orphan_files.append(name)


def load(root: Path) -> Model:
    model = Model(root)
    factory = root / "factory"
    for directory in sorted({stage_dir for _, stage_dir, _ in TYPES.values()}):
        for p in iter_files(factory / directory):
            if p.suffix == ".md":
                parse_markdown(model, p)

    styles = trace_config(model)
    scan_code(model, styles, source=True)
    scan_code(model, styles, source=False)
    return model


# --------------------------------------------------------------------------- checks


def where(item: Item) -> str:
    return f"{item.path}:{item.line}"


def graph_issues(model: Model) -> list[Issue]:
    """Validate existing nodes and edges even when downstream work is still pending."""
    issues = list(model.link_errors)
    items = model.items
    add = issues.append
    # --- structural checks, attributed to the stage of the defining item
    if not model.live("CON"):
        add(Issue("requirements", "No CON items in factory/concept/ (number concept goals as '### CON-001: ...')"))
    for dup_id, loc in model.duplicates:
        add(Issue(TYPES[dup_id.split("-")[0]][0], f"Duplicate definition of {dup_id}", loc))
    for item in items.values():
        stage, directory, allowed = TYPES[item.prefix]
        if not item.path.startswith(f"factory/{directory}/"):
            add(Issue(stage, f"{item.id} must be defined under factory/{directory}/", where(item)))
        for fld, targets in item.links.items():
            if fld not in allowed:
                add(Issue(stage, f"{item.id} uses link field '{fld}', not allowed for {item.prefix}", where(item)))
                continue
            for t in targets:
                if t not in items:
                    add(Issue(stage, f"{item.id} {fld} {t}, which is not defined", where(item)))
                elif t.split("-")[0] not in allowed[fld]:
                    add(Issue(stage, f"{item.id} {fld} {t}: {fld} may only target {sorted(allowed[fld])}", where(item)))
                elif fld == "Dependencies" and (t == item.id or items[t].retired):
                    add(Issue(stage, f"{item.id} Dependencies {t}: dependency must be live and not itself", where(item)))
        linked = [t for ts in item.links.values() for t in ts if t in items]
        if not item.retired and linked and all(items[t].retired for t in linked):
            add(Issue(stage, f"{item.id} traces only to retired items {linked}", where(item)))

    def require_upstream(prefix: str, fld: str, stage: str, need: set[str] | None = None) -> None:
        for item in model.live(prefix):
            targets = [t for t in item.links.get(fld, []) if t in items and not items[t].retired]
            if need:
                targets = [t for t in targets if t.split("-")[0] in need]
            if not targets:
                extra = f" (at least one {sorted(need)})" if need else ""
                add(Issue(stage, f"{item.id} has no '{fld}' link{extra}", where(item)))

    require_upstream("UC", "Source", "requirements")
    require_upstream("US", "Source", "requirements")
    require_upstream("REQ", "Source", "requirements")
    require_upstream("SCN", "Covers", "requirements", need={"REQ"})
    require_upstream("ARCH", "Satisfies", "architecture")
    require_upstream("IF", "Between", "architecture", need={"ARCH"})
    require_upstream("DES", "Refines", "design", need={"ARCH"})
    for prefix in TEST_DIRS:
        stage = TYPES[prefix][0]
        require_upstream(prefix, "Verifies", stage)
    for interface in model.live("IF"):
        endpoints = {i for i in interface.links.get("Between", []) if i in items and not items[i].retired}
        if len(endpoints) < 2:
            add(Issue("architecture", f"{interface.id} needs two distinct live endpoints", where(interface)))
    return issues


def check(model: Model, gate: str = "acceptance", phase: str = "execute") -> list[Issue]:
    issues = graph_issues(model) + model.issues
    add = issues.append
    items = model.items
    rev = model.children()

    def live_children(item_id: str, prefixes: set[str], fld: str | None = None) -> list[str]:
        return [
            c for c, f in rev.get(item_id, [])
            if c.split("-")[0] in prefixes and not items[c].retired and (fld is None or f == fld)
        ]

    def require_downstream(prefix: str, child_prefixes: set[str], stage: str, label: str) -> None:
        for item in model.live(prefix):
            if not live_children(item.id, child_prefixes):
                add(Issue(stage, f"{item.id} is not {label}", where(item), item.id))

    def reaches_req(item_id: str) -> bool:
        """True if a live REQ derives from item_id, directly or through use cases / user stories."""
        stack, seen = [item_id], set()
        while stack:
            for child in live_children(stack.pop(), {"UC", "US", "REQ"}, "Source"):
                if child.startswith("REQ-"):
                    return True
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return False

    # --- requirements
    for item in model.live("CON"):
        if not reaches_req(item.id):
            add(Issue("requirements", f"{item.id} is not covered by any REQ (directly or via UC/US)", where(item)))
    for item in model.live("UC"):
        if not reaches_req(item.id):
            add(Issue("requirements", f"{item.id} is not refined into any REQ (directly or via US)", where(item)))
    require_downstream("UC", {"SCN"}, "requirements", "covered by any SCN (Covers)")
    for item in model.live("REQ"):
        statement = item.fields.get("Statement", "")
        if not statement:
            add(Issue("requirements", f"{item.id} has no 'Statement' (EARS)", where(item)))
            continue
        detected, problem = ears_pattern(statement)
        if problem:
            add(Issue("requirements", f"{item.id} Statement is not valid EARS: {problem}", where(item)))
            continue
        declared = item.fields.get("EARS", "").strip("`*_ ").lower()
        if declared not in EARS_PATTERNS:
            add(Issue("requirements", f"{item.id} needs an 'EARS' field, one of {list(EARS_PATTERNS)} "
                                      f"(statement reads as {detected})", where(item)))
        elif declared != detected:
            add(Issue("requirements", f"{item.id} declares EARS '{declared}' but the statement reads as "
                                      f"'{detected}'", where(item)))
    require_downstream("US", {"REQ"}, "requirements", "refined into any REQ (Source)")

    # --- architecture
    require_downstream("REQ", {"ARCH", "IF"}, "architecture", "allocated to any ARCH/IF (Satisfies)")

    # --- design
    require_downstream("ARCH", {"DES"}, "design", "refined by any DES")

    for interface in model.live("IF"):
        endpoints = set(interface.links.get("Between", []))
        providers = live_children(interface.id, {"DES"}, "Refines")
        if not any(endpoints.intersection(items[i].links.get("Refines", [])) for i in providers):
            add(Issue("design", f"{interface.id} has no design realization at an endpoint",
                      where(interface), interface.id))

    # --- implementation
    for item in model.live("DES"):
        if not model.implements.get(item.id):
            add(Issue("implementation", f"{item.id} has no implementing code (@implements {item.id})", where(item), item.id))
    for tag_id, files in sorted(model.implements.items()):
        if tag_id not in items:
            add(Issue("implementation", f"@implements {tag_id} references an undefined item", ", ".join(files)))
        elif items[tag_id].prefix != "DES":
            add(Issue("implementation", f"@implements {tag_id}: code must implement DES items", ", ".join(files)))
        elif items[tag_id].retired:
            add(Issue("implementation", f"@implements {tag_id}: item is retired", ", ".join(files)))
    for f in model.orphan_files:
        add(Issue("implementation", "Source file has no @implements tag (or @trace-exempt <reason>)", f))

    # --- test cases at every right-side level: upstream link + automation in the right directory
    for prefix, level_dir in TEST_DIRS.items():
        stage = TYPES[prefix][0]
        for item in model.live(prefix):
            if phase == "execute" and not model.tests.get(item.id):
                add(Issue(stage, f"{item.id} has no automated test (@test {item.id})", where(item), item.id))
    for tag_id, files in sorted(model.tests.items()):
        prefix = tag_id.split("-")[0]
        if prefix not in TEST_DIRS:
            add(Issue("unit", f"@test {tag_id}: tag must reference a UT/IT/ST/AT case", ", ".join(files)))
            continue
        stage = TYPES[prefix][0]
        if tag_id not in items:
            add(Issue(stage, f"@test {tag_id} references an undefined test case", ", ".join(files)))
        elif items[tag_id].retired:
            add(Issue(stage, f"@test {tag_id} references a retired test case", ", ".join(files)))
        for f in files:
            if not f.startswith(f"tests/{TEST_DIRS[prefix]}/"):
                add(Issue(stage, f"@test {tag_id} must live under tests/{TEST_DIRS[prefix]}/", f))

    def between(interface: Item) -> list[str]:
        return [t for t in interface.links.get("Between", []) if t in items and not items[t].retired]

    internal_ifs = [i for i in model.live("IF") if between(i) and all(t.startswith("ARCH-") for t in between(i))]
    external_ifs = [i for i in model.live("IF") if any(t.startswith("EXT-") for t in between(i))]

    # --- unit testing <-> implementation: every implemented design unit is unit-tested
    require_downstream("DES", {"UT"}, "unit", "verified by any UT")

    # --- integration testing <-> design: units and components work together as designed
    for interface in internal_ifs:
        if not live_children(interface.id, {"IT"}):
            add(Issue("integration", f"{interface.id} (internal interface) is not verified by any IT", where(interface), interface.id))
    for comp in model.live("ARCH"):
        units = live_children(comp.id, {"DES"})
        if len(units) < 2:
            continue
        comp_ifs = [i.id for i in internal_ifs if comp.id in between(i)]
        if not any(live_children(x, {"IT"}) for x in units + comp_ifs):
            add(Issue("integration", f"{comp.id} has {len(units)} design units but no IT verifies their "
                                     f"collaboration (Verifies one of its DES or interfaces)", where(comp), comp.id))

    # --- system testing <-> architecture: the complete system, as architected, end to end
    require_downstream("ARCH", {"ST"}, "system", "exercised by any ST")
    for interface in external_ifs:
        if not live_children(interface.id, {"ST"}):
            add(Issue("system", f"{interface.id} (external interface) is not verified by any ST", where(interface), interface.id))
    require_downstream("SCN", {"ST"}, "system", "verified end to end by any ST")

    # --- acceptance <-> requirements: every requirement accepted, with evidence
    require_downstream("REQ", {"AT"}, "acceptance", "verified by any AT")
    if phase == "specify":
        paired = {"unit": "design", "integration": "design", "system": "architecture", "acceptance": "requirements"}[gate]
        # Specifications need paired left-side inputs, not code, automation,
        # execution of other test levels, or acceptance verdicts.
        return [i for i in issues if GATES.index(i.stage) <= GATES.index(paired) or i.stage == gate]
    for item_id, rows in sorted(model.verdicts.items()):
        if len(rows) > 1:
            add(Issue("acceptance", f"Duplicate verdict for {item_id}", rows[1][2]))
        for verdict, evidence, loc in rows:
            if item_id not in items:
                add(Issue("acceptance", f"Verdict for {item_id}, which is not defined", loc))
            if verdict not in VERDICTS:
                add(Issue("acceptance", f"Verdict for {item_id} must be accepted|rejected|waived, not '{verdict}'", loc))
            for e in evidence:
                if e not in items:
                    add(Issue("acceptance", f"Verdict for {item_id} cites {e}, which is not defined", loc))
                elif items[e].prefix not in TEST_DIRS or items[e].retired:
                    add(Issue("acceptance", f"Verdict for {item_id} evidence {e} must be a live UT/IT/ST/AT case", loc))
                elif item_id in items and not evidence_relevant(model, item_id, e):
                    add(Issue("acceptance", f"Verdict for {item_id} cites unrelated evidence {e}", loc))
    for prefix in ("CON", "REQ"):
        for item in model.live(prefix):
            rows = model.verdicts.get(item.id, [])
            if not rows:
                add(Issue("acceptance", f"{item.id} has no verdict in the acceptance report", where(item)))
            elif any(v not in ACCEPTING_VERDICTS for v, _, _ in rows):
                add(Issue("acceptance", f"{item.id} is not accepted ({rows[0][2]})", where(item)))
            elif any(v == "accepted" and not e for v, e, _ in rows):
                add(Issue("acceptance", f"{item.id} verdict cites no evidence (AT/ST/IT/UT IDs)", rows[0][2]))
            if prefix == "REQ":
                for verdict, evidence, loc in rows:
                    if verdict == "accepted" and not any(
                        e in items and items[e].prefix == "AT" and not items[e].retired
                        and item.id in items[e].links.get("Verifies", []) for e in evidence
                    ):
                        add(Issue("acceptance", f"{item.id} accepted verdict must cite an AT verifying this requirement", loc))
    return issues


# --------------------------------------------------------------------------- impact & matrix


def evidence_relevant(model: Model, item_id: str, test_id: str) -> bool:
    """Evidence must verify a derivation of the goal/requirement, not just exist."""
    rev = model.children()
    seen, queue = {item_id}, [item_id]
    while queue:
        for child, _ in rev.get(queue.pop(), []):
            if child not in seen and not model.items[child].retired:
                seen.add(child)
                queue.append(child)
    return test_id in seen


def component_scope(model: Model, components: list[str]) -> set[str]:
    """Only refinement establishes ownership; dependencies do not expand scope."""
    selected = set(components)
    for unit in model.live("DES"):
        if selected.intersection(unit.links.get("Refines", [])):
            selected.add(unit.id)
    for case in model.items.values():
        if case.prefix == "UT" and selected.intersection(case.links.get("Verifies", [])):
            selected.add(case.id)
    for interface in model.live("IF"):
        owners = {i for i in interface.links.get("Between", []) if i.startswith("ARCH-")}
        if owners.issubset(selected):
            selected.add(interface.id)
    return selected


def partition_issues(issues: list[Issue], gate: str, scope: set[str] | None = None) -> tuple[list[Issue], list[Issue]]:
    errors, warnings = [], []
    for issue in issues:
        outside_scope = (scope is not None and GATES.index(issue.stage) >= GATES.index("design")
                         and issue.subject and issue.subject not in scope)
        target = warnings if GATES.index(issue.stage) > GATES.index(gate) or outside_scope else errors
        target.append(issue)
    return errors, warnings


def impact(model: Model, ids: list[str]) -> dict[str, list[str]]:
    rev = model.children(include_dependencies=True)
    # A changed provider unit can affect callers that depend on its realized
    # interface. Propagate to those callers without marking the interface
    # specification itself as changed merely because implementation changed.
    for unit in model.live("DES"):
        for interface in unit.links.get("Refines", []):
            if interface.startswith("IF-"):
                rev[unit.id].extend((caller, "Dependencies") for caller, fld in rev.get(interface, [])
                                    if fld == "Dependencies")
    seen: set[str] = set()
    queue = list(ids)
    while queue:
        cur = queue.pop()
        for child, _ in rev.get(cur, []):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    result: dict[str, list[str]] = defaultdict(list)
    for i in sorted(seen | set(ids)):
        if i in model.items and i not in ids:
            result[i.split("-")[0]].append(i)
    affected = seen | set(ids)
    result["code"] = sorted({f for i in affected for f in model.implements.get(i, [])})
    result["tests"] = sorted({f for i in affected for f in model.tests.get(i, [])})
    return {k: v for k, v in result.items() if v}


def regression_impact(model: Model, ids: list[str]) -> tuple[dict[str, list[str]], str]:
    """Conservative verification candidates, separate from artifacts to revise."""
    rework = impact(model, ids)
    affected = set(ids) | {i for key, values in rework.items() if key in TYPES for i in values}
    owners = {t for i in affected if i in model.items and model.items[i].prefix == "DES"
              for t in model.items[i].links.get("Refines", []) if t.startswith("ARCH-") and t in model.items}
    owners.update(i for i in affected if i.startswith("ARCH-") and i in model.items)
    changed_interfaces = {i.id for i in model.live("IF") if i.id in affected}
    for interface in changed_interfaces:
        owners.update(t for t in model.items[interface].links.get("Between", [])
                      if t.startswith("ARCH-") and t in model.items and not model.items[t].retired)
    interfaces = changed_interfaces | {i.id for i in model.live("IF") if owners.intersection(i.links.get("Between", []))}
    requirements = {t for i in owners | interfaces for t in model.items[i].links.get("Satisfies", [])}
    candidates = impact(model, sorted(affected | owners | interfaces | requirements))
    tests = {i for values in candidates.values() for i in values if i in model.items
             and model.items[i].prefix in TEST_DIRS and not model.items[i].retired}
    tests.update(i for i in affected if i in model.items and model.items[i].prefix in TEST_DIRS)
    result = {p: sorted(i for i in tests if i.startswith(p + "-")) for p in TEST_DIRS}
    result["tests"] = sorted({f for i in tests for f in model.tests.get(i, [])})
    # A single-component private change may use the fast suite between global
    # gates. Higher-level evidence remains pending until a slow run on that build.
    broad = len(owners) > 1 or any(i.split("-")[0] in {"CON", "UC", "US", "REQ", "SCN", "ARCH", "IF", "EXT"}
                                   for i in ids)
    return {k: v for k, v in result.items() if v}, "slow" if broad else "fast"


def baseline_changes(root: Path, ref: str, paths: list[str]) -> dict:
    """Read-only comparison against a committed baseline, including new files."""
    if not paths or any(Path(p).is_absolute() or ".." in Path(p).parts or p.startswith(":") for p in paths):
        raise ValueError("--paths requires repository-relative literal paths without '..' or Git pathspec magic")

    def git(*args: str) -> str:
        return subprocess.run(["git", "--literal-pathspecs", "-C", str(root), *args], check=True,
                              capture_output=True, text=True).stdout

    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    for path in paths:
        if not (root / path).exists() and not git("ls-tree", "-r", "--name-only", commit, "--", path).strip():
            raise ValueError(f"Baseline path does not exist in the baseline or workspace: {path}")
    changed = set(filter(None, git("diff", "--no-renames", "--name-only", "-z", commit, "--", *paths).split("\0")))
    changed.update(filter(None, git("diff", "--cached", "--no-renames", "--name-only", "-z",
                                   commit, "--", *paths).split("\0")))
    changed.update(filter(None, git("ls-files", "--others", "--exclude-standard", "-z", "--", *paths).split("\0")))
    return {"mode": "baseline", "baseline": commit, "paths": paths, "changed": sorted(changed), "pass": not changed}


def matrix(model: Model, issues: list[Issue], gate: str) -> str:
    rev = model.children()
    items = model.items

    def kids(i: str, prefixes: set[str]) -> str:
        found = sorted({c for c, _ in rev.get(i, []) if c.split("-")[0] in prefixes})
        return ", ".join(found) or "—"

    def ups(item: Item, fld: str) -> str:
        return ", ".join(item.links.get(fld, [])) or "—"

    def verdict(i: str) -> str:
        return ", ".join(v for v, _, _ in model.verdicts.get(i, [])) or "—"

    def name(item: Item) -> str:
        return f"{item.id}{' (retired)' if item.retired else ''}"

    out = ["# Traceability Matrix", "", "_Generated by `scripts/trace_check.py`. Do not edit._", ""]
    counts = {p: len(model.live(p)) for p in TYPES}
    out += ["## Summary", "", "| " + " | ".join(counts) + " |", "|" + "---|" * len(counts),
            "| " + " | ".join(str(v) for v in counts.values()) + " |", ""]
    errors = [i for i in issues if GATES.index(i.stage) <= GATES.index(gate)]
    out += [f"Gate `{gate}`: **{'PASS' if not errors else f'FAIL ({len(errors)} errors)'}**", ""]

    sections = [
        ("Concept goals", "CON",
         ["Concept goal", "Use cases", "User stories", "Requirements (direct)", "Acceptance verdict"],
         lambda it: [kids(it.id, {"UC"}), kids(it.id, {"US"}), kids(it.id, {"REQ"}), verdict(it.id)]),
        ("Use cases", "UC", ["Use case", "Source", "User stories", "Requirements", "Scenarios"],
         lambda it: [ups(it, "Source"), kids(it.id, {"US"}), kids(it.id, {"REQ"}), kids(it.id, {"SCN"})]),
        ("User stories", "US", ["User story", "Source", "Requirements"],
         lambda it: [ups(it, "Source"), kids(it.id, {"REQ"})]),
        ("Requirements ↔ Acceptance", "REQ",
         ["Requirement", "EARS", "Source", "Scenarios", "Allocated to", "Acceptance tests", "Verdict"],
         lambda it: [it.fields.get("EARS", "—") or "—", ups(it, "Source"), kids(it.id, {"SCN"}),
                     kids(it.id, {"ARCH", "IF"}), kids(it.id, {"AT"}), verdict(it.id)]),
        ("Scenarios", "SCN", ["Scenario", "Covers", "System tests"],
         lambda it: [ups(it, "Covers"), kids(it.id, {"ST"})]),
        ("Architecture ↔ System testing: components", "ARCH",
         ["Component", "Satisfies", "Interfaces", "Design units", "System tests"],
         lambda it: [ups(it, "Satisfies"), kids(it.id, {"IF"}), kids(it.id, {"DES"}), kids(it.id, {"ST"})]),
        ("Architecture: interfaces", "IF",
         ["Interface", "Between", "Satisfies", "Design units", "Integration tests", "System tests"],
         lambda it: [ups(it, "Between"), ups(it, "Satisfies"), kids(it.id, {"DES"}), kids(it.id, {"IT"}),
                     kids(it.id, {"ST"})]),
        ("Design ↔ Integration testing, Implementation ↔ Unit testing", "DES",
         ["Design unit", "Refines", "Integration tests", "Code", "Unit tests"],
         lambda it: [ups(it, "Refines"), kids(it.id, {"IT"}), ", ".join(model.implements.get(it.id, [])) or "—",
                     kids(it.id, {"UT"})]),
    ]
    for title, prefix, headers, row in sections:
        rows = sorted((i for i in items.values() if i.prefix == prefix), key=lambda i: i.id)
        if not rows:
            continue
        out += [f"## {title}", "", "| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
        out += ["| " + " | ".join([name(it)] + row(it)) + " |" for it in rows]
        out.append("")

    tests = sorted((i for i in items.values() if i.prefix in TEST_DIRS), key=lambda i: i.id)
    dependencies = [i for i in items.values() if i.prefix == "DES" and i.links.get("Dependencies")]
    if dependencies:
        dependency_rev = model.children(include_dependencies=True)
        out += ["## Design dependencies", "", "| Unit | Dependencies | Used by |", "|---|---|---|"]
        for unit in sorted((i for i in items.values() if i.prefix == "DES"), key=lambda i: i.id):
            callers = sorted({c for c, fld in dependency_rev.get(unit.id, []) if fld == "Dependencies"})
            out.append(f"| {name(unit)} | {ups(unit, 'Dependencies')} | {', '.join(callers) or '—'} |")
        out.append("")
    if tests:
        out += ["## Test cases", "", "| Test case | Verifies | Automated in |", "|---|---|---|"]
        out += [f"| {name(t)} | {ups(t, 'Verifies')} | {', '.join(model.tests.get(t.id, [])) or '—'} |" for t in tests]
        out.append("")
    if issues:
        out += ["## Issues", ""] + [f"- {i.render()}" for i in issues] + [""]
    return "\n".join(out)


def matrix_bytes(content: str) -> bytes:
    body = content.encode("utf-8")
    return body + f"\n<!-- generated digest {hashlib.sha256(body).hexdigest()} -->\n".encode()


def write_matrix(root: Path, name: str, content: str) -> None:
    path = root / name
    target = path.resolve()
    if path.is_symlink() or not target.is_relative_to(root):
        raise ValueError("Choose a matrix path inside the workspace without symlinks")
    parts = tuple(p.casefold() for p in target.relative_to(root).parts)
    if (not parts or parts[0] in {".git", ".cursor", "src", "tests", "scripts", "templates"}
            or (parts[0] == "factory" and parts[:2] != ("factory", "trace"))):
        raise ValueError(f"Matrix cannot overwrite a factory input: {name}")

    original = target.read_bytes() if target.exists() else None
    if original is not None:
        body, _, _ = original.rpartition(b"\n<!-- generated digest ")
        if not body.startswith(b"# Traceability Matrix\n") or matrix_bytes(body.decode()) != original:
            raise ValueError(f"Preserving existing file or edited matrix: {name}. Review it or choose a new path.")

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
        tmp = Path(output.name)
    try:
        tmp.write_bytes(matrix_bytes(content))
        if original is None:
            os.link(tmp, target)  # Never clobber a file created during generation.
        else:
            if target.is_symlink() or target.read_bytes() != original:
                raise ValueError(f"Matrix changed during generation: {name}")
            os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="V-model traceability checker")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--gate", choices=GATES)
    parser.add_argument("--phase", choices=["specify", "execute"], default="execute")
    parser.add_argument("--scope", nargs="+", metavar="ARCH-ID",
                        help="intermediate component check at design, implementation, or unit; never closes a global gate")
    parser.add_argument("--impact", nargs="+", metavar="ID")
    parser.add_argument("--baseline", metavar="REF", help="compare owned paths against a Git baseline (read-only)")
    parser.add_argument("--paths", nargs="+", metavar="PATH", help="literal repository-relative paths for --baseline")
    parser.add_argument("--matrix", nargs="?", const="factory/trace/matrix.md", metavar="PATH",
                        help="write the matrix (default path factory/trace/matrix.md; implied by --gate acceptance)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-matrix", action="store_true", help="read-only trace validation on resume")
    args = parser.parse_args(argv)
    if args.gate and (args.impact or args.baseline is not None):
        parser.error("--gate cannot be combined with --impact or --baseline")
    if args.no_matrix and args.matrix is not None:
        parser.error("--no-matrix cannot be combined with --matrix")
    if args.baseline == "" or args.matrix == "":
        parser.error("empty baseline or matrix argument")
    args.gate = args.gate or "acceptance"

    root = args.root.resolve()
    if args.baseline:
        if args.impact or args.scope or args.matrix or args.phase != "execute":
            parser.error("--baseline cannot be combined with impact, scope, matrix, or specify mode")
        try:
            result = baseline_changes(root, args.baseline, args.paths or [])
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) else str(exc)
            result = {"mode": "baseline", "pass": False, "error": detail}
        print(json.dumps(result, indent=2) if args.json else
              f"Baseline: {'PASS' if result['pass'] else 'FAIL'}\n" +
              (result.get("error") or "\n".join(result["changed"])))
        return 0 if result["pass"] else 1
    if args.paths:
        parser.error("--paths requires --baseline")
    if args.phase == "specify" and args.gate not in TEST_DIRS.values():
        parser.error("--phase specify requires a unit, integration, system, or acceptance gate")
    if args.scope and args.gate not in {"design", "implementation", "unit"}:
        parser.error("--scope is supported only at design, implementation, and unit")
    if args.matrix and (args.scope or args.phase != "execute"):
        parser.error("matrix generation requires a global execute check")
    if args.impact and (args.scope or args.phase != "execute" or args.matrix):
        parser.error("--impact cannot be combined with scope, specify, or matrix")
    model = load(root)
    if args.scope and any(i not in model.items or model.items[i].prefix != "ARCH" or model.items[i].retired
                          for i in args.scope):
        parser.error("--scope must name existing live ARCH components")

    if args.impact:
        unknown = [i for i in args.impact if i not in model.items]
        problems = graph_issues(model)
        if unknown or problems:
            if args.json:
                print(json.dumps({"ids": args.impact, "unknown": unknown, "impact": {}, "regression": {},
                                  "minimum_suite": None, "errors": [i.__dict__ for i in problems]}, indent=2))
            else:
                if unknown:
                    print(f"Unknown IDs: {', '.join(unknown)}")
                for problem in problems:
                    print(f"ERROR   {problem.render()}")
                print("Cannot recommend a suite until trace links are valid.")
            return 1
        result = impact(model, args.impact)
        regression, suite = regression_impact(model, args.impact)
        if args.json:
            print(json.dumps({"ids": args.impact, "unknown": unknown, "impact": result,
                              "regression": regression, "minimum_suite": suite}, indent=2))
        else:
            print(f"Downstream impact of {', '.join(args.impact)}:")
            for key, values in result.items():
                print(f"  {key}: {', '.join(values)}")
            if not result:
                print("  (nothing downstream)")
            print("Regression candidates (verification only; not automatic specification rework):")
            for key, values in regression.items():
                print(f"  {key}: {', '.join(values)}")
            print(f"Minimum suite from graph: {suite} (public/shared behavior or the accumulation budget may require slow)")
        return 0

    issues = check(model, args.gate, args.phase)
    scope = component_scope(model, args.scope) if args.scope else None
    errors, warnings = partition_issues(issues, args.gate, scope)

    matrix_path = args.matrix or ("factory/trace/matrix.md" if args.gate == "acceptance" and args.phase == "execute" else None)
    if args.no_matrix:
        matrix_path = None
    if matrix_path:
        try:
            write_matrix(root, matrix_path, matrix(model, issues, args.gate))
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(Issue(args.gate, f"Cannot write matrix: {exc}", matrix_path))
            matrix_path = None

    counts = {p: len(model.live(p)) for p in TYPES}
    if args.json:
        print(json.dumps({
            "gate": args.gate, "phase": args.phase, "scope": args.scope,
            "inventory": {"sources": model.source_files, "exemptions": model.exempt_files,
                          "assets": model.assets, "tagged_tests": model.tests,
                          "other_test_files": model.unclassified_tests},
            "check": "component" if args.scope else args.phase, "pass": not errors, "counts": counts,
            "errors": [i.__dict__ for i in errors], "warnings": [i.__dict__ for i in warnings],
        }, indent=2))
    else:
        print("Items: " + ", ".join(f"{k}={v}" for k, v in counts.items() if v) if any(counts.values()) else "Items: none")
        for i in errors:
            print(f"ERROR   {i.render()}")
        for i in warnings:
            print(f"warning {i.render()}")
        label = "Component check" if args.scope else ("Specification check" if args.phase == "specify" else "Gate")
        print(f"{label} '{args.gate}': {'PASS' if not errors else 'FAIL'} "
              f"({len(errors)} errors, {len(warnings)} warnings beyond this gate or scope)")
        if matrix_path:
            print(f"Matrix written to {matrix_path}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
