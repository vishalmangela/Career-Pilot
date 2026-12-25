# Shared helpers for the CareerPilot AI operations scripts (Windows PowerShell 5.1 and PowerShell 7).
# Dot-sourced by the other scripts; never run directly.
#
# Settings (environment):
#   CP_ENV_FILE          env file to use                    (default: <repository>\.env)
#   CP_COMPOSE_PROJECT   Compose project name               (default: careerpilot)
#   CP_BACKUP_DIR        where backup archives are written  (default: <repository>\backups)
# The scripts only ever address the Compose project named above; they never touch other containers.

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$script:CpRoot = Split-Path -Parent $PSScriptRoot
$script:CpEnvFile = if ($env:CP_ENV_FILE) { $env:CP_ENV_FILE } else { Join-Path $script:CpRoot '.env' }
$script:CpProject = if ($env:CP_COMPOSE_PROJECT) { $env:CP_COMPOSE_PROJECT } else { 'careerpilot' }
$script:CpComposeDir = Join-Path (Join-Path $script:CpRoot 'infrastructure') 'docker'

if ($script:CpProject -ne 'careerpilot' -and -not $script:CpProject.StartsWith('careerpilot-')) {
    throw "CP_COMPOSE_PROJECT must be 'careerpilot' or start with 'careerpilot-' (got '$($script:CpProject)')"
}

# Value of a key in the env file (last assignment wins); empty string when the file or the key is missing.
function Get-CpEnvValue {
    param([Parameter(Mandatory = $true)][string]$Key)
    if (-not (Test-Path -LiteralPath $script:CpEnvFile)) { return '' }
    $value = ''
    foreach ($line in [System.IO.File]::ReadAllLines($script:CpEnvFile)) {
        if ($line -match ('^\s*' + [regex]::Escape($Key) + '\s*=\s*(.*)$')) {
            $value = $Matches[1].Trim()
            if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
        }
    }
    return $value
}

function Assert-CpDocker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Docker is not installed. Install Docker Desktop: https://docs.docker.com/desktop/setup/install/windows-install/'
    }
    # Windows PowerShell 5.1 turns anything a native program writes to stderr into an error record when the
    # stream is redirected, so the preference is relaxed around this one probe.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & docker info --format '{{.ServerVersion}}' 2>&1 | Out-Null } finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) { throw 'The Docker daemon is not reachable. Start Docker Desktop and try again.' }
    $version = (& docker compose version --short)
    if ($LASTEXITCODE -ne 0 -or -not $version) { throw 'The Docker Compose plugin is missing (docker compose version).' }
    $parts = ($version -replace '^v', '').Split('.')
    if ([int]$parts[0] -lt 2 -or ([int]$parts[0] -eq 2 -and [int]$parts[1] -lt 24)) {
        throw "Docker Compose 2.24 or newer is required (found $version)."
    }
}

function Assert-CpEnvFile {
    if (-not (Test-Path -LiteralPath $script:CpEnvFile)) {
        throw "$($script:CpEnvFile) does not exist. Run scripts\install.ps1 first."
    }
}

# Refuse to run a stack whose env file still holds template placeholders.
function Assert-CpNoPlaceholders {
    $left = @()
    foreach ($line in [System.IO.File]::ReadAllLines($script:CpEnvFile)) {
        if ($line -match '^\s*([A-Z0-9_]+)\s*=\s*CHANGE_ME') { $left += $Matches[1] }
    }
    if ($left.Count -gt 0) {
        throw "$($script:CpEnvFile) still has CHANGE_ME placeholders for: $($left -join ', '). Run scripts\install.ps1, which generates them."
    }
}

# True when the edge should terminate TLS itself: CP_SITE_ADDRESS names a host instead of a bare port.
function Test-CpTls {
    $site = Get-CpEnvValue 'CP_SITE_ADDRESS'
    if (-not $site) { return $false }
    if ($site.StartsWith(':') -or $site.StartsWith('http://')) { return $false }
    return $true
}

# Docker Compose prefers a variable of the calling shell to the same key in the env file. A value left over in the
# shell (CP_EXTERNAL_ACTIONS from a test session, say) would be applied without a word, so it is named once -
# the name only, never the value. Variables these scripts set themselves are not listed.
$script:CpOverridesShown = $false
function Show-CpShellOverrides {
    if ($script:CpOverridesShown) { return }
    $script:CpOverridesShown = $true
    if (-not (Test-Path -LiteralPath $script:CpEnvFile)) { return }
    $own = @('CP_ENV_FILE', 'CP_COMPOSE_PROJECT', 'CP_BACKUP_DIR', 'CP_BACKUP_PASSPHRASE', 'CP_BACKUP_UID', 'CP_BACKUP_GID',
             'CP_OWNER_EMAIL', 'CP_OWNER_NAME', 'CP_OWNER_PASSWORD')
    $composeText = ''
    foreach ($name in @('compose.prod.yml', 'compose.tls.yml')) {
        $path = Join-Path $script:CpComposeDir $name
        if (Test-Path -LiteralPath $path) { $composeText += [System.IO.File]::ReadAllText($path) }
    }
    $names = @()
    foreach ($item in @(Get-ChildItem Env: | Where-Object { $_.Name -like 'CP_*' })) {
        if ($own -contains $item.Name) { continue }
        if ($composeText -notmatch ('\$\{' + [regex]::Escape($item.Name) + '[:}?-]')) { continue }
        if ((Get-CpEnvValue -Key $item.Name) -cne "$($item.Value)") { $names += $item.Name }
    }
    if ($names.Count -gt 0) {
        Write-Warning ("Set in this shell and different from the env file, so Docker Compose uses the shell's value: " +
            (($names | Sort-Object) -join ', ') + '. Remove them from the shell (Remove-Item Env:<NAME>) to apply the env file.')
    }
}

# Runs docker compose for this project. Throws on a non-zero exit status unless the first argument is
# -AllowFailure. Deliberately a simple function without a param block: every other argument, including ones that
# look like PowerShell parameters (-d, -T, --rm), is passed to docker compose unchanged.
function Invoke-CpCompose {
    $AllowFailure = $false
    $ComposeArgs = @()
    foreach ($item in $args) {
        if ($item -is [string] -and $item -ceq '-AllowFailure') { $AllowFailure = $true } else { $ComposeArgs += "$item" }
    }
    $files = @('-f', (Join-Path $script:CpComposeDir 'compose.prod.yml'))
    if (Test-CpTls) { $files += @('-f', (Join-Path $script:CpComposeDir 'compose.tls.yml')) }
    Show-CpShellOverrides
    & docker compose -p $script:CpProject --env-file $script:CpEnvFile @files @ComposeArgs
    if ($LASTEXITCODE -ne 0 -and -not $AllowFailure) {
        throw "docker compose $($ComposeArgs -join ' ') failed with exit status $LASTEXITCODE"
    }
}

# URL the stack answers on from this machine.
function Get-CpLocalUrl {
    if (Test-CpTls) { return (Get-CpEnvValue 'CP_PUBLIC_URL') }
    $bind = Get-CpEnvValue 'CP_HTTP_BIND'
    if (-not $bind) { $bind = '127.0.0.1:4100' }
    $index = $bind.LastIndexOf(':')
    if ($index -lt 0) { return "http://127.0.0.1:$bind" }
    $hostPart = $bind.Substring(0, $index)
    $port = $bind.Substring($index + 1)
    if (-not $hostPart -or $hostPart -eq '0.0.0.0') { $hostPart = '127.0.0.1' }
    return "http://${hostPart}:$port"
}

# Wait until the application reports ready through the reverse proxy.
function Wait-CpReady {
    param([int]$TimeoutSeconds = 900)
    $url = (Get-CpLocalUrl) + '/readyz'
    Write-Host "waiting for $url (up to $TimeoutSeconds s)"
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 8
            if ($response.StatusCode -eq 200) { Write-Host 'ready'; return }
        } catch {
            # not up yet
        }
        Start-Sleep -Seconds 5
    }
    Invoke-CpCompose -AllowFailure ps
    throw "The application did not become ready in $TimeoutSeconds s. Inspect: docker compose -p $($script:CpProject) logs --tail 100 api migrate"
}

# Absolute backup directory, created if needed, exported for Compose (the ops service mounts it at /backups).
function Use-CpBackupDir {
    param([string]$Directory)
    if (-not $Directory) {
        $Directory = $env:CP_BACKUP_DIR
        if (-not $Directory) { $Directory = Get-CpEnvValue 'CP_BACKUP_DIR' }
        if (-not $Directory) { $Directory = 'backups' }
        # values from the environment or the env file are relative to the repository, not to the current directory
        if (-not [System.IO.Path]::IsPathRooted($Directory)) { $Directory = Join-Path $script:CpRoot $Directory }
    }
    if (-not (Test-Path -LiteralPath $Directory)) { New-Item -ItemType Directory -Path $Directory -Force | Out-Null }
    $env:CP_BACKUP_DIR = (Resolve-Path -LiteralPath $Directory).Path
}

# Ask for the archive passphrase without echo and keep it in this process's environment only.
function Read-CpPassphrase {
    param([switch]$Confirm)
    $first = Read-Host -AsSecureString 'Archive passphrase (12+ characters, not shown)'
    $plain = [System.Net.NetworkCredential]::new('', $first).Password
    if ($Confirm) {
        $second = Read-Host -AsSecureString 'Repeat the passphrase'
        if ($plain -cne [System.Net.NetworkCredential]::new('', $second).Password) { throw 'The passphrases do not match.' }
    }
    if ($plain.Length -lt 12) { throw 'The passphrase must have at least 12 characters.' }
    $env:CP_BACKUP_PASSPHRASE = $plain
}

function New-CpRandomBytes {
    param([int]$Count)
    $bytes = New-Object byte[] $Count
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return , $bytes
}

function New-CpRandomHex {
    param([int]$Count)
    return -join ((New-CpRandomBytes $Count) | ForEach-Object { $_.ToString('x2') })
}

# Writes lines as UTF-8 without a byte-order mark and with LF endings (a BOM would break the first key).
function Write-CpLines {
    param([string]$Path, [string[]]$Lines)
    [System.IO.File]::WriteAllText($Path, (($Lines -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))
}
