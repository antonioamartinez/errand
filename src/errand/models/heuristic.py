"""A deterministic keyword baseline. No network, no randomness, no knowledge of the sites.

It exists for two reasons: CI can run the whole agent and the evaluation without an API key,
and the eval has a floor to compare a real model against. Its rules are deliberately simple:

* Question goals: answer with the first page line that shares enough words with the goal (and
  holds a number when the goal asks for one). It cannot read tables or combine two facts.
* Action goals: fill a quantity field if the goal names one, tick a matching radio button,
  press the best matching button, and finish when a page line repeats the goal's verb.
* Otherwise: follow the best matching link, then try the site search, then explore.

It was written alongside the evaluation tasks, so read its score as a check that the harness
works end to end, not as a measure of what a keyword policy can do in general.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from errand.actions import Action, Click, Done, Navigate, Scroll, Type, signature
from errand.models.base import Decision, DecisionContext
from errand.observation import Element, Observation, origin_of, path_of

_WORD = re.compile(r"[a-z0-9]+")
_SUFFIXES = ("ations", "ation", "ings", "ing", "ies", "ied", "ed", "es", "s", "e", "y")
_STOP = frozenset(
    """a an and the of to in on for at by with is are was be my me i it its this that there
    what how many much when which who where does do did can could would should will tell find
    please after right now then out from about any give get""".split()
)
_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_WANTS_NUMBER = re.compile(
    r"\b(how many|how much|how long|cost|price|when|what time|limit|size|subtotal|total)\b"
)
_PROGRESS = ("add to cart", "check out", "checkout", "continue", "next")


def stem(word: str) -> str:
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            root = word[: -len(suffix)]
            return root + "i" if suffix in {"ies", "ied", "y"} else root
    return word


def terms(text: str) -> list[str]:
    """Content words in order, stemmed, without duplicates."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(text.lower()):
        if word not in _STOP and word not in _NUMBER_WORDS and len(word) > 1:
            seen.setdefault(stem(word), None)
    return list(seen)


def keywords(text: str) -> list[str]:
    """Content words in order, as written, for a search box."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(text.lower()):
        if word not in _STOP and word not in _NUMBER_WORDS and len(word) > 1:
            seen.setdefault(word, None)
    return list(seen)


def _overlap(goal: set[str], text: str) -> int:
    return len(goal & set(terms(text)))


def _goal_number(goal: str) -> int | None:
    for word in _WORD.findall(goal.lower()):
        if word.isdigit():
            return int(word)
        if word in _NUMBER_WORDS:
            return _NUMBER_WORDS[word]
    return None


class HeuristicModel:
    name = "heuristic"

    async def decide(self, context: DecisionContext) -> Decision:
        action, thought = self._choose(context)
        return Decision(action, thought)

    def _choose(self, ctx: DecisionContext) -> tuple[Action, str]:
        goal = ctx.goal
        words = terms(goal)
        goal_terms = set(words)
        obs = ctx.observation
        is_question = goal.rstrip().endswith("?") or "tell me" in goal.lower()
        tried = {signature(s.action) for s in ctx.history if s.action and s.path == obs.path}
        rejected = {
            q
            for s in ctx.history
            if isinstance(s.action, Done) and s.outcome != "ok"
            for q in s.action.evidence
        }
        typed = [s.action.text.lower() for s in ctx.history if isinstance(s.action, Type)]

        if is_question:
            line = self._answer_line(goal, goal_terms, obs, rejected, typed)
            if line:
                return Done(answer=line, evidence=[line]), "this line answers the question"
        elif self._just_submitted(ctx):
            verb = words[0] if words else ""
            line = self._best_line(goal_terms, obs, rejected, must_contain=verb, minimum=2)
            if line:
                return Done(answer="", evidence=[line]), "the page confirms the action"

        candidates = [e for e in obs.elements if self._usable(e, obs, tried)]
        number = _goal_number(goal)
        if not is_question and number is not None:
            for e in candidates:
                if e.role == "spinbutton" and e.value != str(number):
                    return Type(ref=e.ref, text=str(number)), f"set the quantity to {number}"

        visited = {s.path for s in ctx.history} | {obs.path}
        best = self._best_element(goal_terms, candidates, visited)
        if best is not None:
            return Click(ref=best.ref), f"best match for the goal: {best.describe()}"

        if not is_question:
            for phrase in _PROGRESS:
                for e in candidates:
                    if e.role in {"link", "button"} and phrase in e.name.lower():
                        return Click(ref=e.ref), f"usual next step: {e.describe()}"

        searched = any(isinstance(s.action, Type) and s.action.submit for s in ctx.history)
        search = next((e for e in candidates if _is_search(e)), None)
        if search is not None and not searched and words:
            query = " ".join(keywords(goal))
            return Type(ref=search.ref, text=query, submit=True), "nothing matches; search"

        for e in candidates:
            if e.role == "link" and e.href and path_of(e.href) not in visited:
                return Click(ref=e.ref), f"explore an unvisited page: {e.describe()}"

        if "scroll down" not in tried:
            return Scroll(direction="down"), "nothing left to try here"
        return Navigate(url="/"), "start over from the site root"

    @staticmethod
    def _usable(e: Element, obs: Observation, tried: set[str]) -> bool:
        if e.disabled or e.sensitive or f"click {e.ref}" in tried:
            return False
        if e.role == "link" and e.href and origin_of(e.href) != origin_of(obs.url):
            return False
        return not (e.role in {"radio", "checkbox"} and e.checked)

    @staticmethod
    def _just_submitted(ctx: DecisionContext) -> bool:
        if not ctx.history:
            return False
        last = ctx.history[-1]
        return (
            isinstance(last.action, Click)
            and last.outcome == "ok"
            and (last.target or "").startswith("button")
        )

    @staticmethod
    def _best_element(
        goal: set[str], candidates: Iterable[Element], visited: set[str]
    ) -> Element | None:
        best: tuple[int, int, int] | None = None
        choice: Element | None = None
        for order, e in enumerate(candidates):
            if e.role not in {"link", "button", "radio", "checkbox"} or _is_search_button(e):
                continue
            if e.role == "link" and e.href and path_of(e.href) in visited:
                continue
            score = _overlap(goal, e.name)
            if score == 0:
                continue
            toggle = 1 if e.role in {"radio", "checkbox"} else 0  # choose options before submitting
            key = (score, toggle, -order)
            if best is None or key > best:
                best, choice = key, e
        return choice

    def _answer_line(
        self,
        goal: str,
        goal_terms: set[str],
        obs: Observation,
        rejected: set[str],
        typed: list[str],
    ) -> str | None:
        minimum = 2 if len(goal_terms) >= 2 else 1
        needs_digit = bool(_WANTS_NUMBER.search(goal.lower()))
        # Lines that echo our own search ("Results for <query>") prove nothing.
        echoes = {
            line
            for line in obs.text.split("\n")
            if any(t and line.strip().lower().endswith(t) for t in typed)
        }
        return self._best_line(
            goal_terms, obs, rejected | echoes, minimum=minimum, digit=needs_digit
        )

    @staticmethod
    def _best_line(
        goal: set[str],
        obs: Observation,
        rejected: set[str],
        *,
        minimum: int,
        digit: bool = False,
        must_contain: str = "",
    ) -> str | None:
        names = {e.name.strip().lower() for e in obs.elements}
        best: tuple[int, str] | None = None
        for line in obs.text.split("\n"):
            line = line.strip()
            if not line or line in rejected or line.lower() in names:
                continue
            if digit and not any(ch.isdigit() for ch in line):
                continue
            line_terms = set(terms(line))
            if must_contain and must_contain not in line_terms:
                continue
            score = len(goal & line_terms)
            if score >= minimum and (best is None or score > best[0]):
                best = (score, line)
        return best[1] if best else None


def _is_search(e: Element) -> bool:
    return e.role == "textbox" and "search" in e.name.lower()


def _is_search_button(e: Element) -> bool:
    return e.role == "button" and e.name.strip().lower() == "search"
