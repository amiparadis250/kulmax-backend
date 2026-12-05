# Deploying Kulmax (one VPS, Docker Compose + Caddy)

| Address | Container | What |
|---|---|---|
| `https://kulmaxapp.tech` (`www.` redirects here) | `web` | Website + client portal |
| `https://app.kulmaxapp.tech` | `staff` | Staff operations app |
| `https://api.kulmaxapp.tech` | `api` | FastAPI: both apps + sensor gateway |
| not public | `worker` | Scheduled jobs (offline-sensor check every minute, nightly clean-ups) |
| not public | `db` | Postgres 16, data in the `pg_data` volume |

Only `caddy` publishes ports (80, 443). It gets and renews the HTTPS certificates by itself.
Nothing is installed on the server except Docker.

Server layout:
```
/opt/kulmax/
  backend/  staff/  web/          the three git repos (staff = Kulmax-frontend)
  docker-compose.prod.yml  Caddyfile  deploy.sh  backup.sh    copied from backend/deploy/
  .env                            secrets, only on the server (chmod 600)
  backups/                        daily database dumps
```

## 1. First install

### 1.1 Firewall
Open SSH, 80 and 443 only (also in Hostinger's panel firewall, if enabled):
```bash
apt install -y ufw
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp
ufw enable
```
Note: ports Docker publishes bypass ufw, which is why only Caddy publishes any.

### 1.2 Copy the deployment files
```bash
cd /opt/kulmax
cp backend/deploy/docker-compose.prod.yml backend/deploy/Caddyfile \
   backend/deploy/deploy.sh backend/deploy/backup.sh .
chmod +x deploy.sh backup.sh
cp backend/deploy/.env.example .env && chmod 600 .env
```
When these files change in the backend repo later, copy them again the same way.

### 1.3 Fill in `.env`
```bash
openssl rand -hex 24     # -> POSTGRES_PASSWORD
openssl rand -hex 32     # -> JWT_SECRET
nano .env
```
Fill `POSTGRES_PASSWORD`, `JWT_SECRET`, `SEED_ADMIN_PASSWORD` and (optional)
`GOOGLE_MAPS_API_KEY`. The addresses are already set for kulmaxapp.tech. The API refuses to start
if `DATABASE_URL` or `JWT_SECRET` is missing / weak, or `CORS_ORIGINS` is not https.

### 1.4 Build, migrate, start
```bash
./deploy.sh
```
The first build takes ~5-10 minutes. It pulls the repos, builds the three images, starts
Postgres, runs `alembic upgrade head`, starts everything and prints `docker compose ps`.

Check:
```bash
curl https://api.kulmaxapp.tech/health          # {"status":"ok","database":"ok"}
```
Then open https://kulmaxapp.tech and https://app.kulmaxapp.tech. If HTTPS fails at first, see
`docker compose -f docker-compose.prod.yml logs caddy` (usually DNS not pointing here yet, or
port 80/443 closed).

### 1.5 Create the first admin
Uses `SEED_ADMIN_PASSWORD` from `.env` (safe to run again: it never creates a second one).
```bash
docker compose -f docker-compose.prod.yml exec api \
  python tasks.py seed-admin --email admin@kulmaxapp.tech --full-name "Your Name"
```
Sign in at https://app.kulmaxapp.tech, then create the other staff accounts in Users. You can
then empty `SEED_ADMIN_PASSWORD` in `.env`.

### 1.5b Sample data (optional, for trying it out)
Creates sample staff (one per role), 6 clients, 5 trucks with sensors, 15 orders in every
status, payments, readings and one incident. All marked "Sample" / `@sample.kulmax.rw` /
plates `RAS 9xx S`. It stays in the database (lists, totals, reports); run it once.
```bash
docker compose -f docker-compose.prod.yml exec api   python tasks.py seed-sample --confirm-production --password 'ChooseAPassword1'
```
Sign in as `admin@sample.kulmax.rw`, `dispatcher@...` or `accountant@...` (staff app), or
`freshfoods@sample.kulmax.rw` (portal), with that password.

### 1.6 Backups (daily at 02:00 Kigali time)
```bash
timedatectl | grep "Time zone"
```
If the server is on UTC (default), 02:00 Kigali = 00:00 UTC:
```bash
echo '0 0 * * * root /opt/kulmax/backup.sh >> /opt/kulmax/backups/backup.log 2>&1' > /etc/cron.d/kulmax-backup
```
(If it says `Africa/Kigali`, use `0 2 * * *` instead.) Test it once: `./backup.sh`.

Keeps 14 days in `/opt/kulmax/backups/`. **Copy them off the server**: a backup on the same
disk dies with the server. From your PC (PowerShell or Git Bash), e.g. weekly:
```bash
scp root@191.215.47.129:/opt/kulmax/backups/kulmax-*.sql.gz D:/kulmax-backups/
```
Or automate with `rclone` to Google Drive / Backblaze B2 from the server (ask before adding).

Restore (replaces the data in the database):
```bash
gunzip -c backups/kulmax-YYYY-MM-DD_HHMM.sql.gz | \
  docker compose -f docker-compose.prod.yml exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```
Restore into an empty database: `docker compose -f docker-compose.prod.yml down`, remove the
volume (`docker volume rm kulmax_pg_data`), `up -d db`, then the command above.

## 2. Everyday

```bash
cd /opt/kulmax
alias dc='docker compose -f docker-compose.prod.yml'
dc ps                         # status
dc logs -f api                # API log (client verify / reset links while email is not built)
dc logs -f worker
dc restart api
```

### Update to new code
Push to GitHub from your PC, then on the server:
```bash
/opt/kulmax/deploy.sh
```
Migrations run before the new API starts. `NEXT_PUBLIC_*` values (API address, Maps key) are
baked into the apps at build time, so after changing them in `.env` run `deploy.sh` again.

### Rollback
`deploy.sh` keeps the images that were running as `:previous`.
```bash
cd /opt/kulmax
# If the bad release added a migration, undo it first (with the NEW image still in place):
docker compose -f docker-compose.prod.yml run --rm --no-deps api alembic downgrade -1
for i in kulmax-backend kulmax-staff kulmax-web; do docker tag $i:previous $i:latest; done
docker compose -f docker-compose.prod.yml up -d
```
Then fix forward: push a fix (or `git revert`) and run `deploy.sh`. Last resort: restore the
latest backup.

## 3. Hardware gateway (temperature readings)
The hardware company's gateway posts to `https://api.kulmaxapp.tech/api/v1/ingest/readings`
with the header `X-Api-Key: <key>`. Kulmax matches each batch to a truck by its plate, so add
every truck (Trucks → Add truck) before its device goes live. Format and rules:
`backend/docs/specs/readings.md` and `api_keys.md`.

Create a key (shown once; hand it over through a one-time link or by phone, never plain email):
```bash
dc exec api python -m app.features.api_keys.cli create --name "Hardware company" --mode test
```
A **test** key checks and matches everything but stores nothing. When their tests pass, create a
**live** key the same way (`--mode live`) and revoke the test key (admin API
`POST /api/v1/ops/api-keys/{id}/revoke`; a Settings screen comes with the frontend work).

## 3b. WhatsApp alerts (OpenWA)
Staff alerts (too warm / too cold, door open, cooling off, no data, reminders, back to normal)
go to every active admin and dispatcher **with a phone number** on their account
(`backend/docs/specs/notifications.md`, Phase 6a). Use a **dedicated SIM / WhatsApp number**,
not someone's personal one.

1. In `.env`: set `OPENWA_API_KEY` (`openssl rand -hex 24`), keep `WHATSAPP_BACKEND=fake`.
2. Start it: `dc up -d openwa`, then check `dc logs -f openwa` until it listens on 2785.
3. From your own computer, open a tunnel and the dashboard:
   ```bash
   ssh -L 2785:127.0.0.1:2785 root@<server-ip>
   ```
   Open http://localhost:2785 and log in with `OPENWA_API_KEY`.
4. Create a session named exactly like `OPENWA_SESSION` (`kulmax`), start it, and scan the QR
   code with the WhatsApp app of the alert phone (Linked devices → Link a device). Wait for the
   status **ready**. Same thing without the dashboard:
   ```bash
   KEY=<OPENWA_API_KEY>
   curl -s -X POST localhost:2785/api/sessions -H "X-API-Key: $KEY" \
        -H 'Content-Type: application/json' -d '{"name":"kulmax"}'
   curl -s -X POST localhost:2785/api/sessions/kulmax/start -H "X-API-Key: $KEY"
   curl -s localhost:2785/api/sessions/kulmax/qr -H "X-API-Key: $KEY"   # qrCode = PNG data URL
   curl -s localhost:2785/api/sessions/kulmax -H "X-API-Key: $KEY"      # status: ready
   ```
5. Turn sending on: `WHATSAPP_BACKEND=openwa` in `.env`, then `dc up -d api worker`.
6. Check: Settings → Notifications in the staff app shows WhatsApp connected (the worker checks
   every 5 minutes). Every message, sent or failed, is in the notification log.

If the phone is logged out or WhatsApp drops the link, the bell shows "WhatsApp alerts are not
going out": repeat step 4. The session lives in the `openwa_data` volume: keep it (and include it
in backups if you want to avoid re-scanning after a server rebuild).

## 4. Not set up yet
- **Email**: not sent yet (Phase 6). With `PRINT_CLIENT_EMAILS=true`, signup-verification and
  password-reset links appear in `dc logs api` so you can send them by hand.
- **Email to staff**: alerts go to WhatsApp and the dashboard bell only until an email provider
  is chosen.
- **API docs**: off in production. To look at them briefly, set `EXPOSE_DOCS=true`, run
  `dc up -d api`, then set it back.
