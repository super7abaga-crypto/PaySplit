"""End-to-end verification against the deployed instance."""
import re, sys, httpx

BASE = "https://paysplit-a09j.onrender.com"
c = httpx.Client(base_url=BASE, timeout=60, follow_redirects=True)
log = []


def step(name, ok, detail=""):
    log.append(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    print(log[-1])


def csrf(html):
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    return m.group(1) if m else ""


r = c.get("/healthz")
step("healthz", r.status_code == 200 and r.json()["paystack"] == "test", r.text[:90])

r = c.post("/login", data={"email": "demo@paysplit.test", "password": "DemoPass123!"})
dash = r.text
step("customer login", "Hello," in dash, f"{r.status_code}")
step("seeded simulated pay-in visible", "simulated" in dash.lower())
step("split run visible", "completed" in dash.lower())
step("balances rendered", "NGN" in dash)

r = c.get("/statement")
step("statement page", r.status_code == 200)

# admin session
c2 = httpx.Client(base_url=BASE, timeout=60, follow_redirects=True)
c2.post("/login", data={"email": "admin@paysplit.test", "password": "AdminPass123!"})
adm = c2.get("/admin")
step("admin console", adm.status_code == 200)
step("ledger balanced on prod", "balanced" in adm.text.lower())
led = c2.get("/admin/ledger")
step("ledger page", led.status_code == 200 and "Trial balance balances" in led.text)

# real Paystack sandbox pay-in through the deployed app
page = c2.get("/admin/payins").text
m = re.search(r'<option value="(\d+)">demo@paysplit.test', page)
uid = m.group(1) if m else "2"
r = c2.post("/admin/test-payin", data={"user_id": uid, "amount": "12500", "csrf": csrf(page)})
ref = str(r.url).rsplit("/", 1)[-1].split("?")[0]
detail = r.text
account = re.search(r'(\d{10})', detail)
step("live paystack charge created", "PAYSTACK CHECKOUT" in detail, f"ref={ref} account={account.group(1) if account else 'none'}")
step("paystack reference stored", "PS-" in detail)

# confirm through the same code path a signed webhook uses
r2 = c2.post(f"/payins/{ref}/simulate", data={"csrf": csrf(detail)})
step("simulated confirmation accepted", r2.status_code == 200)
after = c2.get(f"/payins/{ref}").text
step("pay-in confirmed", "confirmed" in after.lower())
step("run executed automatically", "Split run" in after)

tb = c2.get("/admin/ledger").text
step("books still balanced after new cycle", "Trial balance balances" in tb)

open("docs/production_verification.txt", "w").write("\n".join(log) + "\n")
print("\nsummary:", sum(1 for l in log if l.startswith("PASS")), "passed,",
      sum(1 for l in log if l.startswith("FAIL")), "failed")
