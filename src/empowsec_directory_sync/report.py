"""The printed summary and the JSON report."""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config
from .errors import ExitCode
from .planner import Action, Plan

__all__ = ["build_report", "render_text", "write_report"]

STATUS_MEANING = {
    ExitCode.OK: "ok",
    ExitCode.PARTIAL: "partial",
    ExitCode.CONFIG: "config_error",
    ExitCode.SOURCE: "source_error",
    ExitCode.EMPOWSEC: "empowsec_error",
    ExitCode.SAFETY: "blocked",
    ExitCode.INCOMPLETE: "incomplete",
}


def _value(value: Any) -> str:
    if value is None:
        return "(empty)"
    if isinstance(value, bool):
        return "active" if value else "inactive"
    return str(value)


def _details(action: Action) -> str:
    if action.kind == "create":
        text = ", ".join(f"{key}={value}" for key, value in action.fields.items())
    elif action.kind == "update":
        text = "; ".join(
            f"{change.field}: {_value(change.old)} -> {_value(change.new)}"
            if change.field != "is_active"
            else "reactivate"
            for change in action.changes
        )
        if action.reason:
            text += f" ({action.reason})"
    else:
        text = action.reason
    return text


def render_text(plan: Plan, config: Config, *, applied: bool, stopped: str | None = None) -> str:
    """A plain-text summary: counts, one row per action, warnings."""
    lines: list[str] = []
    mode = "APPLY" if applied else "PLAN (dry run, nothing was changed)"
    lines.append(f"EmpowSec directory sync {__version__} - {mode}")
    lines.append(f"Source:   {plan.source_description}")
    skipped = ", ".join(f"{reason} {count}" for reason, count in plan.source_skipped.items())
    lines.append(f"          {plan.source_users} user(s) in scope" + (f"; left out: {skipped}" if skipped else ""))
    lines.append(
        f"EmpowSec: {plan.empowsec_users} user(s), {plan.managed_users} managed "
        f"(domains {', '.join(config.sync.managed_domains)}; roles {', '.join(config.sync.managed_roles)})"
    )
    lines.append("")
    counts = plan.counts()
    for kind, count in counts.items():
        note = ""
        if kind in ("deactivate", "remove") and count and not plan.removals_enabled:
            note = "  (held: removals are off; run apply with --allow-removals)"
        lines.append(f"  {kind:<11}{count}{note}")
    if applied:
        statuses = Counter(action.status for action in plan.actions if action.kind != "skip")
        lines.append("")
        lines.append("  result     " + ", ".join(f"{status} {count}" for status, count in sorted(statuses.items())))
    if plan.actions:
        width = max(len(action.email) for action in plan.actions)
        lines.append("")
        header = f"{'ACTION':<11} {'EMAIL':<{width}}  "
        header += "STATUS          DETAILS" if applied else "DETAILS"
        lines.append(header)
        for action in plan.actions:
            row = f"{action.kind:<11} {action.email:<{width}}  "
            details = _details(action)
            if applied and action.kind != "skip":
                outcome = action.detail + (f" [{action.code}]" if action.code else "")
                row += f"{action.status:<15} {details}" + (f" -> {outcome}" if outcome else "")
            else:
                row += details + (" [held]" if action.status == "held" else "")
            lines.append(row.rstrip())
    if plan.warnings:
        lines.append("")
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in plan.warnings)
    if plan.blocked:
        lines.append("")
        lines.append(f"STOPPED by a safety rule, nothing was changed: {plan.blocked}")
        lines.append("Fix the scope, or raise sync.max_removals / sync.max_removal_percent (or the matching options).")
    elif stopped:
        lines.append("")
        lines.append(f"STOPPED: {stopped}")
    elif not applied and plan.has_changes:
        lines.append("")
        lines.append("Run the same command with apply instead of plan to make these changes.")
    elif not applied:
        lines.append("")
        lines.append("Nothing to change.")
    return "\n".join(lines) + "\n"


def build_report(
    *,
    command: str,
    config: Config | None,
    plan: Plan | None,
    started_at: datetime,
    finished_at: datetime,
    exit_code: ExitCode,
    error: str | None = None,
) -> dict[str, Any]:
    """The JSON report: what was planned, what happened, and the exit code."""
    report: dict[str, Any] = {
        "tool": "empowsec-directory-sync",
        "version": __version__,
        "command": command,
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "exit_code": int(exit_code),
        "status": STATUS_MEANING[exit_code],
    }
    if error:
        report["error"] = error
    if config is not None:
        report["source_type"] = config.source_type
        report["managed_domains"] = list(config.sync.managed_domains)
        report["removal_action"] = config.sync.removal_action
    if plan is not None:
        report["source"] = {
            "description": plan.source_description,
            "users_in_scope": plan.source_users,
            "left_out": plan.source_skipped,
        }
        report["empowsec"] = {"users": plan.empowsec_users, "managed_users": plan.managed_users}
        report["removals_enabled"] = plan.removals_enabled
        report["blocked"] = plan.blocked
        report["counts"] = plan.counts()
        report["results"] = dict(Counter(a.status for a in plan.actions if a.kind != "skip"))
        report["warnings"] = list(plan.warnings)
        report["actions"] = [action.to_dict() for action in plan.actions]
    return report


def write_report(path: str, report: dict[str, Any]) -> None:
    """Write the report (it holds e-mail addresses: readable by the owner only where supported)."""
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    descriptor = os.open(file, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, indent=2, default=str)
        handle.write("\n")
