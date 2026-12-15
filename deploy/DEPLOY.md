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
dc logs -f api                # API log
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

1. In `.env`: set `OPENWA_API_KEY` (`openssl rand -hex 24`), `OPENWA_SESSION=kulmax` and
   `WHATSAPP_BACKEND=openwa` (`OPENWA_URL` stays `http://openwa:2785` inside this stack).
2. Start it: `dc up -d openwa`, check `dc logs -f openwa` until it listens on 2785, then
   `dc up -d api worker`.
3. Link the alert phone **from the staff app**: log in as admin → Settings → Notifications →
   **Connect WhatsApp**. Scan the QR code with the WhatsApp app of the alert phone (Linked devices
   → Link a device). The page turns to "Connected" and shows the number. Kulmax creates and starts
   the OpenWA session itself; no tunnel or OpenWA dashboard needed.
4. To use another number: **Disconnect** on the same page, then Connect again with the new phone.
5. Test it: `POST https://api.kulmaxapp.tech/api/v1/ops/notifications/whatsapp/test` as an admin
   (bearer token; optional body `{"phone": "0788…", "text": "…"}`). It answers `status: sent`
   (OpenWA accepted it) or `failed` with the `error`. At most 5 per 10 minutes.

If the page says the WhatsApp service is not reachable, check `dc ps openwa` and `OPENWA_URL`; an
error 401 means `OPENWA_API_KEY` does not match the key OpenWA uses. Every message, sent or failed,
is in the notification log on the same page.

If the phone is logged out or WhatsApp drops the link, the bell shows "WhatsApp alerts are not
going out": Connect again in Settings → Notifications. The session lives in the `openwa_data`
volume: keep it (and include it in backups if you want to avoid re-scanning after a server
rebuild).

## 3c. Email
Kulmax sends email to **clients** through one mailbox over SMTP (Titan mail from Hostinger):
- **confirm your email** at signup (a client must confirm once before they can place orders),
  **reset password**, and "you already have an account";
- emails about their **orders** (payment received).
Staff sign in with their password only (no codes by email).

Set these in `.env` (Titan: Hostinger panel → Emails → your domain → the mailbox):
```
EMAIL_BACKEND=smtp
SMTP_HOST=smtp.titan.email
SMTP_PORT=465
SMTP_SECURITY=ssl
SMTP_USERNAME=noreply@kulmaxapp.tech   # the full mailbox address
SMTP_PASSWORD=...                      # that mailbox's password
PRINT_CLIENT_EMAILS=false
```
Then `dc up -d api worker`. Check it: staff app → Settings → Notifications → Email → **Send a
test email**. A `failed` status shows the mail server's reason (e.g. wrong password).

- Confirm and reset links are never kept: the notification log shows those emails as
  `[redacted]`.
- So that mail is not marked as spam, the domain's DNS needs Titan's **SPF**, **DKIM** and
  **DMARC** records (Hostinger panel → Emails → DNS / Authentication). Hostinger usually adds
  them when the mailbox is created; check they are there.
- While email is not set up (`EMAIL_BACKEND=fake`), set `PRINT_CLIENT_EMAILS=true` to find
  client confirm / reset links in `dc logs api` and send them by hand.

## 3d. Real data: remove the sample data, import the sales sheet
Both commands only **show** what they would do unless you add `--apply`. Take a backup first.

One command does both steps (erase the sample data, then insert `seed_data/` sales with the
newest 10 as delivered orders); the step-by-step commands follow below it.
```bash
dc exec api python tasks.py real-data --recorder-email ernest@kulmax.com           # look
dc exec api python tasks.py real-data --recorder-email ernest@kulmax.com --apply   # do it
```

```bash
cd /opt/kulmax && alias dc='docker compose -f docker-compose.prod.yml'
./backup.sh                                            # 1. backup

dc exec api python tasks.py remove-sample              # 2. look: what is sample, what stays
dc exec api python tasks.py remove-sample --apply      #    delete the sample data

# the 3 staff accounts (each asks for a password; safe to run again)
dc exec api python tasks.py seed-admin --email admin@kulmaxapp.tech --full-name "Your Name"
dc exec api python tasks.py seed-user --email ernest@kulmax.com --full-name "Ernest" --role accountant --phone 07XXXXXXXX
dc exec api python tasks.py seed-user --email dispatch@kulmax.com --full-name "Dispatcher name" --role staff --phone 07XXXXXXXX

# 3. the sales sheet (backend/seed_data/, comes with the code: nothing to copy)
dc exec api python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email ernest@kulmax.com
dc exec api python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email ernest@kulmax.com --apply
```
- `remove-sample` deletes only what `seed-sample` made (`@sample.kulmax.rw`, `RAS 90x S`, their
  orders, sales, readings, incidents, inquiries), in one transaction.
- `import-sales` creates the trucks and categories, and turns the newest 10 rows into delivered
  orders. It records the sales under `--recorder-email`: Ernest's account from `seed-user`
  (if that account doesn't exist, it creates it deactivated).
- Staff then: your admin, Ernest (accountant), one dispatcher (staff). Others: deactivate them
  in Users.
  Rows already imported (same payment reference) are skipped, so a second run adds nothing.

### Real expenses
`seed_data/expenses-2026-07-to-11.csv` (693 MoMo expenses, Jul – Nov 2026) becomes paid expenses
on the money account named like its "paid through" column (create "MTN MOMO" in Finance first).
Rows already there (same reference) are skipped.
```bash
dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email ernest@kulmax.com          # look
dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email ernest@kulmax.com --apply  # import
```

To undo the whole expenses import (deletes every imported expense, its payment, and the
Maintenance and spares / Mileage categories if unused; expenses entered in the app stay):

    dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email admin@kulmax.com --remove --apply

### Example incidents (optional)
The sales sheet has no temperature data, so incident and temperature screens are empty until a
gateway sends readings. `seed-incidents` adds examples through the real path: readings for the
3 newest imported cold-chain trips (too warm, too cold, door open), the incidents those readings
open, each acknowledged and resolved by the admin with the note "Example incident
(seed-incidents)". No WhatsApp alerts are sent for them. Safe to run twice.
```bash
dc exec api python tasks.py seed-incidents --admin-email admin@kulmax.com          # look
dc exec api python tasks.py seed-incidents --admin-email admin@kulmax.com --apply  # add
```

### Finance test data (optional, removable)
`seed-finance` adds 3 test accounts (TEST-CASH 200,000, TEST-MOMO 500,000, TEST-BANK 2,000,000
opening) and 5 test records: 3 expenses paid from them and 2 payables (one due in 10 days, one
5 days overdue and part-paid). Every record has the note "Test data (seed-finance)". Safe to run
twice. `--remove` deletes all of it, with any transfer or funds movement on a test account; it
refuses if a real bill payment or a sale used a test account (move that to a real account first).
```bash
dc exec api python tasks.py seed-finance --admin-email admin@kulmax.com                    # look
dc exec api python tasks.py seed-finance --admin-email admin@kulmax.com --apply            # add
dc exec api python tasks.py seed-finance --admin-email admin@kulmax.com --remove --apply   # remove
```

## 4. Not set up yet
- **Email to staff about incidents**: alerts go to WhatsApp and the dashboard bell; incident
  emails come later.
- **API docs**: off in production. To look at them briefly, set `EXPOSE_DOCS=true`, run
  `dc up -d api`, then set it back.
