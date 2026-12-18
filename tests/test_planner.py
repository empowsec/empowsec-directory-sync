"""The plan: matching, the ownership rule, attribute changes and the safety limits (no HTTP)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from empowsec_directory_sync.config import Config, parse_config
from empowsec_directory_sync.planner import Plan, SafetyLimits, build_plan, is_managed
from empowsec_directory_sync.sources.base import SkippedUser, SourceResult, SourceUser
from empowsec_directory_sync.state import InvitationState

from .conftest import entra_config

NOW = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
ON = SafetyLimits(allow_removals=True, max_removals=100, max_removal_percent=100)


def config(**sync: Any) -> Config:
    data = entra_config()
    data["sync"].update(sync)
    return parse_config(data)


def person(email: str, name: str = "", aliases: tuple[str, ...] = (), **record: Any) -> SourceUser:
    record = {"displayName": name or email.split("@")[0].title(), "mail": email, **record}
    return SourceUser(id=f"id-{email}", email=email, aliases=aliases, record=record)


def member(user_id: int, email: str, name: str = "", **fields: Any) -> dict[str, Any]:
    user = {
        "id": user_id,
        "name": name or email.split("@")[0].title(),
        "email": email,
        "is_active": True,
        "role": "End User",
        "job_title": None,
        "department": None,
        "office_location": None,
        "created_at": "2026-11-29T10:00:00+00:00",
    }
    user.update(fields)
    return user


def plan_for(
    cfg: Config,
    people: list[SourceUser],
    members: list[dict[str, Any]],
    limits: SafetyLimits = ON,
    state: InvitationState | None = None,
) -> Plan:
    return build_plan(cfg, SourceResult(users=people, description="test"), members, limits=limits, state=state, now=NOW)


def kinds(plan: Plan) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for action in plan.actions:
        result.setdefault(action.kind, []).append(action.email)
    return result


def test_creates_updates_and_leaves_equal_users_alone() -> None:
    people = [
        person("jane.example@example.com", "Jane Example", department="Finance", jobTitle="Analyst"),
        person("john.example@example.com", "John Example", department="Sales"),
        person("joan.example@example.com", "Joan Example"),
    ]
    members = [
        member(1, "john.example@example.com", "John Example", department="Marketing"),
        member(2, "joan.example@example.com", "Joan Example"),
    ]
    plan = plan_for(config(), people, members)
    assert kinds(plan) == {"create": ["jane.example@example.com"], "update": ["john.example@example.com"]}
    create = plan.of_kind("create")[0]
    assert create.fields == {
        "name": "Jane Example",
        "department": "Finance",
        "job_title": "Analyst",
        "role": "End User",
    }
    update = plan.of_kind("update")[0]
    assert [(c.field, c.old, c.new) for c in update.changes] == [("department", "Marketing", "Sales")]
    assert plan.has_changes


def test_matching_is_case_insensitive_and_uses_aliases_and_alias_domains() -> None:
    cfg = parse_config(
        entra_config(
            email={"domain_aliases": {"example.org": "example.com"}}, sync={"managed_domains": ["example.com"]}
        )
    )
    people = [
        person("Jane.Example@Example.com", "Jane Example"),
        person("john.example@example.com", "John Example", aliases=("smtp:j.example@example.com",)),
        person("joan.example@example.com", "Joan Example"),
    ]
    members = [
        member(1, "jane.example@example.com", "Jane Example"),
        member(2, "j.example@example.com", "John Example"),
        member(3, "joan.example@example.org", "Joan Example"),
    ]
    plan = plan_for(cfg, people, members)
    assert plan.actions == []


def test_update_email_moves_an_alias_match_to_the_primary_address() -> None:
    people = [person("john.example@example.com", "John Example", aliases=("j.example@example.com",))]
    members = [member(2, "j.example@example.com", "John Example")]
    plan = plan_for(config(update_email=True), people, members)
    (update,) = plan.of_kind("update")
    assert [(c.field, c.new) for c in update.changes] == [("email", "john.example@example.com")]
    assert update.reason == "matched by alias"


def test_alias_matching_can_be_switched_off() -> None:
    cfg = parse_config(entra_config(email={"match_aliases": False}))
    people = [person("john.example@example.com", aliases=("j.example@example.com",))]
    members = [member(2, "j.example@example.com")]
    plan = plan_for(cfg, people, members, limits=SafetyLimits())
    assert kinds(plan) == {"create": ["john.example@example.com"], "deactivate": ["j.example@example.com"]}


def test_ownership_rule_never_touches_admins_other_roles_other_domains_or_ignored_addresses() -> None:
    cfg = config(ignore_emails=["svc-*@example.com"])
    members = [
        member(1, "admin@example.com", role="Company Admin"),
        member(2, "manager@example.com", role="Helpdesk Manager"),
        member(3, "partner@other.example.net"),
        member(4, "svc-scanner@example.com"),
        member(5, "leaver@example.com"),
    ]
    plan = plan_for(cfg, [person("jane.example@example.com")], members)
    assert [a.email for a in plan.removals] == ["leaver@example.com"]
    assert plan.managed_users == 1
    assert is_managed(members[0], cfg) == "Company Admin (never changed by this tool)"
    assert is_managed(members[1], cfg) is not None
    assert is_managed(members[2], cfg) == "domain is not in sync.managed_domains"
    assert is_managed(members[3], cfg) == "matches sync.ignore_emails"


def test_a_listed_admin_is_skipped_not_updated() -> None:
    members = [member(1, "admin@example.com", "Old Name", role="Company Admin")]
    plan = plan_for(config(), [person("admin@example.com", "New Name")], members)
    assert kinds(plan) == {"skip": ["admin@example.com"]}
    assert "Company Admin" in plan.actions[0].reason


def test_people_outside_the_managed_domains_are_not_created() -> None:
    plan = plan_for(config(), [person("jane@contractor.example.net")], [])
    assert kinds(plan) == {"skip": ["jane@contractor.example.net"]}
    assert not plan.has_changes


def test_extra_managed_roles_are_managed() -> None:
    cfg = config(managed_roles=["End User", "Contractor"])
    plan = plan_for(cfg, [], [member(1, "c@example.com", role="Contractor")], limits=SafetyLimits(True, 5, 100))
    # zero users in scope: the removal is blocked, not planned silently
    assert plan.blocked and "no users in scope" in plan.blocked


def test_removals_are_held_without_allow_removals() -> None:
    plan = plan_for(
        config(), [person("a@example.com")], [member(1, "a@example.com"), member(2, "b@example.com")], SafetyLimits()
    )
    (removal,) = plan.removals
    assert removal.status == "held"
    assert not plan.removals_enabled
    assert not plan.has_changes


def test_deactivate_skips_inactive_users_and_remove_includes_them() -> None:
    members = [member(1, "a@example.com"), member(2, "b@example.com", is_active=False), member(3, "c@example.com")]
    deactivate = plan_for(config(), [person("a@example.com")], members)
    assert kinds(deactivate) == {"deactivate": ["c@example.com"]}
    remove = plan_for(config(removal_action="remove"), [person("a@example.com")], members)
    assert kinds(remove) == {"remove": ["b@example.com", "c@example.com"]}


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        (SafetyLimits(True, max_removals=2, max_removal_percent=100), "exceed max_removals (2)"),
        (SafetyLimits(True, max_removals=100, max_removal_percent=20), "more than max_removal_percent (20%)"),
        (SafetyLimits(True, max_removals=3, max_removal_percent=30), None),
    ],
)
def test_removal_limits(limits: SafetyLimits, expected: str | None) -> None:
    members = [member(i, f"user{i}@example.com") for i in range(1, 11)]
    people = [person(f"user{i}@example.com") for i in range(1, 8)]
    plan = plan_for(config(), people, members, limits)
    assert len(plan.removals) == 3
    if expected is None:
        assert plan.blocked is None
    else:
        assert plan.blocked is not None and expected in plan.blocked


def test_limits_only_warn_while_removals_are_off() -> None:
    members = [member(i, f"user{i}@example.com") for i in range(1, 11)]
    plan = plan_for(config(), [person("user1@example.com")], members, SafetyLimits(False, 2, 100))
    assert plan.blocked is None
    assert any("exceed max_removals" in warning for warning in plan.warnings)


def test_empty_source_never_removes() -> None:
    plan = plan_for(config(), [], [member(1, "a@example.com")], ON)
    assert plan.blocked is not None and "no users in scope" in plan.blocked


def test_source_users_all_filtered_out_counts_as_empty() -> None:
    cfg = parse_config(entra_config(filters={"exclude": [{"attribute": "department", "patterns": ["*"]}]}))
    plan = plan_for(cfg, [person("a@example.com", department="Sales")], [member(1, "a@example.com")], ON)
    assert plan.source_users == 0
    assert plan.blocked is not None


def test_filters_include_and_exclude() -> None:
    cfg = parse_config(
        entra_config(
            filters={
                "include": [{"attribute": "companyName", "patterns": ["Example Ltd"]}],
                "exclude": [{"attribute": "jobTitle", "patterns": ["contractor*"]}],
            }
        )
    )
    people = [
        person("a@example.com", companyName="Example Ltd"),
        person("b@example.com", companyName="Example Ltd", jobTitle="Contractor - IT"),
        person("c@example.com", companyName="Other Ltd"),
    ]
    plan = plan_for(cfg, people, [])
    assert kinds(plan) == {"create": ["a@example.com"]}
    assert sum(plan.source_skipped.values()) == 2


def test_missing_attributes_are_not_cleared_unless_configured() -> None:
    members = [member(1, "a@example.com", "A", department="Finance")]
    people = [person("a@example.com", "A")]
    assert plan_for(config(), people, members).actions == []
    plan = plan_for(config(clear_missing_attributes=True), people, members)
    (update,) = plan.of_kind("update")
    assert [(c.field, c.old, c.new) for c in update.changes] == [("department", "Finance", None)]


def test_long_values_are_cut_and_a_longer_sso_value_is_kept() -> None:
    long = "Department of " + "Very Long Names " * 10
    plan = plan_for(config(), [person("a@example.com", "A", department=long)], [])
    assert len(plan.of_kind("create")[0].fields["department"]) <= 100
    # A longer value set by single sign-on whose start matches is equal.
    members = [member(1, "a@example.com", "A", department=long)]
    assert plan_for(config(), [person("a@example.com", "A", department=long)], members).actions == []


def test_reactivation_is_planned_and_can_be_switched_off() -> None:
    members = [member(1, "a@example.com", "A", is_active=False)]
    (update,) = plan_for(config(), [person("a@example.com", "A")], members).of_kind("update")
    assert [(c.field, c.new) for c in update.changes] == [("is_active", True)]
    assert plan_for(config(reactivate=False), [person("a@example.com", "A")], members).actions == []


def test_update_fields_limits_what_is_compared() -> None:
    members = [member(1, "a@example.com", "Old", department="Old")]
    plan = plan_for(config(update_fields=["department"]), [person("a@example.com", "New", department="New")], members)
    (update,) = plan.of_kind("update")
    assert [c.field for c in update.changes] == ["department"]


def test_duplicates_warn_and_skipped_source_users_are_counted() -> None:
    source = SourceResult(
        users=[person("a@example.com"), SourceUser("other", "A@example.com", (), {"displayName": "A2"})],
        skipped=[SkippedUser("x", "x@example.com", "account disabled")],
        description="test",
    )
    members = [member(1, "dup@example.com"), member(2, "DUP@example.com")]
    plan = build_plan(config(), source, members, limits=SafetyLimits(), now=NOW)
    assert plan.source_skipped == {"account disabled": 1}
    assert any("appears twice in the directory" in w for w in plan.warnings)
    assert any("share the address dup@example.com" in w for w in plan.warnings)


def test_missing_name_falls_back_to_the_local_part() -> None:
    plan = plan_for(config(), [SourceUser("1", "jane.example@example.com", (), {"mail": "x"})], [])
    assert plan.of_kind("create")[0].fields["name"] == "jane.example"
    assert plan.warnings


def test_template_mapping() -> None:
    cfg = parse_config(entra_config(mapping={"name": "{givenName} {surname}", "office_location": "{city}, {country}"}))
    people = [person("a@example.com", givenName="Jane", surname="Example", city="Berlin", country="DE")]
    create = plan_for(cfg, people, []).of_kind("create")[0]
    assert create.fields["name"] == "Jane Example"
    assert create.fields["office_location"] == "Berlin, DE"


def test_pending_invitations_are_not_sent_again_until_they_age(tmp_path: Path) -> None:
    state = InvitationState(tmp_path / "state.json")
    state.record("a@example.com", NOW - timedelta(days=2))
    plan = plan_for(config(), [person("a@example.com")], [], state=state)
    assert kinds(plan) == {"skip": ["a@example.com"]}
    assert "invitation pending since 2026-12-16" in plan.actions[0].reason
    state.record("a@example.com", NOW - timedelta(days=8))
    assert kinds(plan_for(config(), [person("a@example.com")], [], state=state)) == {"create": ["a@example.com"]}


def test_joined_invitees_are_forgotten(tmp_path: Path) -> None:
    state = InvitationState(tmp_path / "state.json")
    state.record("a@example.com", NOW)
    plan_for(config(), [person("a@example.com")], [member(1, "a@example.com")], state=state)
    assert state.invitations == {}
