"""Shared fixtures. Every test runs offline: respx answers all requests and refuses unmocked ones."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import respx
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from empowsec_directory_sync.cli import main

from .fakes import COMPANY_KEY, EMPOWSEC, TENANT, FakeEmpowSec, FakeGoogle, FakeGraph

_PREFIXES = ("EMPOWSEC_", "ENTRA_", "GOOGLE_", "IDENTITY_")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith(_PREFIXES):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record retry waits instead of sleeping."""
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    return waits


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as mock:
        yield mock


@pytest.fixture
def empowsec(router: respx.MockRouter) -> FakeEmpowSec:
    return FakeEmpowSec().mount(router)


@pytest.fixture
def graph(router: respx.MockRouter) -> FakeGraph:
    return FakeGraph().mount(router)


@pytest.fixture
def google(router: respx.MockRouter) -> FakeGoogle:
    return FakeGoogle().mount(router)


def entra_config(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "source": {
            "type": "entra",
            "entra": {"tenant_id": TENANT, "client_id": "22222222-3333-4444-5555-666666666666"},
        },
        "sync": {"managed_domains": ["example.com"]},
        "empowsec": {"base_url": EMPOWSEC, "max_retries": 3},
    }
    for section, values in overrides.items():
        if isinstance(values, dict) and isinstance(config.get(section), dict):
            config[section] = {**config[section], **values}
        else:
            config[section] = values
    return config


@pytest.fixture
def service_account_key(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    info = {
        "type": "service_account",
        "project_id": "example-project",
        "private_key_id": "0123456789abcdef",
        "private_key": pem,
        "client_email": "directory-sync@example-project.iam.gserviceaccount.com",
        "client_id": "100000000000000000001",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    path = tmp_path / "service-account.json"
    path.write_text(json.dumps(info), encoding="utf-8")
    return path


Runner = Callable[..., tuple[int, str, dict[str, Any]]]


@pytest.fixture
def run_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Runner:
    """Write the config, run the command line, return (exit code, stdout, JSON report)."""

    def run(
        config: dict[str, Any], *args: str, environ: dict[str, str] | None = None
    ) -> tuple[int, str, dict[str, Any]]:
        config_file = tmp_path / "sync.yaml"
        config_file.write_text(yaml.safe_dump(config), encoding="utf-8")
        report_file = tmp_path / "report.json"
        if report_file.exists():
            report_file.unlink()
        env = {"EMPOWSEC_API_KEY": COMPANY_KEY, "ENTRA_CLIENT_SECRET": "entra-test-secret"}
        env.update(environ or {})
        code = main([*args, "--config", str(config_file), "--report", str(report_file)], environ=env)
        out = capsys.readouterr().out
        report = json.loads(report_file.read_text(encoding="utf-8"))
        return code, out, report

    return run
