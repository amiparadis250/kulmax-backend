#!/usr/bin/env bash
# Daily backup into /opt/kulmax/backups/, keeps the last 14 days: the database (pg_dump -> gzip)
# and the uploaded receipts (tar.gz of the api's /app/uploads).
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

uploads="$BACKUP_DIR/uploads-$(date +%Y-%m-%d_%H%M).tar.gz"
docker compose -f docker-compose.prod.yml exec -T api tar -czf - -C /app uploads > "$uploads.partial"
mv "$uploads.partial" "$uploads"
chmod 600 "$uploads"
# Restore receipts:  docker compose -f docker-compose.prod.yml exec -T api tar -xzf - -C /app < FILE.tar.gz

find "$BACKUP_DIR" -name 'kulmax-*.sql.gz' -mtime +"$((KEEP_DAYS - 1))" -delete
find "$BACKUP_DIR" -name 'uploads-*.tar.gz' -mtime +"$((KEEP_DAYS - 1))" -delete
echo "$(date -Is) backup ok: $file ($(du -h "$file" | cut -f1))"
