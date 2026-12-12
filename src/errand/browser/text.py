"""A JavaScript-free browser: httpx for the network, `html.parser` for the page.

It understands links, forms (GET and POST, with the clicked button's name and value), text
fields, radio buttons, checkboxes and the preselected option of a `<select>` menu, which is
everything the bundled sites use. It exists so the unit tests and the evaluation can run in
milliseconds without Chromium, and so a run can be reproduced on any machine. Playwright
(`errand.browser.playwright`) is the real browser.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import httpx

from errand.actions import Click, Navigate, Scroll, Type
from errand.browser.base import ActionError
from errand.browser.guard import check_origin
from errand.observation import Element, Observation, Role, is_sensitive_field, normalize_text

_BLOCK = frozenset(
    "address article aside blockquote br dd details div dl dt fieldset figcaption figure footer "
    "form h1 h2 h3 h4 h5 h6 header hr legend li main nav ol optgroup option p pre section select "
    "summary table tbody thead tfoot tr ul".split()
)
_CELL = frozenset({"td", "th"})
_SKIP = frozenset({"script", "style", "head", "title", "template", "noscript"})
_MAX_REDIRECTS = 5
_TEXT_INPUTS = frozenset({"text", "email", "search", "tel", "url", "password", ""})
_ASCII_SPACE = re.compile(r"[ \t\n\f\r]+")
_LEADING_INT = re.compile(r"[ \t\n\f\r]*\+?([0-9]+)")


def _display_size(size: str) -> int:
    """A select's size the way HTML parses it: leading digits, and 0 for anything else."""
    match = _LEADING_INT.match(size)
    return int(match.group(1)) if match else 0  # what HTML strips from an option's text


@dataclass
class _Control:
    tag: str
    attrs: dict[str, str]
    form: int | None
    label: list[str] = field(default_factory=list)
    inner: list[str] = field(default_factory=list)
    value: str = ""
    checked: bool = False
    # A <select>: each option's (value, selected, disabled), then the values it would submit.
    options: list[tuple[str, bool, bool]] = field(default_factory=list)
    chosen: list[str] = field(default_factory=list)

    @property
    def type(self) -> str:
        return self.attrs.get("type", "").lower()

    @property
    def role(self) -> Role | None:
        if self.tag == "a":
            return "link" if "href" in self.attrs else None
        if self.tag == "button":
            return "button"
        if self.tag == "textarea":
            return "textbox"
        if self.tag == "select":
            return "combobox"
        if self.tag == "input":
            kind = self.type
            if kind in {"submit", "button", "reset"}:
                return "button"
            if kind == "number":
                return "spinbutton"
            if kind in {"checkbox", "radio"}:
                return kind  # type: ignore[return-value]
            if kind in _TEXT_INPUTS:
                return "textbox"
        return None

    @property
    def is_submit(self) -> bool:
        if self.tag == "button":
            return self.type in {"", "submit"}
        return self.tag == "input" and self.type == "submit"

    def name(self) -> str:
        clean = " ".join
        for candidate in (
            self.attrs.get("aria-label", ""),
            clean(" ".join(self.label).split()),
            clean(" ".join(self.inner).split()) if self.tag in {"a", "button"} else "",
            self.attrs.get("placeholder", ""),
            self.attrs.get("value", "") if self.role == "button" and self.tag == "input" else "",
            self.attrs.get("title", ""),
            self.attrs.get("name", ""),
        ):
            if candidate.strip():
                return " ".join(candidate.split())
        return ""


@dataclass
class _Form:
    action: str
    method: str
    controls: list[_Control] = field(default_factory=list)


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.text: list[str] = []
        self.controls: list[_Control] = []
        self.forms: list[_Form] = []
        self._form: int | None = None
        self._skip = 0
        self._in_title = False
        self._collectors: list[list[str]] = []  # inner text of open <a>, <button>, <label>
        self._open: list[tuple[str, list[str]]] = []
        self._label_for: dict[str, list[str]] = {}
        self._label_stack: list[tuple[str | None, list[str], list[int]]] = []
        self._ids: dict[str, int] = {}
        self._select: _Control | None = None  # the open <select>, whose <option>s are being read
        # Text of an open <option> that has no value attribute.
        self._option: list[str] | None = None
        self._option_attrs: dict[str, str] = {}
        self._optgroup_disabled = False

    # -- structure -------------------------------------------------------------------------
    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k: (v or "") for k, v in attrs_list}
        if tag == "title":
            self._in_title = True
        if tag in _SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in _BLOCK:
            self.text.append("\n")
        elif tag in _CELL:
            self.text.append(" ")
        if tag == "form":
            self.forms.append(
                _Form(attrs.get("action", ""), attrs.get("method", "get").lower() or "get")
            )
            self._form = len(self.forms) - 1
        elif tag == "label":
            self._label_stack.append((attrs.get("for"), [], []))
            self._collectors.append(self._label_stack[-1][1])
        elif tag in {"a", "button", "textarea", "select"}:
            if tag == "textarea":
                self._close_select()
            control = self._add_control(tag, attrs)
            if tag in {"a", "button"}:
                inner = control.inner if control else []  # an <a> without href is plain text
                self._open.append((tag, inner))
                self._collectors.append(inner)
        elif tag == "input":
            self._close_select()  # the HTML parser ends a <select> at an input or textarea
            self._add_control(tag, attrs)
        elif tag == "optgroup" and self._select is not None:
            self._close_option()
            self._optgroup_disabled = "disabled" in attrs
        elif tag == "option" and self._select is not None:
            self._close_option()
            self._option_attrs = attrs
            self._option = []
            self._collectors.append(self._option)

    def _close_option(self) -> None:
        if self._select is None or self._option is None:
            return
        attrs, words = self._option_attrs, self._option
        if self._collectors and self._collectors[-1] is words:
            self._collectors.pop()
        text = _ASCII_SPACE.sub(" ", "".join(words)).strip(" ")
        value = attrs.get("value", text)
        disabled = "disabled" in attrs or self._optgroup_disabled
        self._select.options.append((value, "selected" in attrs, disabled))
        self._option = None

    def _close_select(self) -> None:
        """Work out what a browser would submit: the last option marked selected, else the
        first one that isn't disabled; for a multiple select, every one marked selected.
        Disabled options are never submitted."""
        select = self._select
        if select is None:
            return
        self._close_option()
        options = select.options
        marked = [o for o in options if o[1]]
        if "multiple" in select.attrs:
            picked = marked
        elif _display_size(select.attrs.get("size", "")) > 1:
            picked = marked[-1:]  # a list box starts with nothing selected
        else:
            picked = marked[-1:] or [o for o in options if not o[2]][:1]
        select.chosen = [value for value, _, disabled in picked if not disabled]
        self._select = None
        self._optgroup_disabled = False

    def handle_startendtag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs_list)
        if tag not in {"input", "br", "hr", "img", "meta", "link"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in _BLOCK:
            self.text.append("\n")
        if tag == "form":
            self._form = None
        elif tag == "option":
            self._close_option()
        elif tag == "optgroup":
            self._close_option()
            self._optgroup_disabled = False
        elif tag == "select":
            self._close_select()
        elif tag == "label" and self._label_stack:
            target, words, wrapped = self._label_stack.pop()
            self._collectors.pop()
            if target:
                self._label_for.setdefault(target, []).extend(words)
            for index in wrapped:
                self.controls[index].label.extend(words)
        elif tag in {"a", "button"} and self._open and self._open[-1][0] == tag:
            _, inner = self._open.pop()
            if self._collectors and self._collectors[-1] is inner:
                self._collectors.pop()

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._skip:
            return
        if self._select is not None and self._option is None:
            return  # a browser drops text inside a <select> that isn't in an option
        self.text.append(data)
        for collector in self._collectors:
            collector.append(data)

    # -- controls --------------------------------------------------------------------------
    def _add_control(self, tag: str, attrs: dict[str, str]) -> _Control | None:
        """Record a control; return it if the model will see it."""
        control = _Control(tag, attrs, self._form)
        control.value = attrs.get("value", "")
        control.checked = "checked" in attrs
        if tag == "select":
            self._close_select()
            self._select = control
        if self._form is not None:
            self.forms[self._form].controls.append(control)  # hidden inputs are submitted too
        if control.type == "hidden" or "hidden" in attrs or control.role is None:
            return None
        self.controls.append(control)
        index = len(self.controls) - 1
        if control.attrs.get("id"):
            self._ids[control.attrs["id"]] = index
        if self._label_stack:
            self._label_stack[-1][2].append(index)
        return control

    def finish(self) -> None:
        self._close_select()
        for target, words in self._label_for.items():
            if target in self._ids:
                self.controls[self._ids[target]].label.extend(words)


class _Page:
    def __init__(self, url: str, status: int, html: str) -> None:
        self.url = url
        self.status = status
        parser = _PageParser()
        parser.feed(html)
        parser.close()
        parser.finish()
        self.title = " ".join("".join(parser.title_parts).split())
        self.text = normalize_text("".join(parser.text))
        self.controls = parser.controls
        self.forms = parser.forms

    def element(self, index: int) -> Element:
        c = self.controls[index]
        role = c.role
        assert role is not None
        typable = role in {"textbox", "spinbutton"}
        sensitive = typable and is_sensitive_field(
            c.type,
            c.attrs.get("autocomplete", ""),
            (c.attrs.get("name", ""), c.attrs.get("id", ""), c.name()),
        )
        return Element(
            ref=f"e{index + 1}",
            role=role,
            name=c.name(),
            value=c.value if typable else None,
            checked=c.checked if role in {"checkbox", "radio"} else None,
            disabled="disabled" in c.attrs,
            sensitive=sensitive,
            href=urljoin(self.url, c.attrs["href"]) if role == "link" else None,
        )

    def observation(self) -> Observation:
        return Observation(
            url=self.url,
            title=self.title,
            elements=tuple(self.element(i) for i in range(len(self.controls))),
            text=self.text,
            status=self.status,
        )


class TextBrowser:
    def __init__(self, client: httpx.AsyncClient, allowed_origins: frozenset[str]) -> None:
        self._client = client
        self._allowed = allowed_origins
        self._page: _Page | None = None

    @property
    def page(self) -> _Page:
        if self._page is None:
            raise ActionError("no page is loaded yet")
        return self._page

    async def goto(self, url: str) -> None:
        await self._request("GET", url)

    async def observe(self) -> Observation:
        return self.page.observation()

    async def execute(self, action: Click | Type | Navigate | Scroll) -> None:
        match action:
            case Navigate(url=url):
                await self._request("GET", urljoin(self.page.url, url))
            case Scroll():
                return  # no viewport: every element is already in the observation
            case Click(ref=ref):
                await self._click(self._index(ref))
            case Type(ref=ref, text=text, submit=submit):
                index = self._index(ref)
                control = self.page.controls[index]
                if control.role not in {"textbox", "spinbutton"}:
                    raise ActionError(f'"{control.name()}" is not a text field')
                control.value = text
                if submit:
                    await self._submit(self.page.controls[index], submitter=None)

    def _index(self, ref: str) -> int:
        try:
            index = int(ref.removeprefix("e")) - 1
        except ValueError:
            raise ActionError(f"there is no element {ref} on this page") from None
        if not 0 <= index < len(self.page.controls):
            raise ActionError(f"there is no element {ref} on this page")
        return index

    async def _click(self, index: int) -> None:
        page = self.page
        control = page.controls[index]
        role = control.role
        if role == "link":
            await self._request("GET", urljoin(page.url, control.attrs["href"]))
        elif role == "radio":
            group = control.attrs.get("name")
            for other in page.controls:
                if (
                    other.role == "radio"
                    and other.form == control.form
                    and (other.attrs.get("name") == group)
                ):
                    other.checked = False
            control.checked = True
        elif role == "checkbox":
            control.checked = not control.checked
        elif control.is_submit:
            await self._submit(control, submitter=control)
        elif role == "button":
            raise ActionError(f'button "{control.name()}" does nothing without JavaScript')
        # clicking a text field just focuses it

    async def _submit(self, origin: _Control, submitter: _Control | None) -> None:
        page = self.page
        form_index = origin.form
        if form_index is None:
            raise ActionError("that field is not inside a form, so there is nothing to submit")
        form = page.forms[form_index]
        data: list[tuple[str, str]] = []
        for c in form.controls:
            name = c.attrs.get("name")
            if not name or "disabled" in c.attrs:
                continue
            if c.type == "hidden" or c.role in {"textbox", "spinbutton"}:
                data.append((name, c.value))
            elif c.role in {"checkbox", "radio"}:
                if c.checked:
                    data.append((name, c.attrs.get("value", "on")))
            elif c.tag == "select":
                data.extend((name, value) for value in c.chosen)
            elif c is submitter:
                data.append((name, c.attrs.get("value", "")))
        target = urljoin(page.url, form.action or page.url)
        if form.method == "post":
            await self._request("POST", target, data=data)
        else:
            parts = urlsplit(target)
            await self._request("GET", urlunsplit(parts._replace(query=urlencode(data))))

    async def _request(
        self, method: str, url: str, data: list[tuple[str, str]] | None = None
    ) -> None:
        body = urlencode(data).encode() if data is not None else None
        headers = {"content-type": "application/x-www-form-urlencoded"} if body else None
        for _ in range(_MAX_REDIRECTS + 1):
            # Redirects are followed by hand so every hop passes the origin check.
            check_origin(url, self._allowed)
            try:
                response = await self._client.request(method, url, content=body, headers=headers)
            except httpx.HTTPError as exc:
                raise ActionError(f"request to {url} failed: {exc}") from exc
            if not response.is_redirect:
                break
            url = urljoin(url, response.headers["location"])
            if response.status_code in {301, 302, 303}:
                method, body, headers = "GET", None, None
        else:
            raise ActionError(f"too many redirects from {url}")
        final = str(response.url)
        if "html" not in response.headers.get("content-type", ""):
            raise ActionError(f"{final} is not an HTML page")
        self._page = _Page(final, response.status_code, response.text)


class TextBackend:
    name = "text"

    def __init__(self, timeout_s: float = 10.0) -> None:
        self._timeout = timeout_s

    @asynccontextmanager
    async def session(self, allowed_origins: frozenset[str]) -> AsyncIterator[TextBrowser]:
        async with httpx.AsyncClient(follow_redirects=False, timeout=self._timeout) as client:
            yield TextBrowser(client, allowed_origins)
