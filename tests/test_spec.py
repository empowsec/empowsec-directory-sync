"""Parity with the OpenAPI description in spec/empowsec-api.yaml.

- Every operation the tool claims to call exists with the same method, path and scope.
- Every EmpowSec request made during full runs is one of those operations.
- Every answer of the test fake (and the spec's own examples) is valid against the spec's schemas,
  so the end-to-end tests exercise the tool against API-shaped data.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from empowsec_directory_sync.api_usage import OPERATIONS
from empowsec_directory_sync.config import parse_config
from empowsec_directory_sync.errors import ExitCode
from empowsec_directory_sync.planner import SafetyLimits, build_plan
from empowsec_directory_sync.sources.base import SourceResult, SourceUser

from .conftest import Runner, entra_config
from .fakes import FakeEmpowSec, FakeGraph

ROOT = Path(__file__).resolve().parent.parent
SPEC_URI = "urn:empowsec-api"


@cache
def spec() -> dict[str, Any]:
    with (ROOT / "spec" / "empowsec-api.yaml").open(encoding="utf-8") as handle:
        document: dict[str, Any] = yaml.safe_load(handle)
    return document


@cache
def registry() -> Registry[Any]:
    resource: Resource[Any] = Resource.from_contents(spec(), default_specification=DRAFT202012)
    registry: Registry[Any] = Registry().with_resource(SPEC_URI, resource)
    return registry


def pointer(*parts: str) -> str:
    return "#/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in parts)


def operation_for(method: str, path: str) -> tuple[str, dict[str, Any]] | None:
    for template, item in spec()["paths"].items():
        regex = "^" + re.sub(r"\\\{[^}]+\\\}", r"[^/]+", re.escape(template)) + "$"
        if re.match(regex, path) and method.lower() in item:
            return template, item[method.lower()]
    return None


def response_schema(template: str, method: str, status: int) -> str | None:
    responses = spec()["paths"][template][method.lower()]["responses"]
    response = responses.get(str(status))
    if response is None:
        return None
    if "$ref" in response:
        name = response["$ref"].rsplit("/", 1)[1]
        base: tuple[str, ...] = ("components", "responses", name)
        response = spec()["components"]["responses"][name]
    else:
        base = ("paths", template, method.lower(), "responses", str(status))
    if "content" not in response:
        return None
    return SPEC_URI + pointer(*base, "content", "application/json", "schema")


def validate(schema_ref: str, payload: Any) -> None:
    Draft202012Validator({"$ref": schema_ref}, registry=registry()).validate(payload)


def test_used_operations_exist_in_the_spec() -> None:
    for operation_id, used in OPERATIONS.items():
        found = operation_for(used.method, used.path.replace("{user}", "1"))
        assert found is not None, operation_id
        template, operation = found
        assert template == used.path
        assert operation["operationId"] == operation_id
        scopes = {
            scope
            for requirement in operation.get("security", [])
            for values in requirement.values()
            for scope in values
        }
        assert scopes == ({used.scope} if used.scope else set()), operation_id


def test_bulk_limit_matches_the_spec() -> None:
    from empowsec_directory_sync.applier import BULK_SIZE

    schema = spec()["components"]["schemas"]["CompanyBulkCreate"]["properties"]["users"]
    assert (schema["minItems"], schema["maxItems"]) == (1, BULK_SIZE)
    limits = spec()["components"]["schemas"]["CompanyUserCreate"]["properties"]
    from empowsec_directory_sync.config import EMPOWSEC_FIELDS

    assert {name: limits[name]["maxLength"] for name in EMPOWSEC_FIELDS} == EMPOWSEC_FIELDS


@pytest.fixture
def busy_org(graph: FakeGraph, empowsec: FakeEmpowSec) -> FakeEmpowSec:
    graph.user("jane.example@example.com", displayName="Jane Example", department="Finance")
    graph.user("john.example@example.com", displayName="John Example", department="Sales")
    graph.user("reserved@example.com")
    graph.user("elsewhere@example.com")
    graph.user("b@sso.example.com")
    empowsec.reserved.add("reserved@example.com")
    empowsec.existing_elsewhere.add("elsewhere@example.com")
    empowsec.sso_domains.add("sso.example.com")
    empowsec.add("john.example@example.com", "John Example", department="Marketing")
    empowsec.add("leaver@example.com")
    empowsec.add("gone@example.com")
    empowsec.add("admin@example.com", role="Company Admin")
    empowsec.oauth_clients["client-1"] = "secret-1"
    return empowsec


def test_every_request_is_a_documented_operation_and_every_answer_matches_its_schema(
    run_cli: Runner, busy_org: FakeEmpowSec, sleeps: list[float]
) -> None:
    sync = {
        "managed_domains": ["example.com", "sso.example.com"],
        "max_removal_percent": 100,
        "removal_action": "remove",
    }
    oauth = {"EMPOWSEC_API_KEY": "", "EMPOWSEC_CLIENT_ID": "client-1", "EMPOWSEC_CLIENT_SECRET": "secret-1"}
    busy_org.rate_limit_next = 1
    code, out, _ = run_cli(entra_config(sync=sync), "apply", "--allow-removals", environ=oauth)
    assert code == ExitCode.PARTIAL, out
    code, _, _ = run_cli(entra_config(sync={**sync, "removal_action": "deactivate"}), "apply", "--allow-removals")
    assert code == ExitCode.PARTIAL
    code, _, _ = run_cli(entra_config(), environ={"EMPOWSEC_API_KEY": "csk_wrong"})
    assert code == ExitCode.EMPOWSEC

    used = {(op.method, op.path) for op in OPERATIONS.values()}
    seen: set[tuple[str, str]] = set()
    statuses: set[tuple[str, int]] = set()
    for method, path, status, payload in busy_org.responses:
        found = operation_for(method, path)
        assert found is not None, (method, path)
        template, operation = found
        assert (method, template) in used, (method, template)
        seen.add((method, template))
        statuses.add((operation["operationId"], status))
        schema_ref = response_schema(template, method, status)
        assert schema_ref is not None, f"{operation['operationId']} has no {status} answer in the spec"
        validate(schema_ref, payload)
    assert seen == used
    # The runs above exercised these answers, success and failure alike.
    assert {
        ("companyIssueToken", 200),
        ("companyListUsers", 200),
        ("companyListUsers", 429),
        ("companyListUsers", 401),
        ("companyBulkCreateUsers", 201),
        ("companyBulkCreateUsers", 422),
        ("companyUpdateUser", 200),
        ("companyRemoveUser", 200),
    } <= statuses


def test_spec_examples_are_valid_and_plan_cleanly() -> None:
    paths = spec()["paths"]
    listing = paths["/api/v1/company/users"]["get"]["responses"]["200"]["content"]["application/json"]["examples"][
        "ok"
    ]["value"]
    validate(response_schema("/api/v1/company/users", "GET", 200) or "", listing)
    bulk = paths["/api/v1/company/users/bulk"]["post"]["responses"]["201"]["content"]["application/json"]["examples"][
        "created"
    ]["value"]
    validate(response_schema("/api/v1/company/users/bulk", "POST", 201) or "", bulk)

    config = parse_config(entra_config(sync={"managed_domains": ["acme.example.com"]}))
    (member,) = listing["data"]
    person = SourceUser(
        "1",
        member["email"],
        record={
            "displayName": member["name"],
            "department": member["department"],
            "jobTitle": "Senior Analyst",
            "officeLocation": member["office_location"],
        },
    )
    plan = build_plan(
        config,
        SourceResult(users=[person], description="spec example"),
        listing["data"],
        limits=SafetyLimits(),
        now=datetime(2026, 12, 18, tzinfo=timezone.utc),
    )
    (update,) = plan.actions
    assert update.kind == "update"
    assert [(c.field, c.old, c.new) for c in update.changes] == [("job_title", "Analyst", "Senior Analyst")]


def test_readme_lists_the_scopes() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for op in OPERATIONS.values():
        if op.scope:
            assert f"`{op.scope}`" in readme
    assert "https://app.empowsec.com/docs/api/openapi.yaml" in readme
