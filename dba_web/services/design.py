"""Stage 'schema': LLM produces conceptual + physical JSON; we assemble and validate a
canonical design with dba_agent.design_model (the same model the CLI uses)."""
import re

from dba_agent.design_model import build_design, validate_design
from dba_agent.errors import InvalidResponseError
from dba_agent.schema_sql import DIALECT_NAMES

from .common import want_list

SYSTEM = """You are a database designer. From a project description, its business rules and
the resolved ambiguities you produce a complete conceptual model (entities, attributes,
identifiers, relationships with cardinalities) and a physical model (tables, columns with
SQL data types, primary keys, foreign keys, unique constraints, checks, indexes).
Answer with JSON only."""

PROMPT = """Project: {name}   Target DBMS: {dbms_name} (id: {dbms_id})
Domain: {domain}
Primary entity: {primary_entity}
Constraint rule: {constraint_rule}
Advanced feature: {advanced_feature}
Security: {security}
Reporting: {reporting}
Common tasks: {common_tasks}

Approved business rules:
{rules_text}

Resolved ambiguities (question -> chosen reading):
{amb_text}

Return ONE JSON object:
{{"conceptual": {{
   "entities": [{{"id": "snake_case", "name": "Title", "description": "...", "kind": "strong",
     "attributes": [{{"name": "...", "type": "string|text|integer|decimal|boolean|date|datetime|enum",
       "required": true, "unique": false, "description": "...", "allowed_values": ["...enum only..."]}}],
     "identifiers": [{{"attributes": ["attr"], "primary": true}}]}}],
   "relationships": [{{"id": "...", "name": "...", "description": "...", "identifying": false,
     "participants": [{{"entity": "id", "role": "", "cardinality": {{"min": 0, "max": 1}}}}],
     "attributes": []}}],
   "assumptions": [{{"id": "A1", "text": "...", "rationale": "...", "related_to": []}}],
   "open_questions": [{{"id": "Q1", "text": "...", "impact": "..."}}]
 }},
 "physical": {{
   "tables": [{{"name": "...", "entity": "conceptual entity id", "description": "...",
     "columns": [{{"name": "...", "data_type": "e.g. INTEGER / VARCHAR(50) / TEXT / DATE / TIMESTAMP / NUMERIC(10,2) / BOOLEAN",
       "nullable": false, "identity": false, "source_attribute": "...", "default": null, "description": ""}}],
     "primary_key": ["col"],
     "foreign_keys": [{{"columns": ["col"], "ref_table": "...", "ref_columns": ["id"],
       "on_delete": "RESTRICT", "on_update": "CASCADE", "relationship": "relationship id"}}],
     "unique_constraints": [{{"name": "uq_...", "columns": ["..."]}}],
     "checks": [{{"name": "ck_...", "expression": "SQL expression", "description": ""}}],
     "indexes": [{{"name": "ix_...", "columns": ["..."], "unique": false}}]
   }}]
 }}}}
Rules: every entity becomes a table; N:M relationships become junction tables; include an
audit-friendly created_at TIMESTAMP column where useful; keep identifiers snake_case."""


def _validate_payload(data):
    conc = data.get("conceptual") or {}
    phys = data.get("physical") or {}
    want_list(conc, "entities", min_len=2, what="entities")
    want_list(phys, "tables", min_len=2, what="tables")
    for key in ("assumptions", "open_questions"):
        conc.setdefault(key, [])
    conc.setdefault("relationships", [])
    return {"conceptual": conc, "physical": phys}


def generate_design(project, rules, resolutions, client=None):
    """Returns a validated canonical design dict (ready to store in the designs table)."""
    client = client or _default_client()
    dbms_id = project.get("target_dbms") or "postgresql"
    if dbms_id not in DIALECT_NAMES:
        dbms_id = "postgresql"
    rules_text = "\n".join(f"- {r['rule_id']} ({r['classification']}): {r['statement']}" for r in rules) \
                 or "(none)"
    amb_text = "\n".join(f"- {a['code']} {a['issue']} -> {a['resolution']}" for a in resolutions) \
               or "(none)"
    fmt = {k: project.get(k) or "(not specified)" for k in
           ("name", "domain", "primary_entity", "constraint_rule", "advanced_feature",
            "security", "reporting", "common_tasks")}
    fmt.update(dbms_id=dbms_id, dbms_name=DIALECT_NAMES[dbms_id],
               rules_text=rules_text, amb_text=amb_text)
    data = client.complete_json("web:design", SYSTEM, PROMPT.format(**fmt), validator=_validate_payload)
    rule_rows = []
    for r in rules:
        note = ("Suggested mechanisms: " + ", ".join(r["mechanisms"])) if r.get("mechanisms") else \
               "Enforced by the application layer."
        rule_rows.append({"id": _snake_rule_id(r["rule_id"]), "description": r["statement"],
                          "source": "requirement", "applies_to": r.get("affected") or [],
                          "enforcement": {"mechanism": "application", "implemented_by": [], "note": note}})
    design = build_design(project["name"], {"selected_id": dbms_id, "selected": DIALECT_NAMES[dbms_id]},
                          data["conceptual"], data["physical"], rule_rows)
    try:
        return validate_design(design)
    except InvalidResponseError:
        raise


def _snake_rule_id(rule_id):
    """'BR-01' -> 'br_01' (design_model rule ids are lowercase snake_case)."""
    return re.sub(r"[^a-z0-9]+", "_", str(rule_id).lower()).strip("_") or "rule"


def erd_layout(design):
    """Deterministic ERD layout: entities on a grid, relationships reference node ids.
    Pure function of the design - no LLM, stable across reloads."""
    entities = design["conceptual"]["entities"]
    cols = max(2, round(len(entities) ** 0.5))
    nodes = []
    for i, e in enumerate(entities):
        nodes.append({
            "id": e["id"], "name": e["name"], "kind": e.get("kind", "strong"),
            "x": 60 + (i % cols) * 260, "y": 60 + (i // cols) * 180,
            "attributes": [{"name": a["name"], "type": a.get("type", "string"),
                            "pk": any(a["name"] in ident.get("attributes", [])
                                      for ident in e.get("identifiers", []) if ident.get("primary")),
                            "unique": bool(a.get("unique"))}
                           for a in e.get("attributes", [])],
        })
    edges = []
    for r in design["conceptual"].get("relationships", []):
        parts = r.get("participants", [])
        if len(parts) >= 2:
            edges.append({"id": r["id"], "name": r.get("name", ""),
                          "from": parts[0]["entity"], "to": parts[1]["entity"],
                          "cardinality": [parts[0].get("cardinality", {}), parts[1].get("cardinality", {})]})
    return {"nodes": nodes, "edges": edges}


def _default_client():
    from .common import get_llm_client
    return get_llm_client()
