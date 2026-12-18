"""The EmpowSec Company API operations this tool calls (checked against the OpenAPI description by
``tests/test_spec.py``)."""

from __future__ import annotations

from typing import NamedTuple

__all__ = ["OPERATIONS", "Operation"]


class Operation(NamedTuple):
    method: str
    path: str
    scope: str | None
    when: str


OPERATIONS: dict[str, Operation] = {
    "companyListUsers": Operation("GET", "/api/v1/company/users", "users:read", "every run"),
    "companyBulkCreateUsers": Operation("POST", "/api/v1/company/users/bulk", "users:write", "apply: new users"),
    "companyUpdateUser": Operation(
        "PUT", "/api/v1/company/users/{user}", "users:write", "apply: changed attributes, reactivation, deactivation"
    ),
    "companyRemoveUser": Operation(
        "DELETE", "/api/v1/company/users/{user}", "users:delete", "apply --allow-removals with removal_action: remove"
    ),
    "companyIssueToken": Operation("POST", "/api/v1/company/oauth/token", None, "OAuth clients only"),
}
