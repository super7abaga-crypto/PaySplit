"""Application services: onboarding, pay-ins, webhooks, split execution, receipts."""
from __future__ import annotations

import logging
import re
import smtplib
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import ledger, splits
from .config import settings
from .models import (
    Allocation, AuditLog, Beneficiary, IdempotencyKey, LedgerEntry, LedgerLine, Notification,
    PayIn, SplitRule, SplitRun, User, Wallet, WebhookEvent, utcnow,
)
from .providers import kyc as kyc_provider
from .providers import paystack
from .providers.paystack import ProviderError
from .security import (
    hash_password, new_verification_token, verification_expiry, verify_password,
)

log = logging.getLogger("paysplit")


# --------------------------------------------------------------------------- audit
def audit(db: Session, actor_id: int | None, action: str, entity: str | None = None,
          entity_id=None, meta: dict | None = None) -> None:
    db.add(AuditLog(actor_user_id=actor_id, action=action, entity=entity,
                    entity_id=str(entity_id) if entity_id is not None else None, meta=meta))


# ---------------------------------------------------------------------- notifications
def send_notification(db: Session, user: User | None, recipient: str, subject: str, body: str) -> Notification:
    note = Notification(user_id=user.id if user else None, channel="email",
                        recipient=recipient, subject=subject, body=body)
    db.add(note)
    db.flush()

    if not settings.smtp_host:
        note.status = "no_provider"
        note.error = "No email provider configured (SMTP_HOST unset); message stored, not delivered."
        return note

    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            if settings.smtp_starttls:
                smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
        note.status = "sent"
        note.sent_at = utcnow()
    except Exception as exc:  # delivery failure is recorded, never swallowed
        note.status = "failed"
        note.error = str(exc)[:400]
    return note


# -------------------------------------------------------------------------- onboarding
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def create_user(db: Session, email: str, full_name: str, password: str,
                role: str = "customer", email_verified: bool = False) -> User:
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        # Paystack rejects non-deliverable domains (e.g. .test), so refuse early.
        raise ValueError("Enter a valid email address with a real domain")
    if db.scalar(select(User).where(User.email == email)):
        raise ValueError("An account with that email already exists")

    user = User(email=email, full_name=full_name.strip(), password_hash=hash_password(password),
                role=role, email_verified=email_verified,
                email_verified_at=utcnow() if email_verified else None)
    db.add(user)
    db.flush()

    wallet = Wallet(user_id=user.id, name="Main", kind="main", is_primary=True,
                    account_code=f"WALLET-{uuid.uuid4().hex[:12]}")
    db.add(wallet)
    db.flush()
    ledger.wallet_account(db, wallet)
    return user


def issue_email_verification(db: Session, user: User) -> str:
    raw, hashed = new_verification_token()
    user.verification_token_hash = hashed
    user.verification_expires_at = verification_expiry()
    db.flush()
    link = f"{settings.public_base_url.rstrip('/')}/verify-email?token={raw}"
    send_notification(
        db, user, user.email, "Verify your PaySplit email",
        "Welcome to PaySplit.\n\nConfirm your email address to activate salary splitting:\n"
        f"{link}\n\nThis link expires in 24 hours.",
    )
    return link


def verify_email_token(db: Session, raw_token: str) -> User | None:
    import hashlib
    hashed = hashlib.sha256(raw_token.encode()).hexdigest()
    user = db.scalar(select(User).where(User.verification_token_hash == hashed))
    if not user:
        return None
    expires = user.verification_expires_at
    if expires and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires and expires < datetime.now(timezone.utc):
        return None
    user.email_verified = True
    user.email_verified_at = utcnow()
    user.verification_token_hash = None
    user.verification_expires_at = None
    audit(db, user.id, "email.verified", "user", user.id)
    db.flush()
    return user


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not user.is_active:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def start_kyc(db: Session, user: User, bvn: str, full_name: str, dob: str | None,
              selfie_base64: str | None) -> kyc_provider.KYCResult:
    """Runs the real provider check and records exactly what happened."""
    user.kyc_status = "pending"
    user.kyc_provider = settings.kyc_provider
    user.kyc_full_name = full_name
    user.kyc_dob = dob
    user.bvn_last4 = bvn[-4:] if bvn else None

    bvn_result = kyc_provider.verify_bvn(bvn, full_name, dob)
    live_result = kyc_provider.KYCResult(status="pending", detail="No selfie supplied")
    if selfie_base64:
        live_result = kyc_provider.verify_liveness(selfie_base64)

    if bvn_result.status == "provider_not_configured":
        user.kyc_status = "unverified"
        user.kyc_detail = bvn_result.detail
        user.kyc_checked_at = utcnow()
        db.flush()
        return bvn_result

    if bvn_result.ok and (live_result.ok or not selfie_base64):
        user.kyc_status = "verified"
    else:
        user.kyc_status = "rejected"

    user.kyc_reference = bvn_result.reference
    user.kyc_detail = f"BVN: {bvn_result.detail} | Liveness: {live_result.detail}"
    user.kyc_checked_at = utcnow()
    audit(db, user.id, "kyc.checked", "user", user.id,
          {"status": user.kyc_status, "provider": settings.kyc_provider})
    db.flush()
    return bvn_result if not bvn_result.ok else live_result


def manual_kyc_review(db: Session, user: User, admin_id: int, approved: bool, note: str) -> None:
    """Human review by an operator. Explicitly not an automated provider result."""
    user.kyc_status = "verified" if approved else "rejected"
    user.kyc_provider = "manual_review"
    user.kyc_detail = f"Manually reviewed by admin #{admin_id}: {note}"[:400]
    user.kyc_checked_at = utcnow()
    audit(db, admin_id, "kyc.manual_review", "user", user.id, {"approved": approved, "note": note})
    db.flush()


# ------------------------------------------------------------------------------- wallets
def get_primary_wallet(db: Session, user: User) -> Wallet:
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id, Wallet.is_primary.is_(True)))
    if wallet:
        return wallet
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id).order_by(Wallet.id))
    if wallet:
        wallet.is_primary = True
        db.flush()
        return wallet
    wallet = Wallet(user_id=user.id, name="Main", kind="main", is_primary=True,
                    account_code=f"WALLET-{uuid.uuid4().hex[:12]}")
    db.add(wallet)
    db.flush()
    ledger.wallet_account(db, wallet)
    return wallet


def create_wallet(db: Session, user: User, name: str, kind: str = "savings") -> Wallet:
    wallet = Wallet(user_id=user.id, name=name.strip()[:64], kind=kind,
                    account_code=f"WALLET-{uuid.uuid4().hex[:12]}")
    db.add(wallet)
    db.flush()
    ledger.wallet_account(db, wallet)
    return wallet


# ------------------------------------------------------------------------- beneficiaries
def add_beneficiary(db: Session, user: User, name: str, account_number: str,
                    bank_code: str, bank_name: str) -> Beneficiary:
    ben = Beneficiary(user_id=user.id, name=name.strip(), account_number=account_number.strip(),
                      bank_code=bank_code, bank_name=bank_name)
    try:
        resolved = paystack.resolve_account(ben.account_number, ben.bank_code)
        ben.name = resolved.get("account_name") or ben.name
        ben.resolution_status = "resolved"
    except ProviderError as exc:
        ben.resolution_status = "unresolved"
        ben.resolution_status = "unresolved"
        ben.__dict__["resolution_error"] = exc.message
    db.add(ben)
    db.flush()
    ledger.beneficiary_account(db, ben)
    return ben


# ----------------------------------------------------------------------------- pay-ins
def create_payin(db: Session, user: User, amount_kobo: int) -> PayIn:
    if amount_kobo < 10_000:
        raise ValueError("Minimum salary pay-in is NGN 100.00")
    if not user.email_verified:
        raise ValueError("Verify your email address before collecting salary")
    if user.kyc_status != "verified":
        raise ValueError("Complete KYC verification before collecting salary")

    reference = f"PS-{uuid.uuid4().hex[:20]}"
    payin = PayIn(user_id=user.id, reference=reference, amount=amount_kobo, status="pending")
    db.add(payin)
    db.flush()

    expires = datetime.now(timezone.utc) + timedelta(hours=6)
    try:
        data = paystack.initialize_bank_transfer_charge(user.email, amount_kobo, reference, expires)
        payin.provider_reference = data.get("reference") or reference
        payin.account_number = data.get("account_number")
        payin.account_name = data.get("account_name")
        payin.bank_name = (data.get("bank") or {}).get("name")
        payin.account_expires_at = expires
        payin.channel = data.get("status") or "pending_bank_transfer"
    except ProviderError as exc:
        payin.status = "failed"
        payin.provider_error = exc.message
        audit(db, user.id, "payin.provider_error", "payin", payin.id, {"error": exc.message})
    db.flush()
    return payin


def confirm_payin(db: Session, payin: PayIn, *, provider_amount: int | None = None,
                  channel: str | None = None, simulated: bool = False,
                  provider_reference: str | None = None) -> SplitRun | None:
    """Idempotent: crediting an already-confirmed pay-in is a no-op."""
    if payin.status == "confirmed":
        return db.scalar(select(SplitRun).where(SplitRun.payin_id == payin.id))

    credited = provider_amount if provider_amount is not None else payin.amount
    if credited <= 0:
        raise ValueError("Credited amount must be positive")

    wallet = get_primary_wallet(db, payin.user)
    wallet_acct = ledger.wallet_account(db, wallet)

    ledger.post(
        db,
        reference=f"PAYIN-{payin.reference}",
        kind="salary_payin",
        memo=f"Salary pay-in {payin.reference}" + (" (sandbox simulated)" if simulated else ""),
        postings=[
            ledger.Posting("SYS-CASH-PAYSTACK", "debit", credited),
            ledger.Posting(wallet_acct.code, "credit", credited),
        ],
        payin_id=payin.id,
        simulated=simulated,
    )

    payin.status = "confirmed"
    payin.confirmed_at = utcnow()
    payin.simulated = simulated
    payin.channel = channel or payin.channel
    if provider_reference:
        payin.provider_reference = provider_reference
    payin.amount = credited

    user = payin.user
    send_notification(
        db, user, user.email, f"Salary received: NGN {credited / 100:,.2f}",
        f"Your salary of NGN {credited / 100:,.2f} landed in your PaySplit Main wallet.\n"
        f"Reference: {payin.reference}\n\n"
        + ("This entry came from a sandbox simulation.\n" if simulated else ""),
    )
    audit(db, user.id, "payin.confirmed", "payin", payin.id,
          {"amount": credited, "simulated": simulated})

    run = SplitRun(user_id=user.id, payin_id=payin.id, status="pending",
                   total_amount=credited, simulated=simulated)
    db.add(run)
    db.flush()

    if settings.auto_execute_splits:
        execute_run(db, run, trigger="auto")
    return run


# ------------------------------------------------------------------------- split engine
def execute_run(db: Session, run: SplitRun, trigger: str = "auto") -> SplitRun:
    if run.status in {"completed"}:
        return run
    user = db.get(User, run.user_id)
    primary = get_primary_wallet(db, user)
    rules = list(db.scalars(select(SplitRule).where(SplitRule.user_id == user.id,
                                                    SplitRule.active.is_(True))))
    run.trigger = trigger
    run.status = "processing"
    db.flush()

    try:
        plans, leftover = splits.plan_split(run.total_amount, rules, primary.id)
    except splits.SplitConfigError as exc:
        run.status = "failed"
        run.error = str(exc)
        run.completed_at = utcnow()
        audit(db, user.id, "split.failed", "run", run.id, {"error": str(exc)})
        db.flush()
        return run

    existing = {(a.rule_id, a.amount) for a in run.allocations}
    for idx, plan in enumerate(plans):
        if (plan.rule_id, plan.amount) in existing:
            continue
        alloc = Allocation(run_id=run.id, rule_id=plan.rule_id, label=plan.label,
                           target_type=plan.target_type, target_id=plan.target_id,
                           amount=plan.amount, status="pending")
        run.allocations.append(alloc)
        db.add(alloc)
        db.flush()
        _settle_allocation(db, run, alloc, primary, user, idx)

    run.allocated_amount = sum(a.amount for a in run.allocations)
    run.unallocated_amount = leftover
    failures = [a for a in run.allocations if a.status == "failed"]
    if failures and len(failures) == len(run.allocations) and run.allocations:
        run.status = "failed"
        run.error = failures[0].error
    elif failures:
        run.status = "partial"
        run.error = "; ".join(f"{a.label}: {a.error}" for a in failures)[:500]
    else:
        run.status = "completed"
    run.completed_at = utcnow()
    db.flush()

    send_notification(
        db, user, user.email, f"Split run #{run.id} {run.status}",
        f"Salary of NGN {run.total_amount / 100:,.2f} split across {len(run.allocations)} destination(s).\n"
        f"Allocated: NGN {run.allocated_amount / 100:,.2f}\n"
        f"Left in Main: NGN {run.unallocated_amount / 100:,.2f}\n"
        f"Status: {run.status}\n"
        + (f"Detail: {run.error}\n" if run.error else ""),
    )
    audit(db, user.id, "split.executed", "run", run.id,
          {"status": run.status, "trigger": trigger})
    return run


def _settle_allocation(db: Session, run: SplitRun, alloc: Allocation, primary: Wallet,
                       user: User, idx: int) -> None:
    main_acct = ledger.wallet_account(db, primary)

    if alloc.target_type == "wallet":
        target = db.get(Wallet, alloc.target_id)
        if not target or target.user_id != user.id:
            alloc.status = "failed"
            alloc.error = "Target wallet not found"
            return
        target_acct = ledger.wallet_account(db, target)
        ledger.post(
            db, reference=f"RUN-{run.id}-A{alloc.id}-W",
            kind="split_wallet", memo=f"Split to {target.name} (run #{run.id})",
            postings=[
                ledger.Posting(main_acct.code, "debit", alloc.amount),
                ledger.Posting(target_acct.code, "credit", alloc.amount),
            ],
            run_id=run.id, payin_id=run.payin_id, simulated=run.simulated,
        )
        alloc.status = "credited"
        return

    # beneficiary payout: earmark first (correct books even if the transfer fails)
    ben = db.get(Beneficiary, alloc.target_id)
    if not ben or ben.user_id != user.id:
        alloc.status = "failed"
        alloc.error = "Beneficiary not found"
        return
    ben_acct = ledger.beneficiary_account(db, ben)
    ledger.post(
        db, reference=f"RUN-{run.id}-A{alloc.id}-E",
        kind="split_beneficiary_earmark", memo=f"Earmark payout to {ben.name} (run #{run.id})",
        postings=[
            ledger.Posting(main_acct.code, "debit", alloc.amount),
            ledger.Posting(ben_acct.code, "credit", alloc.amount),
        ],
        run_id=run.id, payin_id=run.payin_id, simulated=run.simulated,
    )
    _attempt_transfer(db, run, alloc, ben, ben_acct)


def _attempt_transfer(db: Session, run: SplitRun, alloc: Allocation, ben: Beneficiary,
                      ben_acct) -> None:
    try:
        if not ben.provider_recipient_code:
            recipient = paystack.create_transfer_recipient(ben.name, ben.account_number, ben.bank_code)
            ben.provider_recipient_code = recipient.get("recipient_code")
            db.flush()
        data = paystack.initiate_transfer(
            ben.provider_recipient_code, alloc.amount,
            reason=f"PaySplit run #{run.id}",
            reference=f"PS-TR-{run.id}-{alloc.id}",
            idempotency_key=f"paysplit-run-{run.id}-alloc-{alloc.id}",
        )
    except ProviderError as exc:
        alloc.status = "failed"
        alloc.error = f"Provider: {exc.message}"
        return

    alloc.status = "paid"
    alloc.provider_reference = data.get("transfer_code") or data.get("reference")
    ledger.post(
        db, reference=f"RUN-{run.id}-A{alloc.id}-S",
        kind="beneficiary_settlement", memo=f"Payout settled to {ben.name} (run #{run.id})",
        postings=[
            ledger.Posting(ben_acct.code, "debit", alloc.amount),
            ledger.Posting("SYS-CASH-PAYSTACK", "credit", alloc.amount),
        ],
        run_id=run.id, payin_id=run.payin_id, simulated=run.simulated,
    )


def retry_allocation(db: Session, alloc: Allocation) -> Allocation:
    run = alloc.run
    user = db.get(User, run.user_id)
    primary = get_primary_wallet(db, user)
    if alloc.target_type == "beneficiary" and alloc.status == "failed":
        ben = db.get(Beneficiary, alloc.target_id)
        if not ben:
            return alloc
        _attempt_transfer(db, run, alloc, ben, ledger.beneficiary_account(db, ben))
        run.status = "completed" if all(a.status in {"credited", "paid"} for a in run.allocations) else "partial"
        db.flush()
    return alloc


# --------------------------------------------------------------------------- webhooks
def handle_paystack_webhook(db: Session, raw_body: bytes, signature: str | None,
                            payload: dict) -> WebhookEvent:
    event_type = payload.get("event", "unknown")
    data = payload.get("data") or {}
    reference = data.get("reference") or ""
    event_id = f"{event_type}:{data.get('id') or reference or uuid.uuid4().hex}"

    valid = paystack.verify_webhook_signature(raw_body, signature)
    existing = db.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event_id))
    if existing:
        existing.duplicate = True
        db.flush()
        return existing

    event = WebhookEvent(event_id=event_id, event_type=event_type, payload=payload,
                         signature_valid=valid)
    db.add(event)
    db.flush()

    if not valid:
        event.error = "Invalid signature; event rejected and not applied"
        audit(db, None, "webhook.rejected", "webhook", event.id)
        db.flush()
        return event

    try:
        if event_type in {"charge.success", "transfer.success"}:
            payin = db.scalar(select(PayIn).where(
                (PayIn.reference == reference) | (PayIn.provider_reference == reference)))
            if not payin:
                event.error = f"No pay-in matches reference {reference}"
            elif payin.status == "confirmed":
                event.error = "Pay-in already confirmed; nothing re-posted"
            else:
                confirm_payin(db, payin, provider_amount=int(data.get("amount") or payin.amount),
                              channel=data.get("channel"), provider_reference=reference)
                event.processed = True
        elif event_type in {"charge.failed", "transfer.failed"}:
            payin = db.scalar(select(PayIn).where(
                (PayIn.reference == reference) | (PayIn.provider_reference == reference)))
            if payin and payin.status != "confirmed":
                payin.status = "failed"
                payin.provider_error = str(data.get("gateway_response") or "Provider reported failure")
            event.processed = True
        else:
            event.error = f"Event {event_type} acknowledged, no handler"
            event.processed = True
    except Exception as exc:  # record, never crash the webhook endpoint
        event.error = str(exc)[:500]
        log.exception("webhook processing failed")

    db.flush()
    return event


# ------------------------------------------------------------------- receipts/reports
def wallet_statement(db: Session, user: User, wallet: Wallet, limit: int = 100) -> list[dict]:
    acct = ledger.wallet_account(db, wallet)
    rows = list(db.scalars(
        select(LedgerLine).where(LedgerLine.account_id == acct.id).order_by(LedgerLine.id.desc()).limit(limit)
    ))
    running = ledger.account_balance(db, acct)
    out = []
    for line in rows:
        delta = line.amount if line.direction == "credit" else -line.amount
        out.append({
            "line": line, "entry": line.entry, "delta": delta, "balance_after": running,
        })
        running -= delta
    return out


def receipt(db: Session, payin: PayIn) -> dict:
    run = db.scalar(select(SplitRun).where(SplitRun.payin_id == payin.id))
    return {
        "payin": payin,
        "run": run,
        "allocations": run.allocations if run else [],
        "customer": payin.user,
        "generated_at": utcnow(),
    }
