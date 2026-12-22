"""The YAML configuration: what to read, how to map it and what the tool may change.

Unknown keys are errors (a typo in a safety setting must not be ignored), and keys that look like
secrets are refused: secrets come from environment variables only (see :mod:`.secret_values`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from .errors import ConfigError
from .mapping import check_expression

__all__ = [
    "EMPOWSEC_FIELDS",
    "AttributeFilter",
    "Config",
    "EmpowSecSettings",
    "EntraSettings",
    "GoogleSettings",
    "SyncSettings",
    "load_config",
    "parse_config",
]

#: empowsec user fields the tool can fill from the directory, with their maximum length.
EMPOWSEC_FIELDS: dict[str, int] = {"name": 255, "department": 100, "job_title": 100, "office_location": 100}

COMPANY_ADMIN_ROLE = "Company Admin"

DEFAULT_MAPPINGS: dict[str, dict[str, str]] = {
    "entra": {
        "name": "displayName",
        "department": "department",
        "job_title": "jobTitle",
        "office_location": "officeLocation",
    },
    "google": {
        "name": "name.fullName",
        "department": "organizations[primary].department",
        "job_title": "organizations[primary].title",
        "office_location": "locations[0].buildingId",
    },
}

_SECRET_KEY = re.compile(r"(secret|password|passwd|api_?key|private_?key|token|credential_?json)$", re.IGNORECASE)
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


@dataclass(frozen=True)
class EntraSettings:
    tenant_id: str
    client_id: str | None
    auth: Literal["client_secret", "managed_identity"] = "client_secret"
    groups: tuple[str, ...] = ()
    include_guests: bool = False
    email_attribute: Literal["mail", "userPrincipalName"] = "mail"
    authority_host: str = "https://login.microsoftonline.com"
    graph_host: str = "https://graph.microsoft.com"


@dataclass(frozen=True)
class GoogleSettings:
    admin_email: str
    customer: str = "my_customer"
    credentials: Literal["service_account_key", "keyless"] = "service_account_key"
    service_account_email: str | None = None
    org_units: tuple[str, ...] = ()
    include_sub_org_units: bool = True
    groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class AttributeFilter:
    """Matches when the attribute value matches one of the glob ``patterns`` (case-insensitive)."""

    attribute: str
    patterns: tuple[str, ...]


@dataclass(frozen=True)
class SyncSettings:
    managed_domains: tuple[str, ...]
    managed_roles: tuple[str, ...] = ("End User",)
    ignore_emails: tuple[str, ...] = ()
    create_role: str = "End User"
    send_invite: bool = False
    update_fields: tuple[str, ...] = ("name", "department", "job_title", "office_location")
    clear_missing_attributes: bool = False
    reactivate: bool = True
    update_email: bool = False
    removal_action: Literal["deactivate", "remove"] = "deactivate"
    max_removals: int = 25
    max_removal_percent: float = 10.0
    state_file: str | None = None
    reinvite_after_days: int = 7


@dataclass(frozen=True)
class EmpowSecSettings:
    base_url: str = "https://app.empowsec.com"
    max_retries: int = 6
    max_retry_wait: float = 120.0
    timeout: float = 30.0


@dataclass(frozen=True)
class Config:
    source_type: Literal["entra", "google"]
    sync: SyncSettings
    entra: EntraSettings | None = None
    google: GoogleSettings | None = None
    mapping: dict[str, str] = field(default_factory=dict)
    domain_aliases: dict[str, str] = field(default_factory=dict)
    match_aliases: bool = True
    include: tuple[AttributeFilter, ...] = ()
    exclude: tuple[AttributeFilter, ...] = ()
    empowsec: EmpowSecSettings = field(default_factory=EmpowSecSettings)


class _Section:
    """Reads one mapping of the YAML document and reports unknown keys with their path."""

    def __init__(self, data: Any, path: str) -> None:
        if data is None:
            data = {}
        if not isinstance(data, Mapping):
            raise ConfigError(f"{path or 'The configuration'} must be a mapping (key: value)")
        for key in data:
            if not isinstance(key, str):
                raise ConfigError(f"{path}: keys must be strings, got {key!r}")
            if _SECRET_KEY.search(key):
                raise ConfigError(
                    f"{self._join(path, key)}: secrets do not belong in the configuration file. "
                    "Use environment variables (see the README, 'Secrets')."
                )
        self._data: dict[str, Any] = dict(data)
        self._path = path
        self._used: set[str] = set()

    @staticmethod
    def _join(path: str, key: str) -> str:
        return f"{path}.{key}" if path else key

    def where(self, key: str) -> str:
        return self._join(self._path, key)

    def raw(self, key: str) -> Any:
        self._used.add(key)
        return self._data.get(key)

    def has(self, key: str) -> bool:
        return key in self._data

    def section(self, key: str) -> _Section:
        return _Section(self.raw(key), self.where(key))

    def string(self, key: str, default: str | None = None, *, required: bool = False) -> str | None:
        value = self.raw(key)
        if value is None:
            if required:
                raise ConfigError(f"{self.where(key)} is required")
            return default
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{self.where(key)} must be a non-empty string")
        return value.strip()

    def required_string(self, key: str) -> str:
        value = self.string(key, required=True)
        assert value is not None  # noqa: S101 - narrowed by required=True
        return value

    def choice(self, key: str, choices: tuple[str, ...], default: str) -> str:
        value = self.string(key, default)
        if value not in choices:
            raise ConfigError(f"{self.where(key)} must be one of {', '.join(choices)}; got {value!r}")
        return value

    def boolean(self, key: str, default: bool) -> bool:
        value = self.raw(key)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise ConfigError(f"{self.where(key)} must be true or false")
        return value

    def integer(self, key: str, default: int, *, minimum: int = 0) -> int:
        value = self.raw(key)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ConfigError(f"{self.where(key)} must be a whole number >= {minimum}")
        return value

    def number(self, key: str, default: float, *, minimum: float = 0.0, maximum: float = math.inf) -> float:
        value = self.raw(key)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not minimum <= value <= maximum:
            raise ConfigError(f"{self.where(key)} must be a number from {minimum:g} to {maximum:g}")
        return float(value)

    def strings(self, key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
        value = self.raw(key)
        if value is None:
            return default
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ConfigError(f"{self.where(key)} must be a list of non-empty strings")
        return tuple(item.strip() for item in value)

    def finish(self) -> None:
        unknown = sorted(set(self._data) - self._used)
        if unknown:
            names = ", ".join(self.where(key) for key in unknown)
            raise ConfigError(f"Unknown setting(s): {names}. Check the spelling against the README.")


def _https_url(value: str, where: str) -> str:
    value = value.rstrip("/")
    if not value.startswith("https://"):
        raise ConfigError(f"{where} must start with https://")
    return value


def _parse_entra(section: _Section) -> EntraSettings:
    tenant_id = section.required_string("tenant_id")
    auth = section.choice("auth", ("client_secret", "managed_identity"), "client_secret")
    client_id = section.string("client_id")
    if auth == "client_secret" and client_id is None:
        raise ConfigError(f"{section.where('client_id')} is required with auth: client_secret")
    groups = section.strings("groups")
    for group in groups:
        if not _GUID.match(group):
            raise ConfigError(f"{section.where('groups')}: {group!r} is not a group object ID (a GUID)")
    email_attribute = section.choice("email_attribute", ("mail", "userPrincipalName"), "mail")
    settings = EntraSettings(
        tenant_id=tenant_id,
        client_id=client_id,
        auth=auth,  # type: ignore[arg-type]
        groups=groups,
        include_guests=section.boolean("include_guests", False),
        email_attribute=email_attribute,  # type: ignore[arg-type]
        authority_host=_https_url(
            section.string("authority_host", EntraSettings.authority_host) or "", section.where("authority_host")
        ),
        graph_host=_https_url(
            section.string("graph_host", EntraSettings.graph_host) or "", section.where("graph_host")
        ),
    )
    section.finish()
    return settings


def _parse_google(section: _Section) -> GoogleSettings:
    credentials = section.choice("credentials", ("service_account_key", "keyless"), "service_account_key")
    service_account_email = section.string("service_account_email")
    if credentials == "keyless" and service_account_email is None:
        raise ConfigError(f"{section.where('service_account_email')} is required with credentials: keyless")
    org_units = section.strings("org_units")
    for unit in org_units:
        if not unit.startswith("/"):
            raise ConfigError(f"{section.where('org_units')}: {unit!r} must be a full path starting with /")
    settings = GoogleSettings(
        admin_email=section.required_string("admin_email"),
        customer=section.string("customer", "my_customer") or "my_customer",
        credentials=credentials,  # type: ignore[arg-type]
        service_account_email=service_account_email,
        org_units=tuple(unit.rstrip("/") or "/" for unit in org_units),
        include_sub_org_units=section.boolean("include_sub_org_units", True),
        groups=section.strings("groups"),
    )
    section.finish()
    return settings


def _parse_mapping(section: _Section, source_type: str) -> dict[str, str]:
    mapping = dict(DEFAULT_MAPPINGS[source_type])
    for key in list(section._data):
        if key not in EMPOWSEC_FIELDS:
            continue
        value = section.raw(key)
        if value is None:
            mapping.pop(key, None)
        elif isinstance(value, str) and value.strip():
            _check(value, section.where(key))
            mapping[key] = value.strip()
        else:
            raise ConfigError(f"{section.where(key)} must be an attribute path, a template or null")
    section.finish()
    if "name" not in mapping:
        raise ConfigError("mapping.name cannot be null: empowsec needs a name for every user")
    return mapping


def _parse_filters(section: _Section, key: str) -> tuple[AttributeFilter, ...]:
    value = section.raw(key)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"{section.where(key)} must be a list of {{attribute, patterns}} entries")
    filters = []
    for index, entry in enumerate(value):
        item = _Section(entry, f"{section.where(key)}[{index}]")
        attribute = item.required_string("attribute")
        _check(attribute, item.where("attribute"))
        filters.append(AttributeFilter(attribute=attribute, patterns=item.strings("patterns")))
        if not filters[-1].patterns:
            raise ConfigError(f"{item.where('patterns')} needs at least one pattern")
        item.finish()
    return tuple(filters)


def _check(expression: str, where: str) -> None:
    try:
        check_expression(expression)
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from exc


def _domain(value: str, where: str) -> str:
    domain = value.strip().lower().lstrip("@")
    if not _DOMAIN.match(domain):
        raise ConfigError(f"{where}: {value!r} is not a domain name")
    return domain


def _parse_sync(section: _Section, mapping: dict[str, str]) -> SyncSettings:
    domains = tuple(_domain(item, section.where("managed_domains")) for item in section.strings("managed_domains"))
    if not domains:
        raise ConfigError(
            f"{section.where('managed_domains')} is required: the e-mail domains whose empowsec users this tool "
            "may create, update and remove"
        )
    roles = section.strings("managed_roles", SyncSettings.managed_roles)
    if any(role.casefold() == COMPANY_ADMIN_ROLE.casefold() for role in roles):
        raise ConfigError(f"{section.where('managed_roles')} cannot include {COMPANY_ADMIN_ROLE}")
    create_role = section.string("create_role", SyncSettings.create_role) or SyncSettings.create_role
    if create_role.casefold() == COMPANY_ADMIN_ROLE.casefold():
        raise ConfigError(f"{section.where('create_role')} cannot be {COMPANY_ADMIN_ROLE}")
    if create_role not in roles:
        raise ConfigError(f"{section.where('create_role')} ({create_role!r}) must be one of sync.managed_roles")
    update_fields = section.strings("update_fields", tuple(mapping))
    for name in update_fields:
        if name not in mapping:
            raise ConfigError(f"{section.where('update_fields')}: {name!r} is not mapped (see the mapping section)")
    state_file = section.string("state_file")
    settings = SyncSettings(
        managed_domains=domains,
        managed_roles=roles,
        ignore_emails=tuple(item.lower() for item in section.strings("ignore_emails")),
        create_role=create_role,
        send_invite=section.boolean("send_invite", False),
        update_fields=update_fields,
        clear_missing_attributes=section.boolean("clear_missing_attributes", False),
        reactivate=section.boolean("reactivate", True),
        update_email=section.boolean("update_email", False),
        removal_action=section.choice("removal_action", ("deactivate", "remove"), "deactivate"),  # type: ignore[arg-type]
        max_removals=section.integer("max_removals", SyncSettings.max_removals),
        max_removal_percent=section.number(
            "max_removal_percent", SyncSettings.max_removal_percent, minimum=0.0, maximum=100.0
        ),
        state_file=state_file,
        reinvite_after_days=section.integer("reinvite_after_days", SyncSettings.reinvite_after_days),
    )
    section.finish()
    return settings


def _parse_empowsec(section: _Section) -> EmpowSecSettings:
    base_url = section.string("base_url", EmpowSecSettings.base_url) or EmpowSecSettings.base_url
    if not base_url.startswith("https://"):
        raise ConfigError(f"{section.where('base_url')} must start with https://")
    settings = EmpowSecSettings(
        base_url=base_url.rstrip("/"),
        max_retries=section.integer("max_retries", EmpowSecSettings.max_retries),
        max_retry_wait=section.number("max_retry_wait", EmpowSecSettings.max_retry_wait, minimum=1.0, maximum=3600.0),
        timeout=section.number("timeout", EmpowSecSettings.timeout, minimum=1.0, maximum=600.0),
    )
    section.finish()
    return settings


def parse_config(data: Any) -> Config:
    """Validate a decoded YAML document and return the configuration."""
    root = _Section(data, "")
    source = root.section("source")
    source_type = source.choice("type", ("entra", "google"), "")
    entra = _parse_entra(source.section("entra")) if source_type == "entra" else None
    google = _parse_google(source.section("google")) if source_type == "google" else None
    other = "google" if source_type == "entra" else "entra"
    if source.has(other):
        raise ConfigError(f"source.{other} is set, but source.type is {source_type}")
    source.finish()

    mapping = _parse_mapping(root.section("mapping"), source_type)

    email = root.section("email")
    aliases_raw = email.raw("domain_aliases") or {}
    if not isinstance(aliases_raw, Mapping):
        raise ConfigError("email.domain_aliases must map an alias domain to the domain empowsec uses")
    domain_aliases = {
        _domain(str(key), "email.domain_aliases"): _domain(str(value), "email.domain_aliases")
        for key, value in aliases_raw.items()
    }
    match_aliases = email.boolean("match_aliases", True)
    email.finish()

    filters = root.section("filters")
    include = _parse_filters(filters, "include")
    exclude = _parse_filters(filters, "exclude")
    filters.finish()

    sync = _parse_sync(root.section("sync"), mapping)
    empowsec = _parse_empowsec(root.section("empowsec"))
    root.finish()
    return Config(
        source_type=source_type,  # type: ignore[arg-type]
        entra=entra,
        google=google,
        mapping=mapping,
        domain_aliases=domain_aliases,
        match_aliases=match_aliases,
        include=include,
        exclude=exclude,
        sync=sync,
        empowsec=empowsec,
    )


def load_config(path: str | Path) -> Config:
    """Read and validate a YAML configuration file."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot read the configuration file {str(file)!r}: {exc.strerror}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{file.name} is not valid YAML: {exc}") from exc
    return parse_config(data)
