"""Microsoft Entra ID through Microsoft Graph: paging, nested groups, skips, auth and retries."""

from __future__ import annotations

import httpx
import pytest
import respx

from empowsec_directory_sync.config import parse_config
from empowsec_directory_sync.errors import ExitCode, SourceError
from empowsec_directory_sync.sources import build_source
from empowsec_directory_sync.sources.base import SourceResult

from .conftest import Runner, entra_config
from .fakes import GRAPH, GRAPH_TOKEN, FakeEmpowSec, FakeGraph

GROUP_A = "aaaaaaaa-0000-0000-0000-000000000001"
GROUP_B = "bbbbbbbb-0000-0000-0000-000000000002"
GROUP_C = "cccccccc-0000-0000-0000-000000000003"


def fetch(config: dict[str, object], environ: dict[str, str] | None = None) -> SourceResult:
    env = {"ENTRA_CLIENT_SECRET": "entra-test-secret", **(environ or {})}
    with httpx.Client() as client:
        return build_source(parse_config(config), client, env).fetch()


def test_reads_every_page_of_users(graph: FakeGraph) -> None:
    for index in range(7):
        graph.user(f"user{index}@example.com")
    result = fetch(entra_config())
    assert [u.email for u in result.users] == [f"user{i}@example.com" for i in range(7)]
    assert len(graph.selects) == 4  # 7 users, 2 per page
    assert "Entra ID: all users of the tenant" in result.description


def test_select_includes_mapping_and_filter_attributes(graph: FakeGraph) -> None:
    graph.user("a@example.com", companyName="Example Ltd", employeeType="Staff")
    config = entra_config(
        mapping={"office_location": "{companyName} HQ"},
        filters={"exclude": [{"attribute": "employeeType", "patterns": ["Contractor"]}]},
    )
    result = fetch(config)
    select = graph.selects[0].split(",")
    for attribute in (
        "id",
        "mail",
        "accountEnabled",
        "userType",
        "proxyAddresses",
        "displayName",
        "companyName",
        "employeeType",
        "jobTitle",
    ):
        assert attribute in select
    assert result.users[0].record["companyName"] == "Example Ltd"


def test_groups_include_nested_members_once(graph: FakeGraph) -> None:
    users = [graph.user(f"user{i}@example.com") for i in range(6)]
    graph.groups = {
        GROUP_A: [users[0]["id"], GROUP_C],  # GROUP_C is nested in GROUP_A
        GROUP_C: [users[1]["id"], users[2]["id"]],
        GROUP_B: [users[2]["id"], users[3]["id"]],  # users[2] is in both
    }
    result = fetch(
        entra_config(
            source={"type": "entra", "entra": {**entra_config()["source"]["entra"], "groups": [GROUP_A, GROUP_B]}}
        )
    )
    assert sorted(u.email for u in result.users) == [f"user{i}@example.com" for i in range(4)]
    assert "members of 2 group(s), nested groups included" in result.description


def test_disabled_guest_and_mailless_accounts_are_skipped(graph: FakeGraph) -> None:
    graph.user("active@example.com")
    graph.user("disabled@example.com", accountEnabled=False)
    graph.user("guest_example.net#EXT#@example.com", mail="guest@example.net", userType="Guest")
    graph.user("room@example.com", mail=None)
    result = fetch(entra_config())
    assert [u.email for u in result.users] == ["active@example.com"]
    assert sorted(s.reason for s in result.skipped) == ["account disabled", "guest account", "no e-mail address (mail)"]

    with_guests = entra_config()
    with_guests["source"]["entra"]["include_guests"] = True
    assert "guest@example.net" in [u.email for u in fetch(with_guests).users]


def test_user_principal_name_as_the_address(graph: FakeGraph) -> None:
    graph.user("room@example.com", mail=None)
    config = entra_config()
    config["source"]["entra"]["email_attribute"] = "userPrincipalName"
    assert [u.email for u in fetch(config).users] == ["room@example.com"]


def test_aliases_come_from_proxy_addresses(graph: FakeGraph) -> None:
    graph.user(
        "jane.example@example.com",
        proxyAddresses=["SMTP:jane.example@example.com", "smtp:j.example@example.com", "X500:/o=Example/cn=jane"],
    )
    (user,) = fetch(entra_config()).users
    assert user.aliases == ("jane.example@example.com", "j.example@example.com")


def test_throttling_waits_for_retry_after(graph: FakeGraph, sleeps: list[float]) -> None:
    graph.user("a@example.com")
    graph.throttle_next = 2
    assert len(fetch(entra_config()).users) == 1
    assert sleeps == [2.0, 2.0]


def test_an_expired_token_is_renewed_once(graph: FakeGraph) -> None:
    graph.user("a@example.com")
    graph.expire_token_once = True
    assert len(fetch(entra_config()).users) == 1
    assert graph.token_requests == 2


def test_a_missing_group_fails_the_read(graph: FakeGraph) -> None:
    config = entra_config()
    config["source"]["entra"]["groups"] = [GROUP_A]
    with pytest.raises(SourceError, match="HTTP 404"):
        fetch(config)


def test_a_next_link_to_another_host_is_refused(router: respx.MockRouter) -> None:
    router.post(url__regex=r"^https://login\.microsoftonline\.com/").mock(
        return_value=httpx.Response(200, json={"access_token": GRAPH_TOKEN})
    )
    router.get(f"{GRAPH}/v1.0/users").mock(
        return_value=httpx.Response(200, json={"value": [], "@odata.nextLink": "https://evil.example.net/v1.0/users"})
    )
    with pytest.raises(SourceError, match="unexpected host"):
        fetch(entra_config())


def test_wrong_secret(graph: FakeGraph) -> None:
    with pytest.raises(SourceError, match="invalid_client"):
        fetch(entra_config(), {"ENTRA_CLIENT_SECRET": "wrong"})


def test_managed_identity_on_app_service(router: respx.MockRouter, graph: FakeGraph) -> None:
    graph.user("a@example.com")
    route = router.get("http://localhost:8081/msi/token").mock(
        return_value=httpx.Response(200, json={"access_token": GRAPH_TOKEN, "expires_on": "1766000000"})
    )
    config = entra_config()
    config["source"]["entra"] = {"tenant_id": "11111111-2222-3333-4444-555555555555", "auth": "managed_identity"}
    env = {"IDENTITY_ENDPOINT": "http://localhost:8081/msi/token", "IDENTITY_HEADER": "header-value"}
    assert len(fetch(config, env).users) == 1
    request = route.calls.last.request
    assert request.headers["X-IDENTITY-HEADER"] == "header-value"
    assert request.url.params["resource"] == GRAPH
    assert graph.token_requests == 0


def test_managed_identity_on_a_virtual_machine(router: respx.MockRouter, graph: FakeGraph) -> None:
    route = router.get("http://169.254.169.254/metadata/identity/oauth2/token").mock(
        return_value=httpx.Response(200, json={"access_token": GRAPH_TOKEN})
    )
    config = entra_config()
    config["source"]["entra"] = {
        "tenant_id": "11111111-2222-3333-4444-555555555555",
        "auth": "managed_identity",
        "client_id": "33333333-0000-0000-0000-000000000000",
    }
    fetch(config)
    request = route.calls.last.request
    assert request.headers["Metadata"] == "true"
    assert request.url.params["client_id"] == "33333333-0000-0000-0000-000000000000"


def test_source_failure_changes_nothing(run_cli: Runner, graph: FakeGraph, empowsec: FakeEmpowSec) -> None:
    empowsec.add("leaver@example.com")
    config = entra_config()
    config["source"]["entra"]["groups"] = [GROUP_A]
    code, _, report = run_cli(config, "apply", "--allow-removals")
    assert code == ExitCode.SOURCE
    assert report["status"] == "source_error"
    assert "HTTP 404" in report["error"]
    assert empowsec.calls == []  # EmpowSec is not even read
