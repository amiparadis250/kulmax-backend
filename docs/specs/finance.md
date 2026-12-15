# Finance
Status: implemented (2026-12-14): money accounts (funds added / withdrawn, statement), expenses,
payables with payments, transfers, summary. Reworked the same day to follow the owner's reference
screens (Accounts, Expenses, Payables); receipt files added the same day. Not built: invoices
(skipped by the owner), matching against bank statements, month locking, approvals.

## Purpose
Sales record the money that comes **in**. Finance adds the money that goes **out** (expenses paid
at once, and payables paid later), **where the money sits** (money accounts), and one summary of
money out: what was spent and paid, where it went, what is owed and when. **No profit** is worked
out anywhere (owner, 2026-12-14). Not double-entry bookkeeping: the outside
accountant keeps the books.

## Decisions (owner, 2026-12-14; change here first)
1. **Roles:** admin and accountant (`FINANCE`) do everything; dispatchers see nothing of finance.
2. **Expenses and payables** are separate lists in the app, one table here (`expenses.kind`):
   - an **expense** is paid when recorded, through one account (`account_id` required): it is
     stored with one payment for its full amount;
   - a **payable** has a **payee** and a **due date** and is paid later, in one or more payments.
   Spending counts on the record's date; money leaving an account counts on the payment date.
3. **Merchant / payee is typed** (no supplier list).
4. **Nothing is deleted**, except a money account no money has moved through (a mistake). Expenses,
   payables, payments, transfers and funds movements are **cancelled with a reason**. Cancelling an
   expense cancels its payment too; a payable with payments: cancel those first.
5. RWF only, `numeric(14,2)`, JSON numbers, > 0. Dates are Kigali business days, never in the
   future (a due date may be).
6. **Receipts:** an expense or payable may have **one receipt / invoice file**, added when the
   user has it ("I have the receipt"), replaced or removed later. At most **3 MB**; **PDF, JPEG,
   PNG or WebP**, recognised from the file's first bytes (not its name or declared type). Files
   live on disk (`core/storage.py`, `UPLOADS_DIR`, the `uploads_data` volume in production, saved
   by `backup.sh`); the table keeps a random key, the cleaned file name, type and size.
7. A sale may say which account received it (`sales.account_id`, optional on Record sale). Sales
   recorded before finance stay as they are, **not linked** to any account (owner, 2026-12-14): the
   app shows no "link old sales" card. (`assign-sales` exists in the API but the app does not use
   it.)

## Data model (feature `finance`)
`money_accounts`: code (≤ 20, unique ignoring case; made up as `ACC-XXXXXXXX` when empty), name
(≤ 80, unique ignoring case), category (`cash` | `mobile_money` | `digital_wallet` | `bank`),
account_type (how money moves: the sale payment methods `cash` | `mobile_money` | `bank_transfer` |
`cheque` | `other`), opening_balance (may be negative), description, is_active.

`account_adjustments`: money added to or withdrawn from an account that is not a sale, an expense or
a transfer. account_id, adjustment_date, direction (`add` | `withdraw`), amount, reference, note,
recorded_by, cancelled_at/by, cancel_reason.

`expense_categories`: name (≤ 60, unique ignoring case), is_active. Seeded: Fuel, Repairs and
maintenance, Tyres, Tolls and parking, Driver allowances, Salaries, Insurance, Government and taxes,
Rent and utilities, Communication, Refrigeration servicing, Office and admin, Other.

`expenses`: kind (`expense` | `payable`), expense_date, due_date (payables: required, ≥ date),
category_id, payee (merchant / payee, typed; required for payables), description (the reason),
reference, amount, amount_paid (sum of active payments, kept in step), vehicle_id (→ cost per
truck), order_id (→ cost per trip; its truck is used when none is given), note, recorded_by,
edited_by/at, cancelled_at/by, cancel_reason, receipt_key / receipt_name / receipt_type /
receipt_size (the receipt file; null when none).

`expense_payments`: expense_id, payment_date (≥ the record's date), amount (active payments never
exceed the amount), account_id (active when chosen), reference, note, recorded_by, cancel fields.

`account_transfers`: transfer_date, from / to account (different, both active), amount, reference,
note, recorded_by, cancel fields.

## Worked-out values
- **Status:** `cancelled`; else `paid` (paid = amount); else `overdue` (due before today; a record
  without a due date is due on its own date); else `partly_paid` (paid > 0) or `unpaid`.
- **Paid through:** the accounts of a record's active payments ("Cash box").
- **Account balance** = opening + sales into it + transfers in + funds added − payments from it −
  transfers out − funds withdrawn (active records only).
- **Statement:** every active movement of an account, newest first, each with the balance after it
  and who recorded it.
- **Payables aging** (open balances by days past due): not yet due, 1–30, 31–60, 61–90, over 90.

## Endpoints (`/api/v1/ops/finance`, tag `ops-finance`, admin + accountant)
| method | path | notes |
|---|---|---|
| GET | `/accounts` | `include_inactive`; each with money_in, money_out, balance; `unassigned_sales` per method |
| POST / PATCH | `/accounts`, `/accounts/{id}` | 409 `account_exists`, `account_code_exists` |
| DELETE | `/accounts/{id}` | 204; 409 `account_in_use` once money moved through it |
| POST | `/accounts/{id}/funds` | {direction, amount, adjustment_date, reference?, note?} → 201 |
| POST | `/account-adjustments/{id}/cancel` | {reason} |
| GET | `/accounts/{id}/transactions` | page, limit + the filters below → {account, items, total, page, limit, money_in, money_out}; each line has the account's balance after it |
| GET | `/transactions` | every account's lines (or `account_id`'s), newest first: `from`, `to`, `kind` (repeatable: sale, expense, payable_payment, transfer_in, transfer_out, add, withdraw), `direction` (in / out), `q` (description, reference, account, who) → page + `money_in`, `money_out` for the whole filter. A transfer is two lines (out of one account, into the other) |
| POST | `/accounts/{id}/assign-sales` | {payment_method} → {assigned, amount} |
| GET / POST / PATCH | `/expense-categories[/{id}]` | with `expenses_count`; 409 `category_exists` |
| GET | `/expenses` | `kind`, `from`, `to`, `due_from`, `due_to`, `category_id`, `vehicle_id`, `order_id`, `account_id`, `status` (repeatable; default all but cancelled), `q` (reason, payee, reference) → page + total_amount, total_paid, total_balance. Expenses newest first, payables soonest due first |
| POST | `/expenses` | expense: `account_id` required; payable: `payee`, `due_date` required → 201 |
| GET / PATCH | `/expenses/{id}` | correcting an expense's amount or date moves its payment with it; a payable's amount never below what is paid (`amount_below_paid`) |
| POST | `/expenses/{id}/cancel` | {reason}; payable with payments → 422 `has_payments` |
| POST | `/expenses/{id}/payments` | payables only (`not_payable`); 422 `overpayment` |
| PUT | `/expenses/{id}/receipt` | the file is the request body (no form); `X-File-Name` header (URL-encoded) → `ExpenseDetail`; 422 `file_too_large`, `file_type_not_allowed`, `expense_cancelled` |
| GET | `/expenses/{id}/receipt` | the file (inline, `no-store`); 404 when none |
| DELETE | `/expenses/{id}/receipt` | removes the file → `ExpenseDetail` |
| POST | `/expense-payments/{id}/cancel` | payable payments (`cancel_the_expense` for an expense's) |
| GET / POST | `/transfers`, POST `/transfers/{id}/cancel` | |
| GET | `/summary` | `from`, `to` (default this month): `spent` + `records` (expenses and payables dated in the period), `paid_out` (payments in the period), by category / truck (amount, count), by month (spent, paid out), top 5 payees (names compared ignoring case), `due_soon` (open payables due in the next 14 days), payables aging, each account's balance with money in / out in the period. No income, no profit |

Errors: 403 other roles, 404 unknown ids, 409 duplicates and `already_cancelled`, 422 rules.

Test data: `tasks.py seed-finance` (app/seed_finance.py) adds accounts TEST-CASH / TEST-MOMO /
TEST-BANK and 5 records noted "Test data (seed-finance)" through this service; `--remove` deletes
them with every transfer and funds movement on a test account (422 `test_account_in_use` if a real
payment or a sale uses a test account).

## Acceptance criteria
- [x] Dispatchers get 403 everywhere; admin and accountant can use everything.
- [x] An expense needs the account it was paid through, lowers that account, shows "paid through".
- [x] A payable needs a payee and a due date; part payments → `partly_paid`, then `paid`; no overpaying.
- [x] A payable past its due date is `overdue`, filterable, and in the aging.
- [x] Cancelling an expense or a payment puts the money back; cancelled records count nowhere.
- [x] Funds added / withdrawn change the balance; cancelling one undoes it.
- [x] The statement lists sales, expenses, transfers and funds with the running balance; the
  Transactions list shows every account's lines, filtered by date, type, direction, account and text.
- [x] An account can be deleted only while no money has moved through it.
- [x] Codes and names of accounts, and category names, are unique ignoring case.
- [x] A receipt (≤ 3 MB, PDF / JPEG / PNG / WebP by content) can be added, viewed, replaced and
  removed; other files and bigger ones are refused; the statement shows who recorded each line.
- [x] The summary has no income or profit: spent, paid out, by category / truck / month / payee,
  due soon, aging and account activity for the period.
