# Security notes

## Implemented

- **Passwords:** scrypt (n=2^14, r=8, p=1) with a 16-byte random salt per password,
  constant-time comparison, minimum length 8. Stored as `scrypt$n$r$p$salt$hash`.
- **Sessions:** itsdangerous HMAC-signed cookie, HTTP-only, SameSite=Lax, `Secure` when
  `APP_ENV=production`, 12-hour max age. Session payload carries a CSRF token.
- **CSRF:** every state-changing form posts a hidden token compared against the session;
  mismatch is a 400.
- **Email verification:** 32-byte URL-safe token, only its SHA-256 hash is stored, 24-hour
  expiry, single use.
- **Webhooks:** HMAC-SHA512 of the raw body compared with `x-paystack-signature` using
  `hmac.compare_digest`. Invalid signatures are stored for forensics but never applied.
- **Live-key guard:** the app refuses to boot with an `sk_live_` key unless
  `ALLOW_LIVE_PAYSTACK=true` is set deliberately.
- **Authorisation:** every customer route scopes queries by `user_id`; admin routes
  require `role == "admin"`. Cross-user access returns 404, not 403, to avoid leaking ids.
- **Money:** integer kobo everywhere; no floats in the ledger or the split engine.
- **SQL injection:** parameterised SQLAlchemy Core/ORM throughout; no string-built SQL.
- **Audit:** pay-in confirmation, split execution, KYC decisions and manual reviews are
  written to `audit_logs` with actor.
- **Secrets:** environment only. `.env` is gitignored; `.env.example` documents names.

## Known gaps (deliberate, documented rather than hidden)

- No rate limiting or login throttling. A production deployment needs it at the edge.
- No 2FA, no password reset flow, no session revocation list.
- No encryption at rest for BVN-adjacent fields; only the last four digits are stored.
- Email delivery depends on SMTP credentials; without them the outbox records
  `no_provider` and the verification link is shown once in the UI instead.
- `idempotency_keys` exists for caller-supplied keys on the JSON API, but the HTML forms
  rely on the ledger reference uniqueness rather than a client key.
- The deployed demo runs on a free instance with an ephemeral SQLite file, so data
  resets on redeploy. Production needs a managed Postgres via `DATABASE_URL`.
