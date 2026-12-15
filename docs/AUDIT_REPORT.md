# Phase 1 audit — PaySplit

**Date:** 15 December 2026
**Auditor:** agent (independent read of source, configuration and live application)
**Scope baseline:** the twelve must-have requirements from the delivery directive. No separate
PRD or project-scope document exists in the repository, the workspace or the shared drive, so
those twelve requirements are the scope of record. This gap is itself a finding.
**Method:** read `README.md`, `docs/ACCEPTANCE_REPORT.md`, `docs/production_verification.txt`,
`docs/live_probe_output.txt`; then read the source (`app/*.py`, templates, tests); then probed
the live service and the Render configuration directly. Claims below were re-tested, not
inherited from earlier reports.

---

## 1. Genuinely implemented and verified

| Area | Evidence |
|---|---|
| Password auth (scrypt, per-password salt, constant-time compare) | `app/security.py`; login/logout exercised live |
| Signed HTTP-only session cookie | Live `Set-Cookie` shows `HttpOnly; Secure; SameSite=lax; Max-Age=43200` |
| CSRF on every state-changing form | Live `POST /admin/users/1/kyc` without token → **400** |
| Role separation | Live: anonymous `/admin` → 303 login; customer session `/admin` → **403** |
| Cross-user object isolation | Live: customer fetching another reference → **404** |
| Webhook HMAC-SHA512 verification | Live: unsigned and bad-signature payloads both `signature_valid: false`, `processed: false` |
| Webhook de-duplication | `webhook_events.event_id` unique; test `test_replayed_event_is_marked_duplicate_and_credits_once` |
| Idempotent crediting | `confirm_payin` early-returns when confirmed; unique ledger reference `PAYIN-<ref>` |
| Double-entry ledger, derived balances, trial balance | 30 tests pass; live admin ledger shows debits == credits |
| Split engine (fixed then percent, basis points, largest remainder) | 11 split tests incl. 1 kobo and 33.33%×3 |
| Wallets, beneficiaries, rules, pay-ins, runs, statement, receipt pages | Rendered live, HTTP 200 |
| Real Paystack sandbox charge creation | Live pay-in produced provider account `1231259783` / `1260616096` |
| Failed-payout accounting (earmark retained, no false success) | `test_beneficiary_payout_failure_keeps_books_correct` |

Test suite: **30 passed** (`pytest -q`), no network required.

## 2. Works only in simulation

- **Pay-in confirmation.** The provider is real up to the charge; the *confirmation* step on
  the live demo is the app's own simulated callback, because no bank transfer can be made to
  the sandbox account. Every such entry is flagged `simulated = true` and labelled in the UI.
- **Seeded demo cycle.** The 8,500 NGN pay-in visible on the live demo is seeded and simulated.
- **Beneficiary payouts.** Attempted against the real sandbox and rejected by the provider;
  no payout has ever succeeded in this environment.

## 3. Blocked by provider limitations (re-verified today)

| Item | Provider response | Consequence |
|---|---|---|
| Dedicated NUBAN | `feature_unavailable` — "Dedicated NUBAN is not available for your business" | No permanent salary account; per-pay-in virtual accounts are used instead |
| Transfer recipients | "We can't make the transfer to this recipient at the moment" | Payout legs fail honestly; funds stay earmarked as payables |
| Dojah KYC/liveness | No `DOJAH_APP_ID` / `DOJAH_SECRET_KEY` present | Adapter complete, returns `provider_not_configured`; only operator manual review is possible |
| Email delivery | No SMTP host configured | Notifications stored as `no_provider`; verification link shown once in the UI |

Dojah onboarding (investigated): a free Dojah dashboard account is required; the sandbox
issues an **App ID** and **Secret Key**, which are exactly the two variables the existing
adapter reads. Their published Python SDK also documents `POST /api/v1/ml/liveness` alongside
`/api/v1/kyc/bvn/basic`. Signup and test-data availability must be confirmed at the dashboard
before any KYC claim is made; the adapter needs no code change either way.

## 4. Unsafe or unreliable — findings

### Critical

1. **Previously disclosed credentials are still active on production.** Both the operator and
   demo logins succeed today (verified: 303 to `/admin` and `/dashboard`). The demo passwords
   are published in `README.md`, `docs/ACCEPTANCE_REPORT.md` and `scripts_verify_prod.py`.
2. **A customer can credit their own wallet without money arriving.**
   `POST /payins/{reference}/simulate` authorises on `payin.user_id == user.id`, so the paying
   customer can confirm their own pending pay-in. Verified locally end to end: a customer with
   no provider transaction moved their wallet from 0 to **500,000 kobo** and produced a
   `completed` split run. The ledger stays internally balanced, which makes this worse: the
   books look correct while the cash asset is fictitious. The only gate is the environment
   flag `SANDBOX_SIMULATION_ENABLED`, which is **true in production**.
3. **Financial history is not durable.** The production service runs SQLite on an ephemeral
   free instance. Verified: the two pay-ins created during last night's production
   verification (`PS-4d305a…`, `PS-6591197…`) now return **404**; only freshly seeded data
   remains. Any wallet, ledger entry or receipt created by a user disappears on restart,
   spin-down or redeploy.

### High

4. **No login rate limiting or lockout.** Five consecutive failed logins were all processed
   normally; there is no counter, delay, CAPTCHA or lockout anywhere in `app/`.
5. **Demo seeding is enabled in production** (`SEED_DEMO=true`, `SEED_DEMO_FLOW=true`), so a
   restart recreates accounts with published passwords and a simulated pay-in.
6. **No session revocation.** 12-hour fixed expiry, no server-side session store, no
   logout-all, no cutoff. Changing a password does not invalidate existing cookies.
7. **No migration or backup mechanism.** Schema is created with `create_all`; there is no
   Alembic history, no dump/restore path, and no way to export the live database from the
   free instance (no shell access).
8. **No reversal mechanism.** Ledger kinds are limited to pay-in, wallet split, beneficiary
   earmark and settlement. There is no reversal or correction entry type, so a wrong
   allocation can only be fixed by new compensating entries written by hand.

### Medium

9. **Money is parsed through `float()`** at the HTTP boundary (`app/main.py`). The ledger and
   split engine are integer-only, but inputs like `12.345` are rounded through binary floating
   point first. `nan`/`inf` inputs are caught and reported, not crashed, but the parsing path
   should be `Decimal`.
10. **A `partial` run can gain new legs on re-execution.** Completed runs are immutable
    (verified: editing a rule and pressing Run now changes nothing), but a partial run is
    re-planned from live rules, and the skip test is `(rule_id, amount)`, so an edited rule
    amount would post an additional allocation for the same pay-in.
11. **Webhook replay window.** De-duplication is by event id only; there is no timestamp
    tolerance, and invalid signatures return HTTP 200 (recorded, not applied).
12. **Verification tokens in plaintext.** The token is hashed in `users`, but the full link is
    stored in `notifications.body` and rendered in the `POST /register` response when SMTP is
    absent. Acceptable as a labelled fallback, not acceptable as a permanent production path.
13. **No security headers** (CSP, HSTS, X-Frame-Options, Referrer-Policy) and **no audit of
    login attempts**.
14. **Single free instance**: cold starts of ~30s, no redundancy, no restart alerting.

## 5. Still missing from the original twelve requirements

| Requirement | Status |
|---|---|
| Automated KYC and liveness | Blocked (no credentials). Manual review only, correctly labelled `manual_review` |
| Dedicated salary collection account | Blocked by Paystack; per-pay-in virtual accounts working |
| Beneficiary payouts | Blocked by Paystack sandbox; failure handling correct |
| Email delivery | Blocked; outbox only |
| Reversals recorded as ledger entries | **Not implemented** |
| Statement/receipt as downloadable PDF | HTML with print-to-PDF only |
| Demo recording | **Not produced** |
| Requirement-by-requirement acceptance report | Present but optimistic on persistence; corrected by this audit |

## 6. Corrections to earlier reports

- `docs/ACCEPTANCE_REPORT.md` states Postgres "is a one-variable switch" and the demo "runs
  SQLite". The second half is true; the first was untested at the time. It is now verified
  that the Render API **does** expose the connection string at
  `/v1/postgres/{id}/connection-info`, so Phase 3 is feasible without any credential guessing.
- `docs/production_verification.txt` records 15/15 passes. Those checks were real, but two of
  the records they created no longer exist, which is finding 3 above.
- `docs/SECURITY.md` lists "no rate limiting" as a known gap; this audit confirms it is
  absent and elevates it, together with the self-confirmation hole, which the security notes
  did not mention at all.

## 7. Phase plan and approval gate

| Phase | Work | Deploy needed |
|---|---|---|
| 2 | Rotate operator and demo passwords, disable demo seeding in production, restrict simulation to operators, add login rate limiting, security headers, password-change-invalidates-session | **Yes** (one deploy) |
| 3 | Wire `DATABASE_URL` to the provisioned Render Postgres, add Alembic baseline, seed idempotently, verify restart durability | **Yes** (same deploy) |
| 4 | Decimal money parsing, freeze run plans after first execution, reversal entries, concurrency test, trial-balance evidence | Yes, with tests |
| 5 | Dojah credentials if supplied; SMTP provider if supplied; keep Paystack behaviour unchanged | No code change required for either |
| 6 | Full live journey, desktop and mobile, screenshots, evidence file | No |
| 7 | Documentation rewrite, tool-choice writeup, acceptance report, demo plan | No |

Per the change-control directive, nothing is merged to `main` or deployed until the changes
and their test evidence are presented for approval. This audit changes documentation only,
on branch `hardening/phase1-audit`.
