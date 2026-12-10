"""``sql_query`` — run a read-only SELECT over an allow-listed set of tables.

Guards: a single statement, ``SELECT``/``WITH`` only, a forbidden-keyword blocklist, a
table allow-list (empty by default ⇒ deny-all) and a hard row cap.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text

from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, ToolExecutionError

CONTRACT = ToolContract(
    name="sql_query",
    description="Run a read-only SQL SELECT against allow-listed tables. DDL/DML are rejected.",
    input_schema={
        "type": "object",
        "properties": {
            "sql": {"type": "string", "minLength": 1, "maxLength": 4000},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100},
        },
        "required": ["sql"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "rows": {"type": "array"},
            "row_count": {"type": "integer"},
            "truncated": {"type": "boolean"},
        },
        "required": ["rows", "row_count"],
    },
    timeout_s=10.0,
    idempotent=True,
    risk_level="high",
)

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|merge|call|"
    r"vacuum|reindex|attach|detach|pragma|replace|upsert|comment|set|begin|commit|rollback|"
    r"into)\b",
    re.IGNORECASE,
)
_TABLE_REF = re.compile(r"\b(?:from|join)\s+([A-Za-z_][\w.]*)", re.IGNORECASE)


def _normalise_table(name: str) -> str:
    return name.strip().strip('"').strip("`").split(".")[-1].lower()


def extract_tables(sql: str) -> list[str]:
    return [_normalise_table(m.group(1)) for m in _TABLE_REF.finditer(sql)]


def validate_sql(sql: str, allowlist: list[str]) -> str:
    """Return the cleaned SQL or raise :class:`ToolExecutionError`."""
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise ToolExecutionError("empty SQL statement")
    if ";" in cleaned:
        raise ToolExecutionError("multiple statements are not permitted")
    if not re.match(r"^(select|with)\b", cleaned, re.IGNORECASE):
        raise ToolExecutionError("only SELECT statements are permitted")
    match = _FORBIDDEN.search(_mask_string_literals(cleaned))
    if match:
        raise ToolExecutionError(f"forbidden keyword in statement: {match.group(0)}")
    tables = extract_tables(cleaned)
    if not tables:
        raise ToolExecutionError("statement must reference at least one table")
    allowed = {t.lower() for t in allowlist}
    if not allowed:
        raise ToolExecutionError("no tables are allow-listed for SQL access")
    denied = [t for t in tables if t not in allowed]
    if denied:
        raise ToolExecutionError(f"table not allow-listed: {', '.join(sorted(set(denied)))}")
    return cleaned


def _mask_string_literals(sql: str) -> str:
    """Blank out single-quoted literals so the keyword scan ignores their contents."""
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def _serialise(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


async def run(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    if ctx.session is None:
        raise ToolExecutionError("sql_query requires a database session")
    limit = int(args.get("limit", 100))
    sql = validate_sql(args["sql"], ctx.settings.tools__sql_allowlist)
    wrapped = f"SELECT * FROM ( {sql} ) AS _agentforge_sub LIMIT {limit}"
    result = await ctx.session.execute(text(wrapped))
    rows = [
        {key: _serialise(value) for key, value in row.items()} for row in result.mappings().all()
    ]
    return {"rows": rows, "row_count": len(rows), "truncated": len(rows) >= limit}
