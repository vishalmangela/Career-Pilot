# Azure virtual machine

A single Ubuntu VM running the Compose stack. Create the VM as below, then follow the [Ubuntu guide](ubuntu.md)
from "Install Docker Engine" onwards. Operations are described in [DEPLOYMENT.md](../../DEPLOYMENT.md).

Status: not deployed to Azure from this repository. The Azure CLI parameters below were checked against the
current `az vm create` reference; the commands themselves were not run. No model provider, job feed, mail or
speech integration has been verified against a live service.

## Sizing

| Use | Size | Disks |
| --- | --- | --- |
| One user or a small team | `Standard_D4s_v5` (4 vCPU, 16 GB); `Standard_D4ps_v5` on ARM64 | 64 GB OS disk, 128 GB Premium SSD data disk for Docker data and backups |
| Trying it out | `Standard_B4ms` (burstable) | 64 GB OS disk |

## Create the VM

```bash
RG=careerpilot-rg; VM=careerpilot; LOC=centralindia

az group create --name "$RG" --location "$LOC"

az vm create \
  --resource-group "$RG" --name "$VM" \
  --image Ubuntu2404 \
  --size Standard_D4s_v5 \
  --admin-username azureuser \
  --generate-ssh-keys --ssh-key-type ed25519 \
  --os-disk-size-gb 64 --data-disk-sizes-gb 128 --storage-sku Premium_LRS \
  --public-ip-sku Standard --public-ip-address-dns-name "careerpilot-$RANDOM" \
  --assign-identity '[system]' \
  --nsg-rule SSH
```

Confirm the image alias for your CLI version with `az vm image list --output table`, or pass the full URN of
the Ubuntu 24.04 LTS image instead.

Network rules - HTTP and HTTPS from anywhere, SSH from your address only:

```bash
az vm open-port --resource-group "$RG" --name "$VM" --port 80,443 --priority 900
az network nsg rule list --resource-group "$RG" --nsg-name "${VM}NSG" --output table      # find the SSH rule's name
az network nsg rule update --resource-group "$RG" --nsg-name "${VM}NSG" --name default-allow-ssh \
  --source-address-prefixes "<your public address>/32"
```

The NSG and rule names are the ones `az vm create` generates; check them with the `list` command before the
update. Do not open 4190, 4191 or 4134: reach Grafana and Prometheus through an SSH tunnel
(`ssh -L 4191:127.0.0.1:4191 azureuser@<host>`), or use Azure Bastion.

Prepare the data disk on the VM and put Docker's data on it before installing Docker:

```bash
lsblk                                         # identify the empty 128 GB disk, for example /dev/sdc
sudo mkfs.ext4 /dev/sdc
sudo mkdir -p /mnt/data
echo "UUID=$(sudo blkid -s UUID -o value /dev/sdc) /mnt/data ext4 defaults,nofail 0 2" | sudo tee -a /etc/fstab
sudo mount -a
sudo mkdir -p /mnt/data/docker /etc/docker
echo '{ "data-root": "/mnt/data/docker" }' | sudo tee /etc/docker/daemon.json
```

Then continue with the [Ubuntu guide](ubuntu.md). Use the VM's DNS name
(`<label>.<region>.cloudapp.azure.com`) or your own domain as `CP_SITE_ADDRESS`.

## TLS options

- **Certificates by the stack** (simplest): `CP_SITE_ADDRESS` + `CP_PUBLIC_URL=https://...`; ports 80 and 443 open.
- **Application Gateway or Front Door in front**: terminate TLS there, forward to the VM's private address on
  port 4100 (`CP_HTTP_BIND=<private address>:4100`), set `CP_COOKIE_SECURE=true` and
  `CP_TRUSTED_PROXIES=<the gateway subnet>`. Disable response buffering and raise the request timeout to at
  least 16 minutes for `/api/events` (server-sent events).

## Azure services worth using

- **Key Vault** for the copy of `CP_MASTER_KEY` and the backup passphrase. The VM's managed identity can read
  them at backup time; the stack itself reads only `.env`.
- **Blob Storage** for off-host backups: give the VM's managed identity the *Storage Blob Data Contributor* role
  on one container and copy each archive after the backup, for example with
  `azcopy login --identity && azcopy copy backups/<archive> https://<account>.blob.core.windows.net/<container>/`.
  Turn on blob versioning or immutability so a compromised host cannot delete history.
- **Azure Backup / disk snapshots** complement, but do not replace, the application backup: a disk snapshot of
  a running database is crash-consistent only.
- **Azure Database for PostgreSQL** is possible (it supports the `vector` extension once allow-listed), but the
  Compose stack is built around its own database container; using a managed database is a Kubernetes-chart
  option (`postgres.enabled=false`) and untested.

## Limits of this layout

One VM is one failure domain: an outage of the VM or its zone is an outage of the application, and the recovery
point is the last backup you copied off the host.
