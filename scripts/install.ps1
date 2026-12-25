<#
.SYNOPSIS
    CareerPilot AI - first installation on Windows 11 with Docker Desktop.

.DESCRIPTION
    1. Checks Docker Desktop and Docker Compose.
    2. Creates .env from .env.example and fills in freshly generated secrets (master key, database, cache,
       Temporal and Grafana passwords, one-time bootstrap token). Secrets are never printed. An existing .env is
       left untouched apart from values that are empty or still a CHANGE_ME placeholder.
    3. Builds the images and starts the stack (database migrations run before the application starts).
    4. Waits until the application reports ready and prints what to do next.

    External actions stay DISABLED (CP_EXTERNAL_ACTIONS=disabled) until you change that yourself.

.PARAMETER NoStart
    Prepare .env and build the images, but do not start the stack.

.PARAMETER NoBuild
    Skip the image build (images already exist or are pulled from a registry).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#>
[CmdletBinding()]
param([switch]$NoStart, [switch]$NoBuild)

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker

# Replace the value of a key only when it is empty or still a CHANGE_ME placeholder.
function Set-CpGenerated {
    param([string]$Key, [string]$Value)
    $current = Get-CpEnvValue $Key
    if ($current -and -not $current.StartsWith('CHANGE_ME')) { return }
    $lines = [System.Collections.Generic.List[string]]::new()
    $done = $false
    foreach ($line in [System.IO.File]::ReadAllLines($script:CpEnvFile)) {
        if (-not $done -and $line -match ('^\s*' + [regex]::Escape($Key) + '\s*=')) {
            $lines.Add("$Key=$Value"); $done = $true
        } else {
            $lines.Add($line)
        }
    }
    if (-not $done) { $lines.Add("$Key=$Value") }
    Write-CpLines -Path $script:CpEnvFile -Lines $lines.ToArray()
    Write-Host "  generated $Key"
}

if (Test-Path -LiteralPath $script:CpEnvFile) {
    Write-Host "$($script:CpEnvFile) exists; keeping it (only empty or CHANGE_ME values are filled in)"
} else {
    $example = Join-Path $script:CpRoot '.env.example'
    if (-not (Test-Path -LiteralPath $example)) { throw ".env.example is missing from $($script:CpRoot)" }
    Write-CpLines -Path $script:CpEnvFile -Lines ([System.IO.File]::ReadAllLines($example))
    Write-Host "created $($script:CpEnvFile) from .env.example"
    # the file holds secrets: remove inherited access and leave it to the current user only
    try {
        $account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        & icacls $script:CpEnvFile /inheritance:r /grant:r "${account}:(R,W)" | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Warning "could not restrict access to $($script:CpEnvFile); check its permissions" }
    } catch {
        Write-Warning "could not restrict access to $($script:CpEnvFile); check its permissions"
    }
}

Set-CpGenerated 'CP_MASTER_KEY' ([Convert]::ToBase64String((New-CpRandomBytes 32)))
Set-CpGenerated 'CP_POSTGRES_PASSWORD' (New-CpRandomHex 24)
Set-CpGenerated 'CP_REDIS_PASSWORD' (New-CpRandomHex 24)
Set-CpGenerated 'CP_TEMPORAL_DB_PASSWORD' (New-CpRandomHex 24)
Set-CpGenerated 'CP_GRAFANA_ADMIN_PASSWORD' (New-CpRandomHex 16)
Set-CpGenerated 'CP_BOOTSTRAP_TOKEN' (New-CpRandomHex 24)

Invoke-CpCompose config --quiet

if (-not $NoBuild) {
    Write-Host 'building images (the first build downloads base images and takes several minutes)'
    Invoke-CpCompose build
    # the backup / restore tool (profile "ops"), so the first backup does not start with a build
    Invoke-CpCompose build ops
}

if ($NoStart) {
    Write-Host 'not starting (-NoStart). Start with: scripts\start.ps1'
    return
}

Invoke-CpCompose up -d
Wait-CpReady -TimeoutSeconds 1200

Write-Host @"

CareerPilot AI is running at $(Get-CpLocalUrl)

Next steps
  1. Create the first owner account:   scripts\bootstrap-owner.ps1
     (registration is closed; the one-time token CP_BOOTSTRAP_TOKEN in $($script:CpEnvFile) authorises it)
  2. Copy CP_MASTER_KEY from $($script:CpEnvFile) to a safe place outside this machine.
     It is not part of any backup, and a restored installation cannot read its documents without it.
  3. Take a first backup:              scripts\backup.ps1
  4. Operator views (this machine only): Prometheus http://127.0.0.1:4190  Grafana http://127.0.0.1:4191

External actions are disabled: no e-mail is sent, no application is submitted, no job feed is read and no
hosted model is called until you configure an integration and set CP_EXTERNAL_ACTIONS yourself. No such
integration has been verified against a live service. See README.md and DEPLOYMENT.md.
"@
