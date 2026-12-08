"""Claude as the policy, through the Anthropic SDK. Needs `pip install errand[anthropic]`.

Each step is one stateless request: the system prompt (cached), then the goal, recent steps
and the current page. The model answers by calling exactly one of the five action tools.
Strict tool schemas guarantee well-formed arguments; `tool_choice` stays on auto because
forcing a tool is rejected by current models, so a reply without a tool call is reported back
to the agent as a failed step rather than retried here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pydantic import ValidationError

from errand.actions import parse_action
from errand.models.base import Decision, DecisionContext, DecisionError, ModelError
from errand.models.prompt import SYSTEM_PROMPT, TOOLS, render_context
from errand.usage import Usage

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic

DEFAULT_MODEL = "claude-opus-5-5"


class ClaudeModel:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        client: AsyncAnthropic | None = None,
        effort: str = "low",
        max_tokens: int = 16_000,
    ) -> None:
        if client is None:
            try:
                from anthropic import AsyncAnthropic
            except ImportError as exc:
                raise ModelError(
                    "the anthropic package is not installed; run `uv sync --extra anthropic`"
                ) from exc
            try:
                client = AsyncAnthropic()
            except Exception as exc:  # e.g. no ANTHROPIC_API_KEY
                raise ModelError(f"cannot create the Anthropic client: {exc}") from exc
        self._client = client
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self.name = f"claude:{model}"
        self.usage = Usage()  # every call this instance made, for the eval's cost totals

    async def decide(self, context: DecisionContext) -> Decision:
        import anthropic

        try:
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=[
                    {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
                ],
                tools=cast(Any, [{**tool, "strict": True} for tool in TOOLS]),
                tool_choice={"type": "auto"},
                output_config=cast(Any, {"effort": self._effort}),
                messages=[{"role": "user", "content": render_context(context)}],
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.APIError as exc:
            raise ModelError(f"Anthropic API error: {exc}") from exc
        except TypeError as exc:
            if "authentication" not in str(exc):
                raise
            raise ModelError("no Anthropic credentials; set ANTHROPIC_API_KEY") from exc

        usage = getattr(response, "usage", None)
        if usage is not None:
            self.usage.record(getattr(response, "model", None) or self._model, usage)
        if response.stop_reason == "refusal":
            raise ModelError("the model declined this request")
        thought = " ".join(b.text for b in response.content if b.type == "text").strip()
        calls = [b for b in response.content if b.type == "tool_use"]
        if not calls:
            if response.stop_reason == "max_tokens":
                raise DecisionError("the reply hit max_tokens before choosing an action")
            raise DecisionError("the reply did not call an action tool")
        call = calls[0]
        try:
            action = parse_action({"kind": call.name, **dict(call.input)})
        except ValidationError as exc:
            raise DecisionError(f"invalid {call.name} arguments: {exc.errors()[0]['msg']}") from exc
        return Decision(action, thought)
