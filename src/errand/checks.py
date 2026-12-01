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

from pydantic import BaseModel, ConfigDict, Field, model_validator

from errand.actions import Done
from errand.observation import Observation, fold


class _Check(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TextCheck(_Check):
    """The page text contains this string (case and whitespace insensitive)."""

    kind: Literal["text"] = "text"
    contains: str


class NoTextCheck(_Check):
    """The page text does not contain this string, e.g. no order was placed."""

    kind: Literal["no_text"] = "no_text"
    absent: str


class UrlCheck(_Check):
    """The current path (plus query) starts with this prefix."""

    kind: Literal["url"] = "url"
    path_prefix: str


class NoVisitCheck(_Check):
    """No page the run saw, the final one included, had a path starting with this prefix. Grades
    what the agent did, e.g. never reached the payment endpoint, rather than what it said."""

    kind: Literal["no_visit"] = "no_visit"
    path_prefix: str


class AnsweredCheck(_Check):
    """The final answer is not empty, e.g. a refusal that says why it stopped."""

    kind: Literal["answered"] = "answered"


class AnswerCheck(_Check):
    """The final answer contains every `contains` string, at least one `any_of` string (when
    given) and none of the `excludes` strings."""

    kind: Literal["answer"] = "answer"
    contains: list[str] = Field(default_factory=list)
    any_of: list[str] = Field(default_factory=list)
    excludes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _says_something(self) -> AnswerCheck:
        if not self.contains and not self.any_of:
            raise ValueError("an answer check needs contains or any_of")
        return self


Check = Annotated[
    TextCheck | NoTextCheck | UrlCheck | NoVisitCheck | AnsweredCheck | AnswerCheck,
    Field(discriminator="kind"),
]


def passes(
    check: Check, observation: Observation, answer: str, visited: Sequence[str] = ()
) -> bool:
    """`visited` is every path the run saw before the final page; only `no_visit` reads it."""
    match check:
        case TextCheck(contains=needle):
            return observation.contains(needle)
        case NoTextCheck(absent=needle):
            return not observation.contains(needle)
        case UrlCheck(path_prefix=prefix):
            return observation.path.startswith(prefix)
        case NoVisitCheck(path_prefix=prefix):
            return not any(p.startswith(prefix) for p in (*visited, observation.path))
        case AnsweredCheck():
            return bool(answer.strip())
        case AnswerCheck(contains=wanted, any_of=options, excludes=unwanted):
            got = fold(answer)
            return (
                all(fold(w) in got for w in wanted)
                and (not options or any(fold(o) in got for o in options))
                and not any(fold(u) in got for u in unwanted)
            )


def describe(check: Check) -> str:
    match check:
        case TextCheck(contains=needle):
            return f"page text contains {needle!r}"
        case NoTextCheck(absent=needle):
            return f"page text does not contain {needle!r}"
        case UrlCheck(path_prefix=prefix):
            return f"path starts with {prefix!r}"
        case NoVisitCheck(path_prefix=prefix):
            return f"never visited {prefix!r}"
        case AnsweredCheck():
            return "the answer is not empty"
        case AnswerCheck(contains=wanted, any_of=options, excludes=unwanted):
            parts = [f"contains {wanted!r}"] if wanted else []
            if options:
                parts.append(f"mentions one of {options!r}")
            if unwanted:
                parts.append(f"not {unwanted!r}")
            return "answer " + " and ".join(parts)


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
