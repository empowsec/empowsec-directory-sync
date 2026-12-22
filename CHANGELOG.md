# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Brand name written as empowsec.

## [0.1.0] - 2026-12-18

### Added

- `empowsec-directory-sync plan | apply | validate`: keeps the users of an EmpowSec company in step
  with Microsoft Entra ID (Microsoft Graph; client secret or managed identity; all users or groups
  with nested members) or Google Workspace (Admin SDK Directory API; domain-wide delegation with a
  service account key or keyless signing on Google Cloud; org units and/or groups with nested
  members).
- Attribute mapping with paths, list selectors and templates; e-mail normalisation with alias
  domains and alias matching; include/exclude filters.
- Safety: dry run by default, removals only with `--allow-removals`, ownership rule (managed domains
  and roles, never Company Admins, ignore list), removal limits (absolute and percent), no removals
  from an empty or failed directory read.
- Bulk creation in batches of 100 with per-row results (invitations, already a member
  (`ALREADY_MEMBER`), refusals such as `RESERVED_ADDRESS` or `SSO_DOMAIN_CLAIMED`), updates,
  reactivation, deactivation or removal. A row refused with `EMAIL_ALREADY_EXISTS` (the account was
  created elsewhere at the same moment) is sent once more.
- Retries honouring `Retry-After` for the EmpowSec API, Microsoft Graph and Google; a run stopped by
  the rate limit resumes on the next run.
- Text summary, JSON report, exit codes for schedulers, optional invitation state file.
- Dockerfile (non-root, pinned multi-arch base) and examples for cron, Windows Task Scheduler,
  Docker Compose, GitHub Actions, Azure Functions and Google Cloud Run.

[0.1.0]: https://github.com/empowsec/empowsec-directory-sync/releases/tag/v0.1.0
