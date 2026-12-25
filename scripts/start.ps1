<#
.SYNOPSIS
    CareerPilot AI - start (or re-create after a configuration change) the production stack.

.DESCRIPTION
    Database migrations run as a one-shot container before the application starts. Data lives in named volumes
    and is not touched.

.PARAMETER NoWait
    Do not wait for the application to report ready.
#>
[CmdletBinding()]
param([switch]$NoWait)

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker
Assert-CpEnvFile
Assert-CpNoPlaceholders
Invoke-CpCompose up -d
if (-not $NoWait) { Wait-CpReady -TimeoutSeconds 900 }
Invoke-CpCompose ps
