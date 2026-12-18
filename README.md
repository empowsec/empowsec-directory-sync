# empowsec-directory-sync

[![CI](https://github.com/empowsec/empowsec-directory-sync/actions/workflows/ci.yml/badge.svg)](https://github.com/empowsec/empowsec-directory-sync/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/empowsec/empowsec-directory-sync/blob/main/LICENSE)

Keep the users of your [EmpowSec](https://empowsec.com) company in step with **Microsoft Entra ID**
(Azure AD) or **Google Workspace**: new starters are added, changed names, departments, job titles
and offices are updated, and (only when you allow it) leavers are deactivated or removed.

It is for IT and security teams who run EmpowSec security awareness training and phishing
simulations and want the user list to follow the directory without CSV uploads. It runs where you
already run scheduled jobs: a server (cron, Windows Task Scheduler), a container, GitHub Actions,
an Azure Function or a Google Cloud Run job.

- **Dry run by default.** `plan` prints what would change; only `apply` changes anything.
- **Removals are off** until you pass `--allow-removals`, they touch only users this tool manages,
  never Company Admins, and a removal limit stops the whole run when the numbers look wrong.
- **Read-only in your directory**: Microsoft Graph `User.Read.All` + `GroupMember.Read.All`, or the
  Google Admin SDK read-only user and group-member scopes.
- **Idempotent and resumable**: every run compares afresh, so running it twice changes nothing the
  second time, and a run stopped by the rate limit finishes on the next run.
- Built on the [EmpowSec Python client](https://github.com/empowsec/empowsec-python) and the public
  [Company API](https://app.empowsec.com/docs/api/openapi.yaml). Sends no telemetry.

## Contents

- [How it works](#how-it-works)
- [Install](#install)
- [Quick start](#quick-start)
- [Permissions](#permissions): [EmpowSec](#empowsec-api-key) | [Microsoft Entra ID](#microsoft-entra-id) | [Google Workspace](#google-workspace)
- [Secrets](#secrets)
- [Configuration reference](#configuration-reference)
- [The safety model](#the-safety-model)
- [Commands, output and exit codes](#commands-output-and-exit-codes)
- [Running on a schedule](#running-on-a-schedule)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## How it works

Each run:

1. reads the people in scope from the directory (all users, or members of groups including nested
   groups, or Google org units), leaving out disabled and suspended accounts, guests (by default)
   and accounts without a mailbox address;
2. applies your filters and attribute mapping;
3. reads every user of your EmpowSec company (Company API, `GET /api/v1/company/users`);
4. matches people by e-mail address (case-insensitive, also by mailbox aliases) and plans:
   - **create** people who are not in EmpowSec yet (bulk requests of up to 100),
   - **update** name, department, job title and office location when they differ, and reactivate
     deactivated users who are back,
   - **deactivate** (or **remove**) managed EmpowSec users who are no longer in scope, if allowed;
5. prints the plan, and with `apply` carries it out: removals first (they free seats), then
   updates, then creates.

If the directory cannot be read completely, nothing is changed.

## Install

Python 3.10 or newer.

Until the packages are on PyPI, install both from GitHub (the EmpowSec client first):

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install "empowsec @ git+https://github.com/empowsec/empowsec-python@v0.1.0"
pip install "empowsec-directory-sync[google] @ git+https://github.com/empowsec/empowsec-directory-sync@v0.1.0"
```

The `[google]` extra adds `google-auth`, used only to sign the Google delegation token with a
service account key; leave it out for Entra ID. Once on PyPI:
`pip install "empowsec-directory-sync[google]"`.

**Docker** (non-root, multi-arch: `linux/amd64` and `linux/arm64`):

```bash
docker build -t empowsec-directory-sync .
docker run --rm -v "$PWD/sync.yaml:/config/sync.yaml:ro" \
  -e EMPOWSEC_API_KEY -e ENTRA_CLIENT_SECRET empowsec-directory-sync plan
```

See [examples/docker](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/docker) for Docker secrets and a multi-arch `buildx` command.

## Quick start

1. Grant the [permissions](#permissions) and create an EmpowSec Company API key.
2. Copy [examples/entra.example.yaml](https://github.com/empowsec/empowsec-directory-sync/blob/main/examples/entra.example.yaml) or
   [examples/google.example.yaml](https://github.com/empowsec/empowsec-directory-sync/blob/main/examples/google.example.yaml) to `sync.yaml` and fill in the IDs,
   your mail domains (`sync.managed_domains`) and the groups or org units in scope.
3. Set the secrets as environment variables:

   ```bash
   export EMPOWSEC_API_KEY="csk_..."            # PowerShell: $env:EMPOWSEC_API_KEY = "csk_..."
   export ENTRA_CLIENT_SECRET="..."             # Entra ID with a client secret
   export GOOGLE_SERVICE_ACCOUNT_KEY_FILE=/secure/sa.json   # Google Workspace with a key
   ```

4. Check the configuration (no network calls), then look at the plan:

   ```bash
   empowsec-directory-sync validate --config sync.yaml
   empowsec-directory-sync plan --config sync.yaml
   ```

   ```text
   EmpowSec directory sync 0.1.0 - PLAN (dry run, nothing was changed)
   Source:   Microsoft Entra ID: members of 1 group(s), nested groups included
             3 user(s) in scope; left out: account disabled 1
   EmpowSec: 5 user(s), 3 managed (domains example.com; roles End User)

     create     1
     update     1
     deactivate 1  (held: removals are off; run apply with --allow-removals)
     remove     0
     skip       0

   ACTION      EMAIL                     DETAILS
   create      jane.example@example.com  name=Jane Example, department=Finance, job_title=Analyst, role=End User
   update      john.example@example.com  department: Marketing -> Sales
   deactivate  leaver@example.com        not in the directory scope [held]

   Warnings:
     - Removals are off; if they were on, the run would stop: 1 removal(s) are 33.3% of the 3 managed users, more than max_removal_percent (10%)

   Run the same command with apply instead of plan to make these changes.
   ```

5. Apply. Start without removals; add `--allow-removals` once the plan looks right:

   ```bash
   empowsec-directory-sync apply --config sync.yaml
   empowsec-directory-sync apply --config sync.yaml --allow-removals --report report.json
   ```

## Permissions

### EmpowSec API key

A Company Admin creates a **Company API key** (`csk_...`) on the **API** page of the company
settings (or an OAuth client, see [Secrets](#secrets)). Give it only these scopes:

| Scope | Needed for |
|---|---|
| `users:read` | Every run: listing the company's users |
| `users:write` | `apply`: creating users (bulk), updating attributes, reactivating, and deactivating (`removal_action: deactivate`) |
| `users:delete` | Only with `removal_action: remove` |

Do not add `users:assign_management_roles`: this tool never assigns roles with management
permissions. API access must be part of your EmpowSec plan. An API key cannot change, deactivate or
remove a Company Admin (the API answers `ADMIN_PROTECTED`), and this tool does not try.

### Microsoft Entra ID

The tool reads users with Microsoft Graph application permissions (no signed-in user):

1. In the [Microsoft Entra admin center](https://entra.microsoft.com), open **Identity >
   Applications > App registrations > New registration**. Name it, for example, *EmpowSec directory
   sync*; *Accounts in this organizational directory only*; no redirect URI. **Register**.
2. Copy the **Directory (tenant) ID** and the **Application (client) ID** into `sync.yaml`
   (`tenant_id`, `client_id`).
3. **API permissions > Add a permission > Microsoft Graph > Application permissions**, add
   - `User.Read.All` (reads users, including `accountEnabled` and the alias addresses),
   - `GroupMember.Read.All` (only when you scope by `groups`; it is narrower than `Group.Read.All`),

   then **Grant admin consent for <your organization>**. No other permission is needed; the tool
   never writes to Entra ID.
4. **Certificates & secrets > Client secrets > New client secret.** Store the value in your secret
   store and provide it as `ENTRA_CLIENT_SECRET`. Note the expiry date: renew it before it expires.
5. To scope the sync, create (or pick) security groups and copy their **Object IDs** into
   `groups`. Members of groups nested inside them are included (`transitiveMembers`).

**Managed identity instead of a secret** (Azure Functions, App Service, Container Apps, VMs): set
`auth: managed_identity` (and `client_id` to the identity's client ID for a user-assigned one). Give
the identity the two app roles with Microsoft Graph PowerShell, as an admin:

```powershell
Connect-MgGraph -Scopes "AppRoleAssignment.ReadWrite.All","Application.Read.All"
$identity = Get-MgServicePrincipal -Filter "displayName eq 'my-function-app'"
$graph = Get-MgServicePrincipal -Filter "appId eq '00000003-0000-0000-c000-000000000000'"
foreach ($role in "User.Read.All", "GroupMember.Read.All") {
    $appRole = $graph.AppRoles | Where-Object { $_.Value -eq $role }
    New-MgServicePrincipalAppRoleAssignment -ServicePrincipalId $identity.Id `
        -PrincipalId $identity.Id -ResourceId $graph.Id -AppRoleId $appRole.Id
}
```

National clouds: set `authority_host` and `graph_host` (for example `https://login.microsoftonline.us`
and `https://graph.microsoft.us`).

### Google Workspace

The tool uses the Admin SDK Directory API with a service account and **domain-wide delegation**,
limited to two read-only scopes:

1. In the [Google Cloud console](https://console.cloud.google.com), pick or create a project and
   enable the **Admin SDK API** (*APIs & Services > Library*).
2. **IAM & Admin > Service accounts > Create service account**, for example
   `directory-sync`. It needs no roles in the project. Note its **Unique ID** (the numeric OAuth
   client ID).
3. With a key: **Keys > Add key > Create new key > JSON**. Keep the file in your secret store and
   point `GOOGLE_SERVICE_ACCOUNT_KEY_FILE` at it. (If your organization blocks key creation, use
   [keyless signing](#keyless-on-google-cloud) instead.)
4. In the [Google Admin console](https://admin.google.com): **Security > Access and data control >
   API controls > Manage Domain Wide Delegation > Add new**. Client ID: the Unique ID from step 2.
   OAuth scopes (exactly these two, comma-separated):

   ```text
   https://www.googleapis.com/auth/admin.directory.user.readonly,https://www.googleapis.com/auth/admin.directory.group.member.readonly
   ```

5. Pick the admin the service account acts as (`admin_email`). Least privilege: create a dedicated
   user, give it a custom admin role (**Account > Admin roles > Create new role**) with only the
   Admin API privileges **Users > Read** and **Groups > Read**, and use that user.
6. Scope the sync with `org_units` (full paths such as `/Staff`) and/or `groups` (group e-mail
   addresses; nested groups are included). With both, a person must match both.

#### Keyless on Google Cloud

On Cloud Run, Compute Engine or GKE, set `credentials: keyless` and `service_account_email` to the
delegated service account. The workload's runtime identity asks the IAM Credentials API to sign
the delegation token, so no key file exists. Grant the runtime identity **Service Account Token
Creator** (`roles/iam.serviceAccountTokenCreator`) on the delegated service account (also when it
is the same account) and enable the **IAM Service Account Credentials API**. See
[examples/cloud-run](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/cloud-run).

## Secrets

Secrets never go in the configuration file: the tool refuses keys such as `client_secret`,
`api_key` or `password` there. Each variable below can instead be given as `<NAME>_FILE`, the path of
a file that holds the value (Docker and Kubernetes secrets, `/run/secrets/...`).

| Variable | Used for |
|---|---|
| `EMPOWSEC_API_KEY` | The Company API key (`csk_...`) |
| `EMPOWSEC_CLIENT_ID`, `EMPOWSEC_CLIENT_SECRET` | Instead of a key: a Company API OAuth client (client credentials) |
| `ENTRA_CLIENT_SECRET` | Entra ID with `auth: client_secret` |
| `GOOGLE_SERVICE_ACCOUNT_KEY_FILE` | Google with `credentials: service_account_key`: path of the JSON key (`GOOGLE_SERVICE_ACCOUNT_KEY` takes the JSON itself; `GOOGLE_APPLICATION_CREDENTIALS` is used as a fallback path) |
| `EMPOWSEC_SYNC_CONFIG` | Optional: the configuration path when `--config` is not given |

Where the secrets live:

- **Azure Functions / App Service**: app settings with Key Vault references,
  `@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/empowsec-api-key/)`;
  they arrive as ordinary environment variables.
- **GitHub Actions**: repository or environment secrets mapped to `env:`.
- **Docker / Kubernetes**: secrets mounted as files, plus the `_FILE` variables.
- **Google Cloud Run**: Secret Manager secrets exposed as environment variables.
- **Windows Task Scheduler**: see [examples/windows-task-scheduler](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/windows-task-scheduler)
  (DPAPI-protected files readable only by the task's account).

Credentials are never logged; the EmpowSec client redacts `Authorization` in debug output. TLS
certificate verification is always on, redirects are not followed, and every request has a timeout.

## Configuration reference

A YAML file; unknown keys are errors, so a misspelt safety setting cannot be silently ignored.
Complete examples: [entra.example.yaml](https://github.com/empowsec/empowsec-directory-sync/blob/main/examples/entra.example.yaml),
[google.example.yaml](https://github.com/empowsec/empowsec-directory-sync/blob/main/examples/google.example.yaml).

**`source`**

| Key | Default | Meaning |
|---|---|---|
| `type` | required | `entra` or `google` |
| `entra.tenant_id` | required | Directory (tenant) ID |
| `entra.client_id` | required for `client_secret` | Application (client) ID; for `managed_identity` the ID of a user-assigned identity |
| `entra.auth` | `client_secret` | `client_secret` or `managed_identity` |
| `entra.groups` | all users | Group object IDs; nested members included |
| `entra.include_guests` | `false` | Include guest (B2B) accounts |
| `entra.email_attribute` | `mail` | `mail` or `userPrincipalName`: the address used in EmpowSec |
| `entra.authority_host`, `entra.graph_host` | public cloud | For national clouds |
| `google.admin_email` | required | The admin the service account acts as |
| `google.customer` | `my_customer` | Customer ID |
| `google.credentials` | `service_account_key` | Or `keyless` (Google Cloud only) |
| `google.service_account_email` | - | Required for `keyless` |
| `google.org_units` | all | Org unit paths, such as `/Staff` |
| `google.include_sub_org_units` | `true` | Include child org units |
| `google.groups` | all | Group e-mail addresses or IDs; nested members included |

**`mapping`**: the EmpowSec field (`name`, `department`, `job_title`, `office_location`) and what to
fill it from: an attribute (`displayName`), a path (`name.fullName`, `organizations[primary].title`,
`locations[0].buildingId`, `emails[type=work].address`, `customSchemas.HR.Team`,
`onPremisesExtensionAttributes.extensionAttribute1`) or a template (`"{givenName} {surname}"`).
`null` turns a field off. Defaults: Entra `displayName`, `department`, `jobTitle`, `officeLocation`;
Google `name.fullName`, `organizations[primary].department`, `organizations[primary].title`,
`locations[0].buildingId`. Values longer than the API allows (name 255, others 100 characters)
are cut.

**`email`**

| Key | Default | Meaning |
|---|---|---|
| `domain_aliases` | `{}` | Map an old or alias domain to the one EmpowSec uses, for example `{example.org: example.com}` |
| `match_aliases` | `true` | Also match existing EmpowSec users by alias addresses (Entra `proxyAddresses`, Google `aliases`) |

Addresses are compared in lower case.

**`filters`**: `include` (every rule must match) and `exclude` (no rule may match), each a list of
`{attribute, patterns}` with case-insensitive wildcards (`*`, `?`). People filtered out count as out
of scope.

**`sync`**

| Key | Default | Meaning |
|---|---|---|
| `managed_domains` | required | E-mail domains this tool may create, update and remove users in |
| `managed_roles` | `["End User"]` | EmpowSec roles this tool may change; `Company Admin` is not allowed here |
| `ignore_emails` | `[]` | Address patterns the tool never creates, changes or removes (`svc-*@example.com`) |
| `create_role` | `End User` | Role of new users; must be in `managed_roles` |
| `send_invite` | `false` | `true` e-mails new accounts an invitation to set a password (leave `false` with single sign-on) |
| `update_fields` | all mapped fields | Fields kept in step after creation |
| `clear_missing_attributes` | `false` | `true`: an empty directory value clears the EmpowSec value |
| `reactivate` | `true` | Reactivate deactivated managed users who are back in scope |
| `update_email` | `false` | Move a user matched by an alias to the directory's primary address |
| `removal_action` | `deactivate` | `deactivate` keeps the user's history; `remove` takes them out of the company (needs `users:delete`) |
| `max_removals` | `25` | Stop the whole run when more removals are planned |
| `max_removal_percent` | `10` | ... or when they are more than this share of the managed users |
| `state_file` | - | Remember invitations sent (see below) |
| `reinvite_after_days` | `7` | With `state_file`: days before the same address is invited again |

**`empowsec`**: `base_url` (default `https://app.empowsec.com`), `max_retries` (6), `max_retry_wait`
(120 seconds), `timeout` (30 seconds).

**Invitations.** An address that already has an EmpowSec account elsewhere is invited instead of
added, and joins once the person accepts. Without `state_file` such people are invited on every
run (the API does not mail the same invitation again within a short time); with it, the tool waits
`reinvite_after_days`. The state file holds addresses and dates only.

## The safety model

In plain words:

1. **Nothing changes unless you say `apply`.** `plan` is the default and only reads.
2. **Nobody is removed unless you also say `--allow-removals`.** Without it, leavers are shown as
   *held* in the plan.
3. **The tool only touches users it manages**: an address on one of your `managed_domains`, a role
   in `managed_roles` (just `End User` unless you add more), and not in `ignore_emails`. Company
   Admins, custom management roles, partner or consultant addresses on other domains are never
   created, changed or removed, even when they are missing from the directory. The EmpowSec API
   enforces the same for Company Admins.
4. **No removals from an empty or broken read.** If any directory call fails (sign-in, permission,
   a missing group, network), the run stops before reading EmpowSec. If the directory returns no
   users in scope, removals are refused.
5. **Removal limits.** If the planned removals exceed `max_removals` or `max_removal_percent` of the
   managed users, the whole run stops (exit code 5) and nothing is changed, not even the creates.
   For an expected large clean-up, raise the limits for one run:
   `--max-removals 200 --max-removal-percent 50`. In a small company one leaver can already be more
   than 10 %; set `max_removal_percent` to suit your size (the plan warns before it matters).
6. **Deactivate before you remove.** The default `deactivate` keeps training and phishing history and
   can be undone (`reactivate`). Note that in a company a partner manages, deactivated users keep
   their seat; use `remove` if seats matter.
7. **Idempotent.** Running the same command twice makes no further changes.

Start with `plan`, then `apply` without removals, then add `--allow-removals`.

## Commands, output and exit codes

```text
empowsec-directory-sync [plan|apply|validate] --config FILE
    [--allow-removals] [--max-removals N] [--max-removal-percent P]
    [--report FILE] [--format text|json] [-v | -vv]
```

`--apply` is the same as the `apply` command. `--report FILE` writes a JSON report (counts, every
action with its result, warnings, exit code); it contains e-mail addresses and is created readable
by its owner only where the system supports it. `--format json` prints the same JSON to stdout.
`-v` logs progress to stderr, `-vv` every HTTP request (never headers or bodies).

| Exit code | Meaning | Changed? |
|---|---|---|
| 0 | Plan computed, or every change made | as planned |
| 1 | Applied, but some rows failed (see the report: `code` and `detail` per row) | the rest |
| 2 | Configuration, command line or a secret missing or invalid | no |
| 3 | The directory could not be read completely | no |
| 4 | EmpowSec refused the credential or a scope is missing | up to that point |
| 5 | Stopped by a safety rule (removal limit, empty directory) | no |
| 6 | Rate limit or a temporary failure outlasted the retries; run again later | up to that point |

Rows can fail for reasons the API gives, for example `SEAT_LIMIT_REACHED` (no free seats; later
batches are not sent), `RESERVED_ADDRESS`, `SSO_DOMAIN_CLAIMED` (another organization claimed the
domain for single sign-on; the other rows are retried without it),
`ADDRESS_ON_OTHER_ORGANIZATION_DOMAIN`, `PARTNER_TEAM_ACCOUNT` or `ADMIN_PROTECTED`.

## Running on a schedule

Once a day is plenty for most organizations. Ready-made examples:

| Where | Example |
|---|---|
| Linux cron | [examples/cron](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/cron) |
| Windows Task Scheduler | [examples/windows-task-scheduler](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/windows-task-scheduler) |
| Docker / Docker Compose | [examples/docker](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/docker) |
| GitHub Actions (scheduled workflow, secrets) | [examples/github-actions](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/github-actions) |
| Azure Functions (timer trigger, managed identity, Key Vault) | [examples/azure-function](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/azure-function) |
| Google Cloud Run job + Cloud Scheduler (keyless) | [examples/cloud-run](https://github.com/empowsec/empowsec-directory-sync/tree/main/examples/cloud-run) |

Alert on any exit code other than 0; 6 usually clears on the next run.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Exit 2, `Set EMPOWSEC_API_KEY ...` | The secret is not in the environment of the job (cron and Task Scheduler start with a minimal environment). |
| Exit 2, `Unknown setting(s)` | A misspelt key; compare with the [reference](#configuration-reference). |
| Exit 2, `Partner API key` | `rsk_` keys belong to the Partner API; create a Company API key (`csk_`). |
| Exit 4, `401 UNAUTHORIZED` | The EmpowSec key is wrong, revoked or expired. |
| Exit 4, `403 FORBIDDEN` "Missing required scope" | Add the scope named in the message to the key (see [EmpowSec API key](#empowsec-api-key)). |
| Exit 4, `403 API_NOT_INCLUDED` | API access is not part of your plan; contact your EmpowSec partner or support. |
| Exit 6, rate limit | Each key allows 60 requests a minute. The tool waits for `Retry-After` up to `max_retries` times; large first runs may need two runs. Raise `empowsec.max_retries` if needed. |
| Exit 3, `invalid_client` / `AADSTS7000215` | Wrong or expired Entra client secret. |
| Exit 3, `HTTP 403: Authorization_RequestDenied` | Admin consent for `User.Read.All` / `GroupMember.Read.All` is missing. |
| Exit 3, `HTTP 404` listing a group | Wrong group object ID, or the group was deleted. |
| Exit 3, `unauthorized_client` (Google) | Domain-wide delegation is missing, has other scopes, or uses the wrong client ID. |
| Exit 3, `HTTP 403: Not Authorized to access this resource/api` (Google) | `admin_email` is not an admin with Users/Groups read privileges, or the Admin SDK API is not enabled. |
| Exit 5, removal limit | Check the scope first (a wrong group or OU looks exactly like this). If the removals are expected, raise the limits for one run. |
| A person is listed as `skip` | The reason is shown: a Company Admin or other unmanaged role, a domain outside `managed_domains`, `ignore_emails`, or a pending invitation. |
| Someone is never created | Check the `left out` counts: disabled, guest, no mail, or filtered out. `-v` shows more. |
| Updates repeat every run | A value is cut to the API's length limit, or SSO keeps changing it; set the field to `null` in `mapping` or drop it from `update_fields`. |

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install "empowsec @ git+https://github.com/empowsec/empowsec-python@v0.1.0"
pip install -e . --group dev           # pip 25.1+
pytest --cov                           # offline: respx fakes of the EmpowSec API, Graph and Google
ruff check . && ruff format --check .
mypy
```

The tests never reach the network. `spec/empowsec-api.yaml` is a copy of the public OpenAPI
description (`python scripts/update_spec.py` refreshes it); `tests/test_spec.py` checks that every
operation the tool calls is in it with the same method, path and scope, and that the fake EmpowSec
API answers match the spec's schemas. See [CONTRIBUTING.md](https://github.com/empowsec/empowsec-directory-sync/blob/main/CONTRIBUTING.md).

The tool calls these Company API operations only: `companyListUsers`, `companyBulkCreateUsers`,
`companyUpdateUser`, `companyRemoveUser` and, with an OAuth client, `companyIssueToken`.

## Links

- EmpowSec API documentation: <https://app.empowsec.com/docs>
- OpenAPI description: <https://app.empowsec.com/docs/api/openapi.yaml>
- EmpowSec Python client: <https://github.com/empowsec/empowsec-python>
- Security issues: see [SECURITY.md](https://github.com/empowsec/empowsec-directory-sync/blob/main/SECURITY.md)

## License

[MIT](https://github.com/empowsec/empowsec-directory-sync/blob/main/LICENSE). Copyright (c) 2026 EmpowSec Corporation. Use of the EmpowSec API is governed by the
[EmpowSec Terms of Service](https://www.empowsec.com/en/terms).
