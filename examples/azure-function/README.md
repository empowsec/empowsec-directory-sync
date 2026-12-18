# Azure Functions (timer trigger)

A Python function app (v2 programming model) that runs the sync on a schedule, reads Entra ID with
its **managed identity** and gets the EmpowSec key from **Key Vault**. Nothing secret is stored in
code or in the app's files.

1. Create a function app: Python 3.11+ on Linux, Flex Consumption or Premium plan
   (`functionTimeout` is one hour; the Consumption plan stops at 10 minutes, enough for most
   organizations). Turn on its **system-assigned managed identity**.
2. Give the identity the Graph app roles `User.Read.All` and `GroupMember.Read.All`
   (PowerShell snippet in the main README, *Managed identity instead of a secret*).
3. Store the EmpowSec Company API key in Key Vault and let the identity read it (*Key Vault Secrets
   User* role). Add the app settings:

   | Setting | Value |
   |---|---|
   | `EMPOWSEC_API_KEY` | `@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/empowsec-api-key/)` |
   | `SYNC_SCHEDULE` | `0 15 5 * * *` |
   | `SYNC_COMMAND` | `plan` at first, then `apply` |
   | `SYNC_ALLOW_REMOVALS` | `false` at first, `true` once the logs look right |

4. Edit `sync.yaml` (tenant ID, groups, domains) and deploy this folder, for example with
   `func azure functionapp publish <app-name>`.

Each run logs the plan or the results to Application Insights. A non-zero exit code fails the run,
so you can alert on failed executions. Reports are not written to disk here; add `--report` with a
path on mounted storage if you want to keep them.
