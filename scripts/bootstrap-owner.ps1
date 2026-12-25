<#
.SYNOPSIS
    CareerPilot AI - create the first owner account of a new installation.

.DESCRIPTION
    Public registration is closed in production (CP_ALLOW_REGISTRATION=false). While the installation has no
    user, the one-time token CP_BOOTSTRAP_TOKEN authorises creating exactly one owner. This script asks for the
    owner's e-mail address, name and password (not shown, at least 12 characters) and makes that request from
    inside the API container, so neither the token nor the password leaves the machine or appears on a command
    line. Afterwards, add further people from the owner's account (POST /api/account/members) and remove
    CP_BOOTSTRAP_TOKEN from the env file; the token stops working as soon as the first user exists.

    Unattended use: when standard input is redirected, the three answers are read from it, one per line -
    e-mail address, full name, password - and nothing is asked:
        Get-Content answers.txt | powershell -File scripts\bootstrap-owner.ps1
#>
[CmdletBinding()]
param()

. (Join-Path $PSScriptRoot '_common.ps1')
Assert-CpDocker
Assert-CpEnvFile

$apiContainer = (Invoke-CpCompose -AllowFailure ps -q api | Select-Object -First 1)
if (-not $apiContainer) { throw 'The API container is not running. Start the stack with scripts\start.ps1.' }

if ([Console]::IsInputRedirected) {
    # unattended: the answers come from standard input
    $email = [Console]::In.ReadLine()
    $name = [Console]::In.ReadLine()
    $first = [Console]::In.ReadLine()
    if (-not $email -or -not $name -or -not $first) {
        throw 'Standard input must hold three lines: e-mail address, full name, password (or run this script in a terminal).'
    }
    $env:CP_OWNER_EMAIL = $email.Trim()
    $env:CP_OWNER_NAME = $name.Trim()
} else {
    $env:CP_OWNER_EMAIL = Read-Host 'Owner e-mail address'
    $env:CP_OWNER_NAME = Read-Host 'Full name'
    $first = [System.Net.NetworkCredential]::new('', (Read-Host -AsSecureString 'Password (12+ characters, not shown)')).Password
    $second = [System.Net.NetworkCredential]::new('', (Read-Host -AsSecureString 'Repeat the password')).Password
    if ($first -cne $second) { throw 'The passwords do not match.' }
}
if ($first.Length -lt 12) { throw 'The password must have at least 12 characters.' }
$env:CP_OWNER_PASSWORD = $first

# The program is base64-encoded so that no quoting rule of PowerShell or Docker can alter it.
$program = @'
import json, os, sys, urllib.error, urllib.request
token = os.environ.get("CP_BOOTSTRAP_TOKEN", "")
if not token:
    sys.exit("CP_BOOTSTRAP_TOKEN is not set for the API container; set it in the env file and run scripts/start.ps1")
body = {"email": os.environ["CP_OWNER_EMAIL"], "full_name": os.environ["CP_OWNER_NAME"],
        "password": os.environ["CP_OWNER_PASSWORD"], "bootstrap_token": token}
req = urllib.request.Request("http://127.0.0.1:4101/api/auth/register", data=json.dumps(body).encode(),
                             headers={"content-type": "application/json"}, method="POST")
try:
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.load(r)
    print("owner account created for", out["user"]["email"], "- account:", out["account"]["name"])
except urllib.error.HTTPError as e:
    try:
        detail = json.load(e).get("error", {})
    except Exception:
        detail = {}
    sys.exit("the API refused the request (HTTP %s): %s" % (e.code, detail.get("message", "no detail")))
'@
$encoded = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($program))
try {
    Invoke-CpCompose exec -T -e CP_OWNER_EMAIL -e CP_OWNER_NAME -e CP_OWNER_PASSWORD api python -c "import base64; exec(base64.b64decode('$encoded').decode())"
} finally {
    Remove-Item Env:CP_OWNER_PASSWORD -ErrorAction SilentlyContinue
}
Write-Host "Sign in at $(Get-CpLocalUrl). Enabling two-factor authentication for this account is recommended."
