"""Secrets come from environment variables, or from files named by ``<NAME>_FILE`` variables.

The ``_FILE`` form works with Docker and Kubernetes secrets (``/run/secrets/...``). Azure Key Vault
references in Azure Functions app settings and GitHub Actions secrets arrive as plain environment
variables. Secrets never come from the configuration file.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from .errors import ConfigError

__all__ = ["read_secret", "read_secret_file", "require_secret"]


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    """The value of ``name``, else the content of the file named by ``name_FILE``, else ``None``.

    Surrounding whitespace (a trailing newline in a secret file) is removed.
    """
    env = os.environ if environ is None else environ
    value = env.get(name, "").strip()
    if value:
        return value
    file_name = env.get(f"{name}_FILE", "").strip()
    if not file_name:
        return None
    return read_secret_file(file_name, f"{name}_FILE")


def read_secret_file(file_name: str, variable: str) -> str:
    """The content of a secret file named by the environment variable ``variable``."""
    try:
        content = Path(file_name).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"{variable} names {file_name!r}, which cannot be read: {exc.strerror}") from exc
    if not content:
        raise ConfigError(f"{variable} names {file_name!r}, which is empty")
    return content


def require_secret(name: str, purpose: str, environ: Mapping[str, str] | None = None) -> str:
    """Like :func:`read_secret`, but a missing secret is a :class:`ConfigError`."""
    value = read_secret(name, environ)
    if value is None:
        raise ConfigError(f"Set {name} (or {name}_FILE with the path of a file that holds it): {purpose}")
    return value
