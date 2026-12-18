"""Configuration validation, secrets handling and the mapping helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from empowsec_directory_sync.config import DEFAULT_MAPPINGS, AttributeFilter, load_config, parse_config
from empowsec_directory_sync.errors import ConfigError
from empowsec_directory_sync.mapping import (
    attribute_roots,
    matches_filters,
    normalize_email,
    render,
    resolve,
)
from empowsec_directory_sync.secret_values import read_secret, require_secret

from .conftest import entra_config

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def test_defaults() -> None:
    config = parse_config(entra_config())
    assert config.mapping == DEFAULT_MAPPINGS["entra"]
    assert config.sync.managed_roles == ("End User",)
    assert config.sync.removal_action == "deactivate"
    assert config.sync.send_invite is False
    assert config.entra is not None and config.entra.email_attribute == "mail"
    assert config.empowsec.base_url == "https://api.empowsec.test"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"sync": {"managed_domains": []}}, "managed_domains is required"),
        ({"sync": {"managed_domains": ["not a domain"]}}, "is not a domain name"),
        ({"sync": {"managed_roles": ["End User", "Company Admin"]}}, "cannot include Company Admin"),
        ({"sync": {"create_role": "Company Admin"}}, "cannot be Company Admin"),
        ({"sync": {"create_role": "Contractor"}}, "must be one of sync.managed_roles"),
        ({"sync": {"max_removals": -1}}, "whole number >= 0"),
        ({"sync": {"max_removal_percent": 150}}, "from 0 to 100"),
        ({"sync": {"removal_action": "delete"}}, "must be one of deactivate, remove"),
        ({"sync": {"send_invite": "yes"}}, "true or false"),
        ({"sync": {"update_fields": ["phone"]}}, "is not mapped"),
        ({"sync": {"max_removal": 3}}, "Unknown setting(s): sync.max_removal"),
        ({"sync": {"managed_domains": "example.com", "reinvite_after_days": 1.5}}, "whole number"),
        ({"surprise": True}, "Unknown setting(s): surprise"),
        ({"mapping": {"name": None}}, "mapping.name cannot be null"),
        ({"mapping": {"department": 5}}, "attribute path, a template or null"),
        ({"mapping": {"phone": "mobilePhone"}}, "Unknown setting(s): mapping.phone"),
        ({"mapping": {"department": "a..b"}}, "mapping.department: Invalid attribute path"),
        ({"mapping": {"department": "orgs[last].x"}}, "Unknown list selector"),
        ({"mapping": {"department": "{}"}}, "names no attribute"),
        ({"filters": {"exclude": [{"attribute": "x[=y]", "patterns": ["*"]}]}}, "filters.exclude[0].attribute"),
        ({"email": {"domain_aliases": ["x"]}}, "domain_aliases must map"),
        ({"filters": {"include": {"attribute": "x"}}}, "must be a list"),
        ({"filters": {"include": [{"attribute": "x", "patterns": []}]}}, "needs at least one pattern"),
        ({"empowsec": {"base_url": "http://app.empowsec.com"}}, "must start with https://"),
        ({"empowsec": {"timeout": 0}}, "from 1 to 600"),
        ({"source": {"type": "okta"}}, "must be one of entra, google"),
        ({"source": {"type": "entra", "entra": {"tenant_id": "t"}}}, "client_id is required"),
        (
            {"source": {"type": "entra", "entra": {"tenant_id": "t", "client_id": "c", "groups": ["Staff"]}}},
            "not a group object ID",
        ),
        (
            {"source": {"type": "entra", "entra": {"tenant_id": "t", "client_id": "c", "graph_host": "http://x"}}},
            "https://",
        ),
        (
            {"source": {"type": "entra", "entra": {"tenant_id": "t", "client_id": "c"}, "google": {}}},
            "source.google is set",
        ),
        (
            {"source": {"type": "google", "google": {"admin_email": "a@example.com", "credentials": "keyless"}}},
            "service_account_email is required",
        ),
        (
            {"source": {"type": "google", "google": {"admin_email": "a@example.com", "org_units": ["Staff"]}}},
            "starting with /",
        ),
        ({"source": {"type": "google", "google": {}}}, "admin_email is required"),
    ],
)
def test_invalid_settings(change: dict[str, Any], message: str) -> None:
    data = entra_config()
    for section, values in change.items():
        if section == "sync":
            data["sync"] = {**data["sync"], **values}
        else:
            data[section] = values
    with pytest.raises(ConfigError) as caught:
        parse_config(data)
    assert message in str(caught.value)


@pytest.mark.parametrize("key", ["client_secret", "api_key", "apiKey", "password", "private_key", "token"])
def test_secrets_are_refused_in_the_file(key: str) -> None:
    data = entra_config()
    data["source"]["entra"][key] = "do-not-put-it-here"
    with pytest.raises(ConfigError, match="secrets do not belong in the configuration file"):
        parse_config(data)


def test_structure_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="must be a mapping"):
        parse_config(["a"])
    with pytest.raises(ConfigError, match="keys must be strings"):
        parse_config({1: "x"})
    with pytest.raises(ConfigError, match="non-empty string"):
        parse_config(entra_config(source={"type": "entra", "entra": {"tenant_id": "", "client_id": "c"}}))
    with pytest.raises(ConfigError, match="list of non-empty strings"):
        parse_config(entra_config(sync={"managed_domains": [1]}))
    bad = tmp_path / "bad.yaml"
    bad.write_text("source: [unclosed")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(bad)
    with pytest.raises(ConfigError, match="Cannot read"):
        load_config(tmp_path / "missing.yaml")


def test_mapping_null_turns_a_field_off_and_domains_are_normalised() -> None:
    config = parse_config(
        entra_config(
            mapping={"office_location": None},
            sync={"managed_domains": ["@Example.COM"], "ignore_emails": ["SVC-*@example.com"]},
        )
    )
    assert "office_location" not in config.mapping
    assert config.sync.update_fields == ("name", "department", "job_title")
    assert config.sync.managed_domains == ("example.com",)
    assert config.sync.ignore_emails == ("svc-*@example.com",)


@pytest.mark.parametrize("name", ["entra.example.yaml", "google.example.yaml", "azure-function/sync.yaml"])
def test_shipped_examples_are_valid(name: str) -> None:
    config = load_config(EXAMPLES / name)
    assert config.sync.managed_domains


def test_resolve_paths() -> None:
    record = {
        "name": {"fullName": "Jane Example"},
        "organizations": [{"title": "Old"}, {"primary": True, "title": "Analyst", "type": "work"}],
        "emails": [{"type": "home", "address": "h@example.net"}, {"type": "work", "address": "w@example.com"}],
        "tags": "x",
    }
    assert resolve(record, "name.fullName") == "Jane Example"
    assert resolve(record, "organizations[primary].title") == "Analyst"
    assert resolve(record, "organizations[0].title") == "Old"
    assert resolve(record, "organizations[5].title") is None
    assert resolve(record, "emails[type=WORK].address") == "w@example.com"
    assert resolve(record, "emails[type=other].address") is None
    assert resolve(record, "tags[0]") is None
    assert resolve(record, "missing.deeper") is None
    assert resolve(record, "name.fullName.more") is None
    assert resolve({"organizations": [{"title": "Only"}]}, "organizations[primary].title") == "Only"
    with pytest.raises(ValueError, match="Unknown list selector"):
        resolve(record, "organizations[last].title")
    with pytest.raises(ValueError, match="Invalid attribute path"):
        resolve(record, "[0]")


def test_render_templates_and_values() -> None:
    record = {"givenName": "Jane", "surname": None, "flag": True, "list": ["a", None, "b"]}
    assert render(record, "{givenName} {surname}") == "Jane"
    assert render(record, "flag") == "true"
    assert render(record, "list") == "a, b"
    assert render(record, "missing") is None
    assert attribute_roots(
        ["{givenName} {surname}", "onPremisesExtensionAttributes.extensionAttribute1", "a[0].b"]
    ) == {
        "givenName",
        "surname",
        "onPremisesExtensionAttributes",
        "a",
    }


def test_normalize_email() -> None:
    assert normalize_email("  Jane.Example@Example.COM ") == "jane.example@example.com"
    assert normalize_email("smtp:j@old.example.com", {"old.example.com": "example.com"}) == "j@example.com"
    assert normalize_email("not-an-address") == "not-an-address"


def test_filters() -> None:
    include = [AttributeFilter("department", ("fin*", "sales"))]
    exclude = [AttributeFilter("jobTitle", ("*intern*",))]
    assert matches_filters({"department": "Finance"}, include, exclude) is None
    assert "does not match" in (matches_filters({"department": "IT"}, include, exclude) or "")
    assert "matches *intern*" in (
        matches_filters({"department": "Sales", "jobTitle": "Sales Intern"}, include, exclude) or ""
    )


def test_read_secret(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("value\n")
    assert read_secret("X", {"X": " direct "}) == "direct"
    assert read_secret("X", {"X_FILE": str(secret)}) == "value"
    assert read_secret("X", {}) is None
    with pytest.raises(ConfigError, match="cannot be read"):
        read_secret("X", {"X_FILE": str(tmp_path / "missing")})
    (tmp_path / "empty").write_text("\n")
    with pytest.raises(ConfigError, match="is empty"):
        read_secret("X", {"X_FILE": str(tmp_path / "empty")})
    with pytest.raises(ConfigError, match="Set X"):
        require_secret("X", "for tests", {})
