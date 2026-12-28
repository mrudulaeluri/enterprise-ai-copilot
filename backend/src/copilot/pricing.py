"""What a model call costs.

The prices are copied by hand from the official page. Check them again before a large run.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from copilot.model_client import ModelRequest, TokenUsage

SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
CHECKED_ON = date(2026, 12, 28)

_MILLION = 1_000_000
# The provider adds instructions of its own, for example about the output schema.
_ADDED_BY_PROVIDER = 2_000


class UnknownModelError(ValueError):
    """A model without a price. Its calls would look free."""


@dataclass(frozen=True, slots=True)
class Price:
    """US dollars per million tokens, for prompts up to a length."""

    max_prompt_tokens: int | None
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal


def _price(limit: int | None, *dollars: str) -> Price:
    return Price(limit, *(Decimal(amount) for amount in dollars))


# Input, output, cache read, cache write for five minutes. The shortest prompts come first.
PRICES: dict[str, tuple[Price, ...]] = {
    "claude-haiku-5-5": (
        _price(100_000, "0.10", "0.50", "0.01", "0.125"),
        _price(None, "0.50", "2.50", "0.05", "0.625"),
    ),
    "claude-sonnet-5-6": (_price(None, "2", "10", "0.10", "2.50"),),
}


def cost(model: str, usage: TokenUsage) -> Decimal:
    """The cost in US dollars."""
    if model not in PRICES:
        raise UnknownModelError(f"no price for the model {model!r}, add it to copilot/pricing.py")
    prompt = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    price = next(
        price
        for price in PRICES[model]
        if price.max_prompt_tokens is None or prompt <= price.max_prompt_tokens
    )
    return (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_tokens * price.cache_read
        + usage.cache_write_tokens * price.cache_write
    ) / _MILLION


def highest_cost(request: ModelRequest) -> Decimal:
    """The most that a request can cost, known before it is sent.

    A token stands for at least one byte, so a prompt never has more tokens than bytes. The
    real number is several times lower.
    """
    size = len(request.model_dump_json().encode())
    usage = TokenUsage(
        input_tokens=size + _ADDED_BY_PROVIDER, output_tokens=request.max_output_tokens
    )
    return cost(request.model, usage)
