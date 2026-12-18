<#
.SYNOPSIS
    Runs empowsec-directory-sync with secrets decrypted from DPAPI files (see Save-SyncSecret.ps1).
    The exit code of the tool becomes the result of the scheduled task (0 = success).
#>
param(
    [string] $Command = 'plan',          # plan first; then apply; then add -AllowRemovals
    [switch] $AllowRemovals,
    [string] $InstallDirectory = "$env:ProgramData\EmpowSec\DirectorySync",
    [string] $SecretDirectory = "$env:ProgramData\EmpowSec\DirectorySync\secrets"
)
$ErrorActionPreference = 'Stop'

foreach ($file in Get-ChildItem -Path $SecretDirectory -Filter '*.dpapi') {
    $secure = Get-Content -Path $file.FullName | ConvertTo-SecureString
    $plain = [System.Net.NetworkCredential]::new('', $secure).Password
    [Environment]::SetEnvironmentVariable($file.BaseName, $plain, 'Process')
}

$reports = Join-Path $InstallDirectory 'reports'
New-Item -ItemType Directory -Force -Path $reports | Out-Null
$report = Join-Path $reports ((Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ') + '.json')
$log = Join-Path $InstallDirectory 'sync.log'

$arguments = @($Command, '--config', (Join-Path $InstallDirectory 'sync.yaml'), '--report', $report)
if ($AllowRemovals) { $arguments += '--allow-removals' }

$exe = Join-Path $InstallDirectory '.venv\Scripts\empowsec-directory-sync.exe'
& $exe @arguments *>> $log
$code = $LASTEXITCODE

# Keep 30 days of reports (they contain e-mail addresses).
Get-ChildItem -Path $reports -Filter '*.json' | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | Remove-Item

exit $code
