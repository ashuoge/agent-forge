"""Tests for scripts/check_migrations.py (destructive-migration gate)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_migrations.py"
spec = importlib.util.spec_from_file_location("check_migrations", SCRIPT)
assert spec and spec.loader
check_migrations = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = check_migrations
spec.loader.exec_module(check_migrations)


def _migration(tmp_path: Path, name: str, revision: str, down: str | None, upgrade: str) -> Path:
    down_literal = "None" if down is None else f'"{down}"'
    text = (
        f'"""test revision"""\n\nrevision = "{revision}"\n'
        f"down_revision = {down_literal}\n\n\n"
        f"def upgrade() -> None:\n{upgrade}\n\n\n"
        "def downgrade() -> None:\n    pass\n"
    )
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_destructive_upgrade_is_flagged(tmp_path: Path) -> None:
    path = _migration(tmp_path, "a.py", "a", None, '    op.drop_column("users", "email")')
    findings = check_migrations.scan_source(path)
    assert len(findings) == 1
    assert findings[0].operation == "op.drop_column"


def test_alter_column_is_flagged(tmp_path: Path) -> None:
    path = _migration(
        tmp_path,
        "b.py",
        "b",
        None,
        '    op.alter_column("t", "c", nullable=False)',
    )
    assert check_migrations.scan_source(path)[0].operation == "op.alter_column"


def test_drop_in_downgrade_is_allowed(tmp_path: Path) -> None:
    path = tmp_path / "c.py"
    path.write_text(
        'revision = "c"\ndown_revision = None\n\n\n'
        "def upgrade() -> None:\n"
        "    op.create_table('t')\n\n\n"
        "def downgrade() -> None:\n"
        "    op.drop_table('t')\n",
        encoding="utf-8",
    )
    assert check_migrations.scan_source(path) == []


def test_graph_detects_multiple_heads(tmp_path: Path) -> None:
    first = _migration(tmp_path, "a.py", "a", None, "    pass")
    second = _migration(tmp_path, "b.py", "b", None, "    pass")
    revisions, problems = check_migrations.collect_graph([first, second])
    assert set(revisions) == {"a", "b"}
    assert any("multiple heads" in problem for problem in problems)


def test_graph_rejects_unknown_parent(tmp_path: Path) -> None:
    child = _migration(tmp_path, "c.py", "c", "missing", "    pass")
    _, problems = check_migrations.collect_graph([child])
    assert any("unknown parent" in problem for problem in problems)


def test_run_blocks_destructive_and_allows_override(tmp_path: Path) -> None:
    _migration(tmp_path, "a.py", "a", None, '    op.drop_table("t")')
    assert check_migrations.run(tmp_path, allow_breaking=False) == 1
    assert check_migrations.run(tmp_path, allow_breaking=True) == 0
