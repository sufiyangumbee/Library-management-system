"""Shared LLM and response-validation helpers for web services."""
import re

from dba_agent.config import load_config
from dba_agent.errors import ConfigError, InvalidResponseError
from dba_agent.llm import LLMClient


class LLMUnavailable(Exception):
    """Raised when no usable LLM config exists (config.json missing/invalid)."""


def get_llm_client(config_path=None):
    try:
        cfg = load_config(config_path)
    except ConfigError as e:
        raise LLMUnavailable(str(e))
    return LLMClient(cfg)


def want_list(data, key, min_len=1, what="items"):
    items = data.get(key)
    if not isinstance(items, list) or len(items) < min_len:
        raise InvalidResponseError(f"Expected '{key}' to be a list with at least {min_len} {what}.")
    for it in items:
        if not isinstance(it, dict):
            raise InvalidResponseError(f"Every {what} entry must be an object.")
    return items


def clean_ident(text, prefix, fallback_no):
    """Normalise a display id like 'BR-3' -> 'BR-03'; keeps unknown text as-is."""
    m = re.match(rf"^{prefix}-?(\d+)$", str(text or "").strip(), re.IGNORECASE)
    if m:
        return f"{prefix}-{int(m.group(1)):02d}"
    return str(text or "").strip() or f"{prefix}-{fallback_no:02d}"


def str_list(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()]
