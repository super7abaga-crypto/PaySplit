"""Double-entry ledger engine.

Rules enforced here, not in the UI:
  * every entry has at least two lines;
  * total debits == total credits (integer kobo);
  * amounts are positive integers;
  * entries are append-only and references are unique, so a replayed posting cannot
    duplicate money;
  * balances are always derived from lines, never cached.
"""
from dataclasses import dataclass
from typing import Iterable, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import LedgerAccount, LedgerEntry, LedgerLine

SYSTEM_ACCOUNTS = [
    # code, name, type, normal balance
    ("SYS-CASH-PAYSTACK", "Cash at Paystack (sandbox)", "asset", "debit"),
    ("SYS-FEES-EXPENSE", "Provider fees", "expense", "debit"),
    ("SYS-REVENUE-FEE", "Platform fee revenue", "revenue", "credit"),
    ("SYS-EQUITY-OPENING", "Opening equity", "equity", "credit"),
]


class LedgerError(Exception):
    pass


class UnbalancedEntry(LedgerError):
    pass


@dataclass(frozen=True)
class Posting:
    account_code: str
    direction: str  # debit | credit
    amount: int


def ensure_system_accounts(db: Session) -> None:
    for code, name, acct_type, normal in SYSTEM_ACCOUNTS:
        if not db.scalar(select(LedgerAccount).where(LedgerAccount.code == code)):
            db.add(LedgerAccount(code=code, name=name, account_type=acct_type,
                                 owner_type="system", normal_balance=normal))
    db.flush()


def get_or_create_account(db: Session, code: str, name: str, account_type: str,
                          owner_type: str, owner_id: int | None, normal_balance: str) -> LedgerAccount:
    acct = db.scalar(select(LedgerAccount).where(LedgerAccount.code == code))
    if acct:
        return acct
    acct = LedgerAccount(code=code, name=name, account_type=account_type,
                         owner_type=owner_type, owner_id=owner_id, normal_balance=normal_balance)
    db.add(acct)
    db.flush()
    return acct


def wallet_account_code(wallet_id: int) -> str:
    return f"WALLET-{wallet_id}"


def beneficiary_account_code(beneficiary_id: int) -> str:
    return f"BEN-{beneficiary_id}"


def wallet_account(db: Session, wallet) -> LedgerAccount:
    """A wallet is a liability of PaySplit to its owner, so credit-normal."""
    return get_or_create_account(
        db, wallet_account_code(wallet.id), f"Wallet payable: {wallet.name}",
        "liability", "wallet", wallet.id, "credit",
    )


def beneficiary_account(db: Session, beneficiary) -> LedgerAccount:
    return get_or_create_account(
        db, beneficiary_account_code(beneficiary.id), f"Beneficiary payable: {beneficiary.name}",
        "liability", "beneficiary", beneficiary.id, "credit",
    )


def post(db: Session, *, reference: str, kind: str, memo: str, postings: Sequence[Posting],
         payin_id: int | None = None, run_id: int | None = None, simulated: bool = False) -> LedgerEntry:
    """Post one balanced entry. Raises UnbalancedEntry on any imbalance or bad input."""
    if not postings:
        raise LedgerError("Entry must contain at least two lines")
    if len(postings) < 2:
        raise LedgerError("Entry must contain at least two lines")

    debits = credits = 0
    for p in postings:
        if p.direction not in {"debit", "credit"}:
            raise LedgerError(f"Invalid direction {p.direction!r}")
        if not isinstance(p.amount, int) or isinstance(p.amount, bool):
            raise LedgerError("Amounts must be integers (kobo)")
        if p.amount <= 0:
            raise LedgerError("Amounts must be positive")
        if p.direction == "debit":
            debits += p.amount
        else:
            credits += p.amount

    if debits != credits:
        raise UnbalancedEntry(f"Unbalanced entry {reference}: debits {debits} != credits {credits}")

    if db.scalar(select(LedgerEntry.id).where(LedgerEntry.reference == reference)):
        raise LedgerError(f"Duplicate ledger reference {reference}")

    entry = LedgerEntry(reference=reference, kind=kind, memo=memo, payin_id=payin_id,
                        run_id=run_id, simulated=simulated)
    db.add(entry)
    db.flush()

    for p in postings:
        acct = db.scalar(select(LedgerAccount).where(LedgerAccount.code == p.account_code))
        if acct is None:
            raise LedgerError(f"Unknown ledger account {p.account_code}")
        db.add(LedgerLine(entry_id=entry.id, account_id=acct.id,
                          direction=p.direction, amount=p.amount))
    db.flush()
    return entry


def account_balance(db: Session, account: LedgerAccount) -> int:
    """Signed balance in the account's normal direction (kobo)."""
    debit = db.scalar(
        select(func.coalesce(func.sum(LedgerLine.amount), 0))
        .where(LedgerLine.account_id == account.id, LedgerLine.direction == "debit")
    ) or 0
    credit = db.scalar(
        select(func.coalesce(func.sum(LedgerLine.amount), 0))
        .where(LedgerLine.account_id == account.id, LedgerLine.direction == "credit")
    ) or 0
    return (debit - credit) if account.is_debit_normal else (credit - debit)


def wallet_balance(db: Session, wallet) -> int:
    return account_balance(db, wallet_account(db, wallet))


def account_ledger(db: Session, account: LedgerAccount, limit: int = 200) -> list[LedgerLine]:
    return list(db.scalars(
        select(LedgerLine).where(LedgerLine.account_id == account.id)
        .order_by(LedgerLine.id.desc()).limit(limit)
    ))


def trial_balance(db: Session) -> dict:
    """Global proof that the books balance, plus per-account rows."""
    total_debit = db.scalar(select(func.coalesce(func.sum(LedgerLine.amount), 0))
                            .where(LedgerLine.direction == "debit")) or 0
    total_credit = db.scalar(select(func.coalesce(func.sum(LedgerLine.amount), 0))
                             .where(LedgerLine.direction == "credit")) or 0

    rows = []
    for acct in db.scalars(select(LedgerAccount).order_by(LedgerAccount.code)):
        debit = db.scalar(select(func.coalesce(func.sum(LedgerLine.amount), 0))
                          .where(LedgerLine.account_id == acct.id,
                                 LedgerLine.direction == "debit")) or 0
        credit = db.scalar(select(func.coalesce(func.sum(LedgerLine.amount), 0))
                           .where(LedgerLine.account_id == acct.id,
                                  LedgerLine.direction == "credit")) or 0
        rows.append({
            "code": acct.code, "name": acct.name, "type": acct.account_type,
            "debit": debit, "credit": credit,
            "balance": (debit - credit) if acct.is_debit_normal else (credit - debit),
        })

    entries = db.scalar(select(func.count(LedgerEntry.id))) or 0
    unbalanced = []
    for entry in db.scalars(select(LedgerEntry).order_by(LedgerEntry.id)):
        d = sum(l.amount for l in entry.lines if l.direction == "debit")
        c = sum(l.amount for l in entry.lines if l.direction == "credit")
        if d != c or len(entry.lines) < 2:
            unbalanced.append({"reference": entry.reference, "debit": d, "credit": c})

    return {
        "total_debit": total_debit, "total_credit": total_credit,
        "balanced": total_debit == total_credit and not unbalanced,
        "entries": entries, "accounts": rows, "unbalanced_entries": unbalanced,
    }
