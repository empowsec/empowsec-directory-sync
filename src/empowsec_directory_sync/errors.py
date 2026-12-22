"""Exceptions and process exit codes."""

from __future__ import annotations

from enum import IntEnum

__all__ = [
    "ConfigError",
    "EmpowSecUnavailableError",
    "ExitCode",
    "IncompleteError",
    "SafetyError",
    "SourceError",
    "SyncError",
]


class ExitCode(IntEnum):
    """Exit codes for schedulers. Nothing was changed for 2, 3, 5 and for 4 during planning."""

    OK = 0
    """The plan was computed (``plan``) or every change was made (``apply``)."""
    PARTIAL = 1
    """``apply`` finished, but some rows failed (see the report); the rest were made."""
    CONFIG = 2
    """The command line, the configuration or a secret is missing or invalid. Nothing was changed."""
    SOURCE = 3
    """The directory could not be read completely (auth, permissions, network). Nothing was changed."""
    EMPOWSEC = 4
    """The empowsec API refused the credential or a scope is missing. Changes stop at that point."""
    SAFETY = 5
    """A safety rule blocked the run (removal limit, empty source). Nothing was changed."""
    INCOMPLETE = 6
    """Rate limit or a temporary failure stopped ``apply`` part way. Run it again later; it resumes."""


class SyncError(Exception):
    """Base class; carries the exit code the command line uses for it."""

    exit_code: ExitCode = ExitCode.PARTIAL


class ConfigError(SyncError):
    """The configuration or a secret is missing or invalid."""

    exit_code = ExitCode.CONFIG


class SourceError(SyncError):
    """The directory (Microsoft Graph or Google Admin SDK) could not be read completely."""

    exit_code = ExitCode.SOURCE


class EmpowSecUnavailableError(SyncError):
    """The empowsec API could not be read or refused the credential."""

    exit_code = ExitCode.EMPOWSEC


class IncompleteError(SyncError):
    """The rate limit or a temporary failure outlasted the retries; run again later."""

    exit_code = ExitCode.INCOMPLETE


class SafetyError(SyncError):
    """A safety rule refused the run before any change."""

    exit_code = ExitCode.SAFETY
