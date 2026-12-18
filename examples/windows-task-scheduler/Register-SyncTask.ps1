<#
.SYNOPSIS
    Registers a daily scheduled task for empowsec-directory-sync. Run as an administrator.

.PARAMETER Account
    The account the task runs as. A group managed service account (gMSA, ends in $) needs no password.
#>
param(
    [Parameter(Mandatory = $true)] [string] $Account,     # e.g. EXAMPLE\svc-empowsec$ (gMSA)
    [string] $At = '05:15',
    [string] $Command = 'plan',
    [switch] $AllowRemovals,
    [string] $InstallDirectory = "$env:ProgramData\EmpowSec\DirectorySync"
)
$ErrorActionPreference = 'Stop'
$script = Join-Path $InstallDirectory 'Run-Sync.ps1'
$argumentLine = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`" -Command $Command"
if ($AllowRemovals) { $argumentLine += ' -AllowRemovals' }

$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argumentLine -WorkingDirectory $InstallDirectory
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 2) -StartWhenAvailable -MultipleInstances IgnoreNew
if ($Account.EndsWith('$')) {
    $principal = New-ScheduledTaskPrincipal -UserId $Account -LogonType Password -RunLevel Limited
    Register-ScheduledTask -TaskName 'EmpowSec directory sync' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force
} else {
    $credential = Get-Credential -UserName $Account -Message 'Password of the task account'
    Register-ScheduledTask -TaskName 'EmpowSec directory sync' -Action $action -Trigger $trigger -Settings $settings `
        -User $Account -Password $credential.GetNetworkCredential().Password -RunLevel Limited -Force
}
