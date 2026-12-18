"""Google Workspace through the Admin SDK Directory API: delegation, paging, OUs, nested groups."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from empowsec_directory_sync.config import parse_config
from empowsec_directory_sync.errors import ConfigError, ExitCode, SourceError
from empowsec_directory_sync.sources import build_source
from empowsec_directory_sync.sources.base import SourceResult
from empowsec_directory_sync.sources.google import SCOPES

from .conftest import Runner
from .fakes import EMPOWSEC, FakeEmpowSec, FakeGoogle

SERVICE_ACCOUNT = "directory-sync@example-project.iam.gserviceaccount.com"


def google_config(**google: Any) -> dict[str, Any]:
    return {
        "source": {"type": "google", "google": {"admin_email": "admin@example.com", **google}},
        "sync": {"managed_domains": ["example.com"]},
        "empowsec": {"base_url": EMPOWSEC, "max_retries": 3},
    }


def fetch(config: dict[str, Any], key: Path | None, **env: str) -> SourceResult:
    environ = dict(env)
    if key is not None:
        environ["GOOGLE_SERVICE_ACCOUNT_KEY_FILE"] = str(key)
    with httpx.Client() as client:
        return build_source(parse_config(config), client, environ).fetch()


def test_delegation_token_and_paging(google: FakeGoogle, service_account_key: Path) -> None:
    for index in range(5):
        google.user(f"user{index}@example.com")
    result = fetch(google_config(), service_account_key)
    assert [u.email for u in result.users] == [f"user{i}@example.com" for i in range(5)]
    assert len(google.user_params) == 3
    assert google.user_params[0] == {"customer": "my_customer", "maxResults": "500", "projection": "basic"}
    assert google.user_params[1]["pageToken"] == "2"
    (claims,) = google.assertions
    assert claims["iss"] == SERVICE_ACCOUNT
    assert claims["sub"] == "admin@example.com"
    assert claims["aud"] == "https://oauth2.googleapis.com/token"
    assert claims["scope"].split() == list(SCOPES)
    assert claims["exp"] - claims["iat"] == 3600


def test_key_content_in_an_environment_variable(google: FakeGoogle, service_account_key: Path) -> None:
    google.user("a@example.com")
    result = fetch(google_config(), None, GOOGLE_SERVICE_ACCOUNT_KEY=service_account_key.read_text())
    assert len(result.users) == 1


def test_application_default_credentials_path(google: FakeGoogle, service_account_key: Path) -> None:
    google.user("a@example.com")
    assert len(fetch(google_config(), None, GOOGLE_APPLICATION_CREDENTIALS=str(service_account_key)).users) == 1


def test_suspended_and_archived_users_are_skipped(google: FakeGoogle, service_account_key: Path) -> None:
    google.user("active@example.com")
    google.user("suspended@example.com", suspended=True)
    google.user("archived@example.com", archived=True)
    result = fetch(google_config(), service_account_key)
    assert [u.email for u in result.users] == ["active@example.com"]
    assert sorted(s.reason for s in result.skipped) == ["account archived", "account suspended"]


def test_org_units_with_and_without_children(google: FakeGoogle, service_account_key: Path) -> None:
    google.user("staff@example.com", ou="/Staff")
    google.user("sales@example.com", ou="/Staff/Sales")
    google.user("staffing@example.com", ou="/Staffing")
    google.user("it@example.com", ou="/IT")
    with_children = fetch(google_config(org_units=["/Staff"]), service_account_key)
    assert [u.email for u in with_children.users] == ["staff@example.com", "sales@example.com"]
    only = fetch(google_config(org_units=["/Staff/"], include_sub_org_units=False), service_account_key)
    assert [u.email for u in only.users] == ["staff@example.com"]
    everyone = fetch(google_config(org_units=["/"]), service_account_key)
    assert len(everyone.users) == 4


def test_groups_include_nested_members(google: FakeGoogle, service_account_key: Path) -> None:
    users = [google.user(f"user{i}@example.com") for i in range(5)]
    google.groups = {
        "all-staff@example.com": [users[0]["id"], "finance@example.com"],
        "finance@example.com": [users[1]["id"], users[2]["id"]],
    }
    result = fetch(google_config(groups=["all-staff@example.com"]), service_account_key)
    assert sorted(u.email for u in result.users) == ["user0@example.com", "user1@example.com", "user2@example.com"]
    assert all(params["includeDerivedMembership"] == "true" for params in google.member_params)
    assert len(google.member_params) == 2  # 4 members incl. the group entry, 2 per page


def test_org_unit_and_group_must_both_match(google: FakeGoogle, service_account_key: Path) -> None:
    a = google.user("a@example.com", ou="/Staff")
    b = google.user("b@example.com", ou="/IT")
    google.user("c@example.com", ou="/Staff")
    google.groups = {"sync@example.com": [a["id"], b["id"]]}
    result = fetch(google_config(org_units=["/Staff"], groups=["sync@example.com"]), service_account_key)
    assert [u.email for u in result.users] == ["a@example.com"]


def test_aliases_and_full_projection_for_custom_schemas(google: FakeGoogle, service_account_key: Path) -> None:
    google.user(
        "jane@example.com",
        aliases=["j@example.com"],
        nonEditableAliases=["jane@example.test-google-a.com"],
        customSchemas={"HR": {"CostCenter": "4711"}},
    )
    config = google_config()
    config["mapping"] = {"department": "customSchemas.HR.CostCenter"}
    (user,) = fetch(config, service_account_key).users
    assert user.aliases == ("j@example.com", "jane@example.test-google-a.com")
    assert google.user_params[0]["projection"] == "full"


def test_throttling_is_retried(google: FakeGoogle, service_account_key: Path, sleeps: list[float]) -> None:
    google.user("a@example.com")
    google.throttle_next = 1
    assert len(fetch(google_config(), service_account_key).users) == 1
    assert len(sleeps) == 1


def test_a_missing_group_fails_the_read(google: FakeGoogle, service_account_key: Path) -> None:
    with pytest.raises(SourceError, match="HTTP 404"):
        fetch(google_config(groups=["missing@example.com"]), service_account_key)


def test_missing_or_invalid_key(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="GOOGLE_SERVICE_ACCOUNT_KEY_FILE"):
        fetch(google_config(), None)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"type": "authorized_user"}))
    with pytest.raises(ConfigError, match="type service_account"):
        fetch(google_config(), bad)
    bad.write_text("{not json")
    with pytest.raises(ConfigError, match="not valid JSON"):
        fetch(google_config(), bad)


def test_keyless_signing_on_google_cloud(router: respx.MockRouter, google: FakeGoogle) -> None:
    google.user("a@example.com")
    router.get("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token").mock(
        return_value=httpx.Response(200, json={"access_token": "runtime-token", "expires_in": 3599})
    )
    claims_seen: list[dict[str, Any]] = []

    def sign(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer runtime-token"
        claims = json.loads(json.loads(request.content)["payload"])
        claims_seen.append(claims)
        import base64

        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return httpx.Response(200, json={"keyId": "k1", "signedJwt": f"eyJhbGciOiJSUzI1NiJ9.{payload}.c2ln"})

    router.post(f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{SERVICE_ACCOUNT}:signJwt").mock(
        side_effect=sign
    )
    config = google_config(credentials="keyless", service_account_email=SERVICE_ACCOUNT)
    assert len(fetch(config, None).users) == 1
    assert claims_seen[0]["iss"] == SERVICE_ACCOUNT
    assert claims_seen[0]["sub"] == "admin@example.com"


def test_end_to_end_with_google(
    run_cli: Runner, google: FakeGoogle, empowsec: FakeEmpowSec, service_account_key: Path
) -> None:
    google.user(
        "jane.example@example.com",
        name={"fullName": "Jane Example"},
        organizations=[
            {"title": "Old", "department": "Old"},
            {"primary": True, "title": "Analyst", "department": "Finance"},
        ],
        locations=[{"buildingId": "Berlin-1"}],
    )
    code, out, report = run_cli(
        google_config(), "apply", environ={"GOOGLE_SERVICE_ACCOUNT_KEY_FILE": str(service_account_key)}
    )
    assert code == ExitCode.OK, out
    user = empowsec.by_email("jane.example@example.com")
    assert user is not None
    assert (user["name"], user["department"], user["job_title"], user["office_location"]) == (
        "Jane Example",
        "Finance",
        "Analyst",
        "Berlin-1",
    )
    assert report["source_type"] == "google"
