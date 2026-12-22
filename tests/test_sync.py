"""End to end through the command line: dry run vs apply, removals, safety, 429s, partial failures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from empowsec_directory_sync.errors import ExitCode

from .conftest import Runner, entra_config
from .fakes import COMPANY_KEY, COMPANY_TOKEN, FakeEmpowSec, FakeGraph, _json

WRITES = ("POST", "PUT", "DELETE")


def writes(fake: FakeEmpowSec) -> list[tuple[str, str]]:
    return [call for call in fake.calls if call[0] in WRITES]


@pytest.fixture
def org(graph: FakeGraph, empowsec: FakeEmpowSec) -> tuple[FakeGraph, FakeEmpowSec]:
    """Directory: Jane (new), John (moved department), Joan (unchanged).
    empowsec: John, Joan, a leaver, a Company Admin who is not in the directory, a partner address."""
    graph.user("jane.example@example.com", displayName="Jane Example", department="Finance", jobTitle="Analyst")
    graph.user("john.example@example.com", displayName="John Example", department="Sales")
    graph.user("joan.example@example.com", displayName="Joan Example")
    empowsec.add("john.example@example.com", "John Example", department="Marketing")
    empowsec.add("joan.example@example.com", "Joan Example")
    empowsec.add("leaver@example.com", "Lee Leaver")
    empowsec.add("admin@example.com", "Ada Admin", role="Company Admin")
    empowsec.add("consultant@partner.example.net", "Con Sultant")
    return graph, empowsec


LIMITS = {"managed_domains": ["example.com"], "max_removals": 5, "max_removal_percent": 50}


def test_dry_run_is_the_default_and_changes_nothing(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    code, out, report = run_cli(entra_config(sync=LIMITS))
    assert code == ExitCode.OK
    assert writes(empowsec) == []
    assert "PLAN (dry run, nothing was changed)" in out
    assert "create     1" in out and "update     1" in out
    assert "deactivate 1  (held: removals are off" in out
    assert "jane.example@example.com" in out and "department: Marketing -> Sales" in out
    assert report["command"] == "plan"
    assert report["counts"] == {"create": 1, "update": 1, "deactivate": 1, "remove": 0, "skip": 0}
    assert {a["email"]: a["status"] for a in report["actions"]}["leaver@example.com"] == "held"


def test_plan_with_allow_removals_still_changes_nothing(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    code, _, report = run_cli(entra_config(sync=LIMITS), "plan", "--allow-removals")
    assert code == ExitCode.OK
    assert writes(empowsec) == []
    assert report["removals_enabled"] is True


def test_apply_without_removals(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    code, out, report = run_cli(entra_config(sync=LIMITS), "apply")
    assert code == ExitCode.OK, out
    assert writes(empowsec) == [("PUT", "/api/v1/company/users/1000"), ("POST", "/api/v1/company/users/bulk")]
    jane = empowsec.by_email("jane.example@example.com")
    assert jane is not None and (jane["department"], jane["job_title"], jane["role"]) == (
        "Finance",
        "Analyst",
        "End User",
    )
    assert empowsec.users[1000]["department"] == "Sales"
    assert empowsec.by_email("leaver@example.com")["is_active"] is True  # type: ignore[index]
    assert report["results"] == {"done": 2, "held": 1}
    assert empowsec.bodies[-1] == {
        "users": [
            {
                "name": "Jane Example",
                "email": "jane.example@example.com",
                "role": "End User",
                "job_title": "Analyst",
                "department": "Finance",
            }
        ],
        "send_invite": False,
    }


def test_apply_is_idempotent(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    assert run_cli(entra_config(sync=LIMITS), "--apply", "--allow-removals")[0] == ExitCode.OK
    before = len(writes(empowsec))
    code, _out, report = run_cli(entra_config(sync=LIMITS), "apply", "--allow-removals")
    assert code == ExitCode.OK
    assert len(writes(empowsec)) == before
    assert report["counts"] == {"create": 0, "update": 0, "deactivate": 0, "remove": 0, "skip": 0}


def test_removals_deactivate_only_managed_users(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    code, out, _ = run_cli(entra_config(sync=LIMITS), "apply", "--allow-removals")
    assert code == ExitCode.OK, out
    assert empowsec.by_email("leaver@example.com")["is_active"] is False  # type: ignore[index]
    assert empowsec.by_email("admin@example.com")["is_active"] is True  # type: ignore[index]
    assert empowsec.by_email("consultant@partner.example.net")["is_active"] is True  # type: ignore[index]
    assert ("PUT", "/api/v1/company/users/1002") in writes(empowsec)
    touched = {path for _, path in writes(empowsec)}
    assert "/api/v1/company/users/1003" not in touched and "/api/v1/company/users/1004" not in touched


def test_removal_action_remove(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    code, _, _ = run_cli(entra_config(sync={**LIMITS, "removal_action": "remove"}), "apply", "--allow-removals")
    assert code == ExitCode.OK
    assert ("DELETE", "/api/v1/company/users/1002") in writes(empowsec)
    assert empowsec.by_email("leaver@example.com") is None
    assert empowsec.by_email("admin@example.com") is not None


def test_safety_limit_aborts_before_any_change(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    for index in range(5):
        empowsec.add(f"old{index}@example.com")
    code, out, report = run_cli(entra_config(), "apply", "--allow-removals")
    assert code == ExitCode.SAFETY
    assert writes(empowsec) == []
    assert "STOPPED by a safety rule" in out
    assert report["status"] == "blocked"
    assert "exceed max_removals" in report["blocked"] or "max_removal_percent" in report["blocked"]
    # A one-off override lets an expected large clean-up through.
    code, _, _ = run_cli(
        entra_config(), "apply", "--allow-removals", "--max-removals", "6", "--max-removal-percent", "80"
    )
    assert code == ExitCode.OK
    assert sum(1 for u in empowsec.users.values() if not u["is_active"]) == 6


def test_plan_reports_the_block_too(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    code, _, _ = run_cli(entra_config(sync={**LIMITS, "max_removals": 0}), "plan", "--allow-removals")
    assert code == ExitCode.SAFETY
    code, _, _ = run_cli(entra_config(sync={**LIMITS, "max_removals": 0}), "plan")
    assert code == ExitCode.OK


def test_empty_source_never_removes(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    empowsec.add("a@example.com")
    code, _, report = run_cli(entra_config(sync={**LIMITS, "max_removal_percent": 100}), "apply", "--allow-removals")
    assert code == ExitCode.SAFETY
    assert "no users in scope" in report["blocked"]
    assert writes(empowsec) == []


def test_rate_limit_is_waited_out(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec], sleeps: list[float]) -> None:
    _, empowsec = org
    empowsec.rate_limit_next = 2
    empowsec.retry_after = "7"
    code, out, _ = run_cli(entra_config(sync=LIMITS), "apply")
    assert code == ExitCode.OK, out
    assert sleeps == [7.0, 7.0]
    assert empowsec.by_email("jane.example@example.com") is not None


def test_exhausted_rate_limit_stops_and_the_next_run_resumes(
    run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec], sleeps: list[float]
) -> None:
    _, empowsec = org
    empowsec.rate_limit_next = 10
    empowsec.rate_limit_paths = ("/api/v1/company/users/bulk",)
    code, _out, report = run_cli(entra_config(sync=LIMITS), "apply")
    assert code == ExitCode.INCOMPLETE
    assert "rate limit" in report["error"]
    statuses = {a["email"]: a["status"] for a in report["actions"]}
    assert statuses["john.example@example.com"] == "done"
    assert statuses["jane.example@example.com"] == "not_attempted"
    assert empowsec.by_email("jane.example@example.com") is None
    # Later the limit has passed: the next run only does what is left.
    empowsec.rate_limit_next = 0
    code, _, report = run_cli(entra_config(sync=LIMITS), "apply")
    assert code == ExitCode.OK
    assert report["counts"]["create"] == 1 and report["counts"]["update"] == 0
    assert empowsec.by_email("jane.example@example.com") is not None


def test_partial_bulk_failures(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    for name in ("new", "reserved", "elsewhere"):
        graph.user(f"{name}@example.com")
    empowsec.reserved.add("reserved@example.com")
    empowsec.existing_elsewhere.add("elsewhere@example.com")
    code, out, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.PARTIAL
    actions = {a["email"]: a for a in report["actions"]}
    assert actions["new@example.com"]["status"] == "done"
    assert actions["reserved@example.com"] | {"detail": ""} == {
        "action": "create",
        "email": "reserved@example.com",
        "status": "failed",
        "code": "RESERVED_ADDRESS",
        "fields": {"name": "Reserved", "role": "End User"},
        "detail": "",
    }
    assert actions["elsewhere@example.com"]["status"] == "done"
    assert actions["elsewhere@example.com"]["code"] == "INVITATION_SENT"
    assert "failed" in out and "RESERVED_ADDRESS" in out


def test_raced_row_is_sent_once_more(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    graph.user("new@example.com")
    graph.user("raced@example.com")
    empowsec.racing.add("raced@example.com")
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.OK
    actions = {a["email"]: a for a in report["actions"]}
    assert actions["new@example.com"]["status"] == "done"
    assert actions["raced@example.com"]["status"] == "done"
    assert actions["raced@example.com"]["code"] == "INVITATION_SENT"
    bulk_bodies = [body["users"] for body in empowsec.bodies if isinstance(body, dict) and "users" in body]
    assert [[row["email"] for row in rows] for rows in bulk_bodies] == [
        ["new@example.com", "raced@example.com"],
        ["raced@example.com"],
    ]


def test_raced_row_is_resent_only_once(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph.user("raced@example.com")
    original = empowsec._bulk

    def always_racing(body: dict[str, Any]) -> httpx.Response:
        empowsec.racing.add("raced@example.com")
        empowsec.existing_elsewhere.discard("raced@example.com")
        return original(body)

    monkeypatch.setattr(empowsec, "_bulk", always_racing)
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.PARTIAL
    assert report["actions"][0]["status"] == "failed"
    assert report["actions"][0]["code"] == "EMAIL_ALREADY_EXISTS"
    assert [p for m, p in writes(empowsec)].count("/api/v1/company/users/bulk") == 2


def test_member_added_meanwhile_is_skipped(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph.user("meanwhile@example.com")
    original = empowsec._bulk

    def added_meanwhile(body: dict[str, Any]) -> httpx.Response:
        empowsec.add("meanwhile@example.com", "Meanwhile")
        return original(body)

    monkeypatch.setattr(empowsec, "_bulk", added_meanwhile)
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.OK
    assert report["actions"][0]["status"] == "done"
    assert report["actions"][0]["code"] == "ALREADY_MEMBER"


def test_no_row_created_is_reported_per_row(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    graph.user("reserved@example.com")
    empowsec.reserved.add("reserved@example.com")
    code, _, report = run_cli(entra_config(), "apply")  # the API answers 422 with the per-row body
    assert code == ExitCode.PARTIAL
    assert report["actions"][0]["code"] == "RESERVED_ADDRESS"


def test_sso_claimed_rows_fail_and_the_rest_is_retried(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec
) -> None:
    graph.user("a@example.com")
    graph.user("b@sso.example.com")
    config = entra_config(sync={"managed_domains": ["example.com", "sso.example.com"]})
    empowsec.sso_domains.add("sso.example.com")
    code, _, report = run_cli(config, "apply")
    assert code == ExitCode.PARTIAL
    actions = {a["email"]: a for a in report["actions"]}
    assert actions["b@sso.example.com"]["code"] == "SSO_DOMAIN_CLAIMED"
    assert "sso.example.com" in actions["b@sso.example.com"]["detail"]
    assert actions["a@example.com"]["status"] == "done"
    assert [p for m, p in writes(empowsec)].count("/api/v1/company/users/bulk") == 2


def test_seat_limit_stops_creating(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    for index in range(150):
        graph.user(f"user{index:03d}@example.com")
    graph.page_size = 100
    empowsec.seat_limit = 20
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.PARTIAL
    assert [p for m, p in writes(empowsec)] == ["/api/v1/company/users/bulk"]  # the second batch is not sent
    assert {a["code"] for a in report["actions"]} == {"SEAT_LIMIT_REACHED"}
    assert empowsec.users == {}


def test_more_than_100_new_users_go_in_batches(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    for index in range(205):
        graph.user(f"user{index:03d}@example.com")
    graph.page_size = 999
    code, _, _ = run_cli(entra_config(), "apply")
    assert code == ExitCode.OK
    sizes = [len(body["users"]) for body in empowsec.bodies if isinstance(body, dict) and "users" in body]
    assert sizes == [100, 100, 5]
    assert len(empowsec.users) == 205


def test_row_validation_errors_fail_only_those_rows(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph.user("good@example.com")
    graph.user("bad@example.com")
    original = empowsec._bulk

    def bulk(body: dict[str, Any]) -> Any:
        if any(row["email"] == "bad@example.com" for row in body["users"]):
            index = next(i for i, row in enumerate(body["users"]) if row["email"] == "bad@example.com")
            message = "The name field must not be greater than 255 characters."
            return _json(
                422,
                {
                    "message": message,
                    "errors": {f"users.{index}.name": [message]},
                    "error": {"code": "VALIDATION_ERROR", "message": message},
                },
            )
        return original(body)

    monkeypatch.setattr(empowsec, "_bulk", bulk)
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.PARTIAL
    actions = {a["email"]: a for a in report["actions"]}
    assert actions["bad@example.com"]["code"] == "VALIDATION_ERROR"
    assert actions["good@example.com"]["status"] == "done"


def test_admin_protected_update_fails_that_row_only(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph.user("a@example.com", displayName="A New")
    graph.user("b@example.com", displayName="B New")
    empowsec.add("a@example.com", "A Old")
    empowsec.add("b@example.com", "B Old")
    # The role changed in empowsec after the list was read: the API refuses, the run goes on.
    original = empowsec._update

    def update(user: dict[str, Any], body: dict[str, Any]) -> Any:
        if user["email"] == "a@example.com":
            user["role"] = "Company Admin"
        return original(user, body)

    monkeypatch.setattr(empowsec, "_update", update)
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.PARTIAL
    actions = {a["email"]: a for a in report["actions"]}
    assert actions["a@example.com"]["code"] == "ADMIN_PROTECTED"
    assert actions["b@example.com"]["status"] == "done"


def test_invalid_api_key(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    code, _, report = run_cli(entra_config(), environ={"EMPOWSEC_API_KEY": "csk_wrong"})
    assert code == ExitCode.EMPOWSEC
    assert "401" in report["error"]


def test_missing_scope(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph.user("a@example.com")
    forbidden = _json(403, {"error": {"code": "FORBIDDEN", "message": "Missing required scope: users:write"}})
    monkeypatch.setattr(empowsec, "_bulk", lambda body: forbidden)
    code, _, report = run_cli(entra_config(), "apply")
    assert code == ExitCode.EMPOWSEC
    assert "Missing required scope: users:write" in report["error"]
    assert report["actions"][0]["status"] == "not_attempted"


def test_partner_key_is_refused(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    code, _, report = run_cli(entra_config(), environ={"EMPOWSEC_API_KEY": "rsk_partner"})
    assert code == ExitCode.CONFIG
    assert "Company API key" in report["error"]


def test_oauth_client_credentials(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    _, empowsec = org
    empowsec.oauth_clients["client-1"] = "client-secret-1"
    code, _, _ = run_cli(
        entra_config(),
        environ={"EMPOWSEC_API_KEY": "", "EMPOWSEC_CLIENT_ID": "client-1", "EMPOWSEC_CLIENT_SECRET": "client-secret-1"},
    )
    assert code == ExitCode.OK
    assert empowsec.calls[0] == ("POST", "/api/v1/company/oauth/token")
    assert COMPANY_TOKEN.startswith("cst_")


def test_secrets_from_files(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec], tmp_path: Path) -> None:
    (tmp_path / "key").write_text(COMPANY_KEY + "\n")
    (tmp_path / "entra").write_text("entra-test-secret\n")
    env = {
        "EMPOWSEC_API_KEY": "",
        "EMPOWSEC_API_KEY_FILE": str(tmp_path / "key"),
        "ENTRA_CLIENT_SECRET": "",
        "ENTRA_CLIENT_SECRET_FILE": str(tmp_path / "entra"),
    }
    assert run_cli(entra_config(), environ=env)[0] == ExitCode.OK


def test_missing_credentials(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    code, _, report = run_cli(entra_config(), environ={"EMPOWSEC_API_KEY": ""})
    assert code == ExitCode.CONFIG
    assert "EMPOWSEC_API_KEY" in report["error"]


def test_state_file_remembers_invitations(
    run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec, tmp_path: Path
) -> None:
    graph.user("elsewhere@example.com")
    empowsec.existing_elsewhere.add("elsewhere@example.com")
    state = tmp_path / "state" / "invitations.json"
    config = entra_config(sync={"managed_domains": ["example.com"], "state_file": str(state)})
    assert run_cli(config, "apply")[0] == ExitCode.OK
    assert "elsewhere@example.com" in json.loads(state.read_text())["invitations"]
    code, _, report = run_cli(config, "apply")
    assert code == ExitCode.OK
    assert report["actions"][0]["action"] == "skip"
    assert writes(empowsec).count(("POST", "/api/v1/company/users/bulk")) == 1


def test_json_output(run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec]) -> None:
    code, out, report = run_cli(entra_config(sync=LIMITS), "--format", "json")
    assert code == ExitCode.OK
    assert json.loads(out) | {"started_at": "", "finished_at": ""} == report | {"started_at": "", "finished_at": ""}


def test_validate_makes_no_calls(
    run_cli: Runner, router: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import yaml

    from empowsec_directory_sync.cli import main

    config = tmp_path / "c.yaml"
    config.write_text(yaml.safe_dump(entra_config()))
    env = {"EMPOWSEC_API_KEY": "csk_x", "ENTRA_CLIENT_SECRET": "s"}
    assert main(["validate", "-c", str(config)], environ=env) == ExitCode.OK
    assert "Configuration OK" in capsys.readouterr().out
    assert router.calls.call_count == 0
    assert main(["validate", "-c", str(config)], environ={"EMPOWSEC_API_KEY": "csk_x"}) == ExitCode.CONFIG
    assert "ENTRA_CLIENT_SECRET" in capsys.readouterr().err


def test_config_from_environment_and_missing_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from empowsec_directory_sync.cli import main

    assert main(["plan"], environ={}) == ExitCode.CONFIG
    assert "--config" in capsys.readouterr().err
    assert main(["validate", "--apply"], environ={}) == ExitCode.CONFIG
    assert "cannot be combined" in capsys.readouterr().err
    assert main(["validate"], environ={"EMPOWSEC_SYNC_CONFIG": str(tmp_path / "missing.yaml")}) == ExitCode.CONFIG


def test_report_write_failure(
    org: tuple[FakeGraph, FakeEmpowSec], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import yaml

    from empowsec_directory_sync.cli import main

    config = tmp_path / "c.yaml"
    config.write_text(yaml.safe_dump(entra_config(sync=LIMITS)))
    env = {"EMPOWSEC_API_KEY": "csk_test_EXAMPLEcompanyKEY0000000000000000", "ENTRA_CLIENT_SECRET": "entra-test-secret"}
    code = main(["plan", "-c", str(config), "--report", str(tmp_path)], environ=env)  # a directory
    assert code == ExitCode.CONFIG
    assert "cannot write the report" in capsys.readouterr().err


def test_server_errors_stop_the_run_as_incomplete(
    run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec], monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    _, empowsec = org
    monkeypatch.setattr(empowsec, "_update", lambda user, body: _json(503, {"message": "Down for maintenance"}))
    code, _, report = run_cli(entra_config(sync=LIMITS), "apply")
    assert code == ExitCode.INCOMPLETE
    assert "unavailable" in report["error"]
    assert len(sleeps) == 3  # PUT is idempotent, so the client retried it


def test_races_with_other_admins_are_handled(
    run_cli: Runner, org: tuple[FakeGraph, FakeEmpowSec], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, empowsec = org
    original_bulk = empowsec._bulk

    def bulk(body: dict[str, Any]) -> Any:
        empowsec.add("jane.example@example.com", "Jane Example")  # added in the app meanwhile
        return original_bulk(body)

    def update(user: dict[str, Any], body: dict[str, Any]) -> Any:
        message = "The department field must not be greater than 100 characters."
        errors = {"department": [message]}
        return _json(
            422, {"message": message, "errors": errors, "error": {"code": "VALIDATION_ERROR", "message": message}}
        )

    def delete(user: dict[str, Any]) -> Any:
        del empowsec.users[user["id"]]  # removed in the app meanwhile
        return _json(404, {"message": "User not found", "error": {"code": "NOT_FOUND", "message": "User not found"}})

    monkeypatch.setattr(empowsec, "_bulk", bulk)
    monkeypatch.setattr(empowsec, "_update", update)
    monkeypatch.setattr(empowsec, "_delete", delete)
    config = entra_config(sync={**LIMITS, "removal_action": "remove"})
    code, _, report = run_cli(config, "apply", "--allow-removals")
    assert code == ExitCode.PARTIAL
    actions = {a["email"]: a for a in report["actions"]}
    assert actions["jane.example@example.com"]["status"] == "done"
    assert "already a member" in actions["jane.example@example.com"]["detail"]
    assert actions["leaver@example.com"]["detail"] == "already gone"
    assert actions["john.example@example.com"]["detail"].startswith("department: The department field")
