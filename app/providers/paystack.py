"""Paystack sandbox adapter.

Only the endpoints PaySplit actually needs are wrapped, each returning the provider's
real response or raising ProviderError with the provider's own message. Nothing is
fabricated: a failure is surfaced as a failure.

Verified against the account's sandbox on 2026-12-14:
  * GET /balance                      -> works
  * POST /charge (bank_transfer)      -> works, returns a real test virtual account
  * GET /dedicated_account            -> feature_unavailable for this business
  * POST /transferrecipient           -> rejected by the sandbox business
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime

import httpx

from ..config import settings

log = logging.getLogger("paysplit.paystack")


class ProviderError(Exception):
    def __init__(self, message: str, *, code: str | None = None, status: int | None = None,
                 raw: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.raw = raw or {}


def _client() -> httpx.Client:
    if not settings.paystack_secret_key:
        raise ProviderError("Paystack is not configured (PAYSTACK_SECRET_KEY missing)")
    return httpx.Client(
        base_url=settings.paystack_base_url,
        headers={
            "Authorization": f"Bearer {settings.paystack_secret_key}",
            "Content-Type": "application/json",
        },
        timeout=20.0,
    )


def _call(method: str, path: str, **kwargs) -> dict:
    with _client() as client:
        try:
            resp = client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Paystack unreachable: {exc}") from exc
    try:
        payload = resp.json()
    except ValueError:
        raise ProviderError(f"Paystack returned non-JSON ({resp.status_code})", status=resp.status_code)
    if not resp.is_success or not payload.get("status"):
        raise ProviderError(
            payload.get("message") or f"Paystack error {resp.status_code}",
            code=payload.get("code"), status=resp.status_code, raw=payload,
        )
    return payload.get("data") or {}


def verify_webhook_signature(raw_body: bytes, signature: str | None) -> bool:
    """Paystack signs the raw body with HMAC-SHA512 using the secret key."""
    if not signature or not settings.paystack_webhook_secret:
        return False
    expected = hmac.new(settings.paystack_webhook_secret.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def balance() -> list[dict]:
    return _call("GET", "/balance")


def list_banks(currency: str = "NGN") -> list[dict]:
    return _call("GET", "/bank", params={"currency": currency})


def resolve_account(account_number: str, bank_code: str) -> dict:
    return _call("GET", "/bank/resolve", params={"account_number": account_number, "bank_code": bank_code})


def create_transfer_recipient(name: str, account_number: str, bank_code: str) -> dict:
    return _call("POST", "/transferrecipient", json={
        "type": "nuban", "name": name, "account_number": account_number,
        "bank_code": bank_code, "currency": "NGN",
    })


def initiate_transfer(recipient_code: str, amount_kobo: int, reason: str,
                      reference: str, idempotency_key: str | None = None) -> dict:
    headers = {"X-Idempotency-Key": idempotency_key} if idempotency_key else None
    with _client() as client:
        resp = client.post("/transfer", json={
            "source": "balance", "amount": amount_kobo, "recipient": recipient_code,
            "reason": reason, "reference": reference,
        }, headers=headers or {})
        payload = resp.json()
    if not resp.is_success or not payload.get("status"):
        raise ProviderError(payload.get("message") or "Transfer failed",
                            code=payload.get("code"), status=resp.status_code, raw=payload)
    return payload.get("data") or {}


def initialize_bank_transfer_charge(email: str, amount_kobo: int, reference: str,
                                   expires_at: datetime | None = None) -> dict:
    """Creates a real sandbox pay-in account for one transfer.

    This is the collection mechanism actually available to this sandbox business:
    Paystack issues a single-use virtual account for the exact amount.
    """
    body: dict = {
        "email": email,
        "amount": amount_kobo,
        "currency": "NGN",
        "reference": reference,
        "bank_transfer": {},
    }
    if expires_at:
        body["bank_transfer"]["account_expires_at"] = expires_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return _call("POST", "/charge", json=body)


def verify_transaction(reference: str) -> dict:
    return _call("GET", f"/transaction/verify/{reference}")


def dedicated_account_available() -> tuple[bool, str]:
    """Probe the Dedicated NUBAN feature without raising."""
    try:
        _call("GET", "/dedicated_account")
        return True, "available"
    except ProviderError as exc:
        return False, exc.message
