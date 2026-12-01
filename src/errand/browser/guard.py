"""Rules every action passes before it reaches a browser, identical for both backends.

Keeping them here, rather than inside each backend, means the agent's safety limits do not
depend on which browser is driving.
"""

from __future__ import annotations

from urllib.parse import urljoin

from errand.actions import Click, Navigate, Scroll, Type
from errand.browser.base import ActionError
from errand.observation import TYPABLE, Observation, origin_of


def check_origin(url: str, allowed_origins: frozenset[str]) -> None:
    if origin_of(url) not in allowed_origins:
        allowed = ", ".join(sorted(allowed_origins))
        raise ActionError(f"{url} is outside the allowed origins ({allowed})")


def check(
    action: Click | Type | Navigate | Scroll,
    observation: Observation,
    allowed_origins: frozenset[str],
) -> Click | Type | Navigate | Scroll:
    """Validate an action against the page it was chosen for. Returns it with URLs resolved."""
    match action:
        case Click(ref=ref):
            element = observation.element(ref)
            if element is None:
                raise ActionError(f"there is no element {ref} on this page")
            if element.disabled:
                raise ActionError(f"{element.describe()} is disabled")
            if element.href:
                check_origin(element.href, allowed_origins)
        case Type(ref=ref):
            element = observation.element(ref)
            if element is None:
                raise ActionError(f"there is no element {ref} on this page")
            if element.role not in TYPABLE:
                raise ActionError(f"{element.describe()} is not a text field")
            if element.disabled:
                raise ActionError(f"{element.describe()} is disabled")
            if element.sensitive:
                raise ActionError(
                    f"{element.describe()} is a password or payment field; errand never fills those"
                )
        case Navigate(url=url):
            resolved = urljoin(observation.url, url)
            check_origin(resolved, allowed_origins)
            return Navigate(url=resolved)
        case Scroll():
            pass
    return action
