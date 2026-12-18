# Windows Task Scheduler

Works with Windows PowerShell 5.1 and PowerShell 7.

1. Install Python 3.10+ for all users, then, as an administrator:

   ```powershell
   $dir = "$env:ProgramData\EmpowSec\DirectorySync"
   New-Item -ItemType Directory -Force $dir | Out-Null
   py -3 -m venv "$dir\.venv"
   & "$dir\.venv\Scripts\pip.exe" install "empowsec @ git+https://github.com/empowsec/empowsec-python@v0.1.0" `
       "empowsec-directory-sync @ git+https://github.com/empowsec/empowsec-directory-sync@v0.1.0"
   Copy-Item .\Run-Sync.ps1, .\sync.yaml $dir
   ```

   Give the task account read access to the folder and write access to `reports` (and the
   `state_file` location, if you use one). Remove access for other users from `secrets`.

2. Save the secrets **as the task account** (DPAPI ties them to that account and this computer):

   ```powershell
   runas /user:EXAMPLE\svc-empowsec "powershell -File .\Save-SyncSecret.ps1 -Name EMPOWSEC_API_KEY"
   runas /user:EXAMPLE\svc-empowsec "powershell -File .\Save-SyncSecret.ps1 -Name ENTRA_CLIENT_SECRET"
   ```

   A gMSA cannot log on interactively; then store the secrets in another way the account can read
   (for example the `_FILE` variables pointing at files with restricted ACLs, or a secret vault).

3. Register the task (starts with `plan`; register again with `-Command apply`, later with
   `-AllowRemovals`, once the reports look right):

   ```powershell
   .\Register-SyncTask.ps1 -Account 'EXAMPLE\svc-empowsec$' -At 05:15 -Command plan
   ```

The task's *Last Run Result* is the tool's exit code (0 = success; see the main README).
