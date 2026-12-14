# PaySplit

Salary splitting for Nigerian workers. When a salary pay-in is confirmed, PaySplit
distributes it into the customer's wallets and pays beneficiaries, recording every kobo
in a double-entry ledger.

**Live demo:** https://paysplit-a09j.onrender.com

**Status: sandbox only.** Paystack test keys, no real money moves, and everything
simulated is labelled simulated in the database, the ledger and the UI.

## What it does

| Area | Implementation |
|---|---|
| Auth | Email + password (scrypt, per-password salt), signed HTTP-only session cookies, CSRF on every form, email verification with single-use hashed tokens (24h) |
| KYC | Dojah sandbox adapter for BVN + liveness; honest `provider_not_configured` state when credentials are absent; operator manual review recorded as `manual_review`, never as a provider result |
| Salary collection | Paystack sandbox `POST /charge` (bank transfer) issues a real single-use virtual account per pay-in |
| Pay-in confirmation | `POST /webhooks/paystack` with HMAC-SHA512 signature verification, event de-duplication, idempotent crediting |
| Wallets | Multi-wallet per customer, balances derived from ledger lines only |
| Beneficiaries | Bank + account, resolved against the provider, provider recipient code stored |
| Split engine | Fixed amounts first (in order), then percentages of the remainder; basis points, integer kobo, largest-remainder rounding; total always reconciles |
| Ledger | Append-only journal, balanced entries enforced in code, unique references, trial balance |
| Execution | Automatic on pay-in confirmation, plus manual "Run now"; per-leg retry |
| Dashboards | Customer: balances, rules, pay-ins, runs, statement, receipts. Admin: users, KYC review, pay-ins, ledger integrity, webhook log, test pay-in |
| Notifications | Outbox table + SMTP sender when configured; otherwise stored with status `no_provider` and shown in the UI |
| Tests | 30 pytest tests over ledger invariants, split maths, webhook security, idempotency and end-to-end flows |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export SECRET_KEY=change-me
export PAYSTACK_SECRET_KEY=sk_test_xxx
export PAYSTACK_PUBLIC_KEY=pk_test_xxx
uvicorn app.main:app --reload
```

Open http://localhost:8000. A demo customer is seeded when `SEED_DEMO=true`
(default outside production). The operator console is at `/admin`.

Environment variables are documented in `.env.example`. `DATABASE_URL` accepts any
SQLAlchemy URL; SQLite is the default and is what the deployed demo currently uses
(ephemeral free instance). Postgres is a one-variable switch.

## Demo walkthrough (5 minutes)

1. Sign in as `admin@paysplit.test` / `AdminPass123!` (change this on a real deployment).
2. `/admin/users` shows the demo worker; KYC state and manual review live here.
3. `/admin/payins` → create a sandbox pay-in for the verified user. Paystack returns a
   real test account number for that exact amount.
4. Open the pay-in and press **Simulate sandbox confirmation**. This runs the same
   confirmation path a signed webhook would, posts the ledger entry flagged
   `simulated=true`, and executes the split run automatically.
5. Sign in as `demo@paysplit.test` / `DemoPass123!` to see the split, the statement and
   the receipt.

## Tests

```bash
pytest -q          # 30 tests, no network required
python scripts_live_probe.py   # optional: hits the real Paystack sandbox
```

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — components, data model, money flow
- [`docs/SECURITY.md`](docs/SECURITY.md) — controls, threat notes, what is not done
- [`docs/PROVIDER_LIMITATIONS.md`](docs/PROVIDER_LIMITATIONS.md) — verified provider limits and evidence
- [`docs/ACCEPTANCE_REPORT.md`](docs/ACCEPTANCE_REPORT.md) — requirement-by-requirement status
