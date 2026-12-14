# Architecture

## Shape

```
Browser ──HTTPS──► FastAPI (Jinja2 + server-rendered HTML, no client framework)
                     │
                     ├── services.py  (onboarding, pay-ins, webhooks, split execution)
                     ├── ledger.py    (double-entry engine, balances, trial balance)
                     ├── splits.py    (pure allocation maths, no I/O)
                     ├── providers/paystack.py  (sandbox adapter)
                     ├── providers/kyc.py       (Dojah sandbox adapter)
                     └── SQLAlchemy ──► Postgres (deployed) / SQLite (local, tests)
                     │
                     └── Paystack sandbox (charge, webhook, transfers)
```

Server-rendered HTML keeps the attack surface small and means the financial paths are
the same code the tests exercise. There is no separate SPA to drift out of sync.

## Data model

| Table | Purpose |
|---|---|
| `users` | identity, role, email-verification state, KYC state |
| `wallets` | one or more per user; each maps to a ledger liability account `WALLET-<id>` |
| `beneficiaries` | external accounts, provider recipient code |
| `split_rules` | ordered rules: `fixed` (kobo) or `percent` (basis points), wallet or beneficiary target |
| `payins` | one salary collection attempt: our reference, provider reference, virtual account, status |
| `split_runs` | one per pay-in (unique constraint), totals, status, trigger |
| `allocations` | one per rule per run, with per-leg status and provider reference |
| `ledger_accounts` / `ledger_entries` / `ledger_lines` | the books |
| `webhook_events` | raw provider callbacks, signature verdict, processing outcome |
| `idempotency_keys` | reserved for caller-supplied keys on mutating APIs |
| `notifications` | outbox with delivery status |
| `audit_logs` | actor, action, entity, metadata |

## Ledger

Accounts: `SYS-CASH-PAYSTACK` (asset), `WALLET-<id>` (liability), `BEN-<id>`
(liability, payable to a beneficiary), plus fee/equity accounts.

| Event | Debit | Credit |
|---|---|---|
| Salary pay-in confirmed | `SYS-CASH-PAYSTACK` | `WALLET-main` |
| Split to wallet | `WALLET-main` | `WALLET-target` |
| Split to beneficiary (earmark) | `WALLET-main` | `BEN-<id>` |
| Transfer settled | `BEN-<id>` | `SYS-CASH-PAYSTACK` |

Invariants enforced in `ledger.post()`: at least two lines, positive integer amounts,
debits equal credits, unique reference. Balances are always aggregated from lines, never
stored. `ledger.trial_balance()` re-derives every entry and asserts global balance; the
admin console shows the result.

Because the earmark and the settlement are separate entries, a failed payout leaves the
money correctly owed to the beneficiary instead of vanishing or silently returning to the
customer. The UI shows the failed leg with the provider's own message and a retry button.

## Split maths

`plan_split(gross, rules, primary_wallet_id)` is pure: no database, no clock, no I/O.

1. Fixed rules are applied in position order. A fixed amount larger than what remains is
   a hard error, not a silent partial.
2. Percentages apply to what is left after fixed amounts, in basis points. A total above
   100% is rejected.
3. Each percentage is floored, then the shortfall is distributed one kobo at a time by
   largest remainder (ties by position), so the sum is exact and deterministic.
4. Whatever is left over stays in the primary wallet and is reported as
   `unallocated_amount` on the run.

`sum(allocations) + unallocated == pay-in amount` is asserted in tests, including a
1-kobo salary and 33.33% x 3.

## Idempotency

Three independent layers:

1. `webhook_events.event_id` is unique (`event:data.id`), so a replayed callback is
   recorded once and marked `duplicate`.
2. `confirm_payin()` returns early if the pay-in is already `confirmed`, so even a new
   event id cannot credit twice.
3. `ledger_entries.reference` is unique (`PAYIN-<ref>`, `RUN-<id>-A<alloc>-<suffix>`), so
   a duplicate posting raises instead of double-spending.

`split_runs.payin_id` is unique, so a pay-in can never produce two runs.

## Execution

Confirmation creates the run and, when `AUTO_EXECUTE_SPLITS` is on, executes it inline.
"Run now" re-executes an existing run; already-settled allocations are skipped by
`(rule_id, amount)` identity. Failed beneficiary legs can be retried individually.
