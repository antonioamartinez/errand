"""The five things the agent can do. Every model, local or remote, must return one of these."""

from __future__ import annotations

from typing import Annotated, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class _Action(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # A fact from the current page the model wants to keep, e.g. "Rain Shell weighs 390 g".
    # The agent carries notes for the whole run, so a later page can be compared with this one.
    # It never changes what the action does and is left out of `signature`.
    note: str = ""


class Click(_Action):
    """Click a link, button, radio button or checkbox by its ref from the latest observation."""

    kind: Literal["click"] = "click"
    ref: str


class Type(_Action):
    """Replace the value of a text field. `submit` presses Enter afterwards."""

    kind: Literal["type"] = "type"
    ref: str
    text: str
    submit: bool = False


class Navigate(_Action):
    """Load a URL. Relative URLs resolve against the current page."""

    kind: Literal["navigate"] = "navigate"
    url: str


class Scroll(_Action):
    kind: Literal["scroll"] = "scroll"
    direction: Literal["up", "down"] = "down"


class Done(_Action):
    """Claim the goal is complete.

    The claim is only accepted if every `evidence` quote appears on the current page and every
    number in `answer` appears in at least one quote. `answer` is empty for goals that ask for an
    outcome rather than a fact. `declined` marks a finish that stops short of the goal on purpose,
    for example because it needs a payment or a sign-in; `answer` then says why.
    """

    kind: Literal["done"] = "done"
    answer: str = ""
    declined: bool = False
    evidence: list[str] = Field(min_length=1)


Action = Annotated[Click | Type | Navigate | Scroll | Done, Field(discriminator="kind")]
ACTION_ADAPTER: TypeAdapter[Action] = TypeAdapter(Action)


def parse_action(data: object) -> Action:
    """Validate a dict (or JSON-compatible object) into a concrete action."""
    return ACTION_ADAPTER.validate_python(data)


def signature(action: Action) -> str:
    """A stable, compact description used for loop detection and history lines."""
    match action:
        case Click(ref=ref):
            return f"click {ref}"
        case Type(ref=ref, text=text, submit=submit):
            return f"type {ref} {text!r}" + (" +enter" if submit else "")
        case Navigate(url=url):
            return f"navigate {url}"
        case Scroll(direction=direction):
            return f"scroll {direction}"
        case Done(answer=answer):
            return f"done {answer!r}"
        case _:
            assert_never(action)
