"""What every directory source returns."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = ["DirectorySource", "SkippedUser", "SourceResult", "SourceUser"]


@dataclass(frozen=True)
class SourceUser:
    """A person in scope with an account that is enabled.

    Attributes:
        id: The directory's object ID.
        email: The address used in EmpowSec (raw; the planner normalises it).
        aliases: Other addresses of the same mailbox (raw), for matching existing EmpowSec users.
        record: The raw directory record, read by the attribute mapping and the filters.
    """

    id: str
    email: str
    aliases: tuple[str, ...] = ()
    record: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SkippedUser:
    """A person in scope who is left out, with the reason (``disabled``, ``guest``, ``no e-mail``...)."""

    id: str
    label: str
    reason: str


@dataclass
class SourceResult:
    users: list[SourceUser] = field(default_factory=list)
    skipped: list[SkippedUser] = field(default_factory=list)
    description: str = ""


class DirectorySource(Protocol):
    name: str

    def fetch(self) -> SourceResult:
        """Read every person in scope. Raises :class:`~empowsec_directory_sync.errors.SourceError`
        when any call fails, so that an incomplete read never leads to removals."""
        ...
