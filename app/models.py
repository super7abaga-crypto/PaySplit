"""Data model.

Money is always an integer count of kobo (1 NGN = 100 kobo). Floats are never used for money.
Ledger tables are append-only: there is no code path that updates or deletes a ledger line.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Index, JSON
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="customer")  # customer | admin
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_token_hash: Mapped[str | None] = mapped_column(String(128))
    verification_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    kyc_status: Mapped[str] = mapped_column(String(16), default="unverified")  # unverified|pending|verified|rejected
    kyc_provider: Mapped[str | None] = mapped_column(String(32))
    kyc_reference: Mapped[str | None] = mapped_column(String(128))
    kyc_detail: Mapped[str | None] = mapped_column(Text)
    kyc_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kyc_full_name: Mapped[str | None] = mapped_column(String(160))
    kyc_dob: Mapped[str | None] = mapped_column(String(32))
    bvn_last4: Mapped[str | None] = mapped_column(String(8))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    wallets: Mapped[list["Wallet"]] = relationship(back_populates="user")
    beneficiaries: Mapped[list["Beneficiary"]] = relationship(back_populates="user")
    rules: Mapped[list["SplitRule"]] = relationship(back_populates="user")

    @property
    def can_receive_salary(self) -> bool:
        return self.email_verified and self.kyc_status == "verified" and self.is_active


class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_wallet_user_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16), default="main")  # main | savings | goal
    account_code: Mapped[str] = mapped_column(String(64), unique=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship(back_populates="wallets")


class Beneficiary(Base):
    __tablename__ = "beneficiaries"
    __table_args__ = (
        UniqueConstraint("user_id", "account_number", "bank_code", name="uq_beneficiary_acct"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    bank_code: Mapped[str] = mapped_column(String(16))
    bank_name: Mapped[str] = mapped_column(String(120))
    account_number: Mapped[str] = mapped_column(String(32))
    provider_recipient_code: Mapped[str | None] = mapped_column(String(64))
    resolution_status: Mapped[str] = mapped_column(String(16), default="unverified")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship(back_populates="beneficiaries")


class SplitRule(Base):
    __tablename__ = "split_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    label: Mapped[str] = mapped_column(String(80))
    rule_type: Mapped[str] = mapped_column(String(16))  # fixed | percent
    value: Mapped[int] = mapped_column(Integer)  # kobo for fixed, basis points for percent
    target_type: Mapped[str] = mapped_column(String(16), default="wallet")  # wallet | beneficiary
    wallet_id: Mapped[int | None] = mapped_column(ForeignKey("wallets.id"))
    beneficiary_id: Mapped[int | None] = mapped_column(ForeignKey("beneficiaries.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship(back_populates="rules")


class PayIn(Base):
    """A salary credit request. `reference` is ours and is what the provider echoes back."""
    __tablename__ = "payins"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    reference: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(32), default="paystack")
    provider_reference: Mapped[str | None] = mapped_column(String(128))
    amount: Mapped[int] = mapped_column(Integer)  # kobo, expected/credited amount
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|confirmed|failed|abandoned
    channel: Mapped[str | None] = mapped_column(String(32))
    account_number: Mapped[str | None] = mapped_column(String(32))
    account_name: Mapped[str | None] = mapped_column(String(120))
    bank_name: Mapped[str | None] = mapped_column(String(120))
    account_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    provider_error: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship()


class SplitRun(Base):
    __tablename__ = "split_runs"
    __table_args__ = (UniqueConstraint("payin_id", name="uq_run_per_payin"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    payin_id: Mapped[int] = mapped_column(ForeignKey("payins.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|processing|completed|partial|failed
    trigger: Mapped[str] = mapped_column(String(16), default="auto")  # auto | manual
    total_amount: Mapped[int] = mapped_column(Integer)
    allocated_amount: Mapped[int] = mapped_column(Integer, default=0)
    unallocated_amount: Mapped[int] = mapped_column(Integer, default=0)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    allocations: Mapped[list["Allocation"]] = relationship(back_populates="run", cascade="all, delete-orphan")
    payin: Mapped["PayIn"] = relationship()


class Allocation(Base):
    __tablename__ = "allocations"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("split_runs.id"), index=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("split_rules.id"))
    label: Mapped[str] = mapped_column(String(80))
    target_type: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[int | None] = mapped_column(Integer)
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|credited|paid|failed
    provider_reference: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    run: Mapped["SplitRun"] = relationship(back_populates="allocations")


class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    account_type: Mapped[str] = mapped_column(String(16))  # asset|liability|equity|revenue|expense
    owner_type: Mapped[str] = mapped_column(String(16), default="system")  # system|user|wallet|beneficiary
    owner_id: Mapped[int | None] = mapped_column(Integer)
    normal_balance: Mapped[str] = mapped_column(String(8))  # debit|credit

    @property
    def is_debit_normal(self) -> bool:
        return self.normal_balance == "debit"


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(96), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(40))
    memo: Mapped[str] = mapped_column(String(255))
    payin_id: Mapped[int | None] = mapped_column(ForeignKey("payins.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("split_runs.id"))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    lines: Mapped[list["LedgerLine"]] = relationship(back_populates="entry", cascade="all, delete-orphan")


class LedgerLine(Base):
    __tablename__ = "ledger_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("ledger_entries.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("ledger_accounts.id"), index=True)
    direction: Mapped[str] = mapped_column(String(6))  # debit|credit
    amount: Mapped[int] = mapped_column(Integer)

    entry: Mapped["LedgerEntry"] = relationship(back_populates="lines")
    account: Mapped["LedgerAccount"] = relationship()


Index("ix_ledger_lines_account_dir", LedgerLine.account_id, LedgerLine.direction)


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), default="paystack")
    event_id: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    signature_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    duplicate: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("scope", "key", name="uq_idem_scope_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(128))
    response: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    channel: Mapped[str] = mapped_column(String(16), default="email")
    recipient: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="queued")  # queued|sent|failed|no_provider
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(80))
    entity: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    meta: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
