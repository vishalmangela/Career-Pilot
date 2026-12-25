# AWS EC2

A single Ubuntu instance running the Compose stack. Launch the instance as described here, then follow the
[Ubuntu guide](ubuntu.md) from "Install Docker Engine" onwards. Operations are in
[DEPLOYMENT.md](../../DEPLOYMENT.md).

Status: not deployed to AWS from this repository; the commands below were not run. Check them against the
current AWS documentation before use. No model provider, job feed, mail or speech integration has been verified
against a live service.

## Sizing

| Use | Instance | Storage |
| --- | --- | --- |
| One user or a small team | `m7g.xlarge` (ARM64) or `m7i.xlarge` (x86-64): 4 vCPU, 16 GB | 80 GB gp3 root volume, encrypted |
| Trying it out | `t4g.large` / `t3.large` (8 GB; tight) | 40 GB gp3 |

The images build for both architectures; Graviton instances are usually the cheaper choice.

## Launch

1. **AMI**: the current Ubuntu Server 24.04 LTS image for your architecture (EC2 console "Quick Start", or
   Canonical's AMI locator).
2. **Security group**: inbound 22 from your own address, 80 and 443 from `0.0.0.0/0` (only if public). Nothing
   else - not 4190, 4191 or 4134.
3. **Instance metadata**: require IMDSv2 and keep the hop limit at 1, so containers cannot obtain the instance
   role's credentials.
4. **IAM role**: optional, for copying backups to S3 (see below).
5. **Elastic IP**: allocate one and associate it, then point your DNS record at it.

With the CLI (replace the placeholders):

```bash
aws ec2 run-instances \
  --image-id <ubuntu-24.04-ami-id> \
  --instance-type m7g.xlarge \
  --key-name <your-key-pair> \
  --security-group-ids <sg-id> \
  --subnet-id <subnet-id> \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=80,VolumeType=gp3,Encrypted=true}' \
  --metadata-options 'HttpTokens=required,HttpPutResponseHopLimit=1,HttpEndpoint=enabled' \
  --iam-instance-profile Name=<instance-profile-name> \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=careerpilot}]'
```

Connect with SSH (`ubuntu@<address>`) or Session Manager, then continue with the [Ubuntu guide](ubuntu.md).

## TLS options

- **Certificates by the stack**: `CP_SITE_ADDRESS=cp.example.com`, `CP_PUBLIC_URL=https://cp.example.com`;
  ports 80 and 443 open; DNS at the Elastic IP.
- **Application Load Balancer with an ACM certificate**: target group on instance port 4100 with health check
  path `/healthz`; in `.env` set `CP_HTTP_BIND=0.0.0.0:4100`, `CP_COOKIE_SECURE=true`,
  `CP_PUBLIC_URL=https://...` and `CP_TRUSTED_PROXIES=<the load balancer subnets' CIDR ranges>`; allow port 4100
  in the instance's security group from the load balancer's security group only. Raise the idle timeout to at
  least 960 seconds: live events are long-lived server-sent-event requests.

## AWS services worth using

- **Secrets Manager or SSM Parameter Store (SecureString)** for the copy of `CP_MASTER_KEY` and the backup
  passphrase.
- **S3** for off-host backups: a bucket with versioning (and Object Lock if you need immutability), default
  encryption, public access blocked, and an instance role limited to `s3:PutObject` on that bucket's prefix.
  After each backup: `aws s3 cp backups/<archive> s3://<bucket>/careerpilot/`. An instance role that cannot
  delete or overwrite means a compromised host cannot destroy the history.
- **EBS snapshots** (Data Lifecycle Manager) complement, but do not replace, the application backup: a snapshot
  of a running database volume is crash-consistent only.
- **RDS for PostgreSQL** supports the `vector` extension, but the Compose stack is built around its own database
  container; an external database is a Kubernetes-chart option (`postgres.enabled=false`) and untested.

## Limits of this layout

One instance is one failure domain. Recovery after losing it is: launch a new instance, install, restore the
latest archive from S3 with the master key from your secret store.
