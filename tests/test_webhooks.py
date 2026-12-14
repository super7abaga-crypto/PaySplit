import hashlib
import hmac
import json

from sqlalchemy import select

from app import services
from app.models import LedgerEntry, PayIn, WebhookEvent

SECRET = "sk_test_unittest"


def sign(payload: dict) -> tuple[bytes, str]:
    raw = json.dumps(payload).encode()
    return raw, hmac.new(SECRET.encode(), raw, hashlib.sha512).hexdigest()


def make_payin(db, user, amount=500_000):
    payin = PayIn(user_id=user.id, reference="PS-TEST-1", amount=amount, status="pending")
    db.add(payin)
    db.commit()
    return payin


def success_payload(ref="PS-TEST-1", amount=500_000, event_id="evt_1"):
    return {"event": "charge.success",
            "data": {"id": event_id, "reference": ref, "amount": amount,
                     "channel": "bank_transfer", "status": "success"}}


def test_valid_signature_credits_and_splits(db, verified_user):
    payin = make_payin(db, verified_user)
    raw, sig = sign(success_payload())
    event = services.handle_paystack_webhook(db, raw, sig, json.loads(raw))
    db.commit()

    assert event.signature_valid is True
    assert event.processed is True
    db.refresh(payin)
    assert payin.status == "confirmed"
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.reference == f"PAYIN-{payin.reference}"))


def test_invalid_signature_is_rejected_and_nothing_posts(db, verified_user):
    payin = make_payin(db, verified_user)
    raw, _ = sign(success_payload())
    event = services.handle_paystack_webhook(db, raw, "deadbeef", json.loads(raw))
    db.commit()

    assert event.signature_valid is False
    assert event.processed is False
    db.refresh(payin)
    assert payin.status == "pending"
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.reference == f"PAYIN-{payin.reference}")) is None


def test_missing_signature_is_rejected(db, verified_user):
    payin = make_payin(db, verified_user)
    raw = json.dumps(success_payload()).encode()
    event = services.handle_paystack_webhook(db, raw, None, json.loads(raw))
    db.commit()
    assert event.signature_valid is False
    assert event.processed is False


def test_replayed_event_is_marked_duplicate_and_credits_once(db, verified_user):
    payin = make_payin(db, verified_user)
    raw, sig = sign(success_payload())
    services.handle_paystack_webhook(db, raw, sig, json.loads(raw))
    db.commit()
    again = services.handle_paystack_webhook(db, raw, sig, json.loads(raw))
    db.commit()

    assert again.duplicate is True
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.kind == "salary_payin")).all()
    assert len(entries) == 1
    assert len(db.scalars(select(WebhookEvent)).all()) == 1


def test_second_event_for_same_reference_does_not_double_credit(db, verified_user):
    payin = make_payin(db, verified_user)
    raw, sig = sign(success_payload(event_id="evt_a"))
    services.handle_paystack_webhook(db, raw, sig, json.loads(raw))
    db.commit()
    raw2, sig2 = sign(success_payload(event_id="evt_b"))
    services.handle_paystack_webhook(db, raw2, sig2, json.loads(raw2))
    db.commit()

    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.kind == "salary_payin")).all()
    assert len(entries) == 1


def test_unknown_reference_is_recorded_not_applied(db, verified_user):
    raw, sig = sign(success_payload(ref="PS-NOT-OURS"))
    event = services.handle_paystack_webhook(db, raw, sig, json.loads(raw))
    db.commit()
    assert event.processed is False
    assert "No pay-in matches" in (event.error or "")


def test_amount_mismatch_credits_provider_amount(db, verified_user):
    payin = make_payin(db, verified_user, amount=500_000)
    raw, sig = sign(success_payload(amount=510_000))
    services.handle_paystack_webhook(db, raw, sig, json.loads(raw))
    db.commit()
    db.refresh(payin)
    assert payin.amount == 510_000
