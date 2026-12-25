"""What the model sees: the interactive elements of a page plus its visible text.

Raw HTML is never sent to a model. Both browser backends reduce a page to the same structure,
so the agent, the models and the checks do not know which backend produced it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

Role = Literal["link", "button", "textbox", "spinbutton", "checkbox", "radio", "combobox"]
TYPABLE: frozenset[str] = frozenset({"textbox", "spinbutton"})

_WS = re.compile(r"\s+")


def normalize_text(raw: str) -> str:
    """Collapse whitespace inside each line and drop blank lines.

    Chromium's `innerText` and the text backend's HTML walk differ in tabs, blank lines and
    trailing spaces; after this they compare equal on the bundled sites.
    """
    lines = (_WS.sub(" ", line).strip() for line in raw.splitlines())
    return "\n".join(line for line in lines if line)


def fold(text: str) -> str:
    """Whitespace-insensitive, case-insensitive form used for every containment check."""
    return _WS.sub(" ", text).strip().casefold()


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


_SENSITIVE_AUTOCOMPLETE_TOKENS = frozenset({"current-password", "new-password", "one-time-code"})
# Names, ids and labels that mark a credential or payment field when autocomplete is missing.
# Deliberately broad: refusing to type into a harmless field costs one step, typing a card
# number into a payment field cannot be undone.
_SENSITIVE_HINT = re.compile(
    r"card|cc-?num|cvv|cvc|csc|security code|expir|passw|passcode|one[- ]?time|otp|\bpin\b",
    re.IGNORECASE,
)


def is_sensitive_field(input_type: str, autocomplete: str, hints: Iterable[str]) -> bool:
    """True for a field the agent must never type into: passwords, payment card details and
    one-time codes. `autocomplete` is split into tokens, so section and billing/shipping
    prefixes such as "billing cc-number" still match, and every cc-* token counts. `hints` are
    the field's name, id and label, checked when autocomplete says nothing."""
    if input_type.lower() == "password":
        return True
    for token in autocomplete.lower().split():
        if token.startswith("cc-") or token in _SENSITIVE_AUTOCOMPLETE_TOKENS:
            return True
    return any(_SENSITIVE_HINT.search(hint) for hint in hints if hint)


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


class Element(BaseModel):
    model_config = ConfigDict(frozen=True)

    ref: str
    role: Role
    name: str
    value: str | None = None
    checked: bool | None = None
    disabled: bool = False
    sensitive: bool = False  # password, card number, one-time code: never typed into
    href: str | None = None

    def describe(self) -> str:
        return f'{self.role} "{self.name}"'


class Observation(BaseModel):
    model_config = ConfigDict(frozen=True)

    url: str
    title: str
    elements: tuple[Element, ...]
    text: str
    status: int = 200

    def element(self, ref: str) -> Element | None:
        return next((e for e in self.elements if e.ref == ref), None)

    @property
    def path(self) -> str:
        return path_of(self.url)

    def contains(self, needle: str) -> bool:
        folded = fold(needle)
        return bool(folded) and folded in fold(self.text)

    def fingerprint(self) -> str:
        """Identifies "the same page in the same state" across steps, ignoring refs and origin.

        Used for loop detection and to check that a replayed run saw what the original saw.
        """
        h = hashlib.sha256()
        h.update(self.path.encode())
        for e in self.elements:
            h.update(f"|{e.role}|{e.name}|{e.value}|{e.checked}|{e.disabled}".encode())
        h.update(self.text.encode())
        return h.hexdigest()[:16]

    def render(
        self, max_text_chars: int = 4000, max_elements: int = 150, max_name_chars: int = 200
    ) -> str:
        """The prompt-facing form: one line per element, then the page text.

        Text and element count are each cut to a limit, and the title and each element's name,
        link and value to max_name_chars, so the page part of the prompt stays bounded however
        big the page is. The cut is reported in the prompt."""

        def cut(s: str) -> str:
            return s if len(s) <= max_name_chars else s[:max_name_chars] + "..."

        origin = origin_of(self.url)
        lines = [f"URL: {self.url}", f"Title: {cut(self.title)}"]
        if self.status >= 400:
            lines.append(f"HTTP status: {self.status}")
        lines.append("Interactive elements:")
        if not self.elements:
            lines.append("(none)")
        for e in self.elements[:max_elements]:
            parts = [f"[{e.ref}] {e.role} {cut(e.name)!r}"]
            if e.href:
                parts.append(
                    f"-> {cut(path_of(e.href) if origin_of(e.href) == origin else e.href)}"
                )
            if e.value is not None:
                parts.append(f"value={cut(e.value)!r}")
            if e.checked is not None:
                parts.append("checked" if e.checked else "unchecked")
            if e.disabled:
                parts.append("disabled")
            if e.sensitive:
                parts.append("sensitive")
            lines.append(" ".join(parts))
        if len(self.elements) > max_elements:
            lines.append(f"... ({len(self.elements) - max_elements} more elements not shown)")
        text = self.text
        if len(text) > max_text_chars:
            text = text[:max_text_chars] + f"\n... ({len(self.text) - max_text_chars} more chars)"
        lines += ["Page text:", text or "(empty)"]
        return "\n".join(lines)
