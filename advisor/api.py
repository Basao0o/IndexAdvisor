"""FastAPI app: JSON API + a single-file web UI."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .service import QueryError, analyze_query

STATIC = Path(__file__).parent / "static"
DEFAULT_DSN = os.environ.get("DATABASE_URL", "postgresql://advisor:advisor@localhost:5433/shop")
# Set ALLOW_CUSTOM_DSN=0 to pin the tool to DATABASE_URL (recommended if it is ever exposed beyond localhost).
ALLOW_CUSTOM_DSN = os.environ.get("ALLOW_CUSTOM_DSN", "1") != "0"

app = FastAPI(title="SQL Query & Index Advisor")


class AnalyzeRequest(BaseModel):
    sql: str
    dsn: Optional[str] = None
    verify: bool = False
    allow_dml: bool = False
    min_rows: int = Field(10_000, ge=1)


@app.get("/api/config")
def config() -> dict:
    return {"default_dsn": DEFAULT_DSN, "custom_dsn": ALLOW_CUSTOM_DSN}


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest) -> dict:  # sync endpoint -> runs in the threadpool
    dsn = req.dsn if (req.dsn and ALLOW_CUSTOM_DSN) else DEFAULT_DSN
    try:
        return analyze_query(dsn, req.sql, req.verify, req.allow_dml, req.min_rows)
    except QueryError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # DB errors: bad SQL, connection refused, timeout...
        raise HTTPException(400, f"{type(e).__name__}: {e}")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
