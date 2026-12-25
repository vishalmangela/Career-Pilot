# Ubuntu server

One host running the whole stack with Docker Engine. This is also the base for the cloud guides
([Azure](azure-vm.md), [AWS](aws-ec2.md), [Google Cloud](gcp-compute-engine.md)).
Everything not specific to the host is in [DEPLOYMENT.md](../../DEPLOYMENT.md).

Status (2026-12-25): **not run on an Ubuntu host** - none was available. The Bash scripts `install.sh`,
`start.sh`, `backup.sh` and `restore.sh` were executed once against a real stack through Git Bash on Windows
(acceptance tests 28, 24 and 23, evidence in `tests/evidence/operations-bash.json`); that exercises their logic
but not Linux behaviour (file permissions, ownership of the backup directory, the Docker engine without Docker
Desktop). `stop.sh`, `upgrade.sh` and `bootstrap-owner.sh` were only syntax-checked. No model provider, job
feed, mail or speech integration has been verified against a live service.

## 1. Host

- Ubuntu 22.04 LTS or 24.04 LTS, x86-64 or ARM64, 4 vCPU, 8 GB memory (16 GB is more comfortable), 60 GB disk.
- A DNS name pointing at the host if it will be reachable from the internet.
- Inbound: 22 from your own address, 80 and 443 from the internet (only if public). Nothing else.

Install Docker Engine and the Compose plugin from Docker's own apt repository, following the official
instructions at <https://docs.docker.com/engine/install/ubuntu/> (packages `docker-ce`, `docker-ce-cli`,
`containerd.io`, `docker-buildx-plugin`, `docker-compose-plugin`). The Docker packages from Ubuntu's own
archive are not what this was written against. Then:

```bash
docker version --format '{{.Server.Version}}'
docker compose version --short            # 2.24 or newer
sudo systemctl enable --now docker        # start at boot
```

Create a dedicated user and give it the checkout:

```bash
sudo adduser --disabled-password --gecos "" deploy
sudo usermod -aG docker deploy            # membership of the docker group is root-equivalent: this user only
sudo mkdir -p /opt/careerpilot && sudo chown deploy:deploy /opt/careerpilot
sudo -iu deploy
git clone <your repository URL> /opt/careerpilot && cd /opt/careerpilot
```

Firewall, if the host is public:

```bash
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw enable
```

Published container ports bypass `ufw`. The stack publishes Prometheus, Grafana and (optionally) the Temporal UI
on `127.0.0.1` only, so they stay private; keep those bind addresses.

## 2. Configure the address

Local use only: skip this section; the application will answer on `http://127.0.0.1:4100`.

Public host with certificates handled by the stack - create `.env` first and set three values:

```bash
cp .env.example .env && chmod 600 .env
```

```ini
CP_SITE_ADDRESS=cp.example.com
CP_PUBLIC_URL=https://cp.example.com
CP_COOKIE_SECURE=true
```

The scripts then add `compose.tls.yml`: Caddy listens on 80 and 443 and obtains a Let's Encrypt certificate.
The DNS record must already resolve to this host. Behind your own reverse proxy or a load balancer instead, see
"Address and TLS" in [DEPLOYMENT.md](../../DEPLOYMENT.md#address-and-tls).

## 3. Install

```bash
scripts/install.sh
scripts/bootstrap-owner.sh
```

`install.sh` fills every `CHANGE_ME` in `.env` with a generated secret, builds, starts and waits for readiness.
Afterwards: sign in, enable two-factor authentication, clear `CP_BOOTSTRAP_TOKEN` in `.env`, run
`scripts/start.sh`, and store `CP_MASTER_KEY` somewhere that is neither this host nor the backup location.

## 4. Verify

```bash
docker compose -p careerpilot ps
curl -fsS http://127.0.0.1:4100/readyz        # or https://cp.example.com/readyz
```

Grafana and Prometheus from your workstation:

```bash
ssh -L 4191:127.0.0.1:4191 -L 4190:127.0.0.1:4190 deploy@cp.example.com
```

## 5. Operate

The containers restart with the Docker daemon (`unless-stopped`), so no systemd unit is needed for the stack.

Backups - create a passphrase file readable by the deploy user only, then schedule:

```bash
sudo install -d -m 700 -o deploy -g deploy /etc/careerpilot
umask 077 && openssl rand -base64 30 > /etc/careerpilot/backup-passphrase     # also store it off the host
crontab -e
```

```cron
30 2 * * * cd /opt/careerpilot && CP_BACKUP_PASSPHRASE="$(cat /etc/careerpilot/backup-passphrase)" scripts/backup.sh --encrypt --keep 14 >> "$HOME/careerpilot-backup.log" 2>&1
```

Copy `backups/` to another machine or object storage after each run, and rehearse
`scripts/restore.sh <archive>` on a second host before you depend on it.

Upgrades: `git pull && scripts/upgrade.sh`; rollback: `scripts/upgrade.sh --rollback` (and restore the
pre-upgrade backup if a migration ran - see [DEPLOYMENT.md](../../DEPLOYMENT.md#upgrade-and-rollback)).

Host hygiene: enable unattended security updates (`sudo apt install unattended-upgrades`) and watch disk usage
(`docker system df`, `df -h`). The container base images are pinned by digest, so they do not change under
you: fixes arrive when the pins are updated in the repository (the `security` workflow reports images that have
become vulnerable), and `git pull && scripts/upgrade.sh` then rebuilds on the new bases.

`make help` lists the same operations as make targets (the Makefile has not been executed by its authors).
