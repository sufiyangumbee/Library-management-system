"""Tests for the dba_web FastAPI app (offline: LLM-backed endpoints are exercised with a
stubbed LLMClient; everything else runs against temp SQLite databases).

Run from the project root:  python -m unittest discover -s tests_web -t .
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp(prefix="dba_web_test_")
os.environ["DBA_WEB_DB"] = str(Path(_tmp) / "app.db")
os.environ["DBA_WEB_LIBRARY_DB"] = str(Path(_tmp) / "library.db")

from fastapi.testclient import TestClient  # noqa: E402

from dba_web import demo  # noqa: E402
from dba_web.app import app  # noqa: E402


def make_client():
    c = TestClient(app)
    c.__enter__()
    return c


def login(c, username="librarian", password="librarian123"):
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return c


def make_project(c, name="City Library", **kw):
    body = {"name": name, "domain": "library", "target_dbms": "sqlite"}
    body.update(kw)
    r = c.post("/api/projects", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


RULES_PAYLOAD = {"rules": [
    {"rule_id": "BR-01", "classification": "S", "statement": "Member e-mail addresses are unique.",
     "source": "explicit", "purpose": "Contact identity.", "er_components": ["E", "A"],
     "affected": ["member"], "mechanisms": ["unique"], "influence": "UNIQUE on member.email"},
    {"rule_id": "BR-02", "classification": "T", "statement": "A loan's due date must be after its loan date.",
     "source": "explicit", "purpose": "Sane history.", "er_components": ["R", "A"],
     "affected": ["loan"], "mechanisms": ["check"], "influence": "CHECK on loan"},
    {"rule_id": "BR-03", "classification": "O", "statement": "Only librarians may add new books to the catalogue.",
     "source": "explicit", "purpose": "Access control.", "er_components": ["E"],
     "affected": ["book"], "mechanisms": ["application"], "influence": "role check in app"},
    {"rule_id": "BR-04", "classification": "Y", "statement": "The system reports the most borrowed books each month.",
     "source": "inferred", "purpose": "Purchasing decisions.", "er_components": ["R"],
     "affected": ["loan"], "mechanisms": ["application"], "influence": "index on loan.book_id"},
]}

AMB_PAYLOAD = {"ambiguities": [
    {"code": "AMB-01", "issue": "Are copies tracked individually?",
     "explanation": "A library may lend copies, not titles.",
     "interpretations": [{"key": "A", "text": "Track each physical copy.",
                          "consequences": "Extra copy table between book and loan."},
                         {"key": "B", "text": "Track loans at book level.",
                          "consequences": "Simpler schema, no per-copy history."}],
     "suggestion": "B"},
]}


class StubClient:
    """Stands in for LLMClient: returns canned payloads, records stage labels."""
    def __init__(self):
        self.calls = []

    def complete_json(self, stage, system, user, validator=None):
        self.calls.append(stage)
        payload = {"web:rules": RULES_PAYLOAD, "web:ambiguity": AMB_PAYLOAD}[stage]
        return validator(payload) if validator else payload


class Auth(unittest.TestCase):
    def test_login_required(self):
        c = make_client()
        self.assertEqual(c.get("/api/projects").status_code, 401)
        self.assertEqual(c.get("/api/demo/books").status_code, 401)

    def test_wrong_password_rejected(self):
        c = make_client()
        self.assertEqual(c.post("/api/login", json={"username": "librarian", "password": "nope"}).status_code, 401)

    def test_login_logout(self):
        c = login(make_client())
        self.assertEqual(c.get("/api/me").json()["username"], "librarian")
        c.post("/api/logout")
        self.assertEqual(c.get("/api/me").status_code, 401)


class Projects(unittest.TestCase):
    def test_crud_and_stage_flow(self):
        c = login(make_client())
        pid = make_project(c)
        p = c.get(f"/api/projects/{pid}").json()
        self.assertEqual(p["stage"], "definition")
        p = c.post(f"/api/projects/{pid}/advance").json()
        self.assertEqual(p["stage"], "rules")
        self.assertIn(pid, [x["id"] for x in c.get("/api/projects").json()])

    def test_unknown_project_404(self):
        c = login(make_client())
        self.assertEqual(c.get("/api/projects/424242").status_code, 404)

    def test_bad_dbms_rejected(self):
        c = login(make_client())
        r = c.post("/api/projects", json={"name": "Bad", "target_dbms": "oracle"})
        self.assertEqual(r.status_code, 400)


class Rules(unittest.TestCase):
    def setUp(self):
        self.c = login(make_client())
        self.pid = make_project(self.c)

    def test_generate_and_approve(self):
        stub = StubClient()
        with mock.patch("dba_web.app._require_client", return_value=stub):
            rules = self.c.post(f"/api/projects/{self.pid}/rules/generate").json()
        self.assertEqual(stub.calls, ["web:rules"])
        self.assertEqual([r["rule_id"] for r in rules], ["BR-01", "BR-02", "BR-03", "BR-04"])
        self.assertTrue(all(r["status"] == "proposed" for r in rules))
        r = self.c.post(f"/api/projects/{self.pid}/rules/BR-01/status", json={"status": "approved"})
        self.assertEqual(r.json()["status"], "approved")
        hist = self.c.get(f"/api/projects/{self.pid}/rules/history").json()
        self.assertEqual(hist[0]["action"], "approved")
        self.assertTrue(any(h["actor"] == "ai" for h in hist))

    def test_generate_without_llm_config_is_503(self):
        with mock.patch("dba_web.app._require_client",
                        side_effect=__import__("fastapi").HTTPException(503, "no config")):
            self.assertEqual(self.c.post(f"/api/projects/{self.pid}/rules/generate").status_code, 503)

    def test_edit_validation(self):
        stub = StubClient()
        with mock.patch("dba_web.app._require_client", return_value=stub):
            self.c.post(f"/api/projects/{self.pid}/rules/generate")
        r = self.c.patch(f"/api/projects/{self.pid}/rules/BR-01", json={"classification": "Z"})
        self.assertEqual(r.status_code, 400)
        r = self.c.patch(f"/api/projects/{self.pid}/rules/BR-01", json={"statement": "E-mails stay unique."})
        self.assertEqual(r.json()["statement"], "E-mails stay unique.")


class Ambiguities(unittest.TestCase):
    def test_generate_and_resolve(self):
        c = login(make_client())
        pid = make_project(c)
        stub = StubClient()
        with mock.patch("dba_web.app._require_client", return_value=stub):
            ambs = c.post(f"/api/projects/{pid}/ambiguities/generate").json()
        self.assertEqual(stub.calls, ["web:ambiguity"])
        self.assertEqual(ambs[0]["code"], "AMB-01")
        self.assertEqual(ambs[0]["status"], "open")
        r = c.post(f"/api/projects/{pid}/ambiguities/AMB-01/resolve",
                   json={"kind": "interpretation", "resolution": "Track loans at book level."})
        self.assertEqual(r.json()["status"], "resolved")
        # the selected interpretation updates the business rules (assignment, Stage 2)
        new_rule = r.json()["new_rule"]
        self.assertIsNotNone(new_rule)
        self.assertEqual(new_rule["source"], "clarification")
        self.assertEqual(new_rule["status"], "approved")
        self.assertIn("Track loans at book level", new_rule["statement"])
        rules = c.get(f"/api/projects/{pid}/rules").json()
        self.assertIn(new_rule["rule_id"], [x["rule_id"] for x in rules])
        r = c.post(f"/api/projects/{pid}/ambiguities/AMB-01/resolve", json={"kind": "bogus", "resolution": "x"})
        self.assertEqual(r.status_code, 400)


class DesignArtifacts(unittest.TestCase):
    def setUp(self):
        self.c = login(make_client())
        self.pid = make_project(self.c)
        self.c.post(f"/api/projects/{self.pid}/design/demo")

    def test_demo_design_stored(self):
        d = self.c.get(f"/api/projects/{self.pid}/design").json()
        self.assertEqual(d["version"], 1)
        self.assertEqual(d["source"], "demo")
        self.assertEqual(d["design"]["dbms"]["id"], "sqlite")
        names = [t["name"] for t in d["design"]["physical"]["tables"]]
        self.assertEqual(names, ["author", "category", "book", "book_author", "copy", "member", "loan", "fine"])

    def test_sql_requires_approval_then_is_cached(self):
        r = self.c.get(f"/api/projects/{self.pid}/sql")
        self.assertEqual(r.status_code, 400)
        self.c.post(f"/api/projects/{self.pid}/design/approve")
        art = self.c.get(f"/api/projects/{self.pid}/sql").json()
        self.assertIn('CREATE TABLE "loan"', art["schema_sql"])
        self.assertIn("PRAGMA foreign_keys = ON", art["schema_sql"])
        cached = self.c.get(f"/api/projects/{self.pid}/sql").json()   # served from stage_artifacts
        self.assertEqual(cached, art)

    def test_normalization_and_erd(self):
        rep = self.c.get(f"/api/projects/{self.pid}/normalization").json()
        self.assertIn("loan", rep)
        erd = self.c.get(f"/api/projects/{self.pid}/erd").json()
        self.assertEqual({n["id"] for n in erd["nodes"]},
                         {"author", "category", "book", "copy", "member", "loan", "fine"})
        self.assertTrue(any(e["from"] == "member" and e["to"] == "loan" for e in erd["edges"]))

    def test_rationale_stage3(self):
        rat = self.c.get(f"/api/projects/{self.pid}/rationale").json()
        self.assertEqual([t["table"] for t in rat["tables"]],
                         ["author", "category", "book", "book_author", "copy", "member", "loan", "fine"])
        junc = next(t for t in rat["tables"] if t["table"] == "book_author")
        self.assertEqual(junc["source"]["type"], "relationship")
        self.assertIn("M:N", junc["why"])
        rels = {r["id"]: r for r in rat["relationships"]}
        self.assertEqual(rels["author_book"]["kind"], "M:N")
        self.assertEqual(rels["author_book"]["separate_table"], "book_author")
        self.assertEqual(rels["member_loan"]["kind"], "1:N")
        self.assertIsNone(rels["member_loan"]["separate_table"])
        self.assertIn("unpaid_fines_block_borrowing", rels["member_loan"]["rules"])
        # constraints linked to the rules that justify them
        loan = next(t for t in rat["tables"] if t["table"] == "loan")
        self.assertTrue(any(c["rule"] == "due_after_loan" for c in loan["constraints"]))

    def test_walkthrough_stage4(self):
        w = self.c.get(f"/api/projects/{self.pid}/walkthrough").json()
        self.assertEqual([s["stage"] for s in w["stages"]], ["0NF", "1NF", "2NF", "3NF"])
        zero = w["stages"][0]
        self.assertTrue(zero["columns"])                 # flattened relation with sample rows
        self.assertEqual(len(zero["rows"]), 3)
        self.assertIn("loan_id", zero["key"])
        self.assertTrue(any("partial" in v.lower() for v in w["stages"][2]["violations"]))
        final = {f["table"]: f for f in w["final"]}
        self.assertEqual(final["loan"]["status"], "OK")
        self.assertIn("loan_id", final["loan"]["primary_key"])
        self.assertTrue(all(f["fds"] or f["status"] == "OK" for f in w["final"]))

    def test_sql_extras_stage6(self):
        self.c.post(f"/api/projects/{self.pid}/design/approve")
        art = self.c.get(f"/api/projects/{self.pid}/sql").json()
        self.assertGreaterEqual(len(art["sample_queries"]), 3)     # assignment: >= 3 SELECT queries
        self.assertTrue(all(q["sql"].lstrip().upper().startswith("SELECT") for q in art["sample_queries"]))
        self.assertIn("CREATE VIEW", art["views_sql"])
        self.assertIn("ROLE", art["roles_sql"].upper())

    def test_generate_design_with_stub_llm(self):
        stub = StubClient()
        with mock.patch("dba_web.app._require_client", return_value=stub):
            self.c.post(f"/api/projects/{self.pid}/rules/generate")
        # design generation refuses without an approved rule
        r = self.c.post(f"/api/projects/{self.pid}/design/generate")
        self.assertEqual(r.status_code, 400)
        self.c.post(f"/api/projects/{self.pid}/rules/BR-01/status", json={"status": "approved"})
        with mock.patch("dba_web.services.design.LLMClient", create=True), \
             mock.patch.object(__import__("dba_web.services.design", fromlist=["generate_design"]),
                               "generate_design", return_value=demo.library_design()):
            r = self.c.post(f"/api/projects/{self.pid}/design/generate")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["version"], 2)   # demo design was version 1


class DemoLibrary(unittest.TestCase):
    def setUp(self):
        self.c = login(make_client())

    def test_catalogue_members_loans_report(self):
        books = self.c.get("/api/demo/books").json()
        self.assertGreaterEqual(len(books), 4)
        self.assertTrue(all("title" in b and "on_loan" in b and "copies_total" in b for b in books))
        self.assertTrue(any(b["category"] == "Science Fiction" for b in books))
        members = self.c.get("/api/demo/members").json()
        marty = next(m for m in members if m["email"] == "marty@example.org")
        self.assertEqual(marty["unpaid_fines"], 0)
        nadia = next(m for m in members if m["email"] == "nadia@example.org")
        self.assertGreater(nadia["unpaid_fines"], 0)              # seeded unpaid fine
        top = self.c.get("/api/demo/reports/most-borrowed").json()
        self.assertTrue(top and "times_borrowed" in top[0])

    def test_borrow_return_cycle_and_guards(self):
        c = self.c
        books = c.get("/api/demo/books").json()
        free = next(b for b in books if not b["on_loan"])
        r = c.post("/api/demo/loans", json={"book_id": free["book_id"], "member_id": 1,
                                            "loan_date": "2024-09-01", "due_date": "2024-08-01"})
        self.assertEqual(r.status_code, 400)                       # due before loan
        r = c.post("/api/demo/loans", json={"book_id": free["book_id"], "member_id": 1,
                                            "loan_date": "2024-09-01", "due_date": "2024-09-15"})
        self.assertEqual(r.status_code, 201)
        loan_id = r.json()["loan_id"]
        self.assertEqual(c.post(f"/api/demo/loans/{loan_id}/return", json={"return_date": "2024-09-10"}).status_code, 200)
        self.assertEqual(c.post(f"/api/demo/loans/{loan_id}/return", json={"return_date": "2024-09-10"}).status_code, 400)

    def test_unpaid_fines_block_borrowing_until_paid(self):
        """The brief's core rule: members with unpaid fines cannot borrow."""
        c = self.c
        books = c.get("/api/demo/books").json()
        free = next(b for b in books if not b["on_loan"])
        r = c.post("/api/demo/loans", json={"book_id": free["book_id"], "member_id": 2,   # Nadia owes 4.50
                                            "loan_date": "2024-09-01", "due_date": "2024-09-15"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("unpaid fines", r.json()["detail"])
        nadia_fine = next(f for f in c.get("/api/demo/fines").json()
                          if f["member_id"] == 2 and not f["paid"])
        self.assertEqual(c.post(f"/api/demo/fines/{nadia_fine['fine_id']}/pay").status_code, 200)
        r = c.post("/api/demo/loans", json={"book_id": free["book_id"], "member_id": 2,
                                            "loan_date": "2024-09-01", "due_date": "2024-09-15"})
        self.assertEqual(r.status_code, 201)

    def test_monthly_category_report(self):
        """Advanced feature: most-borrowed categories for a month."""
        rows = self.c.get("/api/demo/reports/most-borrowed-categories?month=2025-01").json()
        self.assertEqual(sum(r["times_borrowed"] for r in rows), 3)   # 3 loans in Jan 2025
        self.assertTrue(all("category" in r for r in rows))
        alltime = self.c.get("/api/demo/reports/most-borrowed-categories").json()
        self.assertGreaterEqual(sum(r["times_borrowed"] for r in alltime), 7)  # 7 seeded loans (+ test borrows)
        self.assertEqual(self.c.get("/api/demo/reports/most-borrowed-categories?month=2025-1").status_code, 400)


class RoleSecurity(unittest.TestCase):
    """Role-based security: librarians manage the catalogue; members cannot."""

    def test_member_cannot_manage_catalogue(self):
        c = login(make_client(), "member", "member123")
        self.assertEqual(c.post("/api/demo/books", json={"isbn": "x", "title": "Nope"}).status_code, 403)
        self.assertEqual(c.delete("/api/demo/books/1").status_code, 403)
        self.assertEqual(c.post("/api/demo/books/1/copies").status_code, 403)
        self.assertEqual(c.patch("/api/demo/copies/1", json={"status": "lost"}).status_code, 403)
        self.assertEqual(c.post("/api/demo/fines", json={"member_id": 1, "amount": 3}).status_code, 403)
        self.assertEqual(c.post("/api/demo/members", json={"full_name": "X Y", "email": "x@y.org"}).status_code, 403)
        self.assertEqual(c.delete("/api/demo/members/1").status_code, 403)

    def test_remove_member_guards(self):
        c = login(make_client())                            # librarian
        r = c.post("/api/demo/members", json={"full_name": "Temp Member", "email": "temp@example.org"})
        mid = r.json()["member_id"]
        # unpaid fine blocks removal
        r = c.post("/api/demo/fines", json={"member_id": mid, "amount": 1.50})
        fine_id = r.json()["fine_id"]
        r = c.delete(f"/api/demo/members/{mid}")
        self.assertEqual(r.status_code, 400)
        self.assertIn("unpaid fines", r.json()["detail"])
        c.post(f"/api/demo/fines/{fine_id}/pay")
        self.assertEqual(c.delete(f"/api/demo/members/{mid}").status_code, 200)   # clean now: removed
        self.assertFalse(any(m["member_id"] == mid for m in c.get("/api/demo/members").json()))
        # open loan blocks removal
        r = c.post("/api/demo/members", json={"full_name": "Busy Member", "email": "busy@example.org"})
        bid = r.json()["member_id"]
        books = c.get("/api/demo/books").json()
        free = next(b for b in books if not b["on_loan"])
        c.post("/api/demo/loans", json={"book_id": free["book_id"], "member_id": bid,
                                        "loan_date": "2026-02-01", "due_date": "2026-02-15"})
        r = c.delete(f"/api/demo/members/{bid}")
        self.assertEqual(r.status_code, 400)
        self.assertIn("on loan", r.json()["detail"])

    def test_register_new_member(self):
        c = login(make_client())                            # librarian
        r = c.post("/api/demo/members", json={"full_name": "Penelope Page", "email": "penny@example.org"})
        self.assertEqual(r.status_code, 201)
        new_id = r.json()["member_id"]
        members = c.get("/api/demo/members").json()
        penny = next(m for m in members if m["member_id"] == new_id)
        self.assertEqual(penny["unpaid_fines"], 0)
        self.assertEqual(penny["open_loans"], 0)
        # duplicate e-mail is refused (rule member_email_unique)
        r = c.post("/api/demo/members", json={"full_name": "P Page", "email": "PENNY@example.org"})
        self.assertEqual(r.status_code, 400)
        # ...and the new member can borrow immediately
        books = c.get("/api/demo/books").json()
        free = next(b for b in books if not b["on_loan"])
        r = c.post("/api/demo/loans", json={"book_id": free["book_id"], "member_id": new_id,
                                            "loan_date": "2026-01-05", "due_date": "2026-01-19"})
        self.assertEqual(r.status_code, 201)

    def test_member_sees_only_own_fines(self):
        c = login(make_client(), "member", "member123")     # member account is linked to member_id 1
        fines = c.get("/api/demo/fines").json()
        self.assertTrue(fines)
        self.assertTrue(all(f["member_id"] == 1 for f in fines))

    def test_librarian_can_manage_catalogue_and_fines(self):
        c = login(make_client())                            # librarian
        r = c.post("/api/demo/books", json={"isbn": "9780000000000", "title": "Test Book",
                                            "published_year": 2001, "category_id": 1})
        self.assertEqual(r.status_code, 201)
        book_id = r.json()["book_id"]
        r = c.post(f"/api/demo/books/{book_id}/copies")
        self.assertEqual(r.status_code, 201)
        copy_id = r.json()["copy_id"]
        self.assertEqual(c.patch(f"/api/demo/copies/{copy_id}", json={"status": "damaged"}).status_code, 200)
        self.assertEqual(c.patch(f"/api/demo/copies/{copy_id}", json={"status": "bogus"}).status_code, 400)
        r = c.post("/api/demo/fines", json={"member_id": 1, "amount": 3.25})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(c.post(f"/api/demo/fines/{r.json()['fine_id']}/pay").status_code, 200)
        self.assertEqual(c.delete(f"/api/demo/books/{book_id}").status_code, 200)

    def test_member_cannot_pay_others_fine(self):
        c = login(make_client(), "member", "member123")
        others = next(f for f in login(make_client()).get("/api/demo/fines").json() if f["member_id"] != 1)
        self.assertEqual(c.post(f"/api/demo/fines/{others['fine_id']}/pay").status_code, 403)


if __name__ == "__main__":
    unittest.main()
