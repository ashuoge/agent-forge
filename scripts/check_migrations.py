#!/usr/bin/env python
"""Reject destructive Alembic revisions and malformed revision graphs (M11).

The delivery pipeline runs this before building an image. A migration that drops or renames
tables/columns, changes a column type/nullability, or executes destructive SQL in ``upgrade``
is blocked unless the operator passes ``--allow-breaking`` (which should only be used with a
documented, expand/contract migration plan).

Usage (from the repository root):

    python scripts/check_migrations.py
    python scripts/check_migrations.py --migrations-dir backend/alembic/versions
    python scripts/check_migrations.py --allow-breaking
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parents[1] / "backend" / "alembic" / "versions"

DESTRUCTIVE_OPS = {
    "drop_table",
    "drop_column",
    "drop_index",
    "rename_table",
    "rename_column",
}
DANGEROUS_SQL = re.compile(
    r"\b(drop\s+(table|column|database|index)|truncate\s+table|delete\s+from)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    operation: str
    detail: str

    def render(self) -> str:
        return f"{self.path.name}:{self.line}: {self.operation} — {self.detail}"


def _upgrade_function(tree: ast.Module) -> ast.FunctionDef | None:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade":
            return node
    return None


def _downgrade_function(tree: ast.Module) -> ast.FunctionDef | None:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade":
            return node
    return None


def scan_source(path: Path) -> list[Finding]:
    """Return destructive operations found in the ``upgrade`` function of one revision."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    upgrade = _upgrade_function(tree)
    if upgrade is None:
        return []
    findings: list[Finding] = []
    for node in ast.walk(upgrade):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
            continue
        if func.value.id != "op":
            continue
        name = func.attr
        if name in DESTRUCTIVE_OPS:
            findings.append(Finding(path, node.lineno, f"op.{name}", "destructive DDL"))
        elif name == "alter_column":
            keywords = {keyword.arg for keyword in node.keywords}
            risky = keywords & {"type_", "nullable", "existing_type", "new_column_name"}
            if risky:
                findings.append(
                    Finding(
                        path,
                        node.lineno,
                        "op.alter_column",
                        f"alters {', '.join(sorted(risky))}",
                    )
                )
        elif name == "execute":
            sql = _sql_argument(node)
            if sql and DANGEROUS_SQL.search(sql):
                findings.append(Finding(path, node.lineno, "op.execute", sql.strip()[:120]))
    return findings


def _sql_argument(call: ast.Call) -> str:
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return ""


def _literal_assign(tree: ast.Module, name: str) -> object:
    for node in tree.body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            matches = [t for t in node.targets if isinstance(t, ast.Name) and t.id == name]
            if matches:
                target, value = matches[0], node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == name:
                target, value = node.target, node.value
        if target is not None and value is not None:
            try:
                return ast.literal_eval(value)
            except (ValueError, TypeError):
                return None
    return None


def collect_graph(files: list[Path]) -> tuple[dict[str, object], list[str]]:
    """Return ``{revision: down_revision}`` plus graph-level problems."""
    revisions: dict[str, object] = {}
    problems: list[str] = []
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            problems.append(f"{path.name}: cannot parse ({exc})")
            continue
        revision = _literal_assign(tree, "revision")
        down = _literal_assign(tree, "down_revision")
        if not isinstance(revision, str):
            problems.append(f"{path.name}: missing string `revision`")
            continue
        if revision in revisions:
            problems.append(f"{path.name}: duplicate revision {revision}")
            continue
        if _downgrade_function(tree) is None:
            problems.append(f"{path.name}: missing `downgrade()`")
        if _upgrade_function(tree) is None:
            problems.append(f"{path.name}: missing `upgrade()`")
        revisions[revision] = down

    parents: set[str] = set()
    for revision, down in revisions.items():
        values = down if isinstance(down, tuple) else (down,)
        for parent in values:
            if parent is None:
                continue
            parents.add(str(parent))
            if str(parent) not in revisions:
                problems.append(f"revision {revision}: unknown parent {parent}")

    heads = sorted(set(revisions) - parents)
    if len(heads) > 1:
        problems.append("multiple heads: " + ", ".join(heads))
    return revisions, problems


def run(migrations_dir: Path, *, allow_breaking: bool) -> int:
    files = sorted(migrations_dir.glob("*.py"))
    if not files:
        print(f"no migrations found in {migrations_dir}", file=sys.stderr)
        return 2

    revisions, problems = collect_graph(files)
    findings: list[Finding] = []
    for path in files:
        findings.extend(scan_source(path))

    parents: set[str] = set()
    for down in revisions.values():
        if down is None:
            continue
        if isinstance(down, (tuple, list)):
            parents.update(str(item) for item in down if item is not None)
        else:
            parents.add(str(down))
    heads = sorted(set(revisions) - parents)

    print(f"migrations : {len(files)}")
    print(f"revisions  : {len(revisions)}")
    print(f"heads      : {', '.join(heads) or '(none)'}")

    if problems:
        print("\nGRAPH PROBLEMS", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)

    if findings:
        print("\nDESTRUCTIVE OPERATIONS", file=sys.stderr)
        for finding in findings:
            print(f"  - {finding.render()}", file=sys.stderr)

    if problems or (findings and not allow_breaking):
        if findings and not allow_breaking:
            print(
                "\nBLOCKED: destructive migration detected. Use expand/contract (add new, "
                "backfill, switch reads, drop later) or pass --allow-breaking after review.",
                file=sys.stderr,
            )
        return 1
    print("\nOK: migrations are additive and the revision graph has a single head.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrations-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument(
        "--allow-breaking",
        action="store_true",
        help="allow destructive DDL (still fails on graph problems)",
    )
    args = parser.parse_args(argv)
    return run(args.migrations_dir, allow_breaking=args.allow_breaking)


if __name__ == "__main__":
    raise SystemExit(main())
