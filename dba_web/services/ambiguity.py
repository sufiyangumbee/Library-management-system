"""Stage 'ambiguity': surface ambiguous requirements with labelled interpretations.

Each ambiguity offers 2-3 interpretations (A/B/C) with consequences, plus the model's
suggested default. The user resolves an ambiguity by picking an interpretation or writing
a clarification; the resolution feeds the design stage.
"""
from dba_agent.errors import InvalidResponseError

from .common import clean_ident, want_list

SYSTEM = """You are a database designer doing requirements analysis. You find genuinely
ambiguous points in a project description - places where two reasonable readings lead to
DIFFERENT schemas. For each you give the candidate interpretations and their consequences.
Answer with JSON only."""

PROMPT = """Project: {name}
Domain: {domain}
Primary entity: {primary_entity}
Constraint rule: {constraint_rule}
Advanced feature: {advanced_feature}
Security: {security}
Reporting: {reporting}
Common tasks: {common_tasks}

Approved business rules so far:
{rules_text}

List 3-6 ambiguities that actually change the database design (not wording nitpicks).
Return ONE JSON object:
{{"ambiguities": [{{"code": "AMB-01", "issue": "short title",
  "explanation": "why this is ambiguous",
  "interpretations": [{{"key": "A", "text": "reading A", "consequences": "schema impact of A"}},
                      {{"key": "B", "text": "reading B", "consequences": "schema impact of B"}}],
  "suggestion": "A"}}]}}"""


def _validate_amb(raw, no):
    issue = str(raw.get("issue") or "").strip()
    if len(issue) < 5:
        raise InvalidResponseError(f"Ambiguity #{no} has no issue text.")
    interps = want_list(raw, "interpretations", min_len=2, what="interpretations")
    out = []
    for j, it in enumerate(interps):
        text = str(it.get("text") or "").strip()
        if not text:
            raise InvalidResponseError(f"Ambiguity #{no}, interpretation #{j + 1} is empty.")
        out.append({"key": str(it.get("key") or chr(65 + j)).strip().upper()[:1] or chr(65 + j),
                    "text": text,
                    "consequences": str(it.get("consequences") or "").strip()})
    keys = [i["key"] for i in out]
    if len(set(keys)) != len(keys):
        raise InvalidResponseError(f"Ambiguity #{no} reuses an interpretation key.")
    return {
        "code": clean_ident(raw.get("code"), "AMB", no),
        "issue": issue,
        "explanation": str(raw.get("explanation") or "").strip(),
        "interpretations": out,
        "suggestion": str(raw.get("suggestion") or "").strip().upper()[:1],
    }


def validate_ambiguities_payload(data):
    items = want_list(data, "ambiguities", min_len=1, what="ambiguities")
    ambs = [_validate_amb(a, i + 1) for i, a in enumerate(items)]
    codes = [a["code"] for a in ambs]
    if len(set(codes)) != len(codes):
        raise InvalidResponseError("Duplicate ambiguity codes.")
    return {"ambiguities": ambs}


def generate_ambiguities(project, rules, client=None):
    """rules: stored rule rows (only approved/proposed ones are shown to the model)."""
    client = client or _default_client()
    rules_text = "\n".join(f"- {r['rule_id']} ({r['classification']}): {r['statement']}" for r in rules) \
                 or "(none yet)"
    prompt = PROMPT.format(rules_text=rules_text, **{k: project.get(k) or "(not specified)" for k in
                           ("name", "domain", "primary_entity", "constraint_rule",
                            "advanced_feature", "security", "reporting", "common_tasks")})
    data = client.complete_json("web:ambiguity", SYSTEM, prompt, validator=validate_ambiguities_payload)
    return data["ambiguities"]


def _default_client():
    from .common import get_llm_client
    return get_llm_client()
