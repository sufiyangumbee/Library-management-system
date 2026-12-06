"""SQLite persistence for the web application.

One database file (default web_data/dba_web.db, override with DBA_WEB_DB).
All stage output (business rules, ambiguities, designs, normalization
walkthroughs, ERD layouts, SQL artifacts) is stored here so a user can close
the browser and return to a project later. Connections are short-lived and
guarded by a lock so the app behaves under uvicorn's threadpool.
"""
import json
import os
import sqlite3
import threading
from pathlib import Path

from dba_agent.state import now_iso

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "web_data" / "dba_web.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    domain          TEXT NOT NULL,
    primary_entity  TEXT NOT NULL DEFAULT '',
    constraint_rule TEXT NOT NULL DEFAULT '',
    advanced_feature TEXT NOT NULL DEFAULT '',
    security        TEXT NOT NULL DEFAULT '',
    reporting       TEXT NOT NULL DEFAULT '',
    common_tasks    TEXT NOT NULL DEFAULT '',
    target_dbms     TEXT NOT NULL DEFAULT 'postgresql',
    stage           TEXT NOT NULL DEFAULT 'definition',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS business_rules (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    rule_id      TEXT NOT NULL,               -- display id: BR-01, BR-02, ...
    classification TEXT NOT NULL,             -- S | O | T | Y
    statement    TEXT NOT NULL,
    source       TEXT NOT NULL,               -- explicit | inferred | clarification
    purpose      TEXT NOT NULL DEFAULT '',
    er_components TEXT NOT NULL DEFAULT '[]', -- JSON list of E | R | A | C
    affected     TEXT NOT NULL DEFAULT '[]',  -- JSON list of entity/relationship names
    mechanisms   TEXT NOT NULL DEFAULT '[]',  -- JSON list of mechanism ids
    influence    TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'proposed',  -- proposed | approved | rejected
    origin       TEXT NOT NULL DEFAULT 'ai',        -- ai | user
    run_no       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    UNIQUE (project_id, rule_id)
);

CREATE TABLE IF NOT EXISTS ambiguities (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id      INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_no          INTEGER NOT NULL,
    code            TEXT NOT NULL,            -- AMB-01, ...
    issue           TEXT NOT NULL,
    explanation     TEXT NOT NULL DEFAULT '',
    interpretations TEXT NOT NULL DEFAULT '[]', -- JSON [{key, text, consequences}]
    suggestion      TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'open',   -- open | resolved | rejected
    resolution      TEXT NOT NULL DEFAULT '',       -- chosen interpretation / clarification text
    resolution_kind TEXT NOT NULL DEFAULT '',       -- interpretation | clarification | rejected | approved
    created_at      TEXT NOT NULL,
    resolved_at     TEXT
);

CREATE TABLE IF NOT EXISTS rule_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    rule_id    TEXT NOT NULL,
    action     TEXT NOT NULL,                 -- created | edited | approved | rejected | clarified
    before     TEXT,                          -- JSON snapshot or NULL
    after      TEXT,                          -- JSON snapshot or NULL
    actor      TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS designs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version    INTEGER NOT NULL,
    design     TEXT NOT NULL,                 -- canonical design JSON (dba_agent design_model)
    approved   INTEGER NOT NULL DEFAULT 0,
    source     TEXT NOT NULL DEFAULT 'ai',    -- ai | demo | edit
    created_at TEXT NOT NULL,
    UNIQUE (project_id, version)
);

CREATE TABLE IF NOT EXISTS stage_artifacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,                 -- normalization | sql
    version    INTEGER NOT NULL,              -- design version the artifact belongs to
    payload    TEXT NOT NULL,                 -- JSON
    created_at TEXT NOT NULL,
    UNIQUE (project_id, kind, version)
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL,              -- librarian | member
    display_name  TEXT NOT NULL DEFAULT '',
    member_id     INTEGER                     -- link into the demo library DB (members)
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);
"""

STAGES = ["definition", "rules", "ambiguity", "schema", "normalization", "erd", "sql"]

_lock = threading.Lock()


def db_path():
    return Path(os.environ.get("DBA_WEB_DB") or DEFAULT_DB)


def connect(path=None):
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path=None):
    with _lock, connect(path) as conn:
        conn.executescript(SCHEMA)
    seed_users(path)


def _hash_password(password, salt):
    import hashlib
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 60000).hex()


def make_password_hash(password, salt=None):
    salt = salt or os.urandom(16).hex()
    return f"{salt}${_hash_password(password, salt)}"


def check_password(password, stored):
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return make_password_hash(password, salt) == stored


def seed_users(path=None):
    """Demo accounts (documented in the README): one librarian, one member."""
    with _lock, connect(path) as conn:
        if conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]:
            return
        conn.executemany(
            "INSERT INTO users (username, password_hash, role, display_name, member_id) VALUES (?,?,?,?,?)",
            [
                ("librarian", make_password_hash("librarian123"), "librarian", "Laura Librarian", None),
                ("member", make_password_hash("member123"), "member", "Marty Member", 1),
            ],
        )


def q(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def one(conn, sql, params=()):
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def loads(text, default=None):
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


__all__ = ["STAGES", "connect", "init_db", "q", "one", "dumps", "loads", "now_iso",
           "make_password_hash", "check_password", "db_path"]
