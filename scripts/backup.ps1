<#
.SYNOPSIS
    CareerPilot AI - back up the database and the document store into one archive.

.DESCRIPTION
    The application keeps running: the dump and the per-table checksums in the manifest come from one database
    snapshot. The archive holds the PostgreSQL dump, every stored document (already encrypted at rest) and a
    manifest. It does NOT hold CP_MASTER_KEY; keep that somewhere else, or the documents in a restored
    installation cannot be read. Redis and Temporal history are not backed up (see DEPLOYMENT.md).

.PARAMETER Encrypt
    Encrypt the archive (AES-256-GCM, key derived from a passphrase with scrypt). The passphrase is read from
    the environment variable CP_BACKUP_PASSPHRASE, or asked for without echo. It is never stored.

.PARAMETER NoEncrypt
    Write a plain archive even when CP_BACKUP_PASSPHRASE is set.

.PARAMETER Out
    Where the archive goes (default: .\backups, or CP_BACKUP_DIR).

.PARAMETER Keep
    Afterwards keep only the newest N archives in that directory.

.PARAMETER Verify
    Check an existing archive against its manifest and exit.

.EXAMPLE
    scripts\backup.ps1 -Encrypt -Keep 14
#>
[CmdletBinding()]
param([switch]$Encrypt, [switch]$NoEncrypt, [string]$Out, [int]$Keep = 0, [string]$Verify)

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker
Assert-CpEnvFile
if ($Encrypt -and $NoEncrypt) { throw 'Use either -Encrypt or -NoEncrypt.' }

if ($Verify) {
    if (-not (Test-Path -LiteralPath $Verify -PathType Leaf)) { throw "$Verify does not exist" }
    $file = Get-Item -LiteralPath $Verify
    Use-CpBackupDir $file.DirectoryName
    if ($file.Name.EndsWith('.enc') -and -not $env:CP_BACKUP_PASSPHRASE) { Read-CpPassphrase }
    Invoke-CpCompose run --rm -T --no-deps ops /opt/ops/backup.py verify "/backups/$($file.Name)"
    return
}

Use-CpBackupDir $Out
if ($Encrypt -and -not $env:CP_BACKUP_PASSPHRASE) { Read-CpPassphrase -Confirm }
if ($NoEncrypt) { Remove-Item Env:CP_BACKUP_PASSPHRASE -ErrorAction SilentlyContinue }

$arguments = @('/opt/ops/backup.py', 'create', '--out-dir', '/backups', '--data-dir', '/data')
if ($Encrypt) { $arguments += '--encrypt' }
if ($NoEncrypt) { $arguments += '--no-encrypt' }
if ($Keep -gt 0) { $arguments += @('--keep', "$Keep") }

Write-Host "writing the backup to $($env:CP_BACKUP_DIR)"
Invoke-CpCompose run --rm -T ops @arguments
