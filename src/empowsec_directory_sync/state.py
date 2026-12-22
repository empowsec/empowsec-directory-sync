"""Optional memory of invitations already sent (``sync.state_file``).

An address that already has an empowsec account (for example in another organization) is invited
rather than added; it joins once the person accepts. Without this file every run invites such people
again. With it, the tool waits ``sync.reinvite_after_days`` before inviting the same address again.
The file holds e-mail addresses and dates only.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .errors import ConfigError

__all__ = ["InvitationState"]

_VERSION = 1


class InvitationState:
    def __init__(self, path: Path | None, invitations: dict[str, str] | None = None) -> None:
        self.path = path
        self.invitations: dict[str, str] = dict(invitations or {})

    @classmethod
    def load(cls, path: str | None) -> InvitationState:
        if path is None:
            return cls(None)
        file = Path(path)
        if not file.exists():
            return cls(file)
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"The state file {path!r} cannot be read: {exc}") from exc
        invitations = data.get("invitations") if isinstance(data, dict) else None
        if not isinstance(invitations, dict):
            raise ConfigError(f"The state file {path!r} is not a state file of this tool")
        return cls(file, {str(key): str(value) for key, value in invitations.items()})

    def pending_since(self, email: str, now: datetime, max_age_days: int) -> datetime | None:
        """When ``email`` was invited, if that was less than ``max_age_days`` ago."""
        value = self.invitations.get(email)
        if value is None:
            return None
        try:
            sent = datetime.fromisoformat(value)
        except ValueError:
            return None
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=timezone.utc)
        return sent if now - sent < timedelta(days=max_age_days) else None

    def record(self, email: str, when: datetime) -> None:
        self.invitations[email] = when.astimezone(timezone.utc).isoformat(timespec="seconds")

    def forget(self, email: str) -> None:
        self.invitations.pop(email, None)

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        payload = {"version": _VERSION, "invitations": dict(sorted(self.invitations.items()))}
        temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.path)
