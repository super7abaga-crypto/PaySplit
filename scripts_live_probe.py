"""Live sandbox probe: proves the Paystack adapter talks to the real test API."""
import os, sys
sys.path.insert(0, ".")
from datetime import datetime, timedelta, timezone
from app.providers import paystack

print("mode:", "test" if os.environ["PAYSTACK_SECRET_KEY"].startswith("sk_test_") else "LIVE")
print("balance:", paystack.balance())
print("banks:", len(paystack.list_banks()), "NGN banks")
ref = f"PS-PROBE-{datetime.now(timezone.utc).strftime('%H%M%S')}"
data = paystack.initialize_bank_transfer_charge("paysplit.probe@example.com", 250000, ref,
                                               datetime.now(timezone.utc) + timedelta(hours=2))
print("charge:", {k: data.get(k) for k in ("reference", "status", "account_number", "account_name")},
      (data.get("bank") or {}).get("name"))
verified = paystack.verify_transaction(data["reference"])
print("verify:", verified.get("status"), verified.get("amount"), verified.get("currency"))
ok, detail = paystack.dedicated_account_available()
print("dedicated_nuban_available:", ok, "|", detail)
try:
    paystack.create_transfer_recipient("Probe Beneficiary", "0000000000", "044")
    print("transfer_recipient: created")
except paystack.ProviderError as exc:
    print("transfer_recipient_error:", exc.message)
