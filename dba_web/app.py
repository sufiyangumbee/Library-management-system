"""FastAPI backend for the DBA-Agent web app.

Run:  python -m uvicorn dba_web.app:app --reload
Auth: cookie sessions against the users table (demo accounts in dba_web.db.seed_users).
All designer endpoints require a logged-in user; the LLM-backed generation endpoints
return 503 when no LLM is configured (everything else, including the demo, still works).
"""
import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from dba_agent.errors import LLMError

from . import db as dbm
from . import demo
from .db import STAGES, connect, dumps, init_db, loads, now_iso, one, q
from .services import LLMUnavailable, get_llm_client
from .services import ambiguity as amb_svc
from .services import artifacts, rules as rules_svc
from .services import design as design_svc

STATIC_DIR = dbm.PROJECT_ROOT / "dba_web" / "static"

@asynccontextmanager
async def lifespan(app):
    init_db()
    demo.build_demo_db()
    yield


app = FastAPI(title="Library Management System", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def _no_cache(request, call_next):
    """No caching: the static SPA files are edited during development, and stale
    modules in the browser cache are a recurring source of confusion."""
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# ------------------------------------------------------------------ auth
def _current_user(request: Request):
    token = request.cookies.get("dba_token")
    if not token:
        raise HTTPException(401, "Not logged in.")
    with connect() as conn:
        row = one(conn, """
            SELECT u.id, u.username, u.role, u.display_name, u.member_id
            FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ?""", (token,))
    if not row:
        raise HTTPException(401, "Session expired. Log in again.")
    return row


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: LoginIn, response: Response):
    with connect() as conn:
        user = one(conn, "SELECT * FROM users WHERE username = ?", (body.username.strip().lower(),))
        if not user or not dbm.check_password(body.password, user["password_hash"]):
            raise HTTPException(401, "Wrong username or password.")
        token = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?,?,?)",
                     (token, user["id"], now_iso()))
    response.set_cookie("dba_token", token, httponly=True, samesite="lax")
    return {"username": user["username"], "role": user["role"], "display_name": user["display_name"]}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get("dba_token")
    if token:
        with connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
    response.delete_cookie("dba_token")
    return {"ok": True}


@app.get("/api/me")
def me(user=Depends(_current_user)):
    return user


# ------------------------------------------------------------------ projects
class ProjectIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    domain: str = ""
    primary_entity: str = ""
    constraint_rule: str = ""
    advanced_feature: str = ""
    security: str = ""
    reporting: str = ""
    common_tasks: str = ""
    target_dbms: str = "postgresql"


def _project_or_404(conn, pid):
    p = one(conn, "SELECT * FROM projects WHERE id = ?", (pid,))
    if not p:
        raise HTTPException(404, "Unknown project.")
    return p


@app.get("/api/projects")
def list_projects(user=Depends(_current_user)):
    with connect() as conn:
        return q(conn, "SELECT id, name, domain, stage, target_dbms, created_at, updated_at "
                       "FROM projects ORDER BY updated_at DESC")


@app.post("/api/projects", status_code=201)
def create_project(body: ProjectIn, user=Depends(_current_user)):
    if body.target_dbms not in ("postgresql", "mysql_mariadb", "sqlite", "sql_server"):
        raise HTTPException(400, "Unknown target_dbms.")
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO projects (name, domain, primary_entity, constraint_rule, advanced_feature,
                                     security, reporting, common_tasks, target_dbms, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (body.name, body.domain, body.primary_entity, body.constraint_rule, body.advanced_feature,
             body.security, body.reporting, body.common_tasks, body.target_dbms, now_iso(), now_iso()))
        return _project_or_404(conn, cur.lastrowid)


@app.get("/api/projects/{pid}")
def get_project(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        return _project_or_404(conn, pid)


@app.patch("/api/projects/{pid}")
def update_project(pid: int, body: ProjectIn, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        conn.execute(
            """UPDATE projects SET name=?, domain=?, primary_entity=?, constraint_rule=?, advanced_feature=?,
               security=?, reporting=?, common_tasks=?, target_dbms=?, updated_at=? WHERE id=?""",
            (body.name, body.domain, body.primary_entity, body.constraint_rule, body.advanced_feature,
             body.security, body.reporting, body.common_tasks, body.target_dbms, now_iso(), pid))
        return _project_or_404(conn, pid)


@app.post("/api/projects/{pid}/advance")
def advance_stage(pid: int, user=Depends(_current_user)):
    """Move a project to the next stage in the pipeline (definition .. sql)."""
    with connect() as conn:
        p = _project_or_404(conn, pid)
        i = STAGES.index(p["stage"])
        if i >= len(STAGES) - 1:
            raise HTTPException(400, "Already at the final stage.")
        conn.execute("UPDATE projects SET stage = ?, updated_at = ? WHERE id = ?",
                     (STAGES[i + 1], now_iso(), pid))
        return _project_or_404(conn, pid)


# ------------------------------------------------------------------ rules
def _require_client():
    try:
        return get_llm_client()
    except LLMUnavailable as e:
        raise HTTPException(503, f"LLM not configured: {e}")


def _llm_call(fn, *args):
    """Run an LLM-backed service function; map dba_agent errors to HTTP."""
    try:
        return fn(*args, client=_require_client())
    except LLMError as e:
        raise HTTPException(502, f"The model call failed: {e}")


@app.get("/api/projects/{pid}/rules")
def list_rules(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        rows = q(conn, "SELECT * FROM business_rules WHERE project_id = ? ORDER BY rule_id", (pid,))
    for r in rows:
        for k in ("er_components", "affected", "mechanisms"):
            r[k] = loads(r[k], [])
    return rows


@app.post("/api/projects/{pid}/rules/generate")
def generate_rules(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        p = _project_or_404(conn, pid)
    rules = _llm_call(rules_svc.generate_rules, p)
    run_no = (max([r["run_no"] for r in list_rules(pid)] or [0])) + 1
    with connect() as conn:
        for r in rules:
            conn.execute(
                """INSERT INTO business_rules
                   (project_id, rule_id, classification, statement, source, purpose,
                    er_components, affected, mechanisms, influence, status, origin, run_no,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'proposed','ai',?,?,?)""",
                (pid, r["rule_id"], r["classification"], r["statement"], r["source"], r["purpose"],
                 dumps(r["er_components"]), dumps(r["affected"]), dumps(r["mechanisms"]), r["influence"],
                 run_no, now_iso(), now_iso()))
            _history(conn, pid, r["rule_id"], "created", None, r, actor="ai")
    return list_rules(pid)


class RulePatch(BaseModel):
    statement: str | None = None
    classification: str | None = None
    purpose: str | None = None


@app.patch("/api/projects/{pid}/rules/{rule_id}")
def edit_rule(pid: int, rule_id: str, body: RulePatch, user=Depends(_current_user)):
    with connect() as conn:
        row = one(conn, "SELECT * FROM business_rules WHERE project_id = ? AND rule_id = ?", (pid, rule_id))
        if not row:
            raise HTTPException(404, "Unknown rule.")
        before = dict(row)
        stmt = (body.statement or row["statement"]).strip()
        cls = (body.classification or row["classification"]).upper()
        if cls not in rules_svc.CLASSIFICATIONS:
            raise HTTPException(400, f"classification must be one of {rules_svc.CLASSIFICATIONS}")
        if len(stmt) < 8:
            raise HTTPException(400, "statement is too short.")
        conn.execute("UPDATE business_rules SET statement=?, classification=?, purpose=?, updated_at=? WHERE id=?",
                     (stmt, cls, body.purpose if body.purpose is not None else row["purpose"], now_iso(), row["id"]))
        after = one(conn, "SELECT * FROM business_rules WHERE id = ?", (row["id"],))
        _history(conn, pid, rule_id, "edited", before, after)
        return after


@app.post("/api/projects/{pid}/rules/{rule_id}/status")
def set_rule_status(pid: int, rule_id: str, body: dict, user=Depends(_current_user)):
    status = str(body.get("status") or "")
    if status not in ("proposed", "approved", "rejected"):
        raise HTTPException(400, "status must be proposed|approved|rejected.")
    with connect() as conn:
        row = one(conn, "SELECT * FROM business_rules WHERE project_id = ? AND rule_id = ?", (pid, rule_id))
        if not row:
            raise HTTPException(404, "Unknown rule.")
        conn.execute("UPDATE business_rules SET status=?, updated_at=? WHERE id=?",
                     (status, now_iso(), row["id"]))
        _history(conn, pid, rule_id, status, row, {**row, "status": status})
        return one(conn, "SELECT * FROM business_rules WHERE id = ?", (row["id"],))


@app.get("/api/projects/{pid}/rules/history")
def rule_history(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        return q(conn, "SELECT rule_id, action, actor, created_at FROM rule_history "
                       "WHERE project_id = ? ORDER BY id DESC LIMIT 100", (pid,))


def _history(conn, pid, rule_id, action, before, after, actor="user"):
    conn.execute("INSERT INTO rule_history (project_id, rule_id, action, before, after, actor, created_at) "
                 "VALUES (?,?,?,?,?,?,?)",
                 (pid, rule_id, action,
                  dumps(before) if before is not None else None,
                  dumps(after) if after is not None else None, actor, now_iso()))


# ------------------------------------------------------------------ ambiguities
def _amb_row(r):
    r["interpretations"] = loads(r["interpretations"], [])
    return r


@app.get("/api/projects/{pid}/ambiguities")
def list_ambiguities(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        return [_amb_row(r) for r in
                q(conn, "SELECT * FROM ambiguities WHERE project_id = ? ORDER BY run_no, code", (pid,))]


@app.post("/api/projects/{pid}/ambiguities/generate", status_code=201)
def generate_ambiguities(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        p = _project_or_404(conn, pid)
        rules = q(conn, "SELECT * FROM business_rules WHERE project_id = ? AND status != 'rejected' "
                        "ORDER BY rule_id", (pid,))
        for r in rules:
            r["affected"] = loads(r["affected"], [])
        run_no = (one(conn, "SELECT MAX(run_no) m FROM ambiguities WHERE project_id = ?", (pid,))["m"] or 0) + 1
    ambs = _llm_call(amb_svc.generate_ambiguities, p, rules)
    with connect() as conn:
        for a in ambs:
            conn.execute(
                """INSERT INTO ambiguities (project_id, run_no, code, issue, explanation, interpretations,
                                            suggestion, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (pid, run_no, a["code"], a["issue"], a["explanation"], dumps(a["interpretations"]),
                 a["suggestion"], now_iso()))
    return list_ambiguities(pid)


class ResolveIn(BaseModel):
    kind: str                        # interpretation | clarification | rejected
    resolution: str                  # chosen interpretation text or free clarification


@app.post("/api/projects/{pid}/ambiguities/{code}/resolve")
def resolve_ambiguity(pid: int, code: str, body: ResolveIn, user=Depends(_current_user)):
    if body.kind not in ("interpretation", "clarification", "rejected"):
        raise HTTPException(400, "kind must be interpretation|clarification|rejected.")
    if body.kind != "rejected" and not body.resolution.strip():
        raise HTTPException(400, "resolution text is required.")
    with connect() as conn:
        row = one(conn, "SELECT * FROM ambiguities WHERE project_id = ? AND code = ?", (pid, code))
        if not row:
            raise HTTPException(404, "Unknown ambiguity.")
        status = "resolved" if body.kind != "rejected" else "rejected"
        conn.execute("UPDATE ambiguities SET status=?, resolution=?, resolution_kind=?, resolved_at=? WHERE id=?",
                     (status, body.resolution.strip(), body.kind, now_iso(), row["id"]))
        new_rule = None
        if status == "resolved":
            # the chosen interpretation becomes a clarification-sourced business rule
            # (the assignment: 'the selected interpretation must update the relevant business rules')
            nums = [int(r["rule_id"].split("-")[1]) for r in
                    q(conn, "SELECT rule_id FROM business_rules WHERE project_id = ?", (pid,))
                    if r["rule_id"].startswith("BR-") and r["rule_id"].split("-")[1].isdigit()]
            rid = f"BR-{max(nums or [0]) + 1:02d}"
            stmt = f"{row['issue']}: {body.resolution.strip()}"
            conn.execute(
                """INSERT INTO business_rules
                   (project_id, rule_id, classification, statement, source, purpose,
                    er_components, affected, mechanisms, influence, status, origin, run_no,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,'', '[]','[]','[]','', 'approved', 'user', ?, ?, ?)""",
                (pid, rid, "O", stmt, "clarification", row["run_no"], now_iso(), now_iso()))
            new_rule = one(conn, "SELECT * FROM business_rules WHERE project_id = ? AND rule_id = ?",
                           (pid, rid))
            _history(conn, pid, rid, "clarified", None, new_rule, actor="user")
        out = _amb_row(one(conn, "SELECT * FROM ambiguities WHERE id = ?", (row["id"],)))
        out["new_rule"] = new_rule
        return out


# ------------------------------------------------------------------ design / artifacts
def _latest_design(conn, pid, required=True):
    row = one(conn, "SELECT * FROM designs WHERE project_id = ? ORDER BY version DESC LIMIT 1", (pid,))
    if not row and required:
        raise HTTPException(404, "No design generated yet.")
    return row


@app.get("/api/projects/{pid}/design")
def get_design(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        row = _latest_design(conn, pid, required=False)
        if not row:
            return {"design": None}
        return {"version": row["version"], "approved": bool(row["approved"]), "source": row["source"],
                "created_at": row["created_at"], "design": loads(row["design"], {})}


@app.post("/api/projects/{pid}/design/generate", status_code=201)
def generate_design(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        p = _project_or_404(conn, pid)
        rules = q(conn, "SELECT * FROM business_rules WHERE project_id = ? AND status = 'approved' "
                        "ORDER BY rule_id", (pid,))
        if not rules:
            raise HTTPException(400, "Approve at least one business rule first.")
        for r in rules:
            r["affected"] = loads(r["affected"], [])
        resolutions = [_amb_row(r) for r in
                       q(conn, "SELECT * FROM ambiguities WHERE project_id = ? AND status = 'resolved'", (pid,))]
        version = (one(conn, "SELECT MAX(version) v FROM designs WHERE project_id = ?", (pid,))["v"] or 0) + 1
    design = _llm_call(design_svc.generate_design, p, rules, resolutions)
    with connect() as conn:
        conn.execute("INSERT INTO designs (project_id, version, design, source, created_at) VALUES (?,?,?,'ai',?)",
                     (pid, version, dumps(design), now_iso()))
    return {"version": version, "design": design}


@app.post("/api/projects/{pid}/design/demo", status_code=201)
def load_demo_design(pid: int, user=Depends(_current_user)):
    """Load the built-in Library Management design (no LLM needed) - for trying the later stages."""
    design = demo.library_design()
    with connect() as conn:
        p = _project_or_404(conn, pid)
        design = demo.library_design(p["target_dbms"])
        version = (one(conn, "SELECT MAX(version) v FROM designs WHERE project_id = ?", (pid,))["v"] or 0) + 1
        conn.execute("INSERT INTO designs (project_id, version, design, source, created_at) VALUES (?,?,?,'demo',?)",
                     (pid, version, dumps(design), now_iso()))
    return {"version": version, "design": design}


@app.post("/api/projects/{pid}/design/approve")
def approve_design(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        row = _latest_design(conn, pid)
        conn.execute("UPDATE designs SET approved = 1 WHERE id = ?", (row["id"],))
        return {"version": row["version"], "approved": True}


@app.get("/api/projects/{pid}/normalization")
def get_normalization(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        row = _latest_design(conn, pid)
    return artifacts.normalization_report(loads(row["design"], {}))


@app.get("/api/projects/{pid}/rationale")
def get_rationale(pid: int, user=Depends(_current_user)):
    """Stage 3: relational schema presentation with per-table/per-relationship explanations."""
    from .services import rationale as rationale_svc
    with connect() as conn:
        _project_or_404(conn, pid)
        row = _latest_design(conn, pid)
    return rationale_svc.schema_rationale(loads(row["design"], {}))


@app.get("/api/projects/{pid}/walkthrough")
def get_walkthrough(pid: int, user=Depends(_current_user)):
    """Stage 4: the 0NF -> 3NF normalization walkthrough rooted at the project's primary entity."""
    from .services import walkthrough as wt_svc
    with connect() as conn:
        p = _project_or_404(conn, pid)
        row = _latest_design(conn, pid)
    root = (p.get("primary_entity") or "").strip().lower().replace(" ", "_")
    # accept singular/plural and match against entity ids
    design = loads(row["design"], {})
    ids = [e["id"] for e in design.get("conceptual", {}).get("entities", [])]
    if root not in ids:
        root = next((i for i in ids if root.rstrip("s") == i or root == i + "s"), None)
    return wt_svc.walkthrough(design, root)


@app.get("/api/projects/{pid}/erd")
def get_erd(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        row = _latest_design(conn, pid)
    return design_svc.erd_layout(loads(row["design"], {}))


@app.get("/api/projects/{pid}/sql")
def get_sql(pid: int, user=Depends(_current_user)):
    with connect() as conn:
        _project_or_404(conn, pid)
        row = _latest_design(conn, pid)
        if not row["approved"]:
            raise HTTPException(400, "Approve the design before generating SQL.")
        design = loads(row["design"], {})
        cached = one(conn, "SELECT payload FROM stage_artifacts WHERE project_id = ? AND kind = 'sql' "
                           "AND version = ?", (pid, row["version"]))
    if cached:
        return loads(cached["payload"], {})
    out = artifacts.sql_artifacts(design)
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO stage_artifacts (project_id, kind, version, payload, created_at) "
                     "VALUES (?,?,?,?,?)", (pid, "sql", row["version"], dumps(out), now_iso()))
    return out


# ------------------------------------------------------------------ demo library
@app.get("/api/demo/books")
def demo_books(user=Depends(_current_user)):
    with demo.connect() as conn:
        return demo.list_books(conn)


def _require_librarian(user):
    if user["role"] != "librarian":
        raise HTTPException(403, "Librarians only: only librarians can add/remove books and manage copies.")
    return user


class BookIn(BaseModel):
    isbn: str
    title: str
    published_year: int | None = None
    category_id: int | None = None
    author_ids: list[int] = []


@app.post("/api/demo/books", status_code=201)
def demo_add_book(body: BookIn, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            book_id = demo.add_book(conn, body.isbn, body.title, body.published_year,
                                    body.category_id, body.author_ids)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"book_id": book_id}


@app.delete("/api/demo/books/{book_id}")
def demo_remove_book(book_id: int, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            demo.remove_book(conn, book_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}


@app.post("/api/demo/books/{book_id}/copies", status_code=201)
def demo_add_copy(book_id: int, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            return {"copy_id": demo.add_copy(conn, book_id)}
        except ValueError as e:
            raise HTTPException(400, str(e))


@app.patch("/api/demo/copies/{copy_id}")
def demo_set_copy(copy_id: int, body: dict, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            demo.set_copy_status(conn, copy_id, str(body.get("status") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}


@app.get("/api/demo/fines")
def demo_fines(user=Depends(_current_user)):
    with demo.connect() as conn:
        # members see only their own fines; librarians see everything
        member_id = None if user["role"] == "librarian" else user["member_id"]
        return demo.list_fines(conn, member_id)


class FineIn(BaseModel):
    member_id: int
    amount: float
    loan_id: int | None = None


@app.post("/api/demo/fines", status_code=201)
def demo_assess_fine(body: FineIn, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            return {"fine_id": demo.assess_fine(conn, body.member_id, body.amount, body.loan_id)}
        except ValueError as e:
            raise HTTPException(400, str(e))


@app.post("/api/demo/fines/{fine_id}/pay")
def demo_pay_fine(fine_id: int, user=Depends(_current_user)):
    with demo.connect() as conn:
        row = conn.execute("SELECT member_id FROM fines WHERE fine_id = ?", (fine_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown fine.")
        if user["role"] != "librarian" and user["member_id"] != row["member_id"]:
            raise HTTPException(403, "You can only pay your own fines.")
        try:
            demo.pay_fine(conn, fine_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}


@app.get("/api/demo/reports/most-borrowed")
def demo_most_borrowed(user=Depends(_current_user)):
    with demo.connect() as conn:
        return demo.most_borrowed(conn)


@app.get("/api/demo/reports/most-borrowed-categories")
def demo_most_borrowed_categories(month: str | None = None, user=Depends(_current_user)):
    """Advanced feature (stored procedure): monthly most-borrowed categories. month = YYYY-MM."""
    if month and len(month) != 7:
        raise HTTPException(400, "month must be YYYY-MM.")
    with demo.connect() as conn:
        return demo.most_borrowed_categories(conn, month)


@app.get("/api/demo/members")
def demo_members(user=Depends(_current_user)):
    with demo.connect() as conn:
        return demo.list_members(conn)


class MemberIn(BaseModel):
    full_name: str
    email: str


@app.post("/api/demo/members", status_code=201)
def demo_add_member(body: MemberIn, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            return {"member_id": demo.add_member(conn, body.full_name, body.email)}
        except ValueError as e:
            raise HTTPException(400, str(e))


@app.delete("/api/demo/members/{member_id}")
def demo_remove_member(member_id: int, user=Depends(_current_user)):
    _require_librarian(user)
    with demo.connect() as conn:
        try:
            demo.remove_member(conn, member_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}


@app.get("/api/demo/loans")
def demo_loans(open_only: bool = False, user=Depends(_current_user)):
    with demo.connect() as conn:
        return demo.list_loans(conn, open_only)


class BorrowIn(BaseModel):
    book_id: int
    member_id: int
    loan_date: str
    due_date: str


@app.post("/api/demo/loans", status_code=201)
def demo_borrow(body: BorrowIn, user=Depends(_current_user)):
    with demo.connect() as conn:
        try:
            loan_id = demo.borrow(conn, body.book_id, body.member_id, body.loan_date, body.due_date)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"loan_id": loan_id}


@app.post("/api/demo/loans/{loan_id}/return")
def demo_return(loan_id: int, body: dict, user=Depends(_current_user)):
    return_date = str(body.get("return_date") or "").strip()
    if not return_date:
        raise HTTPException(400, "return_date is required (YYYY-MM-DD).")
    with demo.connect() as conn:
        try:
            demo.return_loan(conn, loan_id, return_date)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}


# ------------------------------------------------------------------ static frontend
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
