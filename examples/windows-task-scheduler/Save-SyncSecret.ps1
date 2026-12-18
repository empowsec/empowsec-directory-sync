<#
.SYNOPSIS
    Stores one secret for empowsec-directory-sync, encrypted with Windows DPAPI.

.DESCRIPTION
    Run this as the account the scheduled task runs as (for example: runas /user:EXAMPLE\svc-empowsec powershell).
    The file can be decrypted only by that account on this computer.

.EXAMPLE
    .\Save-SyncSecret.ps1 -Name EMPOWSEC_API_KEY
    .\Save-SyncSecret.ps1 -Name ENTRA_CLIENT_SECRET
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('EMPOWSEC_API_KEY', 'EMPOWSEC_CLIENT_ID', 'EMPOWSEC_CLIENT_SECRET', 'ENTRA_CLIENT_SECRET', 'GOOGLE_SERVICE_ACCOUNT_KEY')]
    [string] $Name,
    [string] $SecretDirectory = "$env:ProgramData\EmpowSec\DirectorySync\secrets"
)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $SecretDirectory | Out-Null
$secure = Read-Host -AsSecureString -Prompt "Value of $Name"
$secure | ConvertFrom-SecureString | Set-Content -Path (Join-Path $SecretDirectory "$Name.dpapi") -Encoding ASCII
Write-Host "Saved $Name for $env:USERDOMAIN\$env:USERNAME"
