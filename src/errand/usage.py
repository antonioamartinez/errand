"""Token counts and an estimated cost for the API calls a model makes.

Only Claude reports usage; the baseline and scripted models make no calls. Cost is an estimate
from list prices, priced per call by the model that actually answered (a server-side fallback
can answer with a different model). Calls to a model missing from `PRICES` are counted but not
priced, and `unpriced_calls` says how many there were.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# US dollars per million tokens: input, output, 5-minute cache write, cache read.
# Anthropic list prices as of December 2026.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
}


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    unpriced_calls: int = 0

    def record(self, model: str, usage: Any) -> None:
        """Add one API response's `usage` block, priced for `model`."""
        tokens = [
            int(getattr(usage, name, 0) or 0)
            for name in (
                "input_tokens",
                "output_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            )
        ]
        self.calls += 1
        self.input_tokens += tokens[0]
        self.output_tokens += tokens[1]
        self.cache_write_tokens += tokens[2]
        self.cache_read_tokens += tokens[3]
        prices = PRICES.get(model)
        if prices is None:
            self.unpriced_calls += 1
            return
        self.cost_usd += sum(t * p for t, p in zip(tokens, prices, strict=True)) / 1_000_000

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            calls=self.calls + other.calls,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cost_usd=self.cost_usd + other.cost_usd,
            unpriced_calls=self.unpriced_calls + other.unpriced_calls,
        )

    def line(self) -> str:
        cost = f"${self.cost_usd:.2f}"
        if self.unpriced_calls:
            cost += f" (plus {self.unpriced_calls} unpriced calls)"
        return (
            f"{self.calls} API calls, {self.input_tokens:,} input, "
            f"{self.cache_write_tokens:,} cache write, {self.cache_read_tokens:,} cache read, "
            f"{self.output_tokens:,} output tokens, about {cost}"
        )


def total(usages: list[Usage | None]) -> Usage | None:
    """Sum the usages that exist; None when no model reported any."""
    present = [u for u in usages if u is not None]
    if not present:
        return None
    out = Usage()
    for u in present:
        out = out + u
    return out
