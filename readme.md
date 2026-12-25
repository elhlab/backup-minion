# Backup Minion

A small helper that runs host-level backups to a Proxmox Backup Server using `proxmox-backup-client`. Each backup job archives one or more directories or files on the Proxmox VE host. While a job runs, the VMs and containers that use that data (its *dependents*) are shut down cleanly.

## How a job runs

Jobs run one at a time. For each job, its running dependents are shut down gracefully, with a generous timeout (600 seconds). Then the backup runs, and the dependents that were shut down are started again. If a shutdown fails or times out, the backup is skipped and the dependents that did shut down are restarted. A failing job does not prevent other jobs from running.

At the end of a run, the log is mailed to `root`, with a subject indicating the status of the run. Proxmox forwards it to whatever [notification targets](https://pve.proxmox.com/wiki/Notifications) you've set up, even [Discord](https://github.com/elhlab/proxmox-discord-notifications) if that's more your style.

## Requirements

- A Proxmox VE host (PVE 8 or later)
- Python 3.10 or later
- PyYAML (`python3-yaml`)
- Optional, for the result mails: the `mail` command and a configured Proxmox notification target

## Installation

1. Clone the repository to `/opt/backup-minion`. `backup.sh` depends on that path.
   ```
   git clone https://github.com/elhlab/backup-minion.git /opt/backup-minion
   cd /opt/backup-minion
   chmod +x backup.sh
   ```
2. Install PyYAML:
   ```
   apt install python3-yaml
   ```
3. Create the config files from the examples and fill them in (see below):
   ```
   cp conf.example.yaml conf.yaml
   cp .env.example .env
   chmod 600 .env
   ```
4. Schedule `backup.sh` in root's crontab (`crontab -e` as root). It loads `.env`, runs `backup.py` and mails the result. For example, every night at 03:30:
   ```
   30 3 * * * /opt/backup-minion/backup.sh
   ```

## Configuration

`conf.yaml` contains a list of backup jobs:

```yaml
# File: /opt/backup-minion/conf.yaml
# Description: Backup job configuration for backup-minion

# See the readme for the rules.

# Optional encryption defaults for all jobs
encrypt: true
keyfile: /etc/pve/priv/storage/pbs1.enc

backup_jobs:
  - id: documents
    sources:
      documents.pxar: /tank/documents
    dependents:
      - VM:100
      - CT:101

    # uses its own key instead of the global one
    keyfile: /root/backup-keys/documents.json

  - id: photos
    sources:
      photos.pxar: /tank/photos
      gallery.conf: /etc/gallery/gallery.conf

    encrypt: false
    # dependents is optional
```

- **`id`:** the job name. It's also the backup ID on the Proxmox Backup Server.
- **`sources`:** archive names mapped to paths on the host, e.g. `documents.pxar: /tank/documents`. The type is `pxar`, `img`, `conf` or `log`, and the name may only contain letters, digits, `-` and `_`. Which type fits what is explained under [Backup Content](https://pbs.proxmox.com/docs/terminology.html#backup-content) in the Proxmox Backup docs (`conf` and `log` are what it calls BLOBs). Every path must exist.
- **`dependents`:** optional list of guests to shut down during the backup, written as `VM:<vmid>` or `CT:<ctid>`. Shutdown does not follow the listed order.

## Encryption

Backups can be encrypted with a `proxmox-backup-client` key file. Set `encrypt` and `keyfile` per job, or globally in `conf.yaml` to apply them to all jobs.

```yaml
encrypt: true
keyfile: /etc/pve/priv/storage/<STORAGE-ID>.enc
```

Proxmox VE keeps the encryption key of each PBS storage in `/etc/pve/priv/storage/<STORAGE-ID>.enc`. This file is not password-protected, so you can reuse it directly. For a separate key, see [Encryption](https://pbs.proxmox.com/docs/backup-client.html#encryption) in the Proxmox Backup docs.

If your key is password-protected, set `PBS_ENCRYPTION_PASSWORD` in `.env` (see [PBS Environment Variables](https://pbs.proxmox.com/docs/backup-client.html#environment-variables)).

## Environment variables

`backup.sh` loads `.env`: one `NAME=value` per line, `#` for comments. Values are taken literally, so don't quote them.

```sh
# File: /opt/backup-minion/.env
# Description: Environment variables for backup-minion

# One NAME=value per line. Values are taken literally, so don't quote them.

# Repository to back up to: [[user@]host[:port]:]datastore (user may be an API token: user@realm!token)
PBS_REPOSITORY=backup@pbs!minion@pbs.example.com:8007:store1
# Password or API token secret for that user
PBS_PASSWORD=your-password-or-token-secret
# TLS certificate fingerprint of the Proxmox Backup Server
PBS_FINGERPRINT=aa:bb:cc:...

# Optional: DEBUG, INFO, WARNING or ERROR (default INFO)
#LOGLEVEL=INFO
```

| Variable | Required | Description |
|---|---|---|
| `PBS_REPOSITORY` | yes | Repository to back up to, as `[[user@]host[:port]:]datastore`. The user can be an API token (`user@realm!token`). |
| `PBS_PASSWORD` | yes | Password or API token secret for that user. |
| `PBS_FINGERPRINT` | yes | TLS certificate fingerprint of the Proxmox Backup Server. |
| `LOGLEVEL` | no | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Defaults to `INFO`. |

The three `PBS_*` variables are read by `proxmox-backup-client` itself. The script only checks at startup that they're set.
