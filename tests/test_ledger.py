import pytest

from app import ledger, services
from app.models import User


def test_balanced_entry_posts_and_moves_balance(db, user):
    wallet = services.get_primary_wallet(db, user)
    acct = ledger.wallet_account(db, wallet)
    assert ledger.account_balance(db, acct) == 0

    ledger.post(db, reference="T-1", kind="test", memo="credit wallet",
                postings=[ledger.Posting("SYS-CASH-PAYSTACK", "debit", 50_000),
                          ledger.Posting(acct.code, "credit", 50_000)])
    db.commit()
    assert ledger.wallet_balance(db, wallet) == 50_000


def test_unbalanced_entry_is_rejected(db, user):
    wallet = services.get_primary_wallet(db, user)
    acct = ledger.wallet_account(db, wallet)
    with pytest.raises(ledger.UnbalancedEntry):
        ledger.post(db, reference="T-2", kind="test", memo="bad",
                    postings=[ledger.Posting("SYS-CASH-PAYSTACK", "debit", 50_000),
                              ledger.Posting(acct.code, "credit", 49_999)])


def test_single_line_entry_is_rejected(db, user):
    wallet = services.get_primary_wallet(db, user)
    acct = ledger.wallet_account(db, wallet)
    with pytest.raises(ledger.LedgerError):
        ledger.post(db, reference="T-3", kind="test", memo="one line",
                    postings=[ledger.Posting(acct.code, "credit", 100)])


@pytest.mark.parametrize("amount", [0, -1, 1.5, "100"])
def test_non_positive_or_non_integer_amounts_rejected(db, user, amount):
    wallet = services.get_primary_wallet(db, user)
    acct = ledger.wallet_account(db, wallet)
    with pytest.raises(ledger.LedgerError):
        ledger.post(db, reference=f"T-4-{amount}", kind="test", memo="bad amount",
                    postings=[ledger.Posting("SYS-CASH-PAYSTACK", "debit", amount),
                              ledger.Posting(acct.code, "credit", amount)])


def test_duplicate_reference_cannot_double_post(db, user):
    wallet = services.get_primary_wallet(db, user)
    acct = ledger.wallet_account(db, wallet)
    postings = [ledger.Posting("SYS-CASH-PAYSTACK", "debit", 10_000),
                ledger.Posting(acct.code, "credit", 10_000)]
    ledger.post(db, reference="T-5", kind="test", memo="first", postings=postings)
    db.commit()
    with pytest.raises(ledger.LedgerError):
        ledger.post(db, reference="T-5", kind="test", memo="replay", postings=postings)
    db.rollback()
    assert ledger.wallet_balance(db, wallet) == 10_000


def test_trial_balance_reports_balanced_books(db, user):
    wallet = services.get_primary_wallet(db, user)
    acct = ledger.wallet_account(db, wallet)
    ledger.post(db, reference="T-6", kind="test", memo="x",
                postings=[ledger.Posting("SYS-CASH-PAYSTACK", "debit", 7_777),
                          ledger.Posting(acct.code, "credit", 7_777)])
    db.commit()
    tb = ledger.trial_balance(db)
    assert tb["balanced"] is True
    assert tb["total_debit"] == tb["total_credit"] == 7_777
