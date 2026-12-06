"""Stages 'normalization' and 'sql': deterministic artifacts computed from the stored
canonical design using dba_agent's analysis and generators (no LLM involved)."""
from dba_agent.normalization_analysis import analyze_design
from dba_agent.schema_sql import generate_schema_sql, quote
from dba_agent.seed_data import SeedError, build_model, coverage_report, render_seed_sql

SEED_RECORD_LIMIT = 5


def _report_root(design):
    """Central table for reports: the entity table with the most foreign keys."""
    entities = [t for t in design["physical"]["tables"]
                if (t.get("source") or {}).get("type") != "relationship"]
    pool = entities or design["physical"]["tables"]
    return max(pool, key=lambda t: len(t.get("foreign_keys", [])))


def roles_sql(design):
    """Authorization (Y-class) rules -> database roles. A generic two-role scheme:
    app_admin (full catalogue management = librarian) and app_user (read + borrow)."""
    dialect = (design.get("dbms") or {}).get("id", "postgresql")
    tables = [t["name"] for t in design["physical"]["tables"]]
    if dialect == "sqlite":
        return ("-- SQLite has no ROLE/GRANT support: enforce authorization rules in the application\n"
                "-- layer (the web demo does exactly this with its librarian/member roles).")
    q = lambda n: quote(dialect, n)
    all_tables = ", ".join(q(t) for t in tables)
    root = _report_root(design)
    comment = ("-- Authorization rules from the design require database roles.\n"
               "-- app_admin: librarians (manage catalogue, copies, fines)\n"
               "-- app_user: members (read catalogue, borrow/return, see own data)")
    grant_user = f"GRANT SELECT ON {all_tables} TO {q('app_user')};"
    grant_user_write = (f"GRANT INSERT, UPDATE ON {q(root['name'])} TO {q('app_user')};"
                        if dialect in ("postgresql", "mysql_mariadb", "sql_server") else "")
    grant_admin = (f"GRANT ALL PRIVILEGES ON {all_tables} TO {q('app_admin')};"
                   if dialect in ("postgresql", "mysql_mariadb") else
                   f"GRANT SELECT, INSERT, UPDATE, DELETE ON {all_tables} TO {q('app_admin')};")
    return "\n".join([comment, f"CREATE ROLE {q('app_admin')};", f"CREATE ROLE {q('app_user')};",
                      grant_user, grant_user_write, grant_admin])


def _display_col(table):
    """Best human-readable column of a table (first non-key string column)."""
    for c in table["columns"]:
        t = (c["data_type"] or "").upper()
        if ("CHAR" in t or "TEXT" in t) and c["name"] not in table["primary_key"]:
            return c["name"]
    return table["primary_key"][0]


def sample_queries(design):
    """At least three SELECT queries satisfying the reporting requirements, derived
    from the design's structure (dialect-aware quoting; standard SQL)."""
    dialect = (design.get("dbms") or {}).get("id", "postgresql")
    tables = design["physical"]["tables"]
    by_name = {t["name"]: t for t in tables}
    q = lambda n: quote(dialect, n)
    root = _report_root(design)
    parents = [by_name[fk["ref_table"]] for fk in root.get("foreign_keys", [])
               if fk["ref_table"] in by_name]

    queries = []
    # Q1: row counts per table (catalogue overview)
    queries.append({
        "name": "row_counts_per_table",
        "purpose": "Reporting: overview of how many rows each table holds.",
        "sql": "\nUNION ALL\n".join(f"SELECT '{t['name']}' AS table_name, COUNT(*) AS rows FROM {q(t['name'])}"
                                     for t in tables) + ";",
    })
    # Q2: detail report joining the central table to its parents
    if parents:
        joins = []
        select_cols = [f"r.{q(root['primary_key'][0])}"]
        for fk, p in zip(root["foreign_keys"], parents):
            alias = f"p_{p['name']}"
            joins.append(f"JOIN {q(p['name'])} {alias} ON {alias}.{q(fk['ref_columns'][0])} = r.{q(fk['columns'][0])}")
            select_cols.append(f"{alias}.{q(_display_col(p))} AS {alias}")
        queries.append({
            "name": f"{root['name']}_detail_report",
            "purpose": f"Reporting: every {root['name']} row with its related "
                       + ", ".join(p["name"] for p in parents) + ".",
            "sql": (f"SELECT {', '.join(select_cols)}\nFROM {q(root['name'])} r\n" + "\n".join(joins) +
                    f"\nORDER BY r.{q(root['primary_key'][0])};"),
        })
    # Q3: aggregate report (count per parent) - the 'most X' report shape
    if parents:
        p = parents[0]
        fk = root["foreign_keys"][0]
        queries.append({
            "name": f"{root['name']}_count_per_{p['name']}",
            "purpose": f"Reporting: number of {root['name']} rows per {p['name']} (ranking report).",
            "sql": (f"SELECT p.{q(_display_col(p))} AS {p['name']}, COUNT(*) AS total\n"
                    f"FROM {q(root['name'])} r JOIN {q(p['name'])} p "
                    f"ON p.{q(fk['ref_columns'][0])} = r.{q(fk['columns'][0])}\n"
                    f"GROUP BY p.{q(_display_col(p))}\nORDER BY total DESC;"),
        })
    # Q4 (library flavour): nullable-date report on the central table first (e.g. open loans)
    ordered = [root] + [t for t in tables if t is not root]
    date_cols = [(t, c) for t in ordered for c in t["columns"]
                 if c.get("nullable") and "DATE" in (c["data_type"] or "").upper()]
    if date_cols:
        t, c = date_cols[0]
        queries.append({
            "name": f"open_{t['name']}_report",
            "purpose": f"Reporting: {t['name']} rows where {c['name']} is not set yet (open items).",
            "sql": (f"SELECT *\nFROM {q(t['name'])}\nWHERE {q(c['name'])} IS NULL\n"
                    f"ORDER BY {q(t['primary_key'][0])};"),
        })
    return queries


def normalization_report(design):
    """Per-table 1NF/2NF/3NF analysis. Returns {table: result} (see dba_agent.normalization_analysis)."""
    return analyze_design(design)


def sql_artifacts(design, seed_records=None):
    """{'schema_sql', 'schema_notes', 'table_order', 'seed_sql', 'seed_coverage',
        'roles_sql', 'sample_queries', 'views_sql'}.

    seed_records: optional {table: [row dicts]}. Without records (or when the schema
    cannot be seeded safely) seed_sql is an empty string with the reason in coverage.
    """
    schema = generate_schema_sql(design)
    out = {
        "schema_sql": schema.sql,
        "schema_notes": schema.notes,
        "table_order": schema.table_order,
        "seed_sql": "",
        "seed_coverage": {},
        "roles_sql": roles_sql(design),
        "sample_queries": sample_queries(design),
    }
    out["views_sql"] = "\n\n".join(
        f"CREATE VIEW {quote((design.get('dbms') or {}).get('id', 'postgresql'), qry['name'])} AS\n"
        + qry["sql"].rstrip(";") + ";" for qry in out["sample_queries"])
    if seed_records:
        try:
            model = build_model(design)
            out["seed_sql"] = render_seed_sql(model, seed_records)
            out["seed_coverage"] = coverage_report(model, seed_records)
        except SeedError as e:
            out["seed_coverage"] = {"error": str(e)}
    return out
