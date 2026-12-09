import sqlite3

import pytest
from fastapi.testclient import TestClient

from advisor.api import app
from advisor.cli import main
from advisor.demo import create_demo_db
from advisor.errors import friendly_error
from advisor.service import QueryError, analyze_query, get_schema


@pytest.fixture(scope="module")
def demo_dsn(tmp_path_factory):
    return create_demo_db(str(tmp_path_factory.mktemp("d") / "demo.db"), n_orders=20_000)


def test_sqlite_schema(demo_dsn):
    s = get_schema(demo_dsn)
    orders = next(t for t in s["tables"] if t["name"] == "orders")
    assert orders["rows"] == 20_000
    assert [c["name"] for c in orders["columns"]][:2] == ["id", "user_id"]
    assert orders["columns"][0]["pk"] is True


def test_findings_carry_plain_language_help(demo_dsn):
    r = analyze_query(demo_dsn, "SELECT id FROM orders WHERE status = 'refunded'", min_rows=1000)
    help_ = r["findings"][0]["help"]
    assert {"what", "why", "fix", "tradeoff"} <= set(help_)


def test_missing_sqlite_file_is_friendly(tmp_path):
    with pytest.raises(QueryError, match="not found"):
        analyze_query(f"sqlite:///{tmp_path}/nope.db", "SELECT 1")
    assert not (tmp_path / "nope.db").exists()  # must not silently create an empty DB


def test_friendly_messages(demo_dsn):
    with pytest.raises(sqlite3.OperationalError) as e:
        analyze_query(demo_dsn, "SELECT * FROM nope")
    assert "Check the schema panel" in friendly_error(e.value, demo_dsn)
    import psycopg
    with pytest.raises(psycopg.OperationalError) as e:
        psycopg.connect("postgresql://u:secret@127.0.0.1:1/db", connect_timeout=2)
    msg = friendly_error(e.value, "postgresql://u:secret@127.0.0.1:1/db")
    assert "Cannot connect to 127.0.0.1:1" in msg and "secret" not in msg


def test_api_schema_analyze_and_errors(demo_dsn):
    c = TestClient(app)
    assert c.get("/").status_code == 200
    assert any(t["name"] == "users" for t in c.get("/api/schema", params={"dsn": demo_dsn}).json()["tables"])
    ok = c.post("/api/analyze", json={"sql": "SELECT id FROM orders WHERE status='refunded'",
                                      "dsn": demo_dsn, "min_rows": 1000})
    assert ok.status_code == 200 and ok.json()["suggestions"]
    bad = c.post("/api/analyze", json={"sql": "SELECT * FROM nope", "dsn": demo_dsn})
    assert bad.status_code == 400 and "no such table" in bad.json()["detail"].lower()
    gone = c.get("/api/schema", params={"dsn": "sqlite:////tmp/definitely-missing.db"})
    assert gone.status_code == 400 and "not found" in gone.json()["detail"]


def test_demo_command(tmp_path, capsys):
    assert main(["demo", "--path", str(tmp_path / "d.db"), "--orders", "20000"]) == 0
    out = capsys.readouterr().out
    assert "Suggested indexes" in out and "faster" in out


def test_web_command_uses_demo_db_when_pg_unreachable(tmp_path, monkeypatch):
    import uvicorn
    called = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("advisor.cli._pg_reachable", lambda: False)
    monkeypatch.setattr("advisor.demo.ensure_demo_db", lambda: f"sqlite:///{tmp_path / 'demo.db'}")
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, log_level: called.update(host=host, port=port))
    assert main(["web", "--no-browser", "--port", "8123"]) == 0
    assert called == {"host": "127.0.0.1", "port": 8123}


def test_default_dsn_prefers_local_demo_db(tmp_path, monkeypatch):
    from advisor.api import _default_dsn
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert _default_dsn().startswith("postgresql://")
    (tmp_path / "demo.db").write_bytes(b"")
    assert _default_dsn() == f"sqlite:///{tmp_path / 'demo.db'}"


def test_desktop_command_uses_demo_db_when_pg_unreachable(tmp_path, monkeypatch):
    called = {}
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("advisor.cli._pg_reachable", lambda: False)
    monkeypatch.setattr("advisor.demo.ensure_demo_db", lambda: f"sqlite:///{tmp_path / 'demo.db'}")
    monkeypatch.setattr("advisor.desktop.launch_desktop", lambda dsn: called.update(dsn=dsn) or 0)
    assert main(["desktop"]) == 0
    assert called == {"dsn": f"sqlite:///{tmp_path / 'demo.db'}"}


