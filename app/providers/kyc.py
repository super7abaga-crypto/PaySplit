"""Nigeria KYC + liveness through a real provider sandbox (Dojah).

The adapter is complete, but it can only report `verified` when real sandbox
credentials are present and the provider actually answers. With no credentials the
status is `provider_not_configured` and the UI says so plainly. There is no
"pretend verified" branch anywhere in this module.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from ..config import settings

log = logging.getLogger("paysplit.kyc")


class KYCError(Exception):
    pass


@dataclass
class KYCResult:
    status: str            # verified | rejected | pending | provider_not_configured | error
    reference: str | None = None
    detail: str = ""
    provider: str = "dojah"
    raw: dict | None = None

    @property
    def ok(self) -> bool:
        return self.status == "verified"


def configured() -> bool:
    if settings.kyc_provider == "dojah":
        return bool(settings.dojah_app_id and settings.dojah_secret_key)
    return False


def _headers() -> dict:
    return {
        "AppId": settings.dojah_app_id,
        "Authorization": settings.dojah_secret_key,
        "Content-Type": "application/json",
    }


def _request(method: str, path: str, **kwargs) -> dict:
    with httpx.Client(base_url=settings.dojah_base_url, headers=_headers(), timeout=30.0) as client:
        try:
            resp = client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise KYCError(f"KYC provider unreachable: {exc}") from exc
    try:
        return {"status_code": resp.status_code, "body": resp.json()}
    except ValueError:
        return {"status_code": resp.status_code, "body": {"raw": resp.text[:500]}}


def verify_bvn(bvn: str, full_name: str, dob: str | None = None) -> KYCResult:
    """BVN lookup + name match. Real call; never fabricated."""
    if not configured():
        return KYCResult(
            status="provider_not_configured",
            detail="Dojah sandbox credentials are not set (DOJAH_APP_ID / DOJAH_SECRET_KEY).",
        )
    try:
        result = _request("GET", "/api/v1/kyc/bvn/basic", params={"bvn": bvn})
    except KYCError as exc:
        return KYCResult(status="error", detail=str(exc))

    body = result["body"] if isinstance(result, dict) else {}
    entity = (body.get("entity") or {}) if isinstance(body, dict) else {}
    if result["status_code"] != 200 or not entity:
        return KYCResult(status="rejected", detail=str(body)[:400], raw=body)

    provider_name = " ".join(filter(None, [entity.get("first_name"), entity.get("last_name")])).strip().lower()
    supplied = " ".join(full_name.lower().split())
    tokens = [t for t in supplied.split() if len(t) > 1]
    matched = bool(provider_name) and all(t in provider_name for t in tokens)

    return KYCResult(
        status="verified" if matched else "rejected",
        reference=str(entity.get("bvn") or "")[-4:].rjust(4, "*"),
        detail=("Name matches BVN record" if matched else
                f"Name mismatch: provider returned '{provider_name}'"),
        raw=body,
    )


def verify_liveness(selfie_base64: str) -> KYCResult:
    """Liveness/selfie check against the sandbox."""
    if not configured():
        return KYCResult(
            status="provider_not_configured",
            detail="Dojah sandbox credentials are not set (DOJAH_APP_ID / DOJAH_SECRET_KEY).",
        )
    try:
        result = _request("POST", "/api/v1/kyc/liveness", json={"image": selfie_base64})
    except KYCError as exc:
        return KYCResult(status="error", detail=str(exc))
    body = result["body"] if isinstance(result, dict) else {}
    entity = body.get("entity") or {}
    ok = bool(entity.get("liveness")) or str(entity.get("confidence")) in {"high", "very_high"}
    return KYCResult(
        status="verified" if ok else "rejected",
        detail=str(entity)[:400],
        raw=body,
    )


def provider_status() -> dict:
    return {
        "provider": settings.kyc_provider,
        "configured": configured(),
        "mode": "sandbox",
        "base_url": settings.dojah_base_url,
        "required_env": ["DOJAH_APP_ID", "DOJAH_SECRET_KEY"],
    }
