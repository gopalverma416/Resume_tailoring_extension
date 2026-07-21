"""Anthropic API wrapper: prompt caching, cost logging, robust JSON parsing.

The tailoring engine talks to Claude through exactly one function here,
`tailor_call`, which owns:
  - the cache_control markers on the invariant blocks (master + KB),
  - a running conversation so retries carry prior context cheaply,
  - token accounting + a per-run cost estimate.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from . import prompts

# Default model. `claude-sonnet-5` is the current Sonnet API string; verify the
# latest at https://docs.claude.com/en/api/overview before pinning long-term.
DEFAULT_MODEL = os.environ.get("RESUME_TAILOR_MODEL", "claude-sonnet-5")
MAX_TOKENS = 8000

# Approximate Sonnet pricing (USD per million tokens) for the cost log. These
# are estimates for logging only — not billing. Update if pricing changes.
PRICE_INPUT = 3.00 / 1_000_000
PRICE_OUTPUT = 15.00 / 1_000_000
PRICE_CACHE_WRITE = 3.75 / 1_000_000
PRICE_CACHE_READ = 0.30 / 1_000_000


class LLMError(RuntimeError):
    """Raised for unrecoverable problems talking to the model."""


@dataclass
class Usage:
    """Accumulated token usage across every call in one tailoring run."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0

    def add(self, raw: Any) -> None:
        self.input_tokens += getattr(raw, "input_tokens", 0) or 0
        self.output_tokens += getattr(raw, "output_tokens", 0) or 0
        self.cache_creation_tokens += getattr(raw, "cache_creation_input_tokens", 0) or 0
        self.cache_read_tokens += getattr(raw, "cache_read_input_tokens", 0) or 0

    def estimated_cost(self) -> float:
        return (
            self.input_tokens * PRICE_INPUT
            + self.output_tokens * PRICE_OUTPUT
            + self.cache_creation_tokens * PRICE_CACHE_WRITE
            + self.cache_read_tokens * PRICE_CACHE_READ
        )

    def summary(self) -> str:
        return (
            f"tokens — in:{self.input_tokens} out:{self.output_tokens} "
            f"cache_write:{self.cache_creation_tokens} cache_read:{self.cache_read_tokens} "
            f"| est. cost: ${self.estimated_cost():.4f}"
        )


@dataclass
class Conversation:
    """Holds the growing message list so retries stay context-cheap.

    The first user turn carries the master resume + KB (marked cacheable) and
    the JD. Subsequent turns append the model's prior JSON and the retry nudge,
    so the model can revise its own last answer instead of starting over.
    """

    client: Any
    model: str
    master_tex: str
    kb_json: str
    usage: Usage = field(default_factory=Usage)
    _messages: list[dict[str, Any]] = field(default_factory=list)

    def _first_user_content(self, jd: str) -> list[dict[str, Any]]:
        # Split so the invariant prefix (master + KB) can be cached, while the
        # JD — which changes every run — is a separate, uncached block.
        invariant = (
            "=== MY MASTER RESUME (LaTeX) ===\n"
            f"{self.master_tex}\n\n"
            "=== MY KNOWLEDGE BASE (JSON) ===\n"
            f"{self.kb_json}\n"
        )
        jd_block = f"\n=== JOB DESCRIPTION ===\n{jd}\n"
        return [
            {
                "type": "text",
                "text": invariant,
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": jd_block},
        ]

    def send_initial(self, jd: str) -> dict[str, Any]:
        self._messages = [{"role": "user", "content": self._first_user_content(jd)}]
        return self._exchange()

    def send_followup(self, nudge: str) -> dict[str, Any]:
        if not self._messages:
            raise LLMError("send_followup called before send_initial")
        self._messages.append({"role": "user", "content": nudge})
        return self._exchange()

    def _exchange(self) -> dict[str, Any]:
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=MAX_TOKENS,
            system=[
                {
                    "type": "text",
                    "text": prompts.SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=self._messages,
        )
        self.usage.add(resp.usage)
        text = _text_from_response(resp)
        # Record the assistant turn so a follow-up can reference it.
        self._messages.append({"role": "assistant", "content": text})
        return parse_tailor_json(text)


def _text_from_response(resp: Any) -> str:
    parts = []
    for block in getattr(resp, "content", []) or []:
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "".join(parts).strip()


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_tailor_json(text: str) -> dict[str, Any]:
    """Parse the model's JSON, tolerating stray fences/preamble.

    Raises LLMError with the raw text attached so the caller can decide whether
    to retry with a repair nudge.
    """
    candidate = text.strip()
    # Strip markdown fences if the model added them despite instructions.
    if candidate.startswith("```"):
        candidate = _FENCE_RE.sub("", candidate).strip()

    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        # Last resort: grab the outermost {...} span.
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(candidate[start : end + 1])
            except json.JSONDecodeError as exc:
                raise LLMError(f"invalid JSON from model: {exc}") from exc
        else:
            raise LLMError("model response contained no JSON object")

    if not isinstance(data, dict) or "tex" not in data:
        raise LLMError('model JSON missing required "tex" key')

    # Normalise the optional list fields so downstream code never KeyErrors.
    for key in ("changes", "keywords_covered", "gaps"):
        data.setdefault(key, [])
        if not isinstance(data[key], list):
            data[key] = [str(data[key])]
    return data


def make_client() -> Any:
    """Construct an Anthropic client, failing loudly if the key is missing."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise LLMError(
            "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and add your "
            "key, or export it in your shell."
        )
    try:
        import anthropic  # imported lazily so --help works without the dep
    except ImportError as exc:
        raise LLMError(
            "The 'anthropic' package is not installed. Run: pip install -r requirements.txt"
        ) from exc
    return anthropic.Anthropic()
