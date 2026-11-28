#!/bin/bash

# File: /opt/backup-minion/backup.sh
# Description: Initiator for backup-minion

export PATH=/usr/sbin:/usr/bin:/bin:$PATH
cd /opt/backup-minion || { echo "Failed to change directory to /opt/backup-minion"; exit 1; }

# Export each NAME=value line literally (no quoting, no expansion).
[ -f ./.env ] || { echo "Missing .env in /opt/backup-minion"; exit 1; }
while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|\#*) continue ;; esac
    export "$line"
done < ./.env

python3 ./backup.py > "./backup_output.log" 2>&1

if [ $? -eq 0 ]; then
    cat ./backup_output.log | mail -s "Backup Success: Cron backups ran." root
else
    cat ./backup_output.log | mail -s "Backup Failure: Cron backup failed" root
fi