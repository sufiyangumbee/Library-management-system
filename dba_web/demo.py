"""Runnable Library Management demonstration database.

Two things live here:
  - library_design(): a canonical dba_agent design for a small library (used to demo the
    schema/normalization/ERD stages without an LLM, and by the tests);
  - build_demo_db() + query helpers: a SEPARATE SQLite file (web_data/library.db,
    override with DBA_WEB_LIBRARY_DB) holding demo data the web UI lets you browse:
    books, authors, members, loans; borrow/return actions; a 'most borrowed' report.
"""
import os
import sqlite3
from pathlib import Path

from dba_agent.design_model import build_design, validate_design
from dba_agent.state import now_iso

from .db import PROJECT_ROOT

DEFAULT_LIBRARY_DB = PROJECT_ROOT / "web_data" / "library.db"


def library_db_path():
    return Path(os.environ.get("DBA_WEB_LIBRARY_DB") or DEFAULT_LIBRARY_DB)


# ---------------------------------------------------------------- canonical design
def _attr(name, typ="string", required=True, unique=False, **kw):
    return dict({"name": name, "type": typ, "required": required, "unique": unique, "description": name}, **kw)


def _ent(eid, name, attrs, pk, kind="strong", extra_ids=()):
    return {"id": eid, "name": name, "description": f"A {name.lower()} of the library.", "kind": kind,
            "attributes": attrs, "identifiers": [{"attributes": [pk], "primary": True}] + list(extra_ids)}


def _col(name, typ, nullable=False, src=None, identity=False, default=None):
    return {"name": name, "data_type": typ, "nullable": nullable, "identity": identity,
            "source_attribute": src or name, "default": default, "description": ""}


def library_design(dbms_id="sqlite"):
    """Canonical design for the demo library; validated by dba_agent.design_model."""
    from dba_agent.schema_sql import DIALECT_NAMES
    if dbms_id not in DIALECT_NAMES:
        dbms_id = "sqlite"
    # per-dialect type spellings (SQL Server: no TIMESTAMP-as-datetime, no BOOLEAN)
    ts_type = "DATETIME2" if dbms_id == "sql_server" else "TIMESTAMP"
    bool_type = "BIT" if dbms_id == "sql_server" else "BOOLEAN"
    bool_false = "0" if dbms_id == "sql_server" else "FALSE"
    conceptual = {
        "entities": [
            _ent("author", "Author", [_attr("author_id", "integer", unique=True),
                                      _attr("full_name"), _attr("born", "date", required=False)], "author_id"),
            _ent("category", "Category", [_attr("category_id", "integer", unique=True),
                                          _attr("name", unique=True)], "category_id",
                 extra_ids=[{"attributes": ["name"], "primary": False}]),
            _ent("book", "Book", [_attr("book_id", "integer", unique=True), _attr("isbn", unique=True),
                                  _attr("title"), _attr("published_year", "integer", required=False)], "book_id",
                 extra_ids=[{"attributes": ["isbn"], "primary": False}]),
            _ent("copy", "Copy", [_attr("copy_id", "integer", unique=True),
                                  _attr("status", "enum", allowed_values=["available", "lost", "damaged",
                                                                          "withdrawn"])], "copy_id"),
            _ent("member", "Member", [_attr("member_id", "integer", unique=True), _attr("full_name"),
                                      _attr("email", unique=True),
                                      _attr("joined_at", "datetime")], "member_id",
                 extra_ids=[{"attributes": ["email"], "primary": False}]),
            _ent("loan", "Loan", [_attr("loan_id", "integer", unique=True), _attr("loan_date", "date"),
                                  _attr("due_date", "date"), _attr("return_date", "date", required=False)],
                 "loan_id"),
            _ent("fine", "Fine", [_attr("fine_id", "integer", unique=True), _attr("amount", "decimal"),
                                  _attr("paid", "boolean"), _attr("assessed_at", "datetime")], "fine_id"),
        ],
        "relationships": [
            {"id": "author_book", "name": "wrote", "description": "Authors write books.", "identifying": False,
             "participants": [{"entity": "author", "role": "", "cardinality": {"min": 0, "max": "N"}},
                              {"entity": "book", "role": "", "cardinality": {"min": 1, "max": "N"}}],
             "attributes": []},
            {"id": "book_category", "name": "is categorized as", "description": "Every book has one category.",
             "identifying": False,
             "participants": [{"entity": "book", "role": "", "cardinality": {"min": 0, "max": "N"}},
                              {"entity": "category", "role": "", "cardinality": {"min": 1, "max": "1"}}],
             "attributes": []},
            {"id": "book_copy", "name": "is stocked as", "description": "A book is stocked as physical copies.",
             "identifying": False,
             "participants": [{"entity": "book", "role": "", "cardinality": {"min": 1, "max": 1}},
                              {"entity": "copy", "role": "", "cardinality": {"min": 0, "max": "N"}}],
             "attributes": []},
            {"id": "copy_loan", "name": "is lent as", "description": "A copy may be loaned many times.",
             "identifying": False,
             "participants": [{"entity": "copy", "role": "", "cardinality": {"min": 1, "max": 1}},
                              {"entity": "loan", "role": "", "cardinality": {"min": 0, "max": "N"}}],
             "attributes": []},
            {"id": "member_loan", "name": "borrows", "description": "A member borrows copies.",
             "identifying": False,
             "participants": [{"entity": "member", "role": "", "cardinality": {"min": 1, "max": 1}},
                              {"entity": "loan", "role": "", "cardinality": {"min": 0, "max": "N"}}],
             "attributes": []},
            {"id": "member_fine", "name": "owes", "description": "Fines are assessed to members.",
             "identifying": False,
             "participants": [{"entity": "member", "role": "", "cardinality": {"min": 1, "max": 1}},
                              {"entity": "fine", "role": "", "cardinality": {"min": 0, "max": "N"}}],
             "attributes": []},
            {"id": "loan_fine", "name": "incurs", "description": "An overdue loan may incur a fine.",
             "identifying": False,
             "participants": [{"entity": "loan", "role": "", "cardinality": {"min": 0, "max": 1}},
                              {"entity": "fine", "role": "", "cardinality": {"min": 0, "max": "N"}}],
             "attributes": []},
        ],
        "business_rules": [
            {"id": "due_after_loan", "description": "Due date must be after the loan date.",
             "source": "requirement", "applies_to": ["loan"]},
            {"id": "return_not_before_loan", "description": "A return date, when present, cannot precede the loan date.",
             "source": "requirement", "applies_to": ["loan"]},
            {"id": "member_email_unique", "description": "Member e-mail addresses are unique.",
             "source": "requirement", "applies_to": ["member"]},
            {"id": "unpaid_fines_block_borrowing",
             "description": "Members with unpaid fines cannot borrow.",
             "source": "requirement", "applies_to": ["member_loan", "fine"]},
            {"id": "positive_fine_amount", "description": "A fine amount must be positive.",
             "source": "requirement", "applies_to": ["fine"]},
            {"id": "copy_status_values", "description": "Copy status is available, lost, damaged or withdrawn.",
             "source": "requirement", "applies_to": ["copy"]},
            {"id": "librarians_manage_catalogue",
             "description": "Only librarians can add/remove books and manage copies.",
             "source": "requirement", "applies_to": ["book", "copy"]},
        ],
        "assumptions": [{"id": "A1", "text": "Loans are made against individual copies of a book.",
                         "rationale": "Stated in the brief (librarians manage copies).", "related_to": ["loan"]}],
        "open_questions": [{"id": "Q1", "text": "Are reservation queues needed?",
                            "impact": "Would add a reservation entity between member and book."}],
    }
    def _fk(name, cols, ref, rcols, rel, od="NO ACTION", ou="CASCADE"):
        return {"name": name, "columns": cols, "ref_table": ref, "ref_columns": rcols, "on_delete": od,
                "on_update": ou, "relationship": rel}

    def _t(name, src, cols, pk, **kw):
        t = {"name": name, "description": "", "source": src, "columns": cols, "primary_key": pk,
             "primary_key_name": f"pk_{name}", "foreign_keys": [], "unique_constraints": [],
             "check_constraints": [], "indexes": []}
        t.update(kw)
        return t

    e = lambda i: {"type": "entity", "id": i}
    fd = lambda t, d, dep: {"table": t, "determinant": d, "dependent": dep, "note": ""}
    physical = {
        "tables": [
            _t("author", e("author"), [_col("author_id", "INTEGER", identity=True),
                                       _col("full_name", "VARCHAR(80)"),
                                       _col("born", "DATE", nullable=True)], ["author_id"]),
            _t("category", e("category"), [_col("category_id", "INTEGER", identity=True),
                                           _col("name", "VARCHAR(60)")], ["category_id"],
               unique_constraints=[{"name": "uq_category_name", "columns": ["name"]}]),
            _t("book", e("book"), [_col("book_id", "INTEGER", identity=True), _col("isbn", "VARCHAR(20)"),
                                   _col("title", "VARCHAR(200)"), _col("published_year", "INTEGER", nullable=True),
                                   _col("category_id", "INTEGER", src="")],
               ["book_id"],
               foreign_keys=[_fk("fk_book_category", ["category_id"], "category", ["category_id"],
                                 "book_category", "NO ACTION")],
               unique_constraints=[{"name": "uq_book_isbn", "columns": ["isbn"]}],
               check_constraints=[{"name": "ck_book_year", "expression": "published_year BETWEEN 1450 AND 2100",
                                   "description": "Plausible publication year."}]),
            _t("book_author", {"type": "relationship", "id": "author_book"},
               [_col("book_id", "INTEGER", src=""), _col("author_id", "INTEGER", src="")],
               ["book_id", "author_id"],
               foreign_keys=[_fk("fk_ba_book", ["book_id"], "book", ["book_id"], "author_book", "CASCADE"),
                             _fk("fk_ba_author", ["author_id"], "author", ["author_id"], "author_book", "CASCADE")]),
            _t("copy", e("copy"), [_col("copy_id", "INTEGER", identity=True),
                                   _col("book_id", "INTEGER", src=""),
                                   _col("status", "VARCHAR(10)", default="'available'")], ["copy_id"],
               foreign_keys=[_fk("fk_copy_book", ["book_id"], "book", ["book_id"], "book_copy", "CASCADE")],
               check_constraints=[{"name": "ck_copy_status",
                                   "expression": "status IN ('available','lost','damaged','withdrawn')",
                                   "description": "copy_status_values."}],
               indexes=[{"name": "ix_copy_book", "columns": ["book_id"], "unique": False,
                         "purpose": "list copies of a book"}]),
            _t("member", e("member"), [_col("member_id", "INTEGER", identity=True),
                                       _col("full_name", "VARCHAR(80)"), _col("email", "VARCHAR(120)"),
                                       _col("joined_at", ts_type)], ["member_id"],
               unique_constraints=[{"name": "uq_member_email", "columns": ["email"]}]),
            _t("loan", e("loan"), [_col("loan_id", "INTEGER", identity=True),
                                   _col("copy_id", "INTEGER", src=""), _col("member_id", "INTEGER", src=""),
                                   _col("loan_date", "DATE"), _col("due_date", "DATE"),
                                   _col("return_date", "DATE", nullable=True)], ["loan_id"],
               foreign_keys=[_fk("fk_loan_copy", ["copy_id"], "copy", ["copy_id"], "copy_loan"),
                             _fk("fk_loan_member", ["member_id"], "member", ["member_id"], "member_loan")],
               check_constraints=[
                   {"name": "ck_loan_due_after_loan", "expression": "due_date > loan_date",
                    "description": "due_after_loan."},
                   {"name": "ck_loan_return_not_before_loan",
                    "expression": "return_date IS NULL OR return_date >= loan_date",
                    "description": "return_not_before_loan."}],
               indexes=[{"name": "ix_loan_member", "columns": ["member_id"], "unique": False,
                         "purpose": "list loans of a member"},
                        {"name": "ix_loan_copy", "columns": ["copy_id"], "unique": False,
                         "purpose": "loan history of a copy"}]),
            _t("fine", e("fine"), [_col("fine_id", "INTEGER", identity=True),
                                   _col("member_id", "INTEGER", src=""),
                                   _col("loan_id", "INTEGER", nullable=True, src=""),
                                   _col("amount", "NUMERIC(8,2)"), _col("paid", bool_type, default=bool_false),
                                   _col("assessed_at", ts_type)], ["fine_id"],
               foreign_keys=[_fk("fk_fine_member", ["member_id"], "member", ["member_id"], "member_fine",
                                 "NO ACTION", "NO ACTION"),
                             _fk("fk_fine_loan", ["loan_id"], "loan", ["loan_id"], "loan_fine", "SET NULL",
                                 "NO ACTION")],
               check_constraints=[{"name": "ck_fine_positive", "expression": "amount > 0",
                                   "description": "positive_fine_amount."}],
               indexes=[{"name": "ix_fine_member_unpaid", "columns": ["member_id"], "unique": False,
                         "purpose": "unpaid-fines lookup when borrowing"}]),
        ],
        "functional_dependencies": [
            fd("author", ["author_id"], ["full_name", "born"]),
            fd("category", ["category_id"], ["name"]),
            fd("category", ["name"], ["category_id"]),
            fd("book", ["book_id"], ["isbn", "title", "published_year", "category_id"]),
            fd("book", ["isbn"], ["book_id"]),
            fd("copy", ["copy_id"], ["book_id", "status"]),
            fd("member", ["member_id"], ["full_name", "email", "joined_at"]),
            fd("member", ["email"], ["member_id"]),
            fd("loan", ["loan_id"], ["copy_id", "member_id", "loan_date", "due_date", "return_date"]),
            fd("fine", ["fine_id"], ["member_id", "loan_id", "amount", "paid", "assessed_at"]),
        ],
        "denormalizations": [],
        "business_rule_enforcement": [
            {"rule_id": "due_after_loan", "mechanism": "schema", "implemented_by": ["ck_loan_due_after_loan"]},
            {"rule_id": "return_not_before_loan", "mechanism": "schema",
             "implemented_by": ["ck_loan_return_not_before_loan"]},
            {"rule_id": "member_email_unique", "mechanism": "schema", "implemented_by": ["uq_member_email"]},
            {"rule_id": "unpaid_fines_block_borrowing", "mechanism": "application", "implemented_by": [],
             "note": "Checked in borrow(): a member with SUM(unpaid fines) > 0 is refused; "
                     "enforceable as a BEFORE INSERT trigger on loan on PostgreSQL."},
            {"rule_id": "positive_fine_amount", "mechanism": "schema", "implemented_by": ["ck_fine_positive"]},
            {"rule_id": "copy_status_values", "mechanism": "schema", "implemented_by": ["ck_copy_status"]},
            {"rule_id": "librarians_manage_catalogue", "mechanism": "application", "implemented_by": [],
             "note": "Role-based: only librarian accounts may call the book/copy endpoints "
                     "(GRANT on PostgreSQL mirrors this)."},
        ],
        "assumptions": [{"id": "T1", "text": "Surrogate integer keys are generated by the DBMS.",
                         "rationale": "Simplicity."}],
    }
    for t in physical["tables"]:
        for c in t["columns"]:
            if c["source_attribute"] == "":
                c["source_attribute"] = None
    enforce = {"due_after_loan": ["ck_loan_due_after_loan"],
               "return_not_before_loan": ["ck_loan_return_not_before_loan"],
               "member_email_unique": ["uq_member_email"],
               "positive_fine_amount": ["ck_fine_positive"],
               "copy_status_values": ["ck_copy_status"]}
    rules = []
    for r in conceptual["business_rules"]:
        if r["id"] in enforce:
            rules.append(dict(r, enforcement={"mechanism": "schema", "implemented_by": enforce[r["id"]],
                                              "note": ""}))
        else:
            note = {"unpaid_fines_block_borrowing":
                    "Checked in borrow(): a member with unpaid fines is refused.",
                    "librarians_manage_catalogue":
                    "Role-based: only librarian accounts may add/remove books or manage copies."}[r["id"]]
            rules.append(dict(r, enforcement={"mechanism": "application", "implemented_by": [],
                                              "note": note}))
    design = build_design("Library Management", {"selected_id": dbms_id, "selected": DIALECT_NAMES[dbms_id]},
                          conceptual, physical, rules, meta={"origin": "demo"})
    return validate_design(design)


# ---------------------------------------------------------------- runnable demo DB
# Physical loan model: loans are made against individual COPIES of a book.
# Business rule (per the project brief): a member with UNPAID fines cannot borrow.
# SQLite has no stored procedures; the "monthly most-borrowed categories" routine is
# implemented as the parametrized query most_borrowed_categories(month) - on PostgreSQL
# the same body becomes the stored procedure sp_most_borrowed_categories(yyyymm).
DEMO_SCHEMA = """
CREATE TABLE IF NOT EXISTS authors (
    author_id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, born TEXT);
CREATE TABLE IF NOT EXISTS categories (
    category_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS books (
    book_id INTEGER PRIMARY KEY, isbn TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    published_year INTEGER CHECK (published_year BETWEEN 1450 AND 2100),
    category_id INTEGER REFERENCES categories(category_id));
CREATE TABLE IF NOT EXISTS book_authors (
    book_id INTEGER NOT NULL REFERENCES books(book_id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES authors(author_id) ON DELETE CASCADE,
    PRIMARY KEY (book_id, author_id));
CREATE TABLE IF NOT EXISTS copies (
    copy_id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(book_id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available','lost','damaged','withdrawn')));
CREATE TABLE IF NOT EXISTS members (
    member_id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
    joined_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS loans (
    loan_id INTEGER PRIMARY KEY,
    copy_id INTEGER NOT NULL REFERENCES copies(copy_id),
    member_id INTEGER NOT NULL REFERENCES members(member_id),
    loan_date TEXT NOT NULL, due_date TEXT NOT NULL, return_date TEXT,
    CHECK (due_date > loan_date),
    CHECK (return_date IS NULL OR return_date >= loan_date));
CREATE TABLE IF NOT EXISTS fines (
    fine_id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(member_id),
    loan_id INTEGER REFERENCES loans(loan_id),
    amount REAL NOT NULL CHECK (amount > 0),
    paid INTEGER NOT NULL DEFAULT 0 CHECK (paid IN (0, 1)),
    assessed_at TEXT NOT NULL);
"""

SEED = {
    "authors": [(1, "Jane Austen", "1775-12-16"), (2, "Ursula K. Le Guin", "1929-10-21"),
                (3, "Jorge Luis Borges", "1899-08-24")],
    "categories": [(1, "Fiction"), (2, "Science Fiction"), (3, "Fantasy")],
    # books: (id, isbn, title, year, category_id)
    "books": [(1, "9780141439518", "Pride and Prejudice", 1813, 1),
              (2, "9780441569595", "The Left Hand of Darkness", 1969, 2),
              (3, "9780802130303", "Ficciones", 1944, 1),
              (4, "9780061120084", "A Wizard of Earthsea", 1968, 3)],
    "book_authors": [(1, 1), (2, 2), (3, 3), (4, 2)],
    # copies: (id, book_id, status)
    "copies": [(1, 1, "available"), (2, 1, "available"), (3, 2, "available"),
               (4, 2, "available"), (5, 3, "available"), (6, 4, "available")],
    "members": [(1, "Marty Member", "marty@example.org", "2024-01-15T09:00:00Z"),
                (2, "Nadia Novel", "nadia@example.org", "2024-03-02T10:30:00Z")],
    # loans: (id, copy_id, member_id, loan_date, due_date, return_date)
    "loans": [(1, 1, 1, "2024-05-01", "2024-05-15", "2024-05-12"),
              (2, 3, 1, "2024-06-01", "2024-06-15", "2024-06-14"),
              (3, 5, 2, "2024-06-03", "2024-06-17", "2024-06-16"),
              (4, 4, 2, "2024-07-01", "2024-07-15", None),
              (5, 3, 1, "2025-01-06", "2025-01-20", "2025-01-18"),
              (6, 6, 2, "2025-01-10", "2025-01-24", "2025-01-22"),
              (7, 2, 1, "2025-01-12", "2025-01-26", None)],
    # fines: (id, member_id, loan_id, amount, paid, assessed_at) - Nadia has an unpaid fine
    "fines": [(1, 2, 3, 4.50, 0, "2024-06-18T00:00:00Z"),
              (2, 1, 5, 2.00, 1, "2025-01-21T00:00:00Z")],
}

_INSERTS = {
    "authors": "INSERT INTO authors VALUES (?,?,?)",
    "categories": "INSERT INTO categories VALUES (?,?)",
    "books": "INSERT INTO books VALUES (?,?,?,?,?)",
    "book_authors": "INSERT INTO book_authors VALUES (?,?)",
    "copies": "INSERT INTO copies VALUES (?,?,?)",
    "members": "INSERT INTO members VALUES (?,?,?,?)",
    "loans": "INSERT INTO loans VALUES (?,?,?,?,?,?)",
    "fines": "INSERT INTO fines VALUES (?,?,?,?,?,?)",
}


def connect(path=None):
    p = Path(path) if path else library_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def build_demo_db(path=None, force=False):
    """Create and seed the demo library DB (idempotent unless force=True).
    An outdated demo database (pre-copies schema) is rebuilt in place (no file deletion,
    so a stale connection on Windows cannot block the rebuild)."""
    p = Path(path) if path else library_db_path()
    with connect(p) as conn:
        tables = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
        outdated = "loans" in tables and "copy_id" not in [
            r["name"] for r in conn.execute("PRAGMA table_info(loans)").fetchall()]
        if force or outdated:
            for t in ("fines", "loans", "copies", "book_authors", "books", "categories",
                      "authors", "members"):
                conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.executescript(DEMO_SCHEMA)
        if conn.execute("SELECT COUNT(*) c FROM books").fetchone()["c"] and not force and not outdated:
            return p
        for table in _INSERTS:
            conn.execute(f"DELETE FROM {table}")
        for table, rows in SEED.items():
            conn.executemany(_INSERTS[table], rows)
    return p


def _rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def list_books(conn):
    rows = _rows(conn, """
        SELECT b.book_id, b.isbn, b.title, b.published_year, c.name AS category,
               (SELECT GROUP_CONCAT(a.full_name, ', ') FROM book_authors ba
                JOIN authors a ON a.author_id = ba.author_id WHERE ba.book_id = b.book_id) AS authors,
               (SELECT COUNT(*) FROM copies cp WHERE cp.book_id = b.book_id) AS copies_total,
               (SELECT COUNT(*) FROM copies cp WHERE cp.book_id = b.book_id AND cp.status = 'available'
                  AND NOT EXISTS(SELECT 1 FROM loans l WHERE l.copy_id = cp.copy_id AND l.return_date IS NULL)
               ) AS copies_available
        FROM books b
        LEFT JOIN categories c ON c.category_id = b.category_id
        ORDER BY b.title""")
    for r in rows:
        r["on_loan"] = 0 if r["copies_available"] else 1
    return rows


def list_members(conn):
    return _rows(conn, """
        SELECT m.member_id, m.full_name, m.email, m.joined_at,
               (SELECT COUNT(*) FROM loans l WHERE l.member_id = m.member_id AND l.return_date IS NULL) AS open_loans,
               COALESCE((SELECT SUM(f.amount) FROM fines f WHERE f.member_id = m.member_id AND f.paid = 0), 0)
                   AS unpaid_fines
        FROM members m ORDER BY m.full_name""")


def list_loans(conn, open_only=False):
    sql = """
        SELECT l.loan_id, b.title AS book, l.copy_id, m.full_name AS member,
               l.loan_date, l.due_date, l.return_date
        FROM loans l
        JOIN copies cp ON cp.copy_id = l.copy_id
        JOIN books b ON b.book_id = cp.book_id
        JOIN members m ON m.member_id = l.member_id
        {where} ORDER BY l.loan_date DESC"""
    return _rows(conn, sql.format(where="WHERE l.return_date IS NULL" if open_only else ""))


def list_fines(conn, member_id=None):
    sql = """
        SELECT f.fine_id, m.full_name AS member, f.member_id, f.loan_id, f.amount, f.paid, f.assessed_at
        FROM fines f JOIN members m ON m.member_id = f.member_id
        {where} ORDER BY f.paid, f.assessed_at DESC"""
    where = "WHERE f.member_id = ?" if member_id else ""
    return _rows(conn, sql.format(where=where), (member_id,) if member_id else ())


def most_borrowed(conn, limit=5):
    return _rows(conn, """
        SELECT b.title, COUNT(*) AS times_borrowed
        FROM loans l JOIN copies cp ON cp.copy_id = l.copy_id JOIN books b ON b.book_id = cp.book_id
        GROUP BY b.book_id ORDER BY times_borrowed DESC, b.title LIMIT ?""", (limit,))


def most_borrowed_categories(conn, month=None, limit=10):
    """The advanced feature: most-borrowed categories for one month ('YYYY-MM') or overall.
    (On PostgreSQL this body ships as the stored procedure sp_most_borrowed_categories.)"""
    where = "WHERE strftime('%Y-%m', l.loan_date) = ?" if month else ""
    params = (month, limit) if month else (limit,)
    return _rows(conn, """
        SELECT COALESCE(c.name, 'Uncategorized') AS category, COUNT(*) AS times_borrowed
        FROM loans l
        JOIN copies cp ON cp.copy_id = l.copy_id
        JOIN books b ON b.book_id = cp.book_id
        LEFT JOIN categories c ON c.category_id = b.category_id
        {where} GROUP BY c.category_id ORDER BY times_borrowed DESC, category LIMIT ?""".format(where=where),
        params)


def add_book(conn, isbn, title, published_year=None, category_id=None, author_ids=()):
    """Librarian action: add a book (optionally with authors). Returns book_id."""
    if not title.strip():
        raise ValueError("Title is required.")
    cur = conn.execute("INSERT INTO books (isbn, title, published_year, category_id) VALUES (?,?,?,?)",
                       (isbn.strip(), title.strip(), published_year, category_id))
    book_id = cur.lastrowid
    for aid in author_ids:
        conn.execute("INSERT INTO book_authors (book_id, author_id) VALUES (?,?)", (book_id, aid))
    return book_id


def remove_book(conn, book_id):
    """Librarian action: remove a book (refused while any copy is on loan)."""
    if conn.execute("""SELECT 1 FROM loans l JOIN copies cp ON cp.copy_id = l.copy_id
                       WHERE cp.book_id = ? AND l.return_date IS NULL""", (book_id,)).fetchone():
        raise ValueError("Cannot remove a book with copies still on loan.")
    if not conn.execute("DELETE FROM books WHERE book_id = ?", (book_id,)).rowcount:
        raise ValueError("Unknown book.")


def add_copy(conn, book_id):
    if not conn.execute("SELECT 1 FROM books WHERE book_id = ?", (book_id,)).fetchone():
        raise ValueError("Unknown book.")
    return conn.execute("INSERT INTO copies (book_id) VALUES (?)", (book_id,)).lastrowid


def set_copy_status(conn, copy_id, status):
    if status not in ("available", "lost", "damaged", "withdrawn"):
        raise ValueError("Status must be available|lost|damaged|withdrawn.")
    if status != "available" and conn.execute(
            "SELECT 1 FROM loans WHERE copy_id = ? AND return_date IS NULL", (copy_id,)).fetchone():
        raise ValueError("That copy is currently on loan.")
    if not conn.execute("UPDATE copies SET status = ? WHERE copy_id = ?", (status, copy_id)).rowcount:
        raise ValueError("Unknown copy.")


def remove_member(conn, member_id):
    """Remove a member. Refused while they have open loans or unpaid fines
    (their history would break referential integrity and the fines rule)."""
    if not conn.execute("SELECT 1 FROM members WHERE member_id = ?", (member_id,)).fetchone():
        raise ValueError("Unknown member.")
    if conn.execute("SELECT 1 FROM loans WHERE member_id = ? AND return_date IS NULL",
                    (member_id,)).fetchone():
        raise ValueError("That member still has books on loan - return them first.")
    if unpaid_fines(conn, member_id) > 0:
        raise ValueError("That member has unpaid fines - mark them paid first.")
    if conn.execute("SELECT 1 FROM loans WHERE member_id = ?", (member_id,)).fetchone():
        raise ValueError("That member has loan history - records are kept for reporting, "
                         "so the member cannot be deleted.")
    conn.execute("DELETE FROM fines WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM members WHERE member_id = ?", (member_id,))


def add_member(conn, full_name, email):
    """Register a new library member. E-mail must be unique (rule member_email_unique)."""
    full_name, email = (full_name or "").strip(), (email or "").strip().lower()
    if len(full_name) < 2:
        raise ValueError("Full name is required.")
    if "@" not in email:
        raise ValueError("A valid e-mail address is required.")
    if conn.execute("SELECT 1 FROM members WHERE lower(email) = ?", (email,)).fetchone():
        raise ValueError("That e-mail address is already registered.")
    return conn.execute("INSERT INTO members (full_name, email, joined_at) VALUES (?,?,?)",
                        (full_name, email, now_iso())).lastrowid


def assess_fine(conn, member_id, amount, loan_id=None):
    if not conn.execute("SELECT 1 FROM members WHERE member_id = ?", (member_id,)).fetchone():
        raise ValueError("Unknown member.")
    if amount <= 0:
        raise ValueError("Fine amount must be positive.")
    return conn.execute("INSERT INTO fines (member_id, loan_id, amount, assessed_at) VALUES (?,?,?,?)",
                        (member_id, loan_id, amount, now_iso())).lastrowid


def pay_fine(conn, fine_id):
    row = conn.execute("SELECT paid FROM fines WHERE fine_id = ?", (fine_id,)).fetchone()
    if not row:
        raise ValueError("Unknown fine.")
    if row["paid"]:
        raise ValueError("That fine is already paid.")
    conn.execute("UPDATE fines SET paid = 1 WHERE fine_id = ?", (fine_id,))


def unpaid_fines(conn, member_id):
    row = conn.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM fines "
                       "WHERE member_id = ? AND paid = 0", (member_id,)).fetchone()
    return row["total"]


def borrow(conn, book_id, member_id, loan_date, due_date):
    """Borrow a copy of a book. Raises ValueError with a user-facing message on rule violations.
    Enforces the brief's business rule: members with unpaid fines cannot borrow."""
    if due_date <= loan_date:
        raise ValueError("Due date must be after the loan date.")
    if not conn.execute("SELECT book_id FROM books WHERE book_id = ?", (book_id,)).fetchone():
        raise ValueError("Unknown book.")
    if not conn.execute("SELECT member_id FROM members WHERE member_id = ?", (member_id,)).fetchone():
        raise ValueError("Unknown member.")
    owing = unpaid_fines(conn, member_id)
    if owing > 0:
        raise ValueError(f"Member has unpaid fines ({owing:.2f}); borrowing is blocked until they are paid.")
    copy_row = conn.execute("""
        SELECT cp.copy_id FROM copies cp
        WHERE cp.book_id = ? AND cp.status = 'available'
          AND NOT EXISTS (SELECT 1 FROM loans l WHERE l.copy_id = cp.copy_id AND l.return_date IS NULL)
        ORDER BY cp.copy_id LIMIT 1""", (book_id,)).fetchone()
    if not copy_row:
        raise ValueError("No copy of that book is currently available.")
    cur = conn.execute(
        "INSERT INTO loans (copy_id, member_id, loan_date, due_date) VALUES (?,?,?,?)",
        (copy_row["copy_id"], member_id, loan_date, due_date))
    return cur.lastrowid


def return_loan(conn, loan_id, return_date):
    row = conn.execute("SELECT loan_id, loan_date, return_date FROM loans WHERE loan_id = ?", (loan_id,)).fetchone()
    if not row:
        raise ValueError("Unknown loan.")
    if row["return_date"] is not None:
        raise ValueError("That loan is already returned.")
    if return_date < row["loan_date"]:
        raise ValueError("Return date cannot precede the loan date.")
    conn.execute("UPDATE loans SET return_date = ? WHERE loan_id = ?", (return_date, loan_id))


__all__ = ["library_design", "build_demo_db", "library_db_path", "connect", "list_books",
           "list_members", "list_loans", "list_fines", "most_borrowed", "most_borrowed_categories",
           "add_book", "remove_book", "add_copy", "set_copy_status", "assess_fine", "pay_fine",
           "add_member", "remove_member", "unpaid_fines", "borrow", "return_loan", "now_iso"]
