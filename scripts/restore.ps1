<#
.SYNOPSIS
    CareerPilot AI - restore a backup archive into a CLEAN installation and verify it.

.DESCRIPTION
    1. The archive is read completely and checked against its manifest (an encrypted archive is authenticated
       too); nothing is changed when it is damaged or the passphrase is wrong.
    2. The application containers are stopped and the database server is started.
    3. The database and the document store are restored. The target must be clean: an empty database and no
       stored documents.
    4. Every table (row count and content checksum) and every file (SHA-256) is compared with the manifest.
    5. The stack is started again (unless -NoStart).

    CP_MASTER_KEY in the env file must be the key the backup was taken under; it is not in the archive.
    The passphrase of an encrypted archive is read from CP_BACKUP_PASSPHRASE or asked for without echo.

.PARAMETER Archive
    The archive to restore (careerpilot-backup-*.tar or *.tar.enc).

.PARAMETER Replace
    DROP the existing database and clear the document store first. Everything in this installation is replaced
    by the archive.

.PARAMETER Yes
    Do not ask for confirmation.

.PARAMETER NoStart
    Leave the application stopped after the restore.
#>
[CmdletBinding()]
param([Parameter(Mandatory = $true, Position = 0)][string]$Archive, [switch]$Replace, [switch]$Yes, [switch]$NoStart)

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker
Assert-CpEnvFile
if (-not (Test-Path -LiteralPath $Archive -PathType Leaf)) { throw "$Archive does not exist" }
$file = Get-Item -LiteralPath $Archive
Use-CpBackupDir $file.DirectoryName
if ($file.Name.EndsWith('.enc') -and -not $env:CP_BACKUP_PASSPHRASE) { Read-CpPassphrase }

Write-Host "checking $($file.Name)"
Invoke-CpCompose run --rm -T --no-deps ops /opt/ops/restore.py "/backups/$($file.Name)" --verify-only

if (-not $Yes) {
    if ($Replace) {
        $answer = Read-Host "This DROPS the database and clears the document store of project '$($script:CpProject)', then restores $($file.Name). Type the project name to continue"
        if ($answer -cne $script:CpProject) { throw 'Not confirmed; nothing was changed.' }
    } else {
        $answer = Read-Host "Restore $($file.Name) into project '$($script:CpProject)'? [y/N]"
        if ($answer -notmatch '^(y|yes)$') { throw 'Not confirmed; nothing was changed.' }
    }
}

Write-Host 'stopping the application containers'
Invoke-CpCompose -AllowFailure stop edge web api worker
Invoke-CpCompose up -d --wait postgres

$database = Get-CpEnvValue 'CP_POSTGRES_DB'
if (-not $database) { $database = 'careerpilot' }
$arguments = @('/opt/ops/restore.py', "/backups/$($file.Name)", '--database', $database, '--create-database', '--data-dir', '/data')
if ($Replace) { $arguments += '--replace' }
Invoke-CpCompose run --rm -T ops @arguments

if ($NoStart) {
    Write-Host 'restored; not starting (-NoStart). Start with: scripts\start.ps1'
} else {
    Invoke-CpCompose up -d
    Wait-CpReady -TimeoutSeconds 900
}
