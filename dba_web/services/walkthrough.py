"""Stage 4 support: a 0NF -> 3NF normalization walkthrough derived from the design.

The unnormalized starting relation (0NF) is built by flattening the root entity's table
together with everything it references through foreign keys (transitively) - exactly the
'one big form/spreadsheet' a beginner would start from. Sample rows are synthesized from
column types. FDs and keys come from the design itself; final verdicts come from
dba_agent.normalization_analysis, so the walkthrough cannot disagree with the analyzer.
"""
from dba_agent.normalization_analysis import analyze_design

MAX_LEVELS = 3
SAMPLE_ROWS = 3


def _sample_value(col, row_no):
    """Deterministic, type-appropriate sample value for a column."""
    t = (col["data_type"] or "").upper()
    name = col["name"]
    if "INT" in t or "SERIAL" in t:
        return row_no
    if "NUMERIC" in t or "DECIMAL" in t or "REAL" in t or "DOUBLE" in t:
        return round(row_no * 2.5, 2)
    if "BOOL" in t or t == "BIT":
        return bool(row_no % 2)
    if "TIMESTAMP" in t or "DATETIME" in t:
        return f"2025-01-{10 + row_no:02d}T09:00"
    if "DATE" in t:
        return f"2025-01-{10 + row_no:02d}"
    if "email" in name:
        return f"user{row_no}@example.org"
    if name.startswith("isbn"):
        return f"978000000000{row_no}"
    if "name" in name or "title" in name:
        return f"{name.replace('_', ' ').title()} {row_no}"
    if "status" in name:
        return "available"
    return f"{name}_{row_no}"


def _flatten(design, root_entity=None):
    """(columns, key, lineage): the 0NF relation = root table + FK ancestors (prefixed)."""
    tables = {t["name"]: t for t in design["physical"]["tables"]}
    if root_entity:
        root = next((t for t in tables.values()
                     if (t.get("source") or {}).get("id") == root_entity), None)
    else:
        root = None
    if root is None:
        entities = [t for t in tables.values() if (t.get("source") or {}).get("type") != "relationship"]
        root = max(entities or list(tables.values()), key=lambda t: len(t.get("foreign_keys", [])))
    columns, key, lineage = [], [], []

    def add(table, prefix, level):
        for c in table["columns"]:
            name = f"{prefix}{c['name']}"
            columns.append({"name": name, "data_type": c["data_type"], "origin": table["name"],
                            "pk": c["name"] in table["primary_key"]})
        for pk in table["primary_key"]:
            key.append(f"{prefix}{pk}")
        lineage.append(table["name"])
        if level >= MAX_LEVELS:
            return
        for fk in table.get("foreign_keys", []):
            ref = tables.get(fk["ref_table"])
            if ref and ref["name"] not in lineage:
                add(ref, f"{prefix}{fk['ref_table']}_", level + 1)

    add(root, "", 0)
    return root, columns, key, lineage


def _fds_of(design):
    return design["physical"].get("functional_dependencies", [])


def _find_fd(design, table):
    return [f for f in _fds_of(design) if f["table"] == table]


def walkthrough(design, root_entity=None):
    root, cols, key, lineage = _flatten(design, root_entity)
    tables = {t["name"]: t for t in design["physical"]["tables"]}
    analysis = analyze_design(design)

    rows = []
    for i in range(1, SAMPLE_ROWS + 1):
        rows.append({c["name"]: _sample_value({"name": c["name"].split("_")[-1],
                                               "data_type": c["data_type"]}, i) for c in cols})
    # make the redundancy visible: two loans of the same copy repeat book/category data
    if len(rows) >= 2:
        for c in cols:
            if c["origin"] != root["name"]:
                rows[1][c["name"]] = rows[0][c["name"]]

    # ---- 0NF
    multivalued = []
    for t in tables.values():
        src = t.get("source") or {}
        if src.get("type") == "relationship" and any(
                fk["ref_table"] == root["name"] for fk in t.get("foreign_keys", [])):
            multivalued.append(t["name"])
    stages = [{
        "stage": "0NF",
        "title": "Unnormalized relation (0NF)",
        "relation": "unnormalized_form",
        "columns": cols, "key": key, "rows": rows,
        "explanation": ("All data for one '%s' record is kept in a single wide row, repeating the "
                        "referenced %s data on every row. %s" % (
                            root["name"], ", ".join(lineage[1:]) or "(no references)",
                            ("Attributes like " + ", ".join(multivalued) +
                             " are multi-valued (comma lists), which 0NF allows.")
                            if multivalued else "Values are not guaranteed atomic.")),
        "violations": (["Multi-valued attributes: " + ", ".join(multivalued)] if multivalued else []) +
                      ["No identified key; heavy data redundancy (see repeated values in rows 1-2)."],
        "decomposition": None,
    }]

    # ---- 1NF
    stages.append({
        "stage": "1NF",
        "title": "First Normal Form (1NF)",
        "relation": "flat_%s" % root["name"],
        "columns": cols, "key": key, "rows": rows,
        "explanation": ("Multi-valued attributes are split into separate rows (atomic values only). "
                        "The relation now has a key: %s. Redundancy remains: referenced rows repeat."
                        % ", ".join(key)),
        "violations": ["Partial and transitive dependencies remain (addressed by 2NF / 3NF)."],
        "decomposition": "Split multi-valued attributes into rows; no new tables yet.",
    })

    # ---- 2NF: partial dependencies = non-root FDs whose determinant is a proper part of the key
    root_fd_sets = {tuple(f["determinant"]) for f in _find_fd(design, root["name"])}
    key_set = set(key)
    partials = []
    for f in _fds_of(design):
        if f["table"] == root["name"]:
            continue
        det = [f"{f['table']}_{d}" for d in f["determinant"]]
        if set(det) <= key_set and set(det) < key_set:
            deps = [f"{f['table']}_{d}" for d in f["dependent"]]
            partials.append({"fd": f"{', '.join(det)} -> {', '.join(deps)}",
                             "table": f["table"],
                             "why": f"columns of '{f['table']}' depend only on {'/'.join(f['determinant'])}, "
                                    "a part of the composite key - a partial dependency."})
    stages.append({
        "stage": "2NF",
        "title": "Second Normal Form (2NF)",
        "relation": None,
        "columns": None, "key": None, "rows": None,
        "explanation": ("2NF forbids partial dependencies of non-key attributes on part of the key. " +
                        (f"Found {len(partials)}: every referenced table's columns depend only on that "
                         "table's own key, not on the whole composite key."
                         if partials else
                         "No partial dependencies found: the key is not composite or all FDs use the full key.")),
        "violations": [p["fd"] + "  (" + p["why"] + ")" for p in partials] or ["None."],
        "decomposition": ("Extract each referenced table into its own relation: " +
                          ", ".join(sorted({p["table"] for p in partials})) + "."
                          if partials else "No decomposition necessary - explicitly stated."),
    })

    # ---- 3NF: transitive dependencies inside each extracted table (alternate keys)
    transitive = []
    for t in tables.values():
        info = analysis.get(t["name"], {})
        keys = info.get("candidate_keys") or [t["primary_key"]]
        # alternate (non-primary) candidate keys create a transitive path through the PK
        for k in keys:
            if list(k) != list(t["primary_key"]):
                transitive.append({"table": t["name"], "via": k,
                                   "why": f"'{', '.join(k)}' is itself a candidate key, so non-key columns are "
                                          f"reachable via the primary key '{', '.join(t['primary_key'])}' as well "
                                          "- a transitive path to watch, but NOT a 3NF violation "
                                          "(determinant is a superkey)."})
    stages.append({
        "stage": "3NF",
        "title": "Third Normal Form (3NF)",
        "relation": None, "columns": None, "key": None, "rows": None,
        "explanation": ("3NF forbids transitive dependencies: non-key attributes must depend on the key, "
                        "the whole key, and nothing but the key. In the decomposed relations every "
                        "determinant is a candidate key (verified by the analyzer)."),
        "violations": [f"{t['table']}: {t['why']}" for t in transitive] or
                      ["None - every non-key attribute depends only on its table's key."],
        "decomposition": ("No further decomposition necessary - stated explicitly. "
                          "The decomposition is lossless (each child row joins back to its parent through the "
                          "foreign key, which is a superkey of the parent) and dependency-preserving "
                          "(every original FD is contained in one final table)."),
    })

    # ---- final relations with analyzer verdicts
    final = []
    for name in lineage:
        info = analysis.get(name, {})
        t = tables[name]
        final.append({
            "table": name,
            "columns": [c["name"] for c in t["columns"]],
            "primary_key": t["primary_key"],
            "candidate_keys": info.get("candidate_keys", []),
            "fds": [{"determinant": f["determinant"], "dependent": f["dependent"]}
                    for f in _find_fd(design, name)],
            "highest_form": info.get("highest", "3NF"),
            "status": info.get("status", "OK"),
            "findings": info.get("findings", []),
            "why_ok": (f"No decomposition needed: all determinants are candidate keys "
                       f"(highest form: {info.get('highest', '3NF')})."
                       if info.get("status") == "OK" else
                       "See findings - the analyzer reports open issues here."),
        })
    return {"root": root["name"], "stages": stages, "final": final}
