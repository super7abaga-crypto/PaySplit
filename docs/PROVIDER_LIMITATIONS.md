# Provider limitations (verified 14 December 2026)

These are not assumptions. Each line is the provider's own response, captured in
[`live_probe_output.txt`](live_probe_output.txt).

## Paystack sandbox

| Capability | Result | Consequence for PaySplit |
|---|---|---|
| `GET /balance` | 200, NGN balance 0 | Sandbox reachable with the configured test key |
| `GET /bank?currency=NGN` | 300 banks | Beneficiary bank list is real |
| `POST /charge` with `bank_transfer` | 200, `pending_bank_transfer`, account `1260251640` at "Test Bank" | Salary collection works: each pay-in gets a real single-use virtual account |
| `GET /transaction/verify/{ref}` | `ongoing`, amount 250000 NGN | The charge is a real provider record, not a local mock |
| `GET /dedicated_account` | **`feature_unavailable`** — "Dedicated NUBAN is not available for your business" | A permanent dedicated salary account number cannot be issued on this sandbox business. PaySplit uses per-pay-in virtual accounts instead, and the admin console states this explicitly |
| `POST /transferrecipient` | **`invalid_bank_code` / "Cannot resolve account" / "We can't make the transfer to this recipient at the moment"** | Beneficiary payout legs fail honestly. The money stays earmarked as a beneficiary payable in the ledger, the run reports `partial`/`failed`, and the UI shows the provider message with a retry action |

### What this means

The full money path is exercised end to end up to the provider boundary:

- salary collection and pay-in confirmation: real provider objects
- wallet splits: fully working, ledger-backed
- beneficiary payouts: attempted against the real sandbox, failing with the provider's
  message, handled correctly rather than faked

To lift the two limits, Paystack must enable Dedicated NUBAN and Transfers for the
business (their own `nextStep` says to email support@paystack.com). No code change is
needed: `providers/paystack.py` already implements both calls.

## KYC / liveness (Dojah sandbox)

`DOJAH_APP_ID` and `DOJAH_SECRET_KEY` are not available in this environment, so no
automated BVN or liveness check could run. The adapter is complete
(`providers/kyc.py`: `/api/v1/kyc/bvn/basic`, `/api/v1/kyc/liveness`) and returns
`provider_not_configured` rather than a fake success. Until credentials exist, an
operator can record a **manual review**, stored as `kyc_provider = "manual_review"` with
the reviewer and note, and displayed as such.

## Email

No SMTP provider is configured. Verification and receipt emails are written to the
`notifications` table with status `no_provider`, and the verification link is shown once
in the UI so the flow remains completable. Nothing claims an email was delivered.

## Database

The Neon host previously present in the environment no longer resolves. A Render
Postgres instance (`paysplit-db`, free plan) was provisioned for this submission, but the
Render API available here does not expose its connection string (`connectionInfo` is
absent for free databases), so it could not be wired without the dashboard password.
The deployed demo therefore runs SQLite on the free web instance: fully functional, but
the file is ephemeral and resets on redeploy. `DATABASE_URL` accepts any SQLAlchemy URL,
so pointing it at Postgres is a one-variable change once credentials exist. Tests and
local development also use SQLite.
