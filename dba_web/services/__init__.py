"""AI services for the web app. Each stage has its own prompt and validator.

Only rules/ambiguity/design generation call the LLM (via dba_agent.llm.LLMClient).
Normalization, ERD layout and SQL artifacts are computed deterministically from the
canonical design with dba_agent's validated building blocks.
"""
from .common import get_llm_client, LLMUnavailable

__all__ = ["get_llm_client", "LLMUnavailable"]
