"""Azure Functions (Python v2 programming model): run empowsec-directory-sync on a timer.

App settings (Configuration > Application settings):

- ``SYNC_SCHEDULE``: NCRONTAB with seconds, for example ``0 15 5 * * *`` (daily 05:15 UTC).
- ``SYNC_COMMAND``: ``plan`` (default) or ``apply``.
- ``SYNC_ALLOW_REMOVALS``: ``true`` to pass ``--allow-removals``.
- ``EMPOWSEC_API_KEY``: a Key Vault reference, for example
  ``@Microsoft.KeyVault(SecretUri=https://example-vault.vault.azure.net/secrets/empowsec-api-key/)``.
- With ``auth: managed_identity`` in ``sync.yaml`` no Entra secret is needed: give the function app's
  identity the Graph app roles ``User.Read.All`` and ``GroupMember.Read.All`` (see the main README).

A run with a non-zero exit code raises, so it shows as failed in Application Insights and alerts.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
from pathlib import Path

import azure.functions as func

from empowsec_directory_sync.cli import main

app = func.FunctionApp()

CONFIG = Path(__file__).with_name("sync.yaml")


@app.timer_trigger(schedule="%SYNC_SCHEDULE%", arg_name="timer", run_on_startup=False, use_monitor=True)
def empowsec_directory_sync(timer: func.TimerRequest) -> None:
    command = os.environ.get("SYNC_COMMAND", "plan")
    arguments = [command, "--config", str(CONFIG)]
    if os.environ.get("SYNC_ALLOW_REMOVALS", "").lower() == "true":
        arguments.append("--allow-removals")
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = main(arguments)
    logging.info("empowsec-directory-sync %s finished with exit code %d\n%s", command, exit_code, output.getvalue())
    if exit_code != 0:
        raise RuntimeError(f"empowsec-directory-sync {command} failed with exit code {exit_code}; see the log above")
