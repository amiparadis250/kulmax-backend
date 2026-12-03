#!/usr/bin/env bash
# Daily database backup: pg_dump -> gzip into /opt/kulmax/backups/, keeps the last 14 days.
# Cron (see DEPLOY.md):  0 2 * * *  root  /opt/kulmax/backup.sh >> /opt/kulmax/backups/backup.log 2>&1
# Restore:  gunzip -c FILE.sql.gz | docker compose -f docker-compose.prod.yml exec -T db \
#             sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
set -euo pipefail

cd "$(dirname "$0")"
BACKUP_DIR=/opt/kulmax/backups
KEEP_DAYS=14
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

file="$BACKUP_DIR/kulmax-$(date +%Y-%m-%d_%H%M).sql.gz"
tmp="$file.partial"

docker compose -f docker-compose.prod.yml exec -T db \
	sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner' | gzip -9 > "$tmp"
mv "$tmp" "$file"
chmod 600 "$file"

find "$BACKUP_DIR" -name 'kulmax-*.sql.gz' -mtime +"$((KEEP_DAYS - 1))" -delete
echo "$(date -Is) backup ok: $file ($(du -h "$file" | cut -f1))"
