"""The directory HTTP helper (retries, errors) and the invitation state file."""

from __future__ import annotations

import email.utils
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx

from empowsec_directory_sync.errors import ConfigError, SourceError
from empowsec_directory_sync.sources._http import SourceHttp, new_http_client
from empowsec_directory_sync.state import InvitationState

URL = "https://directory.example.com/items"


def helper(retries: int = 2, max_wait: float = 120.0) -> SourceHttp:
    return SourceHttp(new_http_client(), service="Test", max_retries=retries, max_retry_wait=max_wait)


def test_retry_after_as_an_http_date(router: respx.MockRouter, sleeps: list[float]) -> None:
    later = email.utils.formatdate(time.time() + 30, usegmt=True)
    router.get(URL).mock(
        side_effect=[httpx.Response(503, headers={"Retry-After": later}), httpx.Response(200, json={})]
    )
    assert helper().json("GET", URL, what="reading") == {}
    assert 25 <= sleeps[0] <= 31


def test_backoff_without_retry_after_and_giving_up(router: respx.MockRouter, sleeps: list[float]) -> None:
    router.get(URL).mock(return_value=httpx.Response(502, text="Bad gateway"))
    with pytest.raises(SourceError, match="HTTP 502: Bad Gateway"):
        helper(retries=2).json("GET", URL, what="reading")
    assert len(sleeps) == 2
    assert all(0 < wait <= 2 for wait in sleeps)


def test_a_retry_after_beyond_the_limit_is_not_waited_for(router: respx.MockRouter, sleeps: list[float]) -> None:
    router.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "3600"}, json={"error": "slow down"}))
    with pytest.raises(SourceError, match="HTTP 429: slow down"):
        helper(max_wait=60).json("GET", URL, what="reading")
    assert sleeps == []


def test_unreadable_retry_after_falls_back_to_backoff(router: respx.MockRouter, sleeps: list[float]) -> None:
    router.get(URL).mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "soon"}), httpx.Response(200, json={})]
    )
    helper().json("GET", URL, what="reading")
    assert len(sleeps) == 1


def test_connection_errors_are_retried_then_reported(router: respx.MockRouter, sleeps: list[float]) -> None:
    router.get(URL).mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(SourceError, match="reading failed: ConnectError"):
        helper(retries=1).json("GET", URL, what="reading")
    assert len(sleeps) == 1


def test_bad_answers(router: respx.MockRouter) -> None:
    router.get(URL).mock(side_effect=[httpx.Response(200, text="<html>"), httpx.Response(200, json=[1])])
    with pytest.raises(SourceError, match="did not return JSON"):
        helper().json("GET", URL, what="reading")
    with pytest.raises(SourceError, match="unexpected answer"):
        helper().json("GET", URL, what="reading")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"error": {"code": "Forbidden", "message": "Insufficient privileges"}}, "Forbidden: Insufficient privileges"),
        (
            {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "Not Authorized"}},
            "403: PERMISSION_DENIED",
        ),
        ({"error": "unauthorized_client"}, "unauthorized_client"),
        ({"other": True}, "Forbidden"),
        ({"error": {}}, "Forbidden"),
    ],
)
def test_error_texts(router: respx.MockRouter, body: object, expected: str) -> None:
    router.get(URL).mock(return_value=httpx.Response(403, json=body))
    with pytest.raises(SourceError, match=expected):
        helper().json("GET", URL, what="reading")


def test_state_file_round_trip_and_errors(tmp_path: Path) -> None:
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    path = tmp_path / "state.json"
    state = InvitationState.load(str(path))
    state.record("a@example.com", now)
    state.save()
    loaded = InvitationState.load(str(path))
    assert loaded.pending_since("a@example.com", now, 7) == now
    loaded.invitations["b@example.com"] = "not a date"
    loaded.invitations["c@example.com"] = "2026-12-17T00:00:00"
    assert loaded.pending_since("b@example.com", now, 7) is None
    assert loaded.pending_since("c@example.com", now, 7) is not None
    InvitationState.load(None).save()  # no file configured: nothing happens
    path.write_text("[]")
    with pytest.raises(ConfigError, match="not a state file"):
        InvitationState.load(str(path))
    path.write_text("{broken")
    with pytest.raises(ConfigError, match="cannot be read"):
        InvitationState.load(str(path))
