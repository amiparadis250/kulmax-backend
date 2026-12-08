# Notifications
Status: Phase 6a implemented (2026-12-05): staff WhatsApp alerts. Email sending implemented
2026-12-08 (SMTP: client account emails and order emails); staff incident emails still to come

## Purpose
Tell the right people about incidents through WhatsApp (self-hosted OpenWA), email (HTTPS email
API) and the dashboard; send reminders; log every attempt. Channels sit behind one `Notifier`
protocol (ADR 0004).

Also sends every **client email** (account and order updates, see "Client emails" below).
Other features never send email themselves: they publish events and this feature reacts.

**Build order:** the email slice (notification log, email queue, `EmailNotifier`,
`FakeNotifier`, templates, staff dashboard feed, client emails) is built together with
`clients`/`orders`. WhatsApp, reminders, temperature alerts and OpenWA come later with
`incidents`.

## Phase 6a: WhatsApp alerts (owner decisions 2026-12-05); overrides the staff-alert rules below
Email to staff stays deferred (no email provider yet); staff alerts go to **WhatsApp + the
dashboard bell**.

**Recipients:** every **active admin and dispatcher (`staff`) with a phone** on their account.
Phone → WhatsApp chat id: digits only; Rwandan `07…` / `7…` become `2507…`; `@c.us` appended.

**What is sent** (English, short, with a link to the staff app's incidents page):
| Event | WhatsApp | Bell |
|---|---|---|
| `incidents.opened` high / low / door_open / cooling_off | one alert per recipient | one entry |
| `incidents.opened` offline (No data), grouped run | **one** grouped alert per recipient listing the trucks | one entry |
| reminder (job) | while the incident is still `open`: every `reminder_interval_minutes` (15), at most `max_whatsapp_reminders` (3) rounds | — |
| `incident.recovered` | "back to normal" per recipient | one entry |
| acknowledged / resolved | nothing (stops reminders) | — |
| OpenWA session not `ready` (job) | — | one `system` entry per disconnection |

**Queue and pacing:** each WhatsApp message is a `notifications` row (`channel = whatsapp`,
`queued`). The worker sends **one message at a time, at least `WHATSAPP_SEND_GAP_SECONDS` (4)
apart** (OpenWA's own pacing is off by default). The notification id is sent as the
`Idempotency-Key`, so a retry never sends twice. Failure → retried after 1 min, at most 3
attempts, then `failed` with the error. Every attempt is logged.

**OpenWA** (verified against its docs 2026-12-05): image `ghcr.io/rmyndharis/openwa`, port 2785,
base `/api`, header `X-API-Key` (master key from `API_MASTER_KEY`, also written to
`/app/data/.api-key`), data volume `/app/data` (session survives restarts), default engine
`whatsapp-web.js` (lower ban risk than baileys; use a dedicated SIM). Send:
`POST /api/sessions/{session}/messages/send-text` `{"chatId": "2507…@c.us", "text": "…"}` → 201
(accepted, not delivered). Status: `GET /api/sessions/{session}` → `status` in created,
initializing, qr_ready, authenticating, ready, disconnected, action_required, failed.
**Session routes take the session id (a UUID OpenWA assigns), not its name** (re-checked
2026-12-06): Kulmax looks the id up from `OPENWA_SESSION` with `GET /api/sessions?name=` before
every call. Linking: `POST /api/sessions {"name"}` (first time), `POST /api/sessions/{id}/start`,
`GET /api/sessions/{id}/qr` → `{qrCode: "data:image/png;base64,…"}` (400 while none), unlink
`POST /api/sessions/{id}/logout` (needs a running session; otherwise `DELETE /api/sessions/{id}`).

**Linking the alert number from the staff app (owner decision 2026-12-06):** the admin connects
the WhatsApp number in Settings → Notifications, not in OpenWA's own dashboard. Connect → Kulmax
creates (if missing) and starts the session → the page shows the QR code (refreshed every few
seconds) → the admin scans it on the alert phone (WhatsApp → Linked devices) → `ready`, the page
shows the linked number. Disconnect unlinks it so another number can be linked. The browser never
talks to OpenWA; the API key stays on the server. OpenWA refusing or unreachable → `502
whatsapp_gateway_error` with OpenWA's reason.

**Config:** `WHATSAPP_BACKEND` (`fake` | `openwa`; `fake` in development and tests: logs and
stores, never sends), `OPENWA_URL`, `OPENWA_API_KEY`, `OPENWA_SESSION` (default `kulmax`),
`WHATSAPP_SEND_GAP_SECONDS` (4), `STAFF_APP_URL` (links in messages).

**Settings** (`notification_settings`, one row, admin): `reminder_interval_minutes` (15, 5–240),
`max_whatsapp_reminders` (3, 0–10), `whatsapp_enabled` (true), `email_enabled` (false; no effect
until email exists). `whatsapp_enabled = false` → alerts reach the bell only. The row also keeps
the last OpenWA status the worker saw.

**Endpoints (admin):** `GET`/`PUT /ops/notifications/settings` → `NotificationSettingsRead`;
`GET /ops/notifications/whatsapp/status` → {connected, status, phone, name, error, backend
(`openwa` | `fake`), checked_at}, asked live from OpenWA (`not_created`, `unreachable`,
`error_<http status>` added to OpenWA's statuses); `POST /ops/notifications/whatsapp/connect` →
the same; `GET /ops/notifications/whatsapp/qr` → {qr_code (data URL or null), status};
`POST /ops/notifications/whatsapp/disconnect` → the same as status;
`POST /ops/notifications/whatsapp/test` {phone?, text?} → 201 `NotificationLogRead`: one message
sent right away (not queued), to the admin's own phone unless `phone` is given, logged with
template `whatsapp_test` and status `sent` or `failed` + `error` (never retried). Sent even with
`whatsapp_enabled = false`. 422 `no_phone` / `invalid_phone`; 5 per admin per 10 minutes (429). Every status read is
remembered like the worker's check (same bell entries on drop / recovery).
`GET /ops/notifications/log` (page, limit, channel, status, incident_id) → `Page[NotificationLogRead]`.
The bell (`/feed`) hides alert / reminder / system entries from the accountant (ADR 0007).

**Jobs:** `send_whatsapp_queue` every 5 s; `send_reminders` every minute;
`check_whatsapp_session` every 5 minutes.

## Phase 2 slice (2026-12-02): implemented
Only the **staff dashboard feed** (the bell): the `notifications` table below is created in
full, but Phase 2 writes only `channel = dashboard` rows (`status = sent`, no recipient), from:
`order.created` with source `client_portal` (template `client_new_order`), `order.status_changed`
by a client to `cancelled` (`client_cancelled_order`), `order_message.created` by a client
(`client_message`). Kind `staff_order`. Visible to every staff role; `read_at` is shared (one
person reading marks it read for all, same as message threads). Endpoints in Phase 2:
`GET /ops/notifications/feed` (page, limit, `unread`) and `POST /ops/notifications/feed/{id}/read`.
Email, WhatsApp, log, settings, OpenWA: Phase 6.

## Data model
`notifications` (log + WhatsApp/email queue)
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| incident_id | uuid | fk incidents, nullable (system messages, e.g. OpenWA disconnected) |
| order_id | uuid | fk orders, nullable (order / message emails) |
| group_key | varchar(64) | nullable; same for all incidents in one grouped offline message |
| kind | varchar(20) | `alert` \| `reminder` \| `system` \| `client_account` \| `client_order` \| `staff_order` |
| template | varchar(50) | template name, e.g. `order_dispatched` |
| channel | varchar(20) | `whatsapp` \| `email` \| `dashboard` |
| sensitive | bool | true for verify/reset emails: body replaced by `[redacted]` once sent |
| recipient_user_id | uuid | fk users, nullable |
| recipient_client_id | uuid | fk clients, nullable |
| recipient_contact_id | uuid | fk notification_contacts, nullable |
| recipient_address | varchar(254) | phone or email actually used; null for dashboard |
| subject | varchar(200) | nullable (email) |
| message | text | |
| status | varchar(10) | `queued` \| `sent` \| `failed` |
| attempts | int | default 0 |
| error | text | nullable |
| send_after | timestamptz | queue ordering |
| sent_at | timestamptz | nullable |
| read_at | timestamptz | nullable (dashboard only) |
| created_at, updated_at | timestamptz | |

`notification_contacts` (recipients that are not users, e.g. drivers — only if confirmed)
| id | name | phone | email | receives (`whatsapp`/`email` flags) | is_active | timestamps |

`notification_settings` (single row, admin-managed): reminder interval (30 min), max WhatsApp
reminders (3), WhatsApp send gap (seconds), OpenWA session name.

Internal: `Recipient` value object {name, phone?, email?, user_id?, contact_id?}, so a plain
phone number can be a recipient.
`class Notifier(Protocol): async def send(self, recipient: Recipient, message: Message) -> SendResult`
Implementations: `OpenWANotifier` (httpx), `EmailNotifier` (httpx), `DashboardNotifier`, `FakeNotifier`.

## Endpoints (staff only; clients have no notification endpoints, they get email)
| method | path | roles | request | response |
|---|---|---|---|---|
| GET | `/api/v1/ops/notifications/feed` | all staff (entries filtered by role: incident entries only for admin, staff; ADR 0007/0008) | page, limit, `unread` | `Page[DashboardNotificationRead]` |
| POST | `/api/v1/ops/notifications/feed/{id}/read` | all staff | | `DashboardNotificationRead` |
| GET | `/api/v1/ops/notifications/log` | admin | page, limit, incident_id, order_id, channel, status, from, to | `Page[NotificationLogRead]` |
| GET/PUT | `/api/v1/ops/notifications/settings` | admin | settings body | `NotificationSettingsRead` |
| GET/POST/PATCH | `/api/v1/ops/notifications/contacts[/{id}]` | admin | contact body | `NotificationContactRead` |
| GET | `/api/v1/ops/notifications/whatsapp/status` | admin | | {connected, checked_at} |

## Client emails
Client updates go **by email only, never WhatsApp** (the OpenWA number is reserved for staff
temperature alerts). All emails use templates from one module
(`app/features/notifications/templates.py`), each with a plain-text and an HTML version, and
links built from `CLIENT_PORTAL_URL`. Every email is logged in `notifications`.

| Event | Recipient | Template |
|---|---|---|
| `client.verification_requested` (signup / email change / resend) | client (new email for a change) | `verify_email` (sensitive) |
| `client.password_reset_requested` | client | `reset_password` (sensitive) |
| `client.signup_existing_email` | existing client | `account_exists` |
| `order.created`, source = client_portal | client | `order_received` ("We received your request ORD-…") |
| `order.created` (any source) | all active admins with email | `staff_new_order` + staff dashboard feed entry |
| `order.status_changed` → confirmed | client | `order_confirmed` (with collection date) |
| → rejected | client | `order_rejected` (with reason) |
| → dispatched | client | `order_dispatched` (truck plate, driver name and phone) |
| → delivered | client | `order_delivered` |
| → cancelled | client | `order_cancelled` (with reason if any); not sent when the client cancelled it themselves? see open questions |
| `order_message.created`, sender = staff | client | `new_message` ("You have a new message about ORD-…" + portal link) |
| `order_message.created`, sender = client | staff dashboard feed only (no email, no WhatsApp) | — |

Orders without a `client_id` (walk-ins) produce no client emails.
Client emails never contain `internal_notes`.

Delivery: event handlers write `queued` email rows; the worker job `send_email_queue` sends
them (every 15 s, up to 3 attempts, then `failed`). See "Sending email".

## Sending email (2026-12-08, owner: the company's Titan mailbox)
- `EmailSender` protocol (`mailer.py`): `SmtpSender` (stdlib `smtplib` in a thread, one
  connection per email, plain text) and `FakeSender` (in-memory outbox; development, tests).
  Config: `EMAIL_BACKEND` (`fake` | `smtp`), `SMTP_HOST` (`smtp.titan.email`), `SMTP_PORT`
  (465), `SMTP_SECURITY` (`ssl` | `starttls`), `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`
  (default = username), `EMAIL_FROM_NAME` (`Kulmax`). The password is never returned by the API.
- Email goes to **clients only** (owner 2026-12-08: no staff sign-in codes / 2FA). Clients
  confirm their email once at signup (clients.md rule 3: unverified clients cannot order).
- Sent **at once** (in the event handler, after logging; failures then go to the worker's
  retries): `verify_email`, `password_reset`, `account_exists`. All three are `sensitive`: the
  logged text becomes `[redacted]` once sent or failed.
- Sent by the worker (`send_email_queue`): order emails such as `payment_received`.
- `GET /notifications/email/status` (admin): backend, sender, SMTP host. `POST /notifications/email/test` (admin) {to?}: one email now to your own address (or
  `to`), returned with `sent` / `failed` + error, not retried, 5 per 10 min.
- In development the API also prints these emails to its console (`dev_email.py`).
- Layout (owner 2026-12-08): each email is sent as plain text **and** branded HTML
  (`email_html.py`: logo embedded as `cid:kulmax-logo`, white card with a heading; no footer)
  In the text, a paragraph that is only a 6-digit code renders as
  the big spaced code; a paragraph that is only a link renders as a green button.

## Business rules
1. Recipients: active users with role admin who have a phone (WhatsApp) / email,
   plus active `notification_contacts` (if that table is confirmed).
2. `high` / `low` opened → WhatsApp + email + dashboard.
3. `offline` opened → email + dashboard only (no WhatsApp). All offline incidents from one check
   run → **one** grouped message per recipient per channel.
4. Reminders: every 30 min while the incident is still `open` (not acknowledged). At most 3
   WhatsApp reminders per incident; after that, reminders continue by email only. Acknowledging
   or resolving stops reminders.
5. WhatsApp messages are queued (`status = queued`) and sent by the worker one at a time, a few
   seconds apart (configurable gap), never in a burst. Failed sends retry up to 3 attempts.
6. Every send attempt is logged: incident, recipient, channel, status, error, sent_at.
7. If OpenWA reports the session disconnected, email all active admins once per disconnection
   (not every check), and log a `system` notification.
8. Email goes through the company mailbox over SMTP (owner 2026-12-08; replaces "HTTPS email
   API"). Another provider = a new `EmailSender` class.
9. Channel failures never break incident creation (notifications react to events after commit).

## Events published / consumed
- Consumes `incidents.opened`, `incident.acknowledged`, `incident.resolved`.
- Consumes `client.verification_requested`, `client.password_reset_requested`,
  `client.signup_existing_email`, `order.created`, `order.status_changed`,
  `order_message.created`.
- Publishes none.

## Jobs
- `send_whatsapp_queue`: every few seconds, send the oldest due queued WhatsApp message.
- `send_email_queue`: every 15 s, send queued emails that are due (retries a minute apart).
- `send_reminders`: every minute, find open incidents due a reminder (rule 4).
- `check_openwa_session`: every 5 min (rule 7).

## Acceptance criteria
Client emails (built first):
- [ ] Each row of the "Client emails" table queues exactly one email to the right address with the right template (fake sender)
- [ ] Email change sends the verification to the **new** address
- [ ] Walk-in orders (no client_id) send no client email
- [ ] No client email ever contains internal_notes; dispatched email contains plate and driver
- [x] Verify/reset bodies are redacted in the log after sending
- [x] Verify / reset / account-exists emails go out at once; a mail-server failure leaves them queued for retry
- [x] Admin test email: sent / failed with the server's reason, rate-limited, admin only
- [x] SMTP sender: logs in, From = "Kulmax <mailbox>", clear error on a wrong password or no connection
- [ ] New order → staff dashboard entry + email to active admins
- [ ] Client message → staff dashboard entry only; staff message → client email
- [x] `send_email_queue` sends queued emails, retries failures up to 3 times, logs status and error
- [ ] No client notification ever goes to WhatsApp

Staff alerts (built with incidents):
- [ ] High/low incident → WhatsApp + email + dashboard entries for each admin with contact
- [ ] Offline incident → email + dashboard only, never WhatsApp
- [ ] 3 offline sensors in one check → one grouped message per recipient per channel
- [ ] Inactive users and staff are not recipients; users without phone get no WhatsApp
- [ ] A contact with only a phone number receives WhatsApp (if contacts confirmed)
- [ ] Reminder at 30, 60, 90 min while open; 4th reminder and later are email only
- [ ] Acknowledged incident gets no more reminders
- [ ] WhatsApp queue sends messages at least N seconds apart
- [ ] Every attempt logged with status and error; failed send retried, then `failed`
- [ ] OpenWA disconnected → admins emailed once per disconnection
- [ ] Tests use `FakeNotifier`; no real HTTP calls in tests
- [ ] Swapping OpenWA for another WhatsApp provider needs only a new `Notifier` class

## Open questions
- When the client cancels their own order, send them a confirmation email anyway? Draft: yes.
- Email handlers run after the business transaction commits; if the process dies in between,
  an email can be lost. Acceptable for now; a transactional outbox can fix it later.
- **Should drivers also receive alerts?** (decides whether `notification_contacts` is built, or
  whether to use the driver phone from orders).
- ~~Email provider~~: decided 2026-12-08, the Titan mailbox over SMTP.
- OpenWA deployment (Docker, `rmyndharis/openwa`, `ENGINE_TYPE=baileys`) — deferred with Docker.
- Reminders for `acknowledged` but unresolved incidents? Draft: no.
- Message language (English / Kinyarwanda / French) and exact wording.
- Quiet hours? Draft: none — cold-chain alerts are 24/7.
