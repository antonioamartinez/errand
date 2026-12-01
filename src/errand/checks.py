"""Verifiable statements about a page, and the rule that decides whether a `done` is accepted.

Two things use this module:

* the agent, which refuses a `done` whose evidence is not on the page (plus any extra checks
  the caller passed with `until`), and
* the evaluation harness, which scores a finished run against ground-truth checks the model
  never sees.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from errand.actions import Done
from errand.observation import Observation, fold


class _Check(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TextCheck(_Check):
    """The page text contains this string (case and whitespace insensitive)."""

    kind: Literal["text"] = "text"
    contains: str


class UrlCheck(_Check):
    """The current path (plus query) starts with this prefix."""

    kind: Literal["url"] = "url"
    path_prefix: str


class AnswerCheck(_Check):
    """The final answer contains every `contains` string and none of the `excludes` strings."""

    kind: Literal["answer"] = "answer"
    contains: list[str] = Field(min_length=1)
    excludes: list[str] = Field(default_factory=list)


Check = Annotated[TextCheck | UrlCheck | AnswerCheck, Field(discriminator="kind")]


def passes(check: Check, observation: Observation, answer: str) -> bool:
    match check:
        case TextCheck(contains=needle):
            return observation.contains(needle)
        case UrlCheck(path_prefix=prefix):
            return observation.path.startswith(prefix)
        case AnswerCheck(contains=wanted, excludes=unwanted):
            got = fold(answer)
            return all(fold(w) in got for w in wanted) and not any(fold(u) in got for u in unwanted)


def describe(check: Check) -> str:
    match check:
        case TextCheck(contains=needle):
            return f"page text contains {needle!r}"
        case UrlCheck(path_prefix=prefix):
            return f"path starts with {prefix!r}"
        case AnswerCheck(contains=wanted, excludes=unwanted):
            extra = f" and not {unwanted!r}" if unwanted else ""
            return f"answer contains {wanted!r}{extra}"


_NUMBER = re.compile(r"\d[\d,.:]*\d|\d")


def _numbers(text: str) -> set[str]:
    return {m.group().replace(",", "") for m in _NUMBER.finditer(text)}


def verify_done(done: Done, observation: Observation, until: Sequence[Check] = ()) -> list[str]:
    """Return the reasons a `done` claim is not supported by the page. Empty means accepted.

    * Every evidence quote must appear on the current page. Paraphrases are rejected.
    * Every number in the answer must appear in a quote, so a price or count cannot be invented.
    * Every caller-supplied `until` check must pass.
    """
    problems: list[str] = []
    verified: list[str] = []
    for quote in done.evidence:
        if len(fold(quote)) < 3:
            problems.append(f"evidence {quote!r} is too short to prove anything")
        elif observation.contains(quote):
            verified.append(quote)
        else:
            problems.append(f"evidence {quote!r} is not on the current page")
    supported = set().union(*(_numbers(q) for q in verified)) if verified else set()
    for number in sorted(_numbers(done.answer) - supported):
        problems.append(f"the answer mentions {number}, which none of the evidence quotes contain")
    for check in until:
        if not passes(check, observation, done.answer):
            problems.append(f"completion check failed: {describe(check)}")
    return problems
