"""Entry point shared by the CLI and the web API."""
from __future__ import annotations

import re
from typing import Any, Dict

from . import pg, sqlite_backend
from .errors import QueryError, friendly_error  # noqa: F401  (re-exported)


def detect_dialect(dsn: str) -> str:
    if dsn.startswith(("postgresql://", "postgres://")):
        return "postgresql"
    if dsn.startswith("sqlite:") or re.search(r"\.(db|sqlite3?)$", dsn):
        return "sqlite"
    raise QueryError("Unsupported connection string. Use postgresql://... or sqlite:///path/to.db")


def validate_sql(sql: str, allow_dml: bool = False) -> str:
    """Accept exactly one statement; read-only unless ``allow_dml``."""
    cleaned = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    cleaned = re.sub(r"--[^\n]*", " ", cleaned).strip()
    cleaned = cleaned.rstrip("; \n\t")
    if not cleaned:
        raise QueryError("Empty query.")
    if ";" in re.sub(r"'(?:[^']|'')*'", "", cleaned):
        raise QueryError("Only a single SQL statement is allowed.")
    first = cleaned.split(None, 1)[0].lower()
    allowed = {"select", "with", "values", "table"} | ({"insert", "update", "delete"} if allow_dml else set())
    if first not in allowed:
        raise QueryError(f"Statements starting with '{first.upper()}' are not allowed"
                         + ("" if allow_dml else " (enable 'allow DML' for INSERT/UPDATE/DELETE; they are rolled back)."))
    return cleaned


def analyze_query(dsn: str, sql: str, verify: bool = False, allow_dml: bool = False,
                  min_rows: int = 10_000) -> Dict[str, Any]:
    dialect = detect_dialect(dsn)
    sql = validate_sql(sql, allow_dml and dialect == "postgresql")
    backend = pg if dialect == "postgresql" else sqlite_backend
    return backend.analyze(dsn, sql, verify=verify, allow_dml=allow_dml, min_rows=min_rows)


def get_schema(dsn: str) -> Dict[str, Any]:
    dialect = detect_dialect(dsn)
    return (pg if dialect == "postgresql" else sqlite_backend).schema(dsn)
