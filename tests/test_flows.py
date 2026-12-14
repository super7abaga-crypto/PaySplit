import re

from sqlalchemy import select

from app import ledger, services
from app.models import PayIn, SplitRun, User
from app.providers.paystack import ProviderError


def csrf_from(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, "csrf token missing"
    return m.group(1)


def test_full_customer_journey(client, monkeypatch):
    # provider stubs only replace the network calls; all money logic stays real
    monkeypatch.setattr("app.providers.paystack.initialize_bank_transfer_charge",
                        lambda *a, **k: {"reference": "chg_1", "account_number": "1260313216",
                                         "account_name": "PAYSTACK CHECKOUT",
                                         "bank": {"name": "Test Bank"},
                                         "status": "pending_bank_transfer"})

    r = client.post("/register", data={"email": "ada@test.local", "full_name": "Ada Obi",
                                       "password": "Passw0rd!23"})
    token = re.search(r"token=([A-Za-z0-9_\-]+)", r.text).group(1)
    client.get(f"/verify-email?token={token}", follow_redirects=False)
    r = client.post("/login", data={"email": "ada@test.local", "password": "Passw0rd!23"},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/dashboard").text
    csrf = csrf_from(page)

    # pay-in blocked until KYC is verified
    r = client.post("/payins", data={"amount": "5000", "csrf": csrf}, follow_redirects=False)
    assert "KYC" in r.headers["location"] or "kyc" in r.headers["location"].lower()

    # operator reviews KYC manually (labelled manual_review)
    admin = client.post("/login", data={"email": "admin@test.local", "password": "AdminPass123!"},
                        follow_redirects=False)
    admin_csrf = csrf_from(client.get("/admin/users").text)
    user_id = 2  # admin is id 1 in the seeded test database
    client.post(f"/admin/users/{user_id}/kyc", data={"decision": "approve", "note": "ID checked",
                                                    "csrf": admin_csrf}, follow_redirects=False)

    client.post("/login", data={"email": "ada@test.local", "password": "Passw0rd!23"},
                follow_redirects=False)
    csrf = csrf_from(client.get("/dashboard").text)

    # split rules: fixed rent + 20% savings into second wallet
    client.post("/wallets", data={"name": "Rent", "csrf": csrf}, follow_redirects=False)
    client.post("/wallets", data={"name": "Savings", "csrf": csrf}, follow_redirects=False)

    from app.db import SessionLocal as _Session
    from app.models import Wallet as _Wallet
    with _Session() as _db:
        ids = {w.name: w.id for w in _db.scalars(select(_Wallet))}
    client.post("/splits", data={"label": "Rent", "rule_type": "fixed", "value": "1000",
                                 "target": f"wallet:{ids['Rent']}", "csrf": csrf}, follow_redirects=False)
    client.post("/splits", data={"label": "Savings", "rule_type": "percent", "value": "20",
                                 "target": f"wallet:{ids['Savings']}", "csrf": csrf}, follow_redirects=False)

    r = client.post("/payins", data={"amount": "5000", "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    reference = r.headers["location"].rsplit("/", 1)[-1].split("?")[0]
    detail = client.get(f"/payins/{reference}").text
    assert "1260313216" in detail

    r = client.post(f"/payins/{reference}/simulate",
                    data={"csrf": csrf_from(detail)}, follow_redirects=False)
    assert r.status_code == 303

    from app.db import SessionLocal
    with SessionLocal() as db:
        payin = db.scalar(select(PayIn).where(PayIn.reference == reference))
        assert payin.status == "confirmed"
        assert payin.simulated is True
        run = db.scalar(select(SplitRun).where(SplitRun.payin_id == payin.id))
        assert run.status == "completed"
        assert run.total_amount == 500_000
        # 5,000 NGN: 1,000 fixed rent, then 20% of the remaining 4,000 = 800
        assert run.allocated_amount == 180_000
        assert run.unallocated_amount == 320_000
        tb = ledger.trial_balance(db)
        assert tb["balanced"] is True

        user = db.scalar(select(User).where(User.email == "ada@test.local"))
        wallets = {w.name: ledger.wallet_balance(db, w) for w in user.wallets}
        assert wallets["Main"] == 320_000
        assert wallets["Rent"] == 100_000
        assert wallets["Savings"] == 80_000

    # receipt + statement render
    assert client.get(f"/receipts/{reference}").status_code == 200
    assert client.get(f"/statement?wallet_id={ids['Savings']}").status_code == 200


def test_beneficiary_payout_failure_keeps_books_correct(client, monkeypatch, db):
    monkeypatch.setattr("app.providers.paystack.initialize_bank_transfer_charge",
                        lambda *a, **k: {"reference": "chg_2", "account_number": "1260313217",
                                         "account_name": "PAYSTACK CHECKOUT",
                                         "bank": {"name": "Test Bank"}, "status": "pending_bank_transfer"})
    monkeypatch.setattr("app.providers.paystack.resolve_account",
                        lambda *a, **k: {"account_name": "JOHN DOE"})
    monkeypatch.setattr("app.providers.paystack.create_transfer_recipient",
                        lambda *a, **k: (_ for _ in ()).throw(
                            ProviderError("Sorry, We can't make the transfer to this recipient at the moment")))

    user = services.create_user(db, "ben@test.local", "Ben Worker", "Passw0rd!23", email_verified=True)
    user.kyc_status = "verified"
    db.commit()
    ben = services.add_beneficiary(db, user, "John Doe", "0001234567", "044", "Access Bank")
    from app.models import SplitRule
    db.add(SplitRule(user_id=user.id, label="Mother", rule_type="percent", value=5_000,
                     target_type="beneficiary", beneficiary_id=ben.id, position=1))
    db.commit()

    payin = PayIn(user_id=user.id, reference="PS-BEN-1", amount=200_000, status="pending")
    db.add(payin)
    db.commit()
    run = services.confirm_payin(db, payin, simulated=True)
    db.commit()

    assert run.status == "failed"           # the only leg failed, honestly reported
    alloc = run.allocations[0]
    assert alloc.status == "failed"
    assert "transfer" in (alloc.error or "").lower()

    # money is still owned by the user, earmarked as a beneficiary payable
    tb = ledger.trial_balance(db)
    assert tb["balanced"] is True
    main = services.get_primary_wallet(db, user)
    assert ledger.wallet_balance(db, main) == 100_000
    payable = ledger.account_balance(db, ledger.beneficiary_account(db, ben))
    assert payable == 100_000
