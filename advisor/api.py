"""FastAPI app: JSON API + a single-file web UI."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .service import analyze_query, detect_dialect, friendly_error, get_schema

def _default_dsn() -> str:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    if os.path.exists("demo.db"):
        return "sqlite:///" + os.path.abspath("demo.db")
    return "postgresql://advisor:advisor@localhost:5433/shop"


STATIC = Path(__file__).parent / "static"
DEFAULT_DSN = _default_dsn()
# Set ALLOW_CUSTOM_DSN=0 to pin the tool to DATABASE_URL (recommended if it is ever exposed beyond localhost).
ALLOW_CUSTOM_DSN = os.environ.get("ALLOW_CUSTOM_DSN", "1") != "0"

app = FastAPI(title="SQL Query & Index Advisor")


class AnalyzeRequest(BaseModel):
    sql: str
    dsn: Optional[str] = None
    verify: bool = False
    allow_dml: bool = False
    min_rows: int = Field(10_000, ge=1)


def _dsn(requested: Optional[str]) -> str:
    return requested if (requested and ALLOW_CUSTOM_DSN) else DEFAULT_DSN


@app.get("/api/config")
def config() -> dict:
    try:
        dialect = detect_dialect(DEFAULT_DSN)
    except Exception:
        dialect = "postgresql"
    return {"default_dsn": DEFAULT_DSN, "custom_dsn": ALLOW_CUSTOM_DSN, "dialect": dialect}


@app.get("/api/schema")
def schema(dsn: Optional[str] = None) -> dict:
    dsn = _dsn(dsn)
    try:
        return get_schema(dsn)
    except Exception as e:
        raise HTTPException(400, friendly_error(e, dsn))


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest) -> dict:  # sync endpoint -> runs in the threadpool
    dsn = _dsn(req.dsn)
    try:
        return analyze_query(dsn, req.sql, req.verify, req.allow_dml, req.min_rows)
    except Exception as e:  # bad SQL, connection refused, timeout... -> actionable message
        raise HTTPException(400, friendly_error(e, dsn))


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
