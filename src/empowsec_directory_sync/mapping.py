"""Attribute paths, templates, e-mail normalisation and filters.

An attribute path walks the raw directory record:

- ``displayName``: a top-level attribute;
- ``name.fullName``: a nested attribute;
- ``organizations[0].title``: an item of a list by position;
- ``organizations[primary].department``: the item with ``primary: true`` (else the first item);
- ``emails[type=work].address``: the first item whose attribute ``type`` equals ``work``.

A template combines attributes: ``"{givenName} {surname}"``. Missing values become empty text.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import AttributeFilter

__all__ = [
    "attribute_roots",
    "check_expression",
    "email_domain",
    "matches_any",
    "matches_filters",
    "normalize_email",
    "render",
    "resolve",
]

_SEGMENT = re.compile(r"^(?P<name>[^.\[\]]+)(?:\[(?P<selector>[^\]]+)\])?$")
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_SPACES = re.compile(r"\s+")


def _check_selector(selector: str) -> None:
    if not (selector.isdigit() or selector == "primary" or ("=" in selector and selector.partition("=")[0].strip())):
        raise ValueError(f"Unknown list selector [{selector}]; use a number, primary or key=value")


def _paths(expression: str) -> list[str]:
    return [path.strip() for path in _PLACEHOLDER.findall(expression)] if "{" in expression else [expression.strip()]


def check_expression(expression: str) -> None:
    """Raise ``ValueError`` when an attribute path or template is not well formed."""
    paths = _paths(expression)
    if not paths:
        raise ValueError(f"The template {expression!r} names no attribute")
    for path in paths:
        for part in path.split("."):
            match = _SEGMENT.match(part.strip())
            if match is None:
                raise ValueError(f"Invalid attribute path {path!r}")
            if match.group("selector") is not None:
                _check_selector(match.group("selector").strip())


def _select(items: list[Any], selector: str) -> Any:
    if selector.isdigit():
        index = int(selector)
        return items[index] if index < len(items) else None
    if selector == "primary":
        for item in items:
            if isinstance(item, Mapping) and item.get("primary") is True:
                return item
        return items[0] if items else None
    if "=" in selector:
        key, _, wanted = selector.partition("=")
        for item in items:
            if isinstance(item, Mapping) and str(item.get(key.strip(), "")).casefold() == wanted.strip().casefold():
                return item
        return None
    _check_selector(selector)
    return None  # pragma: no cover - _check_selector raised


def resolve(record: Mapping[str, Any], path: str) -> Any:
    """The value at ``path`` in ``record``, or ``None`` when any step is missing."""
    current: Any = record
    for part in path.split("."):
        match = _SEGMENT.match(part.strip())
        if match is None:
            raise ValueError(f"Invalid attribute path {path!r}")
        if not isinstance(current, Mapping):
            return None
        current = current.get(match.group("name"))
        selector = match.group("selector")
        if selector is not None:
            if not isinstance(current, list):
                return None
            current = _select(current, selector.strip())
        if current is None:
            return None
    return current


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(_text(item) for item in value if item is not None)
    return str(value)


def render(record: Mapping[str, Any], expression: str) -> str | None:
    """Evaluate an attribute path or a ``{...}`` template; blank results are ``None``."""
    if "{" in expression:
        text = _PLACEHOLDER.sub(lambda match: _text(resolve(record, match.group(1).strip())), expression)
    else:
        text = _text(resolve(record, expression))
    text = _SPACES.sub(" ", text).strip()
    return text or None


def attribute_roots(expressions: Iterable[str]) -> set[str]:
    """Top-level attribute names the expressions read (for Microsoft Graph ``$select``)."""
    roots: set[str] = set()
    for expression in expressions:
        for path in _paths(expression):
            first = path.split(".", 1)[0]
            match = _SEGMENT.match(first)
            if match is not None:
                roots.add(match.group("name"))
    return roots


def normalize_email(address: str, domain_aliases: Mapping[str, str] | None = None) -> str:
    """Lower case, no surrounding whitespace, alias domains replaced by the domain empowsec uses."""
    address = address.strip().lower()
    if address.startswith("smtp:"):
        address = address[5:]
    local, at, domain = address.rpartition("@")
    if not at:
        return address
    if domain_aliases:
        domain = domain_aliases.get(domain, domain)
    return f"{local}@{domain}"


def email_domain(address: str) -> str:
    return address.rpartition("@")[2].lower()


def matches_any(value: str, patterns: Iterable[str]) -> bool:
    """Case-insensitive glob match (``*``, ``?``, ``[abc]``)."""
    folded = value.casefold()
    return any(fnmatch.fnmatchcase(folded, pattern.casefold()) for pattern in patterns)


def _filter_matches(record: Mapping[str, Any], rule: AttributeFilter) -> bool:
    value = render(record, rule.attribute)
    return matches_any(value or "", rule.patterns)


def matches_filters(
    record: Mapping[str, Any], include: Iterable[AttributeFilter], exclude: Iterable[AttributeFilter]
) -> str | None:
    """``None`` when the record passes; otherwise the reason it was filtered out.

    Every ``include`` rule must match; no ``exclude`` rule may match.
    """
    for rule in include:
        if not _filter_matches(record, rule):
            return f"filtered out: {rule.attribute} does not match {', '.join(rule.patterns)}"
    for rule in exclude:
        if _filter_matches(record, rule):
            return f"filtered out: {rule.attribute} matches {', '.join(rule.patterns)}"
    return None


def limit_length(value: str | None, limit: int) -> str | None:
    """Cut a value to ``limit`` characters (the length the empowsec API accepts for the field)."""
    if value is None or len(value) <= limit:
        return value
    return value[:limit].rstrip()
