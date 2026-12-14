# Acceptance report

**Submission:** PaySplit — salary splitting for Nigerian workers
**Deadline:** 15 December 2026, 00:00 WAT
**Prepared:** 14 December 2026, ~23:45 WAT
**Live:** https://paysplit-a09j.onrender.com
**Repository:** https://github.com/super7abaga-crypto/PaySplit
**Mode:** Paystack sandbox only. No real money moved at any point.

## Requirement status

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1 | Real authentication and email verification | **Done** | scrypt password hashing, signed HTTP-only sessions, CSRF on every form, hashed single-use verification tokens with 24h expiry. `tests/test_flows.py::test_full_customer_journey` registers, verifies, signs in |
| 2 | Nigeria KYC and liveness through a real sandbox | **Blocked on credentials** | Dojah sandbox adapter implemented (`providers/kyc.py`, BVN + liveness endpoints). `DOJAH_APP_ID` / `DOJAH_SECRET_KEY` are absent, so the app returns `provider_not_configured` instead of a fake pass. Operator manual review is available and stored as `manual_review` |
| 3 | Dedicated salary collection account via verified provider sandbox | **Partial** | Paystack refuses Dedicated NUBAN for this business (`feature_unavailable`). Working substitute: a real per-pay-in virtual account from `POST /charge` (bank transfer). Verified live: account `1260251640`, "Test Bank", transaction verify returns `ongoing` |
| 4 | Salary pay-in confirmation and webhook handling | **Done** | `POST /webhooks/paystack` with HMAC-SHA512 verification, event de-duplication, idempotent crediting. 7 webhook tests including invalid signature, replay, unknown reference |
| 5 | Wallets and beneficiaries | **Done** | Multi-wallet per user, balances derived from ledger; beneficiary CRUD with provider account resolution |
| 6 | Correct fixed and percentage split engine | **Done** | Fixed first, then percentages of the remainder; basis points; largest-remainder rounding; overflow and >100% rejected. 11 split tests including 1-kobo and 33.33%×3 |
| 7 | Double-entry ledger and idempotency | **Done** | Balanced-entry enforcement, unique references, append-only, derived balances, trial balance. Duplicate posting raises; replayed webhook and duplicate event id both credit once |
| 8 | Manual Run Now and automatic execution | **Done** | Auto-execution on confirmation, `Run now` re-execution, per-leg retry for failed beneficiary payouts |
| 9 | Customer dashboard and transaction history | **Done** | `/dashboard`, `/wallets`, `/statement` (running balance), `/payins`, `/runs` |
| 10 | Admin dashboard and test pay-in | **Done** | `/admin` (users, KYC, pay-ins, ledger integrity, webhook log), test pay-in creates a real sandbox charge |
| 11 | Receipts, statements and essential notifications | **Partial** | Receipts and statements render and print to PDF. Notifications are written to an outbox; delivery needs SMTP credentials, which are absent, so they are stored with status `no_provider` and nothing claims they were sent |
| 12 | Automated tests, deployment and documentation | **Done** | 30 tests passing; live on Render; README, architecture, security, provider-limitation docs |

## Verification performed

- `pytest -q` → **30 passed** (ledger invariants, split maths, webhook security, idempotency, end-to-end customer journey, failed-payout accounting)
- `scripts_live_probe.py` → real Paystack sandbox calls; output in `docs/live_probe_output.txt`
- `scripts_verify_prod.py` → deployed instance: login, dashboards, ledger balance, live charge creation, confirmation, automatic split. Output in `docs/production_verification.txt`

## What is not finished, and why

1. **Automated KYC/liveness.** No Dojah sandbox credentials exist in this environment. Free signup is possible, and the adapter is complete: adding `DOJAH_APP_ID` and `DOJAH_SECRET_KEY` activates it with no code change. Until then identity is only verified by explicit operator review, labelled as such.
2. **Permanent dedicated salary account.** Paystack's own response blocks Dedicated NUBAN for this business. Per-pay-in virtual accounts are real and working; a permanent account number needs Paystack to enable the feature.
3. **Beneficiary payouts.** Paystack rejects transfer recipients on this sandbox business. Payout legs fail with the provider's message, the money stays earmarked as a beneficiary payable, the run reports `failed`/`partial`, and retry is available. This is handled correctly rather than faked.
4. **Email delivery.** No SMTP provider, so verification and receipt emails are queued, not sent; the verification link is surfaced once in the UI so the flow is completable.
5. **Postgres in production.** A free Render Postgres was provisioned, but its connection string is not exposed by the API available here. The demo runs SQLite on an ephemeral instance; `DATABASE_URL` switches to Postgres in one variable.

None of the above is reported as complete. Every simulated financial event carries `simulated = true` in the database, is flagged in the ledger memo, and is labelled in the UI.

## Demo access

- Operator: `ops@paysplit.ng` / `AdminPass123!`
- Customer: `demo@paysplit.ng` / `DemoPass123!`

Both are seeded demo accounts. Change the admin password before any real deployment.
