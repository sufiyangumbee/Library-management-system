"""Stage 'rules': generate classified business rules (S/O/T/Y) from the project definition.

Classification (per the assignment): S = Structural (schema-enforceable),
O = Operational (workflow/process), T = derivational (computed/derived data),
Y = authorization (roles/access control). Each rule also lists which ER
components it touches (E=entity, R=relationship, A=attribute, C=cardinality/constraint).
"""
from dba_agent.errors import InvalidResponseError

from .common import clean_ident, str_list, want_list

CLASSIFICATIONS = ("S", "O", "T", "Y")
CLASSIFICATION_NAMES = {"S": "Structural", "O": "Operational", "T": "Derivational", "Y": "Authorization"}
COMPONENTS = ("E", "R", "A", "C")

SYSTEM = """You are a database design assistant. You write precise, testable business rules for a
database project. Every rule gets a classification letter:
  S structural    - enforceable by schema (keys, foreign keys, checks, triggers)
  O operational   - enforced by workflow/application logic
  T derivational  - derived/computed data (totals, balances, report values)
  Y authorization - roles, privileges, access control
And the ER components it constrains: E entity, R relationship, A attribute, C cardinality/constraint.
For each rule say whether it requires a key, a trigger, or access control, and give the rationale.
Answer with JSON only."""

PROMPT = """Project: {name}
Domain: {domain}
Primary entity: {primary_entity}
Constraint rule (from the user): {constraint_rule}
Advanced feature wanted: {advanced_feature}
Security requirements: {security}
Reporting requirements: {reporting}
Common tasks: {common_tasks}

Write 8-12 business rules for this project. Cover at least the user-given constraint rule,
one operational rule and one temporal rule. Return ONE JSON object:
{{"rules": [{{"rule_id": "BR-01", "classification": "S", "statement": "...",
  "purpose": "why this rule exists", "source": "explicit",
  "er_components": ["E"], "affected": ["entity or relationship names"],
  "mechanisms": ["primary_key", "foreign_key", "check", "unique", "not_null", "trigger", "application"],
  "influence": "how this shapes the schema"}}]}}
source is one of: explicit (user said it), inferred (reasonable assumption), clarification (needs the user)."""


def _validate_rule(raw, no):
    stmt = str(raw.get("statement") or "").strip()
    if len(stmt) < 8:
        raise InvalidResponseError(f"Rule #{no} has no real statement.")
    cls = str(raw.get("classification") or "").strip().upper()[:1]
    if cls not in CLASSIFICATIONS:
        raise InvalidResponseError(f"Rule #{no}: classification must be one of {CLASSIFICATIONS}.")
    comps = [c for c in (str(x).upper()[:1] for x in raw.get("er_components") or []) if c in COMPONENTS]
    src = str(raw.get("source") or "inferred").strip().lower()
    if src not in ("explicit", "inferred", "clarification"):
        src = "inferred"
    return {
        "rule_id": clean_ident(raw.get("rule_id"), "BR", no),
        "classification": cls,
        "statement": stmt,
        "source": src,
        "purpose": str(raw.get("purpose") or "").strip(),
        "er_components": comps or ["E"],
        "affected": str_list(raw.get("affected")),
        "mechanisms": str_list(raw.get("mechanisms")),
        "influence": str(raw.get("influence") or "").strip(),
    }


def validate_rules_payload(data):
    """complete_json validator for the rules prompt."""
    items = want_list(data, "rules", min_len=4, what="rules")
    rules = [_validate_rule(r, i + 1) for i, r in enumerate(items)]
    ids = [r["rule_id"] for r in rules]
    if len(set(ids)) != len(ids):
        raise InvalidResponseError("Duplicate rule_id values.")
    return {"rules": rules}


def generate_rules(project, client=None):
    """Call the LLM; returns the validated list of rule dicts (not yet stored)."""
    client = client or _default_client()
    prompt = PROMPT.format(**{k: project.get(k) or "(not specified)" for k in
                              ("name", "domain", "primary_entity", "constraint_rule",
                               "advanced_feature", "security", "reporting", "common_tasks")})
    data = client.complete_json("web:rules", SYSTEM, prompt, validator=validate_rules_payload)
    return data["rules"]


def _default_client():
    from .common import get_llm_client
    return get_llm_client()
