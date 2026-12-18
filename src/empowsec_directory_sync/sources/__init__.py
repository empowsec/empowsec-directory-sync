"""Directory sources: Microsoft Entra ID and Google Workspace."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from ..config import Config
from ._http import SourceHttp
from .base import DirectorySource, SkippedUser, SourceResult, SourceUser
from .entra import EntraSource
from .google import GoogleSource

__all__ = [
    "DirectorySource",
    "EntraSource",
    "GoogleSource",
    "SkippedUser",
    "SourceResult",
    "SourceUser",
    "build_source",
]


def build_source(config: Config, client: httpx.Client, environ: Mapping[str, str] | None = None) -> DirectorySource:
    """The source the configuration names, reading the attributes the mapping and filters use."""
    expressions = [*config.mapping.values(), *(rule.attribute for rule in (*config.include, *config.exclude))]
    if config.source_type == "entra":
        assert config.entra is not None  # noqa: S101 - guaranteed by parse_config
        http = SourceHttp(client, service="Microsoft Entra ID")
        return EntraSource(config.entra, http, expressions=expressions, environ=environ)
    assert config.google is not None  # noqa: S101 - guaranteed by parse_config
    http = SourceHttp(client, service="Google Workspace")
    return GoogleSource(config.google, http, expressions=expressions, environ=environ)
