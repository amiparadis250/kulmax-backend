#!/usr/bin/env bash
# Update Kulmax to the latest code and restart it. Run on the server:  /opt/kulmax/deploy.sh
#
# 1. git pull in the three repos   2. remember the running images as :previous (for rollback)
# 3. build new images              4. run database migrations (before the new API starts)
# 5. start / replace the containers   6. remove unused images   7. show status
set -euo pipefail

cd "$(dirname "$0")"
COMPOSE=(docker compose -f docker-compose.prod.yml)

echo "==> Pulling code"
for repo in backend staff web; do
	echo "--- $repo"
	git -C "$repo" pull --ff-only
done

echo "==> Keeping the current images as :previous (rollback: see DEPLOY.md)"
for image in kulmax-backend kulmax-staff kulmax-web; do
	if docker image inspect "$image:latest" >/dev/null 2>&1; then
		docker tag "$image:latest" "$image:previous"
	fi
done

echo "==> Building images"
"${COMPOSE[@]}" build

echo "==> Migrating the database"
"${COMPOSE[@]}" up -d --wait db
"${COMPOSE[@]}" run --rm --no-deps api alembic upgrade head

echo "==> Starting"
"${COMPOSE[@]}" up -d --remove-orphans
# Recreate Caddy so an edited Caddyfile is always picked up (a running container can keep
# seeing the old file). Takes about a second; certificates stay in the caddy_data volume.
"${COMPOSE[@]}" up -d --force-recreate --no-deps caddy

echo "==> Removing unused images"
docker image prune -f >/dev/null

"${COMPOSE[@]}" ps
