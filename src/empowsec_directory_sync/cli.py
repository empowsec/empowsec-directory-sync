"""Command line: ``empowsec-directory-sync plan|apply|validate --config sync.yaml``."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from empowsec import APIConnectionError, APIError, CompanyClient

from . import __version__
from .applier import apply_plan, classify_api_error
from .config import Config, load_config
from .errors import ConfigError, EmpowSecUnavailableError, ExitCode, SafetyError, SyncError
from .planner import Plan, SafetyLimits, build_plan
from .report import build_report, render_text, write_report
from .secret_values import read_secret, require_secret
from .sources import build_source
from .sources._http import new_http_client
from .sources.google import load_service_account_key
from .state import InvitationState

__all__ = ["main"]

logger = logging.getLogger("empowsec_directory_sync")

EPILOG = """\
exit codes: 0 ok, 1 some rows failed, 2 configuration error, 3 directory error,
4 empowsec credential or scope error, 5 stopped by a safety rule, 6 incomplete (rate limit or
temporary failure; run again later). Nothing is changed by plan, validate, or exit codes 2, 3 and 5.
"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="empowsec-directory-sync",
        description="Keep empowsec users in sync with Microsoft Entra ID or Google Workspace. "
        "plan (the default) shows the changes without making them; apply makes them.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("plan", "apply", "validate"),
        default="plan",
        help="plan: dry run (default); apply: make the changes; validate: check the configuration and "
        "that the secrets are set, without network calls",
    )
    parser.add_argument(
        "-c",
        "--config",
        help="YAML configuration file (default: $EMPOWSEC_SYNC_CONFIG)",
    )
    parser.add_argument("--apply", action="store_true", help="the same as the apply command")
    parser.add_argument(
        "--allow-removals",
        action="store_true",
        help="deactivate or remove managed empowsec users who left the directory scope (within the safety limits)",
    )
    parser.add_argument("--max-removals", type=int, metavar="N", help="override sync.max_removals for this run")
    parser.add_argument(
        "--max-removal-percent", type=float, metavar="P", help="override sync.max_removal_percent for this run"
    )
    parser.add_argument("--report", metavar="FILE", help="also write a JSON report to FILE")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="output on stdout (default: text)")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="more log output on stderr (-vv: debug)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _configure_logging(verbosity: int) -> None:
    level = logging.WARNING if verbosity == 0 else logging.INFO if verbosity == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    # httpx logs every request at INFO; keep it for -vv only. Neither logs headers or bodies.
    logging.getLogger("httpx").setLevel(logging.INFO if verbosity >= 2 else logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _empowsec_client(config: Config, environ: Mapping[str, str]) -> CompanyClient:
    options: dict[str, Any] = {
        "base_url": config.empowsec.base_url,
        "timeout": config.empowsec.timeout,
        "max_retries": config.empowsec.max_retries,
        "max_retry_wait": config.empowsec.max_retry_wait,
    }
    api_key = read_secret("EMPOWSEC_API_KEY", environ)
    if api_key is not None:
        if api_key.startswith(("rsk_", "rst_")):
            raise ConfigError("EMPOWSEC_API_KEY is a Partner API key; this tool needs a Company API key (csk_...)")
        return CompanyClient(api_key, **options)
    client_id = read_secret("EMPOWSEC_CLIENT_ID", environ)
    if client_id is None:
        raise ConfigError(
            "Set EMPOWSEC_API_KEY (or EMPOWSEC_API_KEY_FILE) to a Company API key, or EMPOWSEC_CLIENT_ID and "
            "EMPOWSEC_CLIENT_SECRET to a Company API OAuth client"
        )
    secret = require_secret("EMPOWSEC_CLIENT_SECRET", "the secret of the empowsec OAuth client", environ)
    return CompanyClient(client_id=client_id, client_secret=secret, **options)


def _check_source_secrets(config: Config, environ: Mapping[str, str]) -> None:
    if config.entra is not None and config.entra.auth == "client_secret":
        require_secret("ENTRA_CLIENT_SECRET", "the client secret of the Entra app registration", environ)
    if config.google is not None and config.google.credentials == "service_account_key":
        load_service_account_key(environ)


def _list_empowsec_users(client: CompanyClient) -> list[dict[str, Any]]:
    users: dict[int, dict[str, Any]] = {}
    try:
        for user in client.users.list(per_page=100):
            users[int(user["id"])] = dict(user)
    except (APIError, APIConnectionError) as error:
        stop = classify_api_error(error)
        raise stop or EmpowSecUnavailableError(f"Listing empowsec users failed: {error}") from error
    return list(users.values())


def _limits(config: Config, args: argparse.Namespace) -> SafetyLimits:
    max_removals = config.sync.max_removals if args.max_removals is None else args.max_removals
    percent = config.sync.max_removal_percent if args.max_removal_percent is None else args.max_removal_percent
    if max_removals < 0 or not 0 <= percent <= 100:
        raise ConfigError("--max-removals must be >= 0 and --max-removal-percent from 0 to 100")
    return SafetyLimits(allow_removals=args.allow_removals, max_removals=max_removals, max_removal_percent=percent)


def run(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    started = datetime.now(timezone.utc)
    command = "apply" if args.apply else args.command
    config: Config | None = None
    plan: Plan | None = None
    error_text: str | None = None
    stopped: str | None = None
    exit_code = ExitCode.OK
    try:
        if args.apply and args.command == "validate":
            raise ConfigError("--apply cannot be combined with validate")
        config_path = args.config or environ.get("EMPOWSEC_SYNC_CONFIG")
        if not config_path:
            raise ConfigError("Name the configuration file with --config (or set EMPOWSEC_SYNC_CONFIG)")
        config = load_config(config_path)
        limits = _limits(config, args)
        if command == "validate":
            _check_source_secrets(config, environ)
            _empowsec_client(config, environ).close()
            print(f"Configuration OK: {config.source_type} -> empowsec ({config.empowsec.base_url})")  # noqa: T201
            return int(ExitCode.OK)
        state = InvitationState.load(config.sync.state_file)
        with _empowsec_client(config, environ) as client, new_http_client() as http:
            source = build_source(config, http, environ).fetch()
            empowsec_users = _list_empowsec_users(client)
            now = datetime.now(timezone.utc)
            plan = build_plan(config, source, empowsec_users, limits=limits, state=state, now=now)
            if plan.blocked:
                raise SafetyError(plan.blocked)
            if command == "apply":
                result = apply_plan(plan, client, config, state=state, now=now)
                exit_code, stopped = result.exit_code, result.stopped
    except SyncError as error:
        exit_code, error_text = error.exit_code, str(error)
    except APIError as error:  # pragma: no cover - every API call above maps its errors
        exit_code, error_text = ExitCode.EMPOWSEC, str(error)

    finished = datetime.now(timezone.utc)
    report = build_report(
        command=command,
        config=config,
        plan=plan,
        started_at=started,
        finished_at=finished,
        exit_code=exit_code,
        error=error_text or stopped,
    )
    if args.format == "json":
        print(json.dumps(report, indent=2, default=str))  # noqa: T201
    else:
        if plan is not None and config is not None:
            print(render_text(plan, config, applied=command == "apply" and not plan.blocked, stopped=stopped), end="")  # noqa: T201
        if error_text and not (plan is not None and plan.blocked):
            print(f"ERROR: {error_text}", file=sys.stderr)  # noqa: T201
    if args.report:
        try:
            write_report(args.report, report)
        except OSError as exc:
            print(f"ERROR: cannot write the report to {args.report}: {exc.strerror}", file=sys.stderr)  # noqa: T201
            if exit_code == ExitCode.OK:
                exit_code = ExitCode.CONFIG
    return int(exit_code)


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    args = _parser().parse_args(argv)
    _configure_logging(args.verbose)
    return run(args, os.environ if environ is None else environ)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
