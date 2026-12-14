"""Thin wrappers around LiteLLM: one place for chat and embeddings, with token and cost tracking.

Every agent calls chat()/embed() from here, so switching OpenAI <-> Claude is a model-name change,
and every call reports its cost (you will compare models on cost in Phase 7).
"""
from __future__ import annotations

from dataclasses import dataclass

import litellm

from datapilot.config import settings

litellm.drop_params = True  # silently drop params a model doesn't support (e.g. temperature)
litellm.suppress_debug_info = True


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.prompt_tokens + other.prompt_tokens,
                     self.completion_tokens + other.completion_tokens,
                     self.cost_usd + other.cost_usd)

    def __str__(self) -> str:
        return f"{self.prompt_tokens} in / {self.completion_tokens} out tokens, ${self.cost_usd:.5f}"


def _cost(response) -> float:
    try:
        cost = (getattr(response, "_hidden_params", None) or {}).get("response_cost")
        return float(cost if cost is not None else litellm.completion_cost(completion_response=response))
    except Exception:  # noqa: BLE001 - unknown model pricing should never break a call
        return 0.0


def chat(messages: list[dict], model: str | None = None, temperature: float = 0.0) -> tuple[str, Usage]:
    """Send a chat request; return (text, usage)."""
    response = litellm.completion(model=model or settings.llm_fast_model,
                                  messages=messages, temperature=temperature)
    u = response.usage
    usage = Usage(u.prompt_tokens or 0, u.completion_tokens or 0, _cost(response))
    return (response.choices[0].message.content or "").strip(), usage


def embed(texts: list[str], model: str | None = None, batch_size: int = 64) -> tuple[list[list[float]], Usage]:
    """Embed texts in batches; return (vectors in input order, usage)."""
    vectors: list[list[float]] = []
    usage = Usage()
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        response = litellm.embedding(model=model or settings.embedding_model, input=batch)
        for item in response.data:
            vectors.append(item["embedding"] if isinstance(item, dict) else item.embedding)
        tokens = getattr(response.usage, "prompt_tokens", 0) or 0
        usage = usage + Usage(tokens, 0, _cost(response))
    return vectors, usage
