<#
.SYNOPSIS
    CareerPilot AI - stop the production stack. Data is kept.

.DESCRIPTION
    Without parameters the containers are stopped (start again with scripts\start.ps1). Containers get time to
    finish: the API drains requests for 25 s and the worker finishes running activities.

    Deleting the volumes is deliberately not offered here; it destroys the installation's data.

.PARAMETER Down
    Also remove the containers and networks. Named volumes (database, documents, certificates, metrics) are kept.
#>
[CmdletBinding()]
param([switch]$Down)

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker
Assert-CpEnvFile
if ($Down) {
    Invoke-CpCompose down --remove-orphans
    Write-Host 'containers and networks removed; volumes kept'
} else {
    Invoke-CpCompose stop
    Write-Host 'stopped; volumes and containers kept'
}
