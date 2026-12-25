<#
.SYNOPSIS
    CareerPilot AI - upgrade the production stack to the version in this checkout (or the image tag in .env).

.DESCRIPTION
    Upgrade
      1. takes a backup first (database + documents); its path is printed - it is your way back;
      2. keeps the images the containers are running from under the tag "rollback" (locally built images;
         this works whether or not CP_VERSION was changed for the upgrade), or records the running version
         (registry images);
      3. builds the new images (CP_IMAGE_PREFIX without a registry) or pulls them (CP_IMAGE_PREFIX with a
         registry, version = CP_VERSION in the env file);
      4. re-creates the containers: the one-shot migration runs first, then the application starts;
      5. waits until the application reports ready. If it does not, the script stops and says how to roll back.

    Rollback (-Rollback)
      Puts the previous images back and restarts. Database migrations are NOT reversed by this. If the new
      version changed the schema, also restore the backup taken in step 1:
          scripts\restore.ps1 backups\<archive> -Replace
      That returns the database and documents to the moment before the upgrade; anything entered since is lost.

.PARAMETER SkipBackup
    Do not take the pre-upgrade backup. There is then no way back if a migration goes wrong.

.PARAMETER Yes
    Do not ask for confirmation.

.PARAMETER Rollback
    Put the previous images back (see above).
#>
[CmdletBinding()]
param([switch]$SkipBackup, [switch]$Yes, [switch]$Rollback)

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker
Assert-CpEnvFile
Assert-CpNoPlaceholders

$prefix = Get-CpEnvValue 'CP_IMAGE_PREFIX'
if (-not $prefix) { $prefix = 'careerpilot' }
$version = Get-CpEnvValue 'CP_VERSION'
if (-not $version) { $version = 'local' }
$images = @('api', 'worker', 'web', 'converter', 'ops')
$fromRegistry = $prefix.Contains('/')
$stateDir = Join-Path (Join-Path $script:CpRoot '.cache') 'upgrade'
if (-not (Test-Path -LiteralPath $stateDir)) { New-Item -ItemType Directory -Path $stateDir -Force | Out-Null }
$previousFile = Join-Path $stateDir 'previous-version'
$howToRollBack = 'Roll back with: scripts\upgrade.ps1 -Rollback   (and restore the pre-upgrade backup if a migration ran)'

function Test-CpImage {
    param([string]$Reference)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & docker image inspect $Reference 2>&1 | Out-Null } finally { $ErrorActionPreference = $previous }
    return ($LASTEXITCODE -eq 0)
}

if ($Rollback) {
    if ($fromRegistry) {
        $previousVersion = if (Test-Path -LiteralPath $previousFile) { (Get-Content -LiteralPath $previousFile -TotalCount 1) } else { '' }
        if (-not $previousVersion) {
            throw "No previous version was recorded. Set CP_VERSION in $($script:CpEnvFile) to the version you want and run scripts\start.ps1."
        }
        throw "Registry images: set CP_VERSION=$previousVersion in $($script:CpEnvFile), then run scripts\start.ps1 (this script does not edit your env file)."
    }
    foreach ($image in $images) {
        if (Test-CpImage "${prefix}-${image}:rollback") {
            & docker tag "${prefix}-${image}:rollback" "${prefix}-${image}:${version}"
            if ($LASTEXITCODE -ne 0) { throw "docker tag failed for ${prefix}-${image}" }
            Write-Host "restored ${prefix}-${image}:${version} from the rollback tag"
        } else {
            Write-Warning "${prefix}-${image}:rollback does not exist; leaving ${prefix}-${image}:${version} as it is"
        }
    }
    Invoke-CpCompose up -d --no-build
    Wait-CpReady -TimeoutSeconds 900
    Write-Host 'previous images are running. If the upgrade had changed the database schema, restore the pre-upgrade backup: scripts\restore.ps1 <archive> -Replace'
    return
}

if (-not $Yes) {
    $answer = Read-Host "Upgrade project '$($script:CpProject)' now? The application restarts. [y/N]"
    if ($answer -notmatch '^(y|yes)$') { throw 'Not confirmed; nothing was changed.' }
}

if ($SkipBackup) {
    Write-Warning 'skipping the pre-upgrade backup (-SkipBackup): there will be no way back if a migration goes wrong'
} else {
    Write-Host 'taking the pre-upgrade backup'
    & (Join-Path $PSScriptRoot 'backup.ps1')
}

if ($fromRegistry) {
    $containerId = (& docker compose -p $script:CpProject ps -q api | Select-Object -First 1)
    if ($containerId) {
        $running = (& docker inspect --format '{{.Config.Image}}' $containerId)
        if ($LASTEXITCODE -eq 0 -and $running) { Write-CpLines -Path $previousFile -Lines @($running.Substring($running.LastIndexOf(':') + 1)) }
    }
    Write-Host "pulling ${prefix}-*:${version}"
    Invoke-CpCompose pull api worker web converter ops
} else {
    # What to keep is what runs now: the image each container was created from. The version in the env file may
    # already name the new release, so "<prefix>-<image>:<version>" is only the last fallback.
    $runningVersion = ''
    $apiContainer = (Invoke-CpCompose -AllowFailure ps -aq api | Select-Object -First 1)
    if ($apiContainer) {
        $runningImage = (& docker inspect --format '{{.Config.Image}}' $apiContainer)
        if ($LASTEXITCODE -eq 0 -and $runningImage -and $runningImage.Contains(':')) {
            $runningVersion = $runningImage.Substring($runningImage.LastIndexOf(':') + 1)
        }
    }
    foreach ($image in $images) {
        $keep = ''
        $container = (Invoke-CpCompose -AllowFailure ps -aq $image | Select-Object -First 1)
        if ($container) {
            $imageId = (& docker inspect --format '{{.Image}}' $container)
            if ($LASTEXITCODE -eq 0 -and $imageId) { $keep = "$imageId".Trim() }
        }
        if (-not $keep -and $runningVersion -and (Test-CpImage "${prefix}-${image}:${runningVersion}")) { $keep = "${prefix}-${image}:${runningVersion}" }
        if (-not $keep -and (Test-CpImage "${prefix}-${image}:${version}")) { $keep = "${prefix}-${image}:${version}" }
        if ($keep) {
            & docker tag $keep "${prefix}-${image}:rollback"
            if ($LASTEXITCODE -ne 0) { throw "docker tag failed for ${prefix}-${image}:rollback" }
        } else {
            Write-Warning "found no image of '${image}' to keep: a rollback will leave ${prefix}-${image} as the upgrade builds it"
        }
    }
    Write-Host 'building the new images'
    Invoke-CpCompose build --pull
    Invoke-CpCompose build ops
}

Write-Host 're-creating the containers (migrations run first)'
try {
    Invoke-CpCompose up -d
    Wait-CpReady -TimeoutSeconds 900
} catch {
    throw "The new version did not come up: $($_.Exception.Message) $howToRollBack"
}
Invoke-CpCompose ps
Write-Host 'upgrade complete. Keep the pre-upgrade backup until you are satisfied with the new version.'
