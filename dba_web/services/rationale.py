"""Stage 3 support: explain the relational schema derived from the canonical design.

Everything here is computed deterministically from the validated design: per-table
purpose/keys/constraints (each linked to the business rule justifying it) and, per
conceptual relationship, the cardinality, optionality, mapping strategy and WHY a
separate relationship table is or is not required.
"""
from dba_agent.design_model import cardinality_text


def _card(p):
    c = p.get("cardinality", {})
    return (c.get("min", 0), c.get("max", 1))


def relationship_kind(parts):
    """'1:1' | '1:N' | 'M:N' from a relationship's two participant cardinalities."""
    maxes = sorted(str(_card(p)[1]) for p in parts)
    if maxes == ["1", "1"]:
        return "1:1"
    if "N" in maxes and maxes[0] == "1":
        return "1:N"
    return "M:N"


def _rule_index(design):
    """rule id -> rule dict (with enforcement) from the validated design."""
    return {r["id"]: r for r in design.get("business_rules", [])}


def _constraint_rules(table, rules):
    """constraint/index name -> rule id (via business_rule_enforcement.implemented_by)."""
    out = {}
    for rid, r in rules.items():
        enf = r.get("enforcement") or {}
        if enf.get("mechanism") != "schema":
            continue
        for name in enf.get("implemented_by") or []:
            out[str(name).lower()] = rid
    return out


def table_rationale(design):
    """Per physical table: purpose, key choice, constraints linked to rules, indexes."""
    rules = _rule_index(design)
    rule_by_obj = {}
    for t in design["physical"]["tables"]:
        rule_by_obj[t["name"]] = _constraint_rules(t, rules)
    out = []
    for t in design["physical"]["tables"]:
        src = t.get("source") or {}
        if src.get("type") == "relationship":
            rel = next((r for r in design["conceptual"].get("relationships", [])
                        if r["id"] == src.get("id")), {})
            why = (f"Associative (junction) table for the M:N relationship '{rel.get('name', src.get('id'))}': "
                   "both participants have cardinality N, so no single table can hold the foreign key; "
                   "the pair of FKs forms the composite primary key.")
        else:
            ent = next((e for e in design["conceptual"].get("entities", []) if e["id"] == src.get("id")), {})
            why = (f"Stores the conceptual entity '{ent.get('name', src.get('id'))}'. "
                   f"{ent.get('description', '')}").strip()
        linked = rule_by_obj[t["name"]]
        constraints = [{"kind": "PRIMARY KEY", "name": t.get("primary_key_name", f"pk_{t['name']}"),
                        "detail": ", ".join(t["primary_key"]),
                        "rule": None,
                        "why": "Uniquely identifies each row; chosen from the entity's primary identifier."}]
        for fk in t.get("foreign_keys", []):
            rel = next((r for r in design["conceptual"].get("relationships", [])
                        if r["id"] == fk.get("relationship")), {})
            constraints.append({
                "kind": "FOREIGN KEY", "name": fk["name"],
                "detail": f"{', '.join(fk['columns'])} -> {fk['ref_table']}({', '.join(fk['ref_columns'])}) "
                          f"ON DELETE {fk.get('on_delete', 'NO ACTION')} ON UPDATE {fk.get('on_update', 'NO ACTION')}",
                "rule": linked.get(fk["name"].lower()),
                "why": f"Implements the relationship '{rel.get('name', fk.get('relationship'))}'."})
        for uq in t.get("unique_constraints", []):
            rid = linked.get(uq["name"].lower())
            constraints.append({"kind": "UNIQUE", "name": uq["name"], "detail": ", ".join(uq["columns"]),
                                "rule": rid,
                                "why": rules[rid]["description"] if rid else
                                       "Alternate key of the entity (from its identifiers)."})
        for ck in t.get("check_constraints", []):
            rid = linked.get(ck["name"].lower()) or None
            constraints.append({"kind": "CHECK", "name": ck["name"], "detail": ck["expression"],
                                "rule": rid,
                                "why": rules[rid]["description"] if rid else ck.get("description", "")})
        for c in t.get("columns", []):
            if not c.get("nullable") and c["name"] not in t["primary_key"]:
                constraints.append({"kind": "NOT NULL", "name": c["name"], "detail": c["data_type"],
                                    "rule": None, "why": "Mandatory attribute in the conceptual model."})
        out.append({
            "table": t["name"], "source": src, "why": why,
            "columns": [{"name": c["name"], "data_type": c["data_type"], "nullable": bool(c.get("nullable")),
                         "identity": bool(c.get("identity")),
                         "pk": c["name"] in t["primary_key"]} for c in t.get("columns", [])],
            "primary_key": t["primary_key"],
            "foreign_keys": [fk["name"] for fk in t.get("foreign_keys", [])],
            "constraints": constraints,
            "indexes": [{"name": i["name"], "columns": i["columns"], "unique": bool(i.get("unique")),
                         "purpose": i.get("purpose", "")} for i in t.get("indexes", [])],
        })
    return out


def relationship_rationale(design):
    """Per conceptual relationship: cardinality, optionality, mapping strategy and justification."""
    out = []
    tables = design["physical"]["tables"]
    for r in design["conceptual"].get("relationships", []):
        parts = r.get("participants", [])
        if len(parts) < 2:
            continue
        kind = relationship_kind(parts)
        a, b = parts[0], parts[1]
        card_text = (f"{cardinality_text(a.get('cardinality', {}))} {a['entity']} : "
                     f"{cardinality_text(b.get('cardinality', {}))} {b['entity']}")
        optionality = (f"{a['entity']} participation is "
                       f"{'mandatory' if _card(a)[0] >= 1 else 'optional'}; "
                       f"{b['entity']} participation is "
                       f"{'mandatory' if _card(b)[0] >= 1 else 'optional'}.")
        junction = next((t for t in tables
                         if (t.get("source") or {}).get("id") == r["id"]), None)
        fks = [fk for t in tables for fk in t.get("foreign_keys", []) if fk.get("relationship") == r["id"]]
        if kind == "M:N":
            strategy = ("Associative table required: both sides are 'many', so neither table can hold the "
                        "foreign key. The junction table carries both FKs (composite PK) plus any "
                        "relationship attributes.")
            separate_table = junction["name"] if junction else None
        elif kind == "1:1":
            strategy = ("Foreign key with a UNIQUE constraint: one side holds the FK and a UNIQUE "
                        "constraint enforces the 1:1 cardinality. No separate table is required.")
            separate_table = None
        else:
            strategy = ("Foreign key on the many side: the table of the 'N' participant carries an FK to "
                        "the '1' participant. No separate relationship table is required.")
            separate_table = None
        related_rules = [br["id"] for br in design.get("business_rules", [])
                         if r["id"] in (br.get("applies_to") or [])]
        out.append({
            "id": r["id"], "name": r.get("name", ""), "kind": kind,
            "participants": [{"entity": p["entity"], "min": _card(p)[0], "max": _card(p)[1],
                              "role": p.get("role", "")} for p in parts],
            "cardinality_text": card_text, "optionality": optionality,
            "strategy": strategy, "separate_table": separate_table,
            "implemented_by": [fk["name"] for fk in fks],
            "rules": related_rules,
        })
    return out


def schema_rationale(design):
    """Full Stage 3 explanation payload."""
    return {
        "dbms": design.get("dbms", {}),
        "tables": table_rationale(design),
        "relationships": relationship_rationale(design),
        "rules": [{"id": r["id"], "description": r["description"],
                   "enforcement": r.get("enforcement", {})}
                  for r in design.get("business_rules", [])],
    }
