"""Microsoft Entra ID through Microsoft Graph (v1.0).

Permissions (application, admin consent): ``User.Read.All`` and, to scope by groups,
``GroupMember.Read.All``. Authentication: client credentials with a client secret, or a managed
identity (Azure Functions, App Service, Container Apps, virtual machines).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping
from typing import Any
from urllib.parse import quote, urlsplit

from ..config import EntraSettings
from ..errors import SourceError
from ..mapping import attribute_roots
from ..secret_values import require_secret
from ._http import SourceHttp
from .base import SkippedUser, SourceResult, SourceUser

__all__ = ["BASE_SELECT", "EntraSource"]

#: Attributes always read; the mapping and the filters add theirs.
BASE_SELECT = (
    "id",
    "displayName",
    "mail",
    "userPrincipalName",
    "accountEnabled",
    "userType",
    "proxyAddresses",
)
PAGE_SIZE = 999
IMDS_ENDPOINT = "http://169.254.169.254/metadata/identity/oauth2/token"


class EntraSource:
    name = "Microsoft Entra ID"

    def __init__(
        self,
        settings: EntraSettings,
        http: SourceHttp,
        *,
        expressions: Iterable[str] = (),
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._settings = settings
        self._http = http
        self._environ = os.environ if environ is None else environ
        roots = attribute_roots(expressions)
        roots.add(settings.email_attribute)
        self._select = ",".join(dict.fromkeys([*BASE_SELECT, *sorted(roots - set(BASE_SELECT))]))
        self._graph_host = urlsplit(settings.graph_host).hostname or ""
        self._token: str | None = None

    # Authentication ------------------------------------------------------------------------------------

    def _fetch_token(self) -> str:
        settings = self._settings
        if settings.auth == "managed_identity":
            body = self._managed_identity_token()
        else:
            secret = require_secret(
                "ENTRA_CLIENT_SECRET", "the client secret of the Entra app registration", self._environ
            )
            body = self._http.json(
                "POST",
                f"{settings.authority_host}/{quote(settings.tenant_id, safe='')}/oauth2/v2.0/token",
                what="token request",
                data={
                    "grant_type": "client_credentials",
                    "client_id": settings.client_id or "",
                    "client_secret": secret,
                    "scope": f"{settings.graph_host}/.default",
                },
            )
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise SourceError("Microsoft Entra ID: the token answer has no access_token")
        return token

    def _managed_identity_token(self) -> dict[str, Any]:
        params = {"resource": self._settings.graph_host}
        if self._settings.client_id:
            params["client_id"] = self._settings.client_id  # a user-assigned identity
        endpoint = self._environ.get("IDENTITY_ENDPOINT")
        header = self._environ.get("IDENTITY_HEADER")
        if endpoint and header:  # App Service, Azure Functions, Container Apps
            return self._http.json(
                "GET",
                endpoint,
                what="managed identity token request",
                params={**params, "api-version": "2019-08-01"},
                headers={"X-IDENTITY-HEADER": header},
            )
        return self._http.json(  # virtual machines and scale sets (instance metadata service)
            "GET",
            IMDS_ENDPOINT,
            what="managed identity token request",
            params={**params, "api-version": "2018-02-01"},
            headers={"Metadata": "true"},
        )

    def _headers(self) -> dict[str, str]:
        if self._token is None:
            self._token = self._fetch_token()
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}

    def _refresh(self) -> dict[str, str]:
        self._token = None
        return self._headers()

    # Reading -------------------------------------------------------------------------------------------

    def _pages(self, url: str, params: dict[str, str], what: str) -> Iterator[dict[str, Any]]:
        next_url: str | None = url
        next_params: dict[str, str] | None = params
        while next_url:
            body = self._http.json(
                "GET",
                next_url,
                what=what,
                params=next_params,
                headers=self._headers(),
                allowed_hosts=frozenset({self._graph_host}),
                reauthenticate=self._refresh,
            )
            values = body.get("value")
            if not isinstance(values, list):
                raise SourceError(f"Microsoft Entra ID: {what} returned no value list")
            for item in values:
                if isinstance(item, dict):
                    yield item
            link = body.get("@odata.nextLink")
            next_url = link if isinstance(link, str) and link else None
            next_params = None  # the next link carries the query

    def _records(self) -> Iterator[dict[str, Any]]:
        params = {"$select": self._select, "$top": str(PAGE_SIZE)}
        base = f"{self._settings.graph_host}/v1.0"
        if not self._settings.groups:
            yield from self._pages(f"{base}/users", params, "listing users")
            return
        for group in self._settings.groups:
            url = f"{base}/groups/{quote(group, safe='')}/transitiveMembers/microsoft.graph.user"
            for record in self._pages(url, params, f"listing the members of group {group}"):
                odata_type = record.get("@odata.type")
                if odata_type is None or odata_type == "#microsoft.graph.user":
                    yield record

    def fetch(self) -> SourceResult:
        scope = (
            f"members of {len(self._settings.groups)} group(s), nested groups included"
            if self._settings.groups
            else "all users of the tenant"
        )
        result = SourceResult(description=f"{self.name}: {scope}")
        seen: set[str] = set()
        for record in self._records():
            object_id = str(record.get("id") or "")
            if not object_id or object_id in seen:
                continue
            seen.add(object_id)
            label = str(record.get("userPrincipalName") or record.get("mail") or object_id)
            if record.get("accountEnabled") is False:
                result.skipped.append(SkippedUser(object_id, label, "account disabled"))
                continue
            if str(record.get("userType") or "").casefold() == "guest" and not self._settings.include_guests:
                result.skipped.append(SkippedUser(object_id, label, "guest account"))
                continue
            email = record.get(self._settings.email_attribute)
            if not isinstance(email, str) or "@" not in email:
                result.skipped.append(
                    SkippedUser(object_id, label, f"no e-mail address ({self._settings.email_attribute})")
                )
                continue
            result.users.append(SourceUser(id=object_id, email=email, aliases=_aliases(record), record=record))
        return result


def _aliases(record: Mapping[str, Any]) -> tuple[str, ...]:
    addresses: list[str] = []
    for value in record.get("proxyAddresses") or ():
        if isinstance(value, str) and value.lower().startswith("smtp:"):
            addresses.append(value[5:])
    for key in ("mail", "userPrincipalName"):
        value = record.get(key)
        if isinstance(value, str) and "@" in value:
            addresses.append(value)
    return tuple(dict.fromkeys(addresses))
