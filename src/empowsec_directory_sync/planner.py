"""Compare the directory with the EmpowSec users and decide what to change.

The plan is pure data: computing it reads nothing and changes nothing. Ownership rule: the tool
creates, updates and removes only *managed* EmpowSec users, that is users

- whose e-mail domain is in ``sync.managed_domains``,
- whose role is in ``sync.managed_roles`` (default ``End User``; never ``Company Admin``),
- and whose address does not match ``sync.ignore_emails``.

Every other EmpowSec user is left alone, even when the directory lists them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from .config import COMPANY_ADMIN_ROLE, EMPOWSEC_FIELDS, Config
from .mapping import email_domain, limit_length, matches_any, matches_filters, normalize_email, render
from .sources.base import SourceResult
from .state import InvitationState

__all__ = ["Action", "ActionKind", "Change", "Plan", "SafetyLimits", "build_plan", "is_managed"]

ActionKind = Literal["create", "update", "deactivate", "remove", "skip"]
REMOVAL_KINDS: frozenset[str] = frozenset({"deactivate", "remove"})


@dataclass(frozen=True)
class Change:
    field: str
    old: Any
    new: Any


@dataclass
class Action:
    """One planned change (or a ``skip`` that explains why a person is left out).

    ``status`` starts as ``planned`` (or ``held`` for removals while removals are off) and is set by
    :mod:`.applier` to ``done``, ``failed`` or ``not_attempted``.
    """

    kind: ActionKind
    email: str
    user_id: int | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    reason: str = ""
    status: str = "planned"
    detail: str = ""
    code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"action": self.kind, "email": self.email, "status": self.status}
        if self.user_id is not None:
            data["user_id"] = self.user_id
        if self.fields:
            data["fields"] = dict(self.fields)
        if self.changes:
            data["changes"] = [{"field": c.field, "old": c.old, "new": c.new} for c in self.changes]
        if self.reason:
            data["reason"] = self.reason
        if self.detail:
            data["detail"] = self.detail
        if self.code:
            data["code"] = self.code
        return data


@dataclass(frozen=True)
class SafetyLimits:
    allow_removals: bool = False
    max_removals: int = 25
    max_removal_percent: float = 10.0


@dataclass
class Plan:
    source_description: str
    source_users: int
    source_skipped: dict[str, int]
    empowsec_users: int
    managed_users: int
    removal_action: str
    removals_enabled: bool
    actions: list[Action] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked: str | None = None

    def of_kind(self, *kinds: str) -> list[Action]:
        return [action for action in self.actions if action.kind in kinds]

    @property
    def removals(self) -> list[Action]:
        return [action for action in self.actions if action.kind in REMOVAL_KINDS]

    def counts(self) -> dict[str, int]:
        counter = Counter(action.kind for action in self.actions)
        return {kind: counter.get(kind, 0) for kind in ("create", "update", "deactivate", "remove", "skip")}

    @property
    def has_changes(self) -> bool:
        return any(
            action.kind in ("create", "update") or (action.kind in REMOVAL_KINDS and self.removals_enabled)
            for action in self.actions
        )


def is_managed(user: Mapping[str, Any], config: Config) -> str | None:
    """``None`` when the tool may change this EmpowSec user, otherwise the reason it may not."""
    role = user.get("role") or ""
    email = normalize_email(str(user.get("email") or ""), config.domain_aliases)
    if str(role).casefold() == COMPANY_ADMIN_ROLE.casefold():
        return "Company Admin (never changed by this tool)"
    if role not in config.sync.managed_roles:
        return f"role {role or 'none'!r} is not in sync.managed_roles"
    if email_domain(email) not in config.sync.managed_domains:
        return "domain is not in sync.managed_domains"
    if matches_any(email, config.sync.ignore_emails):
        return "matches sync.ignore_emails"
    return None


def _same(field_name: str, old: Any, new: Any) -> bool:
    if (old or None) == (new or None):
        return True
    if isinstance(old, str) and isinstance(new, str):
        limit = EMPOWSEC_FIELDS[field_name]
        # A longer value set by single sign-on is kept when its start is what we would send.
        return len(old) > limit and old[:limit].rstrip() == new
    return False


@dataclass
class _Desired:
    email: str
    keys: tuple[str, ...]
    fields: dict[str, str | None]


def _desired_users(
    config: Config, source: SourceResult, skipped: Counter[str], warnings: list[str], actions: list[Action]
) -> list[_Desired]:
    desired: list[_Desired] = []
    seen: dict[str, str] = {}
    for user in source.users:
        reason = matches_filters(user.record, config.include, config.exclude)
        if reason is not None:
            skipped[reason] += 1
            continue
        email = normalize_email(user.email, config.domain_aliases)
        if matches_any(email, config.sync.ignore_emails):
            skipped["matches sync.ignore_emails"] += 1
            continue
        if email in seen:
            warnings.append(
                f"{email} appears twice in the directory (objects {seen[email]} and {user.id}); the first wins"
            )
            continue
        seen[email] = user.id
        if email_domain(email) not in config.sync.managed_domains:
            actions.append(Action("skip", email, reason="domain is not in sync.managed_domains"))
            continue
        aliases = (
            tuple(normalize_email(alias, config.domain_aliases) for alias in user.aliases)
            if config.match_aliases
            else ()
        )
        fields = {
            name: limit_length(render(user.record, expr), EMPOWSEC_FIELDS[name])
            for name, expr in config.mapping.items()
        }
        if not fields.get("name"):
            fields["name"] = email.split("@", 1)[0]
            warnings.append(f"{email} has no value for the name mapping; the local part of the address is used")
        desired.append(_Desired(email, tuple(dict.fromkeys((email, *aliases))), fields))
    return desired


def _index(users: Iterable[Mapping[str, Any]], config: Config, warnings: list[str]) -> dict[str, Mapping[str, Any]]:
    index: dict[str, Mapping[str, Any]] = {}
    for user in users:
        email = normalize_email(str(user.get("email") or ""), config.domain_aliases)
        if not email:
            continue
        if email in index:
            warnings.append(f"Two EmpowSec users share the address {email} (ids {index[email]['id']} and {user['id']})")
            continue
        index[email] = user
    return index


def _updates(desired: _Desired, user: Mapping[str, Any], config: Config) -> list[Change]:
    sync = config.sync
    changes: list[Change] = []
    for name in sync.update_fields:
        new = desired.fields.get(name)
        if new is None and not sync.clear_missing_attributes:
            continue
        if new is None and name == "name":
            continue
        old = user.get(name)
        if not _same(name, old, new):
            changes.append(Change(name, old, new))
    current = str(user.get("email") or "")
    if sync.update_email and current.lower() != desired.email:
        changes.append(Change("email", current, desired.email))
    if user.get("is_active") is False and sync.reactivate:
        changes.append(Change("is_active", False, True))
    return changes


def _check_safety(plan: Plan, limits: SafetyLimits, population: int) -> None:
    count = len(plan.removals)
    if count == 0:
        return
    reason: str | None = None
    if plan.source_users == 0:
        reason = (
            f"the directory returned no users in scope, so {count} removal(s) would empty the company; "
            "check the scope (groups, org units, filters)"
        )
    elif count > limits.max_removals:
        reason = f"{count} removal(s) exceed max_removals ({limits.max_removals})"
    elif population and count * 100.0 / population > limits.max_removal_percent:
        share = count * 100.0 / population
        reason = (
            f"{count} removal(s) are {share:.1f}% of the {population} managed users, "
            f"more than max_removal_percent ({limits.max_removal_percent:g}%)"
        )
    if reason is None:
        return
    if limits.allow_removals:
        plan.blocked = reason
    else:
        plan.warnings.append(f"Removals are off; if they were on, the run would stop: {reason}")


def build_plan(
    config: Config,
    source: SourceResult,
    empowsec_users: Sequence[Mapping[str, Any]],
    *,
    limits: SafetyLimits,
    state: InvitationState | None = None,
    now: datetime,
) -> Plan:
    """Decide the creates, updates and removals that make EmpowSec match the directory."""
    warnings: list[str] = []
    skipped: Counter[str] = Counter(item.reason for item in source.skipped)
    actions: list[Action] = []
    desired = _desired_users(config, source, skipped, warnings, actions)
    index = _index(empowsec_users, config, warnings)
    sync = config.sync

    claimed: set[int] = set()
    for person in desired:
        user = next((index[key] for key in person.keys if key in index and index[key]["id"] not in claimed), None)
        if user is None:
            since = state.pending_since(person.email, now, sync.reinvite_after_days) if state else None
            if since is not None:
                actions.append(Action("skip", person.email, reason=f"invitation pending since {since.date()}"))
                continue
            fields: dict[str, Any] = {"name": person.fields["name"]}
            fields.update({k: v for k, v in person.fields.items() if k != "name" and v is not None})
            fields["role"] = sync.create_role
            actions.append(Action("create", person.email, fields=fields))
            continue
        claimed.add(int(user["id"]))
        if state is not None:
            state.forget(person.email)
        refusal = is_managed(user, config)
        if refusal is not None:
            actions.append(Action("skip", str(user["email"]), user_id=int(user["id"]), reason=refusal))
            continue
        changes = _updates(person, user, config)
        if changes:
            reason = "matched by alias" if str(user.get("email") or "").lower() != person.email else ""
            actions.append(
                Action("update", str(user["email"]), user_id=int(user["id"]), changes=changes, reason=reason)
            )

    population = 0
    kind: ActionKind = "deactivate" if sync.removal_action == "deactivate" else "remove"
    for user in empowsec_users:
        if is_managed(user, config) is not None:
            continue
        if kind == "deactivate" and user.get("is_active") is False:
            continue
        population += 1
        if int(user["id"]) in claimed:
            continue
        actions.append(
            Action(
                kind,
                str(user["email"]),
                user_id=int(user["id"]),
                reason="not in the directory scope",
                status="planned" if limits.allow_removals else "held",
            )
        )

    plan = Plan(
        source_description=source.description,
        source_users=len(desired),
        source_skipped=dict(sorted(skipped.items())),
        empowsec_users=len(empowsec_users),
        managed_users=population,
        removal_action=sync.removal_action,
        removals_enabled=limits.allow_removals,
        actions=actions,
        warnings=warnings,
    )
    _check_safety(plan, limits, population)
    return plan
