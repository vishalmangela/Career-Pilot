# Windows 11 with Docker Desktop

A single-user installation on your own PC: the application answers on `http://127.0.0.1:4100` and nothing is
reachable from other machines. Read [DEPLOYMENT.md](../../DEPLOYMENT.md) for everything that is not
Windows-specific.

Status (2026-12-25): this is the one path that was run end to end. On Windows 11 (ARM64, Docker Desktop 29.10,
Compose 5.8) acceptance tests 28, 24 and 23 installed the stack with `install.ps1`, checked every health check,
restarted and re-created the containers without data loss, and restored an encrypted backup made with
`backup.ps1` into an empty database with `restore.ps1`. The first owner was created with `bootstrap-owner.ps1`,
the stack was stopped with `stop.ps1`, and `upgrade.ps1` and its `-Rollback` were run for a version that does
not change the database schema. TLS was exercised only for the site `localhost` with the proxy's own local
certificate authority, not with a public certificate.
No model provider, job feed, mail or speech integration has been verified against a live service.

## 1. Prerequisites

- Windows 11, x64 or ARM64, with virtualisation enabled in the firmware.
- [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the WSL 2 backend.
  Check in PowerShell:

  ```powershell
  docker version --format '{{.Server.Version}}'
  docker compose version --short      # 2.24 or newer
  ```

- Resources for Docker: 4 CPU cores, 8 GB of memory, 20 GB of free disk. With the WSL 2 backend the limits
  live in `%UserProfile%\.wslconfig`:

  ```ini
  [wsl2]
  memory=8GB
  processors=4
  ```

  Apply with `wsl --shutdown`, then start Docker Desktop again.
- Git for Windows, to get the repository. Clone it to a short path without spaces, for example `C:\careerpilot`.
  Keep the line endings Git checks out: the shell scripts that run inside containers must stay LF, which the
  repository's `.gitattributes` already enforces.

## 2. Install

```powershell
cd C:\careerpilot
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

The first build downloads base images and compiles the web UI; expect 10-30 minutes depending on the machine
and connection. The script ends when the application reports ready, or stops with the command that shows the
relevant logs.

If PowerShell refuses to run scripts in later sessions, either keep using
`powershell -ExecutionPolicy Bypass -File scripts\<name>.ps1`, or allow local scripts for your user once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`. Files extracted from a downloaded ZIP may additionally
need `Get-ChildItem scripts\*.ps1 | Unblock-File`.

## 3. First owner and sign-in

```powershell
scripts\bootstrap-owner.ps1
```

Open <http://127.0.0.1:4100>, sign in, and enable two-factor authentication. Then delete the
`CP_BOOTSTRAP_TOKEN=` value in `.env` and run `scripts\start.ps1`.

Copy `CP_MASTER_KEY` from `.env` into your password manager now. It is not part of any backup.

## 4. Verify

```powershell
docker compose -p careerpilot ps
Invoke-RestMethod http://127.0.0.1:4100/readyz
```

Every service should be `running` and `healthy`; `/readyz` should answer `status: ready`.
Prometheus is at <http://127.0.0.1:4190>, Grafana at <http://127.0.0.1:4191> (user `admin`, password
`CP_GRAFANA_ADMIN_PASSWORD` in `.env`).

## 5. Day to day

| Task | Command |
| --- | --- |
| Start (also after editing `.env`) | `scripts\start.ps1` |
| Stop | `scripts\stop.ps1` |
| Logs of one service | `docker compose -p careerpilot logs -f api` |
| Backup | `scripts\backup.ps1 -Encrypt` |
| Check an archive | `scripts\backup.ps1 -Verify backups\<archive>` |
| Restore into a clean installation | `scripts\restore.ps1 backups\<archive>` |
| Upgrade | `git pull` then `scripts\upgrade.ps1` |
| Roll back the images | `scripts\upgrade.ps1 -Rollback` |

Docker Desktop must be running. To have the stack come back after a reboot, enable "Start Docker Desktop when
you sign in to your computer" in Docker Desktop's settings; the containers restart by themselves once the engine
is up.

### Scheduled backups

Docker Desktop runs in your user session, so schedule the backup to run as you, while you are signed in:

```powershell
$action  = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory 'C:\careerpilot' `
           -Argument '-NoProfile -ExecutionPolicy Bypass -File "C:\careerpilot\scripts\backup.ps1" -Keep 14'
$trigger = New-ScheduledTaskTrigger -Daily -At '02:30'
Register-ScheduledTask -TaskName 'CareerPilot backup' -Action $action -Trigger $trigger
```

An unattended task cannot type a passphrase. Either set `CP_BACKUP_PASSPHRASE` as a user environment variable
(the backups are then encrypted, and the passphrase is stored in your Windows profile, readable by anything
that runs as you), or leave it unset, keep the unencrypted archives on a BitLocker-protected disk, and encrypt
when you copy them elsewhere. Copy archives to another device either way: a backup on the same disk does not
survive that disk.

## 6. Things that differ on Windows

- **Port 4100 already in use** (for example by the development web server of this project): set
  `CP_HTTP_BIND=127.0.0.1:4300` and `CP_PUBLIC_URL=http://127.0.0.1:4300` in `.env`, then `scripts\start.ps1`.
- **Other computers cannot connect** - by design. Publishing plain HTTP on the network would send session
  cookies unencrypted. For shared use, deploy on a server with TLS ([Ubuntu guide](ubuntu.md)).
- **A local model server on the PC** (Ollama, LM Studio): allow it with
  `CP_LOCAL_MODEL_HOSTS=host.docker.internal:11434` (the port your server listens on) and add the provider in
  the application with that address.
- **Slow first start**: on a busy Docker Desktop VM the database migration and the Temporal schema setup can
  take a few minutes. The scripts wait up to 15-20 minutes before giving up.
- **Desktop companion**: the Windows installer is built by the `desktop` GitHub Actions workflow and attached to
  releases. It is unsigned, so SmartScreen warns; verify it against the published `SHA256SUMS.txt`. It is a
  normal visible window and does not hide from screen sharing.

## 7. Removing the installation

```powershell
scripts\stop.ps1 -Down                                   # containers and networks; data volumes are kept
docker volume ls --filter label=com.docker.compose.project=careerpilot
docker compose -p careerpilot down -v                    # deletes the database and all documents - irreversible
```

Take a final backup first if there is anything you may want back.
