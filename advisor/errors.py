"""Shared exceptions and translation of low-level DB errors into actionable messages."""
from __future__ import annotations

import re
import sqlite3
from typing import Optional

import psycopg
from psycopg import errors as pgerr
from psycopg.conninfo import conninfo_to_dict


class QueryError(ValueError):
    """User-facing problem (bad input / unsupported request)."""


def _target(dsn: Optional[str]) -> str:
    try:
        d = conninfo_to_dict(dsn or "")
        return f"{d.get('host', 'localhost')}:{d.get('port', 5432)}"
    except Exception:
        return "the database server"


def friendly_error(exc: BaseException, dsn: Optional[str] = None) -> str:
    """Return a short, actionable message (never includes credentials)."""
    if isinstance(exc, QueryError):
        return str(exc)
    msg = str(exc).strip()
    low = msg.lower()
    diag = getattr(exc, "diag", None)
    primary = (getattr(diag, "message_primary", None) or msg.splitlines()[0] if msg else type(exc).__name__)

    if isinstance(exc, pgerr.QueryCanceled):
        return "The query was cancelled: it ran longer than the 60 s statement timeout. Try a smaller query or add LIMIT."
    if isinstance(exc, pgerr.SyntaxError):
        pos = getattr(diag, "statement_position", None)
        return f"SQL syntax error: {primary}" + (f" (at character {pos})" if pos else "") + "."
    if isinstance(exc, (pgerr.UndefinedTable, pgerr.UndefinedColumn, pgerr.UndefinedFunction)):
        return f"{primary}. Check the schema panel for the available tables and columns."
    if isinstance(exc, pgerr.ReadOnlySqlTransaction):
        return "This statement modifies data. Enable 'allow DML' to analyze it (changes are always rolled back)."
    if isinstance(exc, pgerr.InsufficientPrivilege):
        return f"The database user lacks permission: {primary}."
    if isinstance(exc, psycopg.OperationalError):
        where = _target(dsn)
        if "connection refused" in low or "could not connect" in low:
            return (f"Cannot connect to {where}. Is PostgreSQL running? "
                    "(for the demo: `docker compose up -d` and wait for the seed to finish)")
        if "password authentication failed" in low or "authentication failed" in low:
            return f"Authentication failed for {where}: check the user and password in the connection string."
        if "does not exist" in low and "database" in low:
            return f"{primary}. Check the database name in the connection string."
        if "translate host name" in low or "name or service not known" in low or "nodename nor servname" in low:
            return f"Unknown host in the connection string ({where})."
        if "timeout" in low or "timed out" in low:
            return f"Connection to {where} timed out."
        return f"Database connection problem: {primary}"
    if isinstance(exc, psycopg.ProgrammingError) and "invalid" in low and "conninfo" in low:
        return "Invalid connection string. Expected postgresql://user:password@host:port/dbname or sqlite:///path/to.db"
    if isinstance(exc, sqlite3.OperationalError):
        m = re.match(r"(no such (?:table|column)): (.+)", msg)
        if m:
            return f"{m.group(1).capitalize()}: {m.group(2)}. Check the schema panel for the available names."
        if "syntax error" in low:
            return f"SQL syntax error: {msg}."
        if "unable to open" in low:
            return "Cannot open the SQLite file. Check the path in the connection string."
        return f"SQLite error: {msg}"
    if isinstance(exc, sqlite3.DatabaseError) and "not a database" in low:
        return "That file is not a SQLite database."
    return f"{type(exc).__name__}: {primary}"
