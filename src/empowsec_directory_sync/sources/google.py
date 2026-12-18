"""Google Workspace through the Admin SDK Directory API.

A service account with domain-wide delegation acts as a Workspace administrator (``admin_email``)
with two read-only scopes. The delegation token is requested with a JWT the service account signs:

- ``service_account_key``: with its JSON key (``GOOGLE_SERVICE_ACCOUNT_KEY_FILE``), signed locally
  by ``google-auth`` (``pip install "empowsec-directory-sync[google]"``);
- ``keyless``: on Google Cloud (Cloud Run, Compute Engine, GKE), without a key file: the runtime
  identity asks the IAM Credentials API to sign the JWT.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any
from urllib.parse import quote

from ..config import GoogleSettings
from ..errors import ConfigError, SourceError
from ..mapping import attribute_roots
from ..secret_values import read_secret, read_secret_file
from ._http import SourceHttp
from .base import SkippedUser, SourceResult, SourceUser

__all__ = ["SCOPES", "GoogleSource", "load_service_account_key"]

SCOPES = (
    "https://www.googleapis.com/auth/admin.directory.user.readonly",
    "https://www.googleapis.com/auth/admin.directory.group.member.readonly",
)
TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a secret
DIRECTORY = "https://admin.googleapis.com/admin/directory/v1"
METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"  # noqa: S105
SIGN_JWT = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{email}:signJwt"
_DIRECTORY_HOSTS = frozenset({"admin.googleapis.com"})


def load_service_account_key(environ: Mapping[str, str]) -> dict[str, Any]:
    raw = read_secret("GOOGLE_SERVICE_ACCOUNT_KEY", environ)
    fallback = environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if raw is None and fallback:
        raw = read_secret_file(fallback, "GOOGLE_APPLICATION_CREDENTIALS")
    if raw is None:
        raise ConfigError(
            "Set GOOGLE_SERVICE_ACCOUNT_KEY_FILE to the path of the service account's JSON key "
            "(or GOOGLE_SERVICE_ACCOUNT_KEY to its content), or use credentials: keyless on Google Cloud"
        )
    try:
        info = json.loads(raw)
    except ValueError as exc:
        raise ConfigError("The Google service account key is not valid JSON") from exc
    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise ConfigError("The Google service account key must be a JSON key of type service_account")
    if not info.get("client_email") or not info.get("private_key"):
        raise ConfigError("The Google service account key lacks client_email or private_key")
    return info


def _local_signer(info: Mapping[str, Any]) -> Callable[[dict[str, Any]], str]:
    try:
        from google.auth import crypt, jwt
    except ImportError as exc:  # pragma: no cover - depends on the installation
        raise ConfigError(
            'Signing with a service account key needs google-auth: pip install "empowsec-directory-sync[google]"'
        ) from exc
    try:
        signer = crypt.RSASigner.from_service_account_info(info)  # type: ignore[no-untyped-call]
    except (ValueError, KeyError) as exc:
        raise ConfigError("The private key of the Google service account key cannot be read") from exc

    def sign(claims: dict[str, Any]) -> str:
        token = jwt.encode(signer, claims)  # type: ignore[no-untyped-call]
        return token.decode("ascii") if isinstance(token, bytes) else str(token)

    return sign


class GoogleSource:
    name = "Google Workspace"

    def __init__(
        self,
        settings: GoogleSettings,
        http: SourceHttp,
        *,
        expressions: Iterable[str] = (),
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._http = http
        self._environ = os.environ if environ is None else environ
        self._clock = clock
        self._projection = "full" if "customSchemas" in attribute_roots(expressions) else "basic"
        self._token: str | None = None

    # Authentication ------------------------------------------------------------------------------------

    def _claims(self, issuer: str) -> dict[str, Any]:
        now = int(self._clock())
        return {
            "iss": issuer,
            "sub": self._settings.admin_email,
            "scope": " ".join(SCOPES),
            "aud": TOKEN_URI,
            "iat": now,
            "exp": now + 3600,
        }

    def _keyless_assertion(self) -> str:
        email = self._settings.service_account_email or ""
        metadata = self._http.json(
            "GET", METADATA_TOKEN, what="metadata server token request", headers={"Metadata-Flavor": "Google"}
        )
        runtime_token = metadata.get("access_token")
        if not isinstance(runtime_token, str) or not runtime_token:
            raise SourceError("Google Workspace: the metadata server returned no access token")
        signed = self._http.json(
            "POST",
            SIGN_JWT.format(email=quote(email, safe="@")),
            what="IAM signJwt request",
            headers={"Authorization": f"Bearer {runtime_token}"},
            json={"payload": json.dumps(self._claims(email))},
        )
        assertion = signed.get("signedJwt")
        if not isinstance(assertion, str) or not assertion:
            raise SourceError("Google Workspace: signJwt returned no signed JWT")
        return assertion

    def _fetch_token(self) -> str:
        if self._settings.credentials == "keyless":
            assertion = self._keyless_assertion()
        else:
            info = load_service_account_key(self._environ)
            assertion = _local_signer(info)(self._claims(str(info["client_email"])))
        body = self._http.json(
            "POST",
            TOKEN_URI,
            what="token request (domain-wide delegation)",
            data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        )
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise SourceError("Google Workspace: the token answer has no access_token")
        return token

    def _headers(self) -> dict[str, str]:
        if self._token is None:
            self._token = self._fetch_token()
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}

    def _refresh(self) -> dict[str, str]:
        self._token = None
        return self._headers()

    # Reading -------------------------------------------------------------------------------------------

    def _pages(self, url: str, params: dict[str, str], key: str, what: str) -> Iterator[dict[str, Any]]:
        page_token: str | None = None
        while True:
            query = dict(params)
            if page_token:
                query["pageToken"] = page_token
            body = self._http.json(
                "GET",
                url,
                what=what,
                params=query,
                headers=self._headers(),
                allowed_hosts=_DIRECTORY_HOSTS,
                reauthenticate=self._refresh,
            )
            items = body.get(key) or []
            if not isinstance(items, list):
                raise SourceError(f"Google Workspace: {what} returned no {key} list")
            for item in items:
                if isinstance(item, dict):
                    yield item
            next_token = body.get("nextPageToken")
            if not isinstance(next_token, str) or not next_token:
                return
            page_token = next_token

    def _group_member_ids(self) -> set[str]:
        ids: set[str] = set()
        for group in self._settings.groups:
            url = f"{DIRECTORY}/groups/{quote(group, safe='@')}/members"
            params = {"includeDerivedMembership": "true", "maxResults": "200"}
            for member in self._pages(url, params, "members", f"listing the members of group {group}"):
                if member.get("type") == "USER" and member.get("id"):
                    ids.add(str(member["id"]))
        return ids

    def _in_org_units(self, record: Mapping[str, Any]) -> bool:
        if not self._settings.org_units:
            return True
        path = str(record.get("orgUnitPath") or "/")
        for unit in self._settings.org_units:
            if path == unit or unit == "/":
                return True
            if self._settings.include_sub_org_units and path.startswith(unit + "/"):
                return True
        return False

    def fetch(self) -> SourceResult:
        settings = self._settings
        parts = []
        if settings.org_units:
            parts.append(f"org units {', '.join(settings.org_units)}")
        if settings.groups:
            parts.append(f"members of {len(settings.groups)} group(s), nested groups included")
        result = SourceResult(description=f"{self.name}: {' and '.join(parts) or 'all users'}")
        members = self._group_member_ids() if settings.groups else None
        params = {"customer": settings.customer, "maxResults": "500", "projection": self._projection}
        seen: set[str] = set()
        for record in self._pages(f"{DIRECTORY}/users", params, "users", "listing users"):
            user_id = str(record.get("id") or "")
            if not user_id or user_id in seen:
                continue
            seen.add(user_id)
            if members is not None and user_id not in members:
                continue
            if not self._in_org_units(record):
                continue
            email = record.get("primaryEmail")
            label = str(email or user_id)
            if record.get("suspended") is True:
                result.skipped.append(SkippedUser(user_id, label, "account suspended"))
                continue
            if record.get("archived") is True:
                result.skipped.append(SkippedUser(user_id, label, "account archived"))
                continue
            if not isinstance(email, str) or "@" not in email:
                result.skipped.append(SkippedUser(user_id, label, "no e-mail address"))
                continue
            result.users.append(SourceUser(id=user_id, email=email, aliases=_aliases(record), record=record))
        return result


def _aliases(record: Mapping[str, Any]) -> tuple[str, ...]:
    addresses: list[str] = []
    for key in ("aliases", "nonEditableAliases"):
        for value in record.get(key) or ():
            if isinstance(value, str):
                addresses.append(value)
    return tuple(dict.fromkeys(addresses))
