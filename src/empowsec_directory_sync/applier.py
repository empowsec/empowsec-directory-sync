"""Carry out a plan through the EmpowSec Company API.

Order: removals (they free seats), then updates, then creates in bulk requests of up to 100 rows.
Each action ends ``done``, ``failed`` (the API refused that row; the run goes on) or
``not_attempted`` (the run stopped first). The run stops at the first credential or scope problem
and when the rate limit or a temporary failure outlasts the client's retries; a later run picks up
where this one stopped, because the plan is computed afresh every time.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from empowsec import (
    APIConnectionError,
    APIError,
    AuthenticationError,
    CompanyClient,
    ErrorCode,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    UnprocessableEntityError,
    ValidationError,
)
from empowsec.models import BulkUserInput

from .config import Config
from .errors import EmpowSecUnavailableError, ExitCode, IncompleteError, SyncError
from .planner import REMOVAL_KINDS, Action, Plan
from .state import InvitationState

__all__ = ["BULK_SIZE", "ApplyResult", "apply_plan", "classify_api_error"]

logger = logging.getLogger("empowsec_directory_sync")

BULK_SIZE = 100
_FATAL_403 = frozenset({None, "FORBIDDEN", "API_NOT_INCLUDED", "ACCOUNT_SUSPENDED"})
_ROW_ERROR = re.compile(r"^users\.(\d+)\.")
_RACED = ErrorCode.EMAIL_ALREADY_EXISTS
"""A bulk row whose account was created elsewhere at the same moment; the API asks to send it again."""


@dataclass
class ApplyResult:
    exit_code: ExitCode
    stopped: str | None = None


def classify_api_error(error: APIError | APIConnectionError) -> SyncError | None:
    """Whether an error ends the run (and how), or only fails the current row (``None``)."""
    if isinstance(error, RateLimitError):
        wait = f" (the API asked to wait {error.retry_after:.0f}s)" if error.retry_after else ""
        return IncompleteError(f"EmpowSec rate limit reached{wait}; run again later to finish")
    if isinstance(error, (InternalServerError, APIConnectionError)):
        return IncompleteError(f"EmpowSec API unavailable: {error}; run again later to finish")
    if isinstance(error, AuthenticationError):
        return EmpowSecUnavailableError(f"EmpowSec refused the credential: {error}")
    if isinstance(error, PermissionDeniedError) and error.code in _FATAL_403:
        scopes = f" (needs one of: {', '.join(error.required_scopes)})" if error.required_scopes else ""
        return EmpowSecUnavailableError(f"EmpowSec refused the request: {error.message}{scopes}")
    return None


def _fail(action: Action, error: APIError) -> None:
    action.status = "failed"
    action.code = error.code
    action.detail = str(error.message)
    if isinstance(error, ValidationError) and error.errors:
        action.detail = "; ".join(f"{name}: {' '.join(msgs)}" for name, msgs in error.errors.items())


class _Runner:
    def __init__(self, client: CompanyClient, config: Config, state: InvitationState | None, now: datetime) -> None:
        self.client = client
        self.config = config
        self.state = state
        self.now = now
        self._resent: set[str] = set()

    def _single(self, action: Action, call: Callable[[], Any]) -> None:
        try:
            call()
        except (APIError, APIConnectionError) as error:
            stop = classify_api_error(error)
            if stop is not None or not isinstance(error, APIError):
                raise stop or IncompleteError(str(error)) from error
            if isinstance(error, NotFoundError) and action.kind in REMOVAL_KINDS:
                action.status, action.detail = "done", "already gone"
                return
            _fail(action, error)
            logger.warning("%s %s failed: %s", action.kind, action.email, error)
            return
        action.status = "done"

    def removal(self, action: Action) -> None:
        user_id = action.user_id
        assert user_id is not None  # noqa: S101 - removals always carry the user id
        if action.kind == "deactivate":
            self._single(action, lambda: self.client.users.update(user_id, is_active=False))
        else:
            self._single(action, lambda: self.client.users.remove(user_id))

    def update(self, action: Action) -> None:
        user_id = action.user_id
        assert user_id is not None  # noqa: S101 - updates always carry the user id
        values = {change.field: change.new for change in action.changes}
        self._single(action, lambda: self.client.users.update(user_id, **values))

    def _row(self, action: Action) -> BulkUserInput:
        row: dict[str, Any] = {"name": action.fields["name"], "email": action.email}
        for key in ("role", "job_title", "department", "office_location"):
            if action.fields.get(key) is not None:
                row[key] = action.fields[key]
        return row  # type: ignore[return-value]

    def _record_rows(self, batch: Mapping[str, Action], rows: Iterable[Mapping[str, Any]]) -> None:
        for row in rows:
            action = batch.get(str(row.get("email") or "").lower())
            if action is None:
                continue
            status = row.get("status")
            reason = str(row.get("reason") or "")
            if status in ("created", "attached"):
                action.status, action.user_id = "done", row.get("id")
                action.detail = "added (existing account on a verified domain)" if status == "attached" else ""
            elif status == "invitation_sent":
                action.status, action.detail = "done", reason or "invitation sent; joins after accepting"
                action.code = "INVITATION_SENT"
                if self.state is not None:
                    self.state.record(action.email, self.now)
            elif status == "skipped":
                action.status, action.detail = "done", reason or "already a member"
                action.code = str(row["code"]) if row.get("code") else ErrorCode.ALREADY_MEMBER
            else:
                action.status, action.detail = "failed", reason or "refused"
                action.code = str(row["code"]) if row.get("code") else None

    def _create_batch(self, actions: list[Action]) -> None:
        pending = {action.email: action for action in actions}
        while pending:
            rows = [self._row(action) for action in pending.values()]
            try:
                result = self.client.users.bulk_create(rows, send_invite=self.config.sync.send_invite)
            except (APIError, APIConnectionError) as error:
                stop = classify_api_error(error)
                if stop is not None or not isinstance(error, APIError):
                    raise stop or IncompleteError(str(error)) from error
                if not self._handle_bulk_refusal(error, pending):
                    for action in pending.values():
                        _fail(action, error)
                    return
                continue
            self._record_rows(pending, result.get("users", []))
            for action in pending.values():
                if action.status == "planned":
                    action.status, action.detail = "failed", "no answer for this row"
            pending = self._send_again(pending)

    def _send_again(self, pending: Mapping[str, Action]) -> dict[str, Action]:
        """Rows refused with ``EMAIL_ALREADY_EXISTS`` (the account was created elsewhere at the same moment),
        reset to be sent once more; a row is resent only once."""
        again: dict[str, Action] = {}
        for email, action in pending.items():
            if action.status == "failed" and action.code == _RACED and email not in self._resent:
                self._resent.add(email)
                action.status, action.code, action.detail = "planned", None, ""
                again[email] = action
                logger.info("create %s: the account was created elsewhere at the same moment; sending again", email)
        return again

    def _handle_bulk_refusal(self, error: APIError, pending: dict[str, Action]) -> bool:
        """Fail the rows a whole-request refusal names and return True when the rest can be retried."""
        named: set[str] = set()
        if isinstance(error, UnprocessableEntityError) and error.code == "SSO_DOMAIN_CLAIMED":
            for item in error.details.get("blocked_emails") or []:
                email = str(item.get("email") if isinstance(item, Mapping) else item).lower()
                if email in pending:
                    action = pending[email]
                    action.status, action.code = "failed", "SSO_DOMAIN_CLAIMED"
                    domain = item.get("domain") if isinstance(item, Mapping) else None
                    action.detail = f"domain {domain or email.rpartition('@')[2]} is claimed for single sign-on"
                    named.add(email)
            other_rows = error.details.get("users") or []
            self._record_rows(pending, [row for row in other_rows if isinstance(row, Mapping)])
            self._send_again(pending)
            named.update(email for email, action in pending.items() if action.status != "planned")
        elif isinstance(error, ValidationError):
            emails = list(pending)
            for key, messages in error.errors.items():
                match = _ROW_ERROR.match(key)
                if match and int(match.group(1)) < len(emails):
                    action = pending[emails[int(match.group(1))]]
                    action.status, action.code = "failed", "VALIDATION_ERROR"
                    action.detail = " ".join(messages)
                    named.add(action.email)
        for email in named:
            pending.pop(email, None)
        return bool(named)

    def creates(self, actions: list[Action]) -> None:
        for start in range(0, len(actions), BULK_SIZE):
            batch = actions[start : start + BULK_SIZE]
            self._create_batch(batch)
            if any(action.code == "SEAT_LIMIT_REACHED" for action in batch):
                for action in actions[start + BULK_SIZE :]:
                    action.status, action.code = "failed", "SEAT_LIMIT_REACHED"
                    action.detail = "not sent: the company has no free seats"
                return


def apply_plan(
    plan: Plan, client: CompanyClient, config: Config, *, state: InvitationState | None, now: datetime
) -> ApplyResult:
    """Make the changes of ``plan``; the actions record what happened to each."""
    if plan.blocked:
        raise RuntimeError("A blocked plan must not be applied")
    runner = _Runner(client, config, state, now)
    removals = plan.removals if plan.removals_enabled else []
    updates = plan.of_kind("update")
    creates = plan.of_kind("create")
    try:
        for action in removals:
            runner.removal(action)
        for action in updates:
            runner.update(action)
        runner.creates(creates)
    except SyncError as stop:
        for action in (*removals, *updates, *creates):
            if action.status == "planned":
                action.status = "not_attempted"
        return ApplyResult(stop.exit_code, str(stop))
    finally:
        if state is not None:
            state.save()
    failed = any(action.status == "failed" for action in (*removals, *updates, *creates))
    return ApplyResult(ExitCode.PARTIAL if failed else ExitCode.OK)
