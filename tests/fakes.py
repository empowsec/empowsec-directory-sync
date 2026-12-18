"""In-memory stand-ins for the EmpowSec Company API, Microsoft Graph and the Google Directory API.

Each fake registers respx routes and answers like the real service: the EmpowSec answers follow the
OpenAPI description (``tests/test_spec.py`` validates them against its schemas), Graph and Google
answer with their paging (``@odata.nextLink`` and ``nextPageToken``). Nothing reaches the network.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode

import httpx
import respx

EMPOWSEC = "https://api.empowsec.test"
COMPANY_KEY = "csk_test_EXAMPLEcompanyKEY0000000000000000"
COMPANY_TOKEN = "cst_test_EXAMPLEtokenEXAMPLEtoken0000000000"
TENANT = "11111111-2222-3333-4444-555555555555"
GRAPH = "https://graph.microsoft.com"
GRAPH_TOKEN = "graph-test-token"
GOOGLE_TOKEN = "google-test-token"


def _json(status: int, body: Any, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers)


def _error(status: int, code: str, message: str, details: dict[str, Any] | None = None) -> httpx.Response:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return _json(status, {"message": message, "error": error})


# EmpowSec ----------------------------------------------------------------------------------------------


@dataclass
class FakeEmpowSec:
    users: dict[int, dict[str, Any]] = field(default_factory=dict)
    next_id: int = 1000
    calls: list[tuple[str, str]] = field(default_factory=list)
    bodies: list[Any] = field(default_factory=list)
    responses: list[tuple[str, str, int, Any]] = field(default_factory=list)
    rate_limit_next: int = 0
    rate_limit_paths: tuple[str, ...] = ()
    retry_after: str = "1"
    reserved: set[str] = field(default_factory=set)
    sso_domains: set[str] = field(default_factory=set)
    existing_elsewhere: set[str] = field(default_factory=set)
    racing: set[str] = field(default_factory=set)
    """Addresses whose account another request creates at the same moment: the first bulk row fails with
    ``EMAIL_ALREADY_EXISTS``, after which the address has an account elsewhere."""
    seat_limit: int | None = None
    oauth_clients: dict[str, str] = field(default_factory=dict)

    def add(self, email: str, name: str = "", **fields: Any) -> dict[str, Any]:
        user = {
            "id": self.next_id,
            "name": name or email.split("@")[0].replace(".", " ").title(),
            "email": email,
            "is_active": True,
            "role": "End User",
            "job_title": None,
            "department": None,
            "office_location": None,
            "created_at": "2026-11-29T10:00:00+00:00",
        }
        user.update(fields)
        self.users[self.next_id] = user
        self.next_id += 1
        return user

    def by_email(self, email: str) -> dict[str, Any] | None:
        return next((u for u in self.users.values() if u["email"].lower() == email.lower()), None)

    def mount(self, router: respx.MockRouter) -> FakeEmpowSec:
        base = re.escape(EMPOWSEC)
        router.route(url__regex=rf"^{base}/").mock(side_effect=self._handle)
        return self

    # Plumbing ------------------------------------------------------------------------------------------

    def _active(self) -> int:
        return sum(1 for user in self.users.values() if user["is_active"] and user["role"] != "Company Admin")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        body = json.loads(request.content) if request.content else None
        self.bodies.append(body)
        response = self._dispatch(request, path, body)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        self.responses.append((request.method, path, response.status_code, payload))
        return response

    def _dispatch(self, request: httpx.Request, path: str, body: Any) -> httpx.Response:
        if path == "/api/v1/company/oauth/token":
            return self._token(request)
        if request.headers.get("authorization") not in (f"Bearer {COMPANY_KEY}", f"Bearer {COMPANY_TOKEN}"):
            return _json(401, {"error": {"code": "UNAUTHORIZED", "message": "Invalid or expired credentials"}})
        if self.rate_limit_next and (not self.rate_limit_paths or path in self.rate_limit_paths):
            self.rate_limit_next -= 1
            message = "Too many requests. Please try again later."
            return _json(
                429,
                {"message": message, "error": {"code": "TOO_MANY_REQUESTS", "message": message}},
                headers={"Retry-After": self.retry_after, "X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "0"},
            )
        if path == "/api/v1/company/users" and request.method == "GET":
            return self._list(request)
        if path == "/api/v1/company/users/bulk" and request.method == "POST":
            return self._bulk(body)
        match = re.fullmatch(r"/api/v1/company/users/(\d+)", path)
        if match:
            user = self.users.get(int(match.group(1)))
            if user is None:
                return _error(404, "NOT_FOUND", "User not found")
            if request.method == "PUT":
                return self._update(user, body)
            if request.method == "DELETE":
                return self._delete(user)
        return _error(404, "NOT_FOUND", "Not found")

    def _token(self, request: httpx.Request) -> httpx.Response:
        body = (
            json.loads(request.content)
            if request.headers.get("content-type", "").startswith("application/json")
            else {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        )
        if self.oauth_clients.get(body.get("client_id", "")) != body.get("client_secret"):
            return _json(401, {"error": "invalid_client", "error_description": "Client authentication failed"})
        return _json(
            200,
            {
                "access_token": COMPANY_TOKEN,
                "token_type": "Bearer",
                "expires_in": 86400,
                "expires_at": "2026-12-19T10:00:00+00:00",
                "scope": "users:read users:write users:delete",
            },
        )

    def _list(self, request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        per_page = int(request.url.params.get("per_page", "20"))
        assert 1 <= per_page <= 100
        users = [dict(self.users[key]) for key in sorted(self.users)]
        last_page = max(1, -(-len(users) // per_page))
        data = users[(page - 1) * per_page : page * per_page]
        meta = {"current_page": page, "last_page": last_page, "per_page": per_page, "total": len(users)}
        return _json(200, {"data": data, "meta": meta})

    def _bulk(self, body: dict[str, Any]) -> httpx.Response:
        rows = body.get("users") or []
        if not 1 <= len(rows) <= 100:
            message = "The users field must have between 1 and 100 items."
            return _json(
                422,
                {
                    "message": message,
                    "errors": {"users": [message]},
                    "error": {"code": "VALIDATION_ERROR", "message": message},
                },
            )
        bad = {
            f"users.{i}.email": ["The email field must be a valid email address."]
            for i, r in enumerate(rows)
            if "@" not in r["email"]
        }
        if bad:
            message = next(iter(bad.values()))[0]
            return _json(
                422, {"message": message, "errors": bad, "error": {"code": "VALIDATION_ERROR", "message": message}}
            )
        blocked = [
            {"email": row["email"], "domain": row["email"].rpartition("@")[2]}
            for row in rows
            if row["email"].rpartition("@")[2] in self.sso_domains
        ]
        if blocked:
            return _error(
                422,
                "SSO_DOMAIN_CLAIMED",
                "Some email domains are already in use by other organizations. "
                "Contact support if you believe this is wrong.",
                {"blocked_emails": blocked},
            )
        joining = [
            r
            for r in rows
            if not self.by_email(r["email"]) and r["email"] not in self.existing_elsewhere | self.reserved
        ]
        if self.seat_limit is not None and self._active() + len(joining) > self.seat_limit:
            return _error(
                422,
                "SEAT_LIMIT_REACHED",
                "Your organization has reached its user limit.",
                {"seat_limit_type": "hard", "reseller_contact": None, "requested": len(joining)},
            )
        results: list[dict[str, Any]] = []
        created = invited = failed = 0
        for row in rows:
            email = row["email"]
            if self.by_email(email):
                results.append(
                    {
                        "email": email,
                        "status": "skipped",
                        "code": "ALREADY_MEMBER",
                        "reason": f"{email} is already a member.",
                    }
                )
            elif email in self.racing:
                self.racing.discard(email)
                self.existing_elsewhere.add(email)
                failed += 1
                results.append(
                    {
                        "email": email,
                        "status": "failed",
                        "code": "EMAIL_ALREADY_EXISTS",
                        "reason": "This email address was registered at the same moment. Send the row again.",
                    }
                )
            elif email in self.reserved:
                failed += 1
                results.append(
                    {
                        "email": email,
                        "status": "failed",
                        "code": "RESERVED_ADDRESS",
                        "reason": "This address is reserved.",
                    }
                )
            elif email in self.existing_elsewhere:
                invited += 1
                results.append(
                    {
                        "email": email,
                        "status": "invitation_sent",
                        "reason": f"{email} already has an account, so we sent them an invitation. "
                        "They join once they accept it.",
                    }
                )
            else:
                user = self.add(
                    email,
                    row["name"],
                    role=row.get("role") or "End User",
                    job_title=row.get("job_title"),
                    department=row.get("department"),
                    office_location=row.get("office_location"),
                )
                created += 1
                results.append({"id": user["id"], "email": email, "status": "created"})
        payload = {"data": {"created": created, "invited": invited, "failed": failed, "users": results}}
        return _json(201 if created else 422, payload)

    def _update(self, user: dict[str, Any], body: dict[str, Any]) -> httpx.Response:
        if user["role"] == "Company Admin":
            message = (
                "An API key cannot grant the Company Admin role, or change the role, name, e-mail address, password or "
                "membership of a Company Admin. A Company Admin can do this in the app."
            )
            return _error(422, "ADMIN_PROTECTED", message)
        reactivating = body.get("is_active") is True and not user["is_active"]
        if reactivating and self.seat_limit is not None and self._active() + 1 > self.seat_limit:
            return _error(
                422,
                "SEAT_LIMIT_REACHED",
                "Your organization has reached its user limit.",
                {"seat_limit_type": "hard", "reseller_contact": None},
            )
        if "department" in body and body["department"] is not None and len(body["department"]) > 100:
            message = "The department field must not be greater than 100 characters."
            return _json(
                422,
                {
                    "message": message,
                    "errors": {"department": [message]},
                    "error": {"code": "VALIDATION_ERROR", "message": message},
                },
            )
        for key in ("name", "email", "role", "job_title", "department", "office_location", "is_active"):
            if key in body:
                user[key] = body[key]
        return _json(200, {"data": dict(user), "message": "User updated successfully."})

    def _delete(self, user: dict[str, Any]) -> httpx.Response:
        if user["role"] == "Company Admin":
            return _error(422, "ADMIN_PROTECTED", "An API key cannot remove a Company Admin.")
        del self.users[user["id"]]
        return _json(200, {"message": "User removed from company successfully."})


# Microsoft Graph ---------------------------------------------------------------------------------------


@dataclass
class FakeGraph:
    users: list[dict[str, Any]] = field(default_factory=list)
    groups: dict[str, list[str]] = field(default_factory=dict)
    """Group id -> direct member ids (user ids or other group ids)."""
    page_size: int = 2
    secret: str = "entra-test-secret"
    token_requests: int = 0
    selects: list[str] = field(default_factory=list)
    fail_paths: dict[str, int] = field(default_factory=dict)
    expire_token_once: bool = False
    throttle_next: int = 0

    def user(self, upn: str, **fields: Any) -> dict[str, Any]:
        user = {
            "id": f"u-{len(self.users) + 1:04d}",
            "displayName": upn.split("@")[0].replace(".", " ").title(),
            "mail": upn,
            "userPrincipalName": upn,
            "accountEnabled": True,
            "userType": "Member",
            "proxyAddresses": [f"SMTP:{upn}"],
            "department": None,
            "jobTitle": None,
            "officeLocation": None,
        }
        user.update(fields)
        self.users.append(user)
        return user

    def mount(self, router: respx.MockRouter) -> FakeGraph:
        router.post(f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token").mock(side_effect=self._token)
        router.route(url__regex=rf"^{re.escape(GRAPH)}/v1\.0/").mock(side_effect=self._handle)
        return self

    def _token(self, request: httpx.Request) -> httpx.Response:
        self.token_requests += 1
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        if form.get("client_secret") != self.secret or form.get("grant_type") != "client_credentials":
            return _json(
                401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret provided."}
            )
        assert form.get("scope") == f"{GRAPH}/.default"
        return _json(200, {"token_type": "Bearer", "expires_in": 3599, "access_token": GRAPH_TOKEN})

    def _members(self, group: str, seen: set[str] | None = None) -> list[str]:
        seen = set() if seen is None else seen
        result: list[str] = []
        for member in self.groups[group]:
            if member in self.groups:
                if member not in seen:
                    seen.add(member)
                    result.extend(self._members(member, seen))
            elif member not in result:
                result.append(member)
        return result

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {GRAPH_TOKEN}":
            return _json(401, {"error": {"code": "InvalidAuthenticationToken", "message": "Access token is empty."}})
        if self.expire_token_once:
            self.expire_token_once = False
            return _json(
                401, {"error": {"code": "InvalidAuthenticationToken", "message": "Lifetime validation failed."}}
            )
        if self.throttle_next:
            self.throttle_next -= 1
            return _json(
                429,
                {"error": {"code": "TooManyRequests", "message": "Too many requests"}},
                headers={"Retry-After": "2"},
            )
        path = request.url.path
        if self.fail_paths.get(path):
            return _json(
                self.fail_paths[path],
                {"error": {"code": "Request_ResourceNotFound", "message": "Resource does not exist."}},
            )
        params = request.url.params
        select = params.get("$select", "")
        self.selects.append(select)
        if path == "/v1.0/users":
            records = list(self.users)
        else:
            match = re.fullmatch(r"/v1\.0/groups/([^/]+)/transitiveMembers/microsoft\.graph\.user", path)
            if match is None or match.group(1) not in self.groups:
                return _json(
                    404, {"error": {"code": "Request_ResourceNotFound", "message": "Resource does not exist."}}
                )
            ids = self._members(match.group(1))
            records = [u for u in self.users if u["id"] in ids]
        start = int(params.get("$skiptoken", "0"))
        fields = select.split(",") if select else list(records[0]) if records else []
        page = [
            {k: r.get(k) for k in fields if k in r} | {"id": r["id"]} for r in records[start : start + self.page_size]
        ]
        body: dict[str, Any] = {"@odata.context": f"{GRAPH}/v1.0/$metadata#users", "value": page}
        if start + self.page_size < len(records):
            query = urlencode({"$select": select, "$top": params.get("$top", ""), "$skiptoken": start + self.page_size})
            body["@odata.nextLink"] = f"{GRAPH}{path}?{query}"
        return _json(200, body)


# Google Directory --------------------------------------------------------------------------------------


def decode_jwt_claims(assertion: str) -> dict[str, Any]:
    payload = assertion.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))  # type: ignore[no-any-return]


@dataclass
class FakeGoogle:
    users: list[dict[str, Any]] = field(default_factory=list)
    groups: dict[str, list[str]] = field(default_factory=dict)
    """Group key -> direct members (user ids or other group keys)."""
    page_size: int = 2
    assertions: list[dict[str, Any]] = field(default_factory=list)
    member_params: list[dict[str, str]] = field(default_factory=list)
    user_params: list[dict[str, str]] = field(default_factory=list)
    throttle_next: int = 0

    def user(self, email: str, ou: str = "/", **fields: Any) -> dict[str, Any]:
        user = {
            "id": f"g{len(self.users) + 1:04d}",
            "primaryEmail": email,
            "name": {"fullName": email.split("@")[0].replace(".", " ").title()},
            "suspended": False,
            "archived": False,
            "orgUnitPath": ou,
        }
        user.update(fields)
        self.users.append(user)
        return user

    def mount(self, router: respx.MockRouter) -> FakeGoogle:
        router.post("https://oauth2.googleapis.com/token").mock(side_effect=self._token)
        router.route(url__regex=r"^https://admin\.googleapis\.com/admin/directory/v1/").mock(side_effect=self._handle)
        return self

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
        self.assertions.append(decode_jwt_claims(form["assertion"]))
        return _json(200, {"access_token": GOOGLE_TOKEN, "expires_in": 3599, "token_type": "Bearer"})

    def _members(self, key: str, derived: bool) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for member in self.groups[key]:
            if member in self.groups:
                result.append({"id": f"grp-{member}", "email": member, "type": "GROUP", "status": "ACTIVE"})
                if derived:
                    result.extend(self._members(member, derived))
            else:
                user = next(u for u in self.users if u["id"] == member)
                result.append({"id": member, "email": user["primaryEmail"], "type": "USER", "status": "ACTIVE"})
        return result

    def _page(self, items: list[Any], key: str, params: httpx.QueryParams) -> httpx.Response:
        start = int(params.get("pageToken", "0"))
        body: dict[str, Any] = {"kind": f"admin#directory#{key}", key: items[start : start + self.page_size]}
        if start + self.page_size < len(items):
            body["nextPageToken"] = str(start + self.page_size)
        return _json(200, body)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {GOOGLE_TOKEN}":
            return _json(401, {"error": {"code": 401, "message": "Invalid Credentials", "status": "UNAUTHENTICATED"}})
        if self.throttle_next:
            self.throttle_next -= 1
            return _json(429, {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}})
        path = request.url.path
        params = request.url.params
        if path == "/admin/directory/v1/users":
            self.user_params.append(dict(params))
            return self._page(list(self.users), "users", params)
        match = re.fullmatch(r"/admin/directory/v1/groups/([^/]+)/members", path)
        if match and match.group(1) in self.groups:
            self.member_params.append(dict(params))
            members = self._members(match.group(1), params.get("includeDerivedMembership") == "true")
            return self._page(members, "members", params)
        return _json(404, {"error": {"code": 404, "message": "Resource Not Found: groupKey", "status": "NOT_FOUND"}})


def emails(users: Iterable[dict[str, Any]]) -> set[str]:
    return {user["email"] for user in users}
