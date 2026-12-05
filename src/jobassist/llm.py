"""Thin wrapper around the Claude API: forced tool calls for JSON, prompt caching,
token/cost accounting and a hard per-run budget."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger("jobassist.llm")

# USD per million tokens: (input, output). Haiku's price is for prompts under 100K tokens;
# our prompts are far smaller. Cache reads cost a fraction of input, cache writes 1.25x.
PRICES = {
    "haiku": (0.10, 0.50, 0.10),  # (in, out, cache-read multiplier)
    "sonnet": (2.00, 10.00, 0.05),
    "opus": (4.00, 20.00, 0.05),
}
CACHE_WRITE_MULT = 1.25


def price_for(model: str) -> tuple[float, float, float]:
    m = model.lower()
    for key, value in PRICES.items():
        if key in m:
            return value
    return PRICES["sonnet"]  # unknown model: assume the pricier tier, to stay under budget


def estimate_cost(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0,
                  cache_write: int = 0) -> float:
    pin, pout, cache_mult = price_for(model)
    return (input_tokens * pin + output_tokens * pout + cache_read * pin * cache_mult
            + cache_write * pin * CACHE_WRITE_MULT) / 1_000_000


class BudgetExceeded(RuntimeError):
    pass


class AuthFailed(RuntimeError):
    """Claude rejected the API key (HTTP 401/403): invalid, revoked or expired."""


def is_auth_error(exc: Exception) -> bool:
    name = type(exc).__name__
    if name in {"AuthenticationError", "PermissionDeniedError"}:
        return True
    return getattr(exc, "status_code", None) in (401, 403)


@dataclass
class Budget:
    run_cap: float
    month_spent: float = 0.0
    month_cap: float = float("inf")
    spent: float = 0.0
    calls: int = 0
    on_usage: Callable[..., None] | None = None
    log: list[dict] = field(default_factory=list)

    def remaining(self) -> float:
        return min(self.run_cap - self.spent, self.month_cap - self.month_spent - self.spent)

    def check(self, reserve: float = 0.0) -> None:
        if self.remaining() <= reserve:
            raise BudgetExceeded(
                f"budget reached (run ${self.spent:.3f} of ${self.run_cap:.2f}; "
                f"month ${self.month_spent + self.spent:.2f} of ${self.month_cap:.2f})")

    def record(self, model: str, purpose: str, usage) -> float:
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        cr = getattr(usage, "cache_read_input_tokens", 0) or 0
        cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cost = estimate_cost(model, inp, out, cr, cw)
        self.spent += cost
        self.calls += 1
        entry = dict(model=model, purpose=purpose, input_tokens=inp, output_tokens=out,
                     cache_read=cr, cache_write=cw, cost=cost)
        self.log.append(entry)
        log.info("claude %s %s: in=%d out=%d cache_r=%d cache_w=%d $%.4f", model, purpose,
                 inp, out, cr, cw, cost)
        if self.on_usage:
            self.on_usage(**entry)
        return cost


class Claude:
    """Calls a model with a forced tool so the reply is always JSON matching a schema."""

    def __init__(self, api_key: str, budget: Budget, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, max_retries=2)
        self.client = client
        self.budget = budget

    # Models that reject a forced tool_choice ("tool"/"any"), learned at run time.
    _no_forced_tool: set[str] = set()

    @staticmethod
    def _forced_tool_rejected(e: Exception) -> bool:
        text = str(e).lower()
        return "tool_choice" in text and ("not supported" in text or "unsupported" in text)

    def call_tool(self, *, model: str, purpose: str, system_static: str, system_dynamic: str,
                  user: str, tool_name: str, tool_description: str, schema: dict,
                  max_tokens: int = 1500, reserve: float = 0.002) -> tuple[dict, float]:
        """Return the tool input Claude produced, plus the call's cost.

        Asks for a forced tool call first. Some models reject a forced tool_choice; for those
        it falls back to tool_choice "auto" with an explicit instruction to call the tool, and
        retries once if the reply has no tool call.
        """
        self.budget.check(reserve)
        system = [{"type": "text", "text": system_static,
                   "cache_control": {"type": "ephemeral"}}]
        if system_dynamic:
            system.append({"type": "text", "text": system_dynamic})
        tools = [{"name": tool_name, "description": tool_description, "input_schema": schema}]
        nudge = (f"\n\nRespond only by calling the {tool_name} tool with your complete answer. "
                 "Do not reply with plain text.")

        def create(forced: bool, prompt: str):
            try:
                return self.client.messages.create(
                    model=model, max_tokens=max_tokens, system=system,
                    messages=[{"role": "user", "content": prompt}], tools=tools,
                    tool_choice=({"type": "tool", "name": tool_name} if forced
                                 else {"type": "auto"}),
                )
            except Exception as e:
                if is_auth_error(e):
                    raise AuthFailed(f"{purpose}: {type(e).__name__}") from e
                raise

        forced = model not in self._no_forced_tool
        try:
            resp = create(forced, user if forced else user + nudge)
        except Exception as e:
            if not (forced and self._forced_tool_rejected(e)):
                raise
            log.info("%s rejects a forced tool_choice; using auto for this model", model)
            self._no_forced_tool.add(model)
            forced = False
            resp = create(False, user + nudge)

        total = 0.0
        for attempt in range(2):
            total += self.budget.record(model, purpose, resp.usage)
            for block in resp.content:
                if getattr(block, "type", None) == "tool_use" and block.name == tool_name:
                    return dict(block.input), total
            if forced or attempt == 1:
                break
            self.budget.check(reserve)
            resp = create(False, user + nudge + " This is required.")
        raise ValueError(f"{purpose}: model did not return the {tool_name} tool call")
