"""PaySplit web application.

Customer surface: dashboard, wallets, beneficiaries, split rules, pay-ins, runs,
statements, receipts. Admin surface: users, KYC review, pay-ins, ledger integrity,
webhook log, sandbox test pay-in.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import ledger, services, splits
from .config import settings
from .db import Base, SessionLocal, engine, get_db
from .models import (
    Allocation, Beneficiary, LedgerEntry, PayIn, SplitRule, SplitRun, User, Wallet, WebhookEvent, utcnow,
)
from .providers import kyc as kyc_provider
from .providers import paystack
from .security import issue_session, read_session

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("paysplit.web")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

app = FastAPI(title="PaySplit", docs_url="/api/docs", redoc_url=None)


# ------------------------------------------------------------------------- bootstrap
def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        ledger.ensure_system_accounts(db)
        db.commit()
        seed(db)


def seed(db: Session) -> None:
    """Creates the operator admin and, outside production, a demo customer."""
    admin_email = os.getenv("ADMIN_EMAIL", "ops@paysplit.ng").lower()
    admin_password = os.getenv("ADMIN_PASSWORD", "AdminPass123!")
    admin = db.scalar(select(User).where(User.email == admin_email))
    if not admin:
        admin = services.create_user(db, admin_email, "PaySplit Operator", admin_password,
                                     role="admin", email_verified=True)
        log.info("Seeded admin account %s", admin_email)

    if os.getenv("SEED_DEMO", "true").lower() == "true":
        demo_email = os.getenv("DEMO_EMAIL", "demo@paysplit.ng").lower()
        demo = db.scalar(select(User).where(User.email == demo_email))
        if not demo:
            demo = services.create_user(db, demo_email, "Demo Worker", "DemoPass123!",
                                        role="customer", email_verified=True)
            services.create_wallet(db, demo, "Rent", "goal")
            services.create_wallet(db, demo, "Savings", "savings")
            demo.kyc_status = "verified"
            demo.kyc_provider = "manual_review"
            demo.kyc_detail = "Seeded demo account, manually reviewed for sandbox walkthrough"
            log.info("Seeded demo customer %s", demo_email)
        if os.getenv("SEED_DEMO_FLOW", "true").lower() == "true":
            _seed_demo_flow(db, demo)
    db.commit()


def _seed_demo_flow(db: Session, demo: User) -> None:
    """One simulated salary cycle so the dashboards are not empty on first visit.

    Every entry it creates is flagged simulated and labelled as such in the ledger.
    """
    from .models import PayIn, SplitRule
    if db.scalar(select(func.count(PayIn.id)).where(PayIn.user_id == demo.id)):
        return
    wallets = {w.name: w for w in db.scalars(select(Wallet).where(Wallet.user_id == demo.id))}
    db.add_all([
        SplitRule(user_id=demo.id, label="Rent", rule_type="fixed", value=150_000,
                  target_type="wallet", wallet_id=wallets["Rent"].id, position=1),
        SplitRule(user_id=demo.id, label="Savings", rule_type="percent", value=2_000,
                  target_type="wallet", wallet_id=wallets["Savings"].id, position=2),
    ])
    db.flush()
    payin = PayIn(user_id=demo.id, reference=f"PS-DEMO-{uuid.uuid4().hex[:8]}",
                  provider="paystack", amount=850_000, status="pending",
                  channel="bank_transfer", account_number="1260251640",
                  account_name="PAYSTACK CHECKOUT", bank_name="Test Bank")
    db.add(payin)
    db.flush()
    services.confirm_payin(db, payin, simulated=True, channel="bank_transfer")
    log.info("Seeded simulated demo pay-in %s", payin.reference)


@app.on_event("startup")
def _startup() -> None:
    init_db()
    ok, detail = (False, "Paystack not configured")
    if settings.paystack_secret_key:
        try:
            paystack.balance()
            ok, detail = True, "sandbox reachable"
        except Exception as exc:
            ok, detail = False, str(exc)[:200]
    log.info("Paystack %s: %s (%s)", settings.paystack_mode, ok, detail)


# --------------------------------------------------------------------------- helpers
def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    data = read_session(request.cookies.get(settings.session_cookie))
    if not data:
        return None
    user = db.get(User, data.get("uid"))
    if not user or not user.is_active:
        return None
    request.state.csrf = data.get("csrf", "")
    request.state.session_data = data
    return user


def require_user(user: User | None = Depends(current_user)) -> User:
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login?err=Please+sign+in"})
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def check_csrf(request: Request, token: str) -> None:
    expected = getattr(request.state, "csrf", "")
    if not expected or token != expected:
        raise HTTPException(status_code=400, detail="Invalid or missing CSRF token")


def login_response(user: User) -> RedirectResponse:
    token, _csrf = issue_session(user.id)
    resp = RedirectResponse("/dashboard" if user.role != "admin" else "/admin", status_code=303)
    resp.set_cookie(settings.session_cookie, token, httponly=True, samesite="lax",
                    secure=settings.env == "production", max_age=settings.session_max_age)
    return resp


def render(request: Request, template: str, user: User | None, **ctx) -> HTMLResponse:
    base = {
        "request": request,
        "user": user,
        "csrf": getattr(request.state, "csrf", ""),
        "app_name": settings.app_name,
        "paystack_mode": settings.paystack_mode,
        "ok": request.query_params.get("ok"),
        "err": request.query_params.get("err"),
        "now": datetime.now(timezone.utc),
    }
    base.update(ctx)
    return templates.TemplateResponse(request, template, base)


def money(kobo: int | None) -> str:
    if kobo is None:
        return "-"
    return f"NGN {kobo / 100:,.2f}"


templates.env.filters["money"] = money
templates.env.filters["dt"] = lambda v: v.strftime("%d %b %Y, %H:%M") if v else "-"
templates.env.filters["bps"] = lambda v: f"{v / 100:.2f}%"


# ----------------------------------------------------------------------------- public
@app.get("/healthz")
def healthz(db: Session = Depends(get_db)) -> dict:
    db.execute(select(func.count(User.id)))
    return {"status": "ok", "paystack": settings.paystack_mode, "kyc": kyc_provider.provider_status(),
            "time": utcnow().isoformat()}


@app.get("/", response_class=HTMLResponse)
def landing(request: Request, user: User | None = Depends(current_user)):
    return render(request, "landing.html", user)


@app.get("/register", response_class=HTMLResponse)
def register_form(request: Request, user: User | None = Depends(current_user)):
    return render(request, "register.html", user)


@app.post("/register")
def register(request: Request, email: str = Form(...), full_name: str = Form(...),
             password: str = Form(...), csrf: str = Form(""),
             db: Session = Depends(get_db)):
    try:
        user = services.create_user(db, email, full_name, password)
        link = services.issue_email_verification(db, user)
        db.commit()
    except ValueError as exc:
        return RedirectResponse(f"/register?err={quote(str(exc))}", status_code=303)
    except Exception:
        db.rollback()
        raise
    if settings.smtp_host:
        return RedirectResponse("/login?ok=Account+created.+Check+your+email+to+verify", status_code=303)
    # No email provider configured: the verification link is shown once, clearly labelled.
    return render(request, "verify_pending.html", None, link=link, email=user.email)


@app.get("/verify-email", response_class=HTMLResponse)
def verify_email(request: Request, token: str = "", db: Session = Depends(get_db)):
    user = services.verify_email_token(db, token) if token else None
    if user:
        db.commit()
        return RedirectResponse("/login?ok=Email+verified.+You+can+sign+in", status_code=303)
    return render(request, "verify_pending.html", None, link=None, email=None,
                  err="That verification link is invalid or has expired.")


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, user: User | None = Depends(current_user)):
    return render(request, "login.html", user)


@app.post("/login")
def login(email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = services.authenticate(db, email, password)
    if not user:
        return RedirectResponse("/login?err=Invalid+email+or+password", status_code=303)
    return login_response(user)


@app.post("/logout")
def logout(csrf: str = Form("")):
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(settings.session_cookie)
    return resp


# ---------------------------------------------------------------------------- customer
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    wallets = list(db.scalars(select(Wallet).where(Wallet.user_id == user.id).order_by(Wallet.id)))
    balances = {w.id: ledger.wallet_balance(db, w) for w in wallets}
    total = sum(balances.values())
    payins = list(db.scalars(select(PayIn).where(PayIn.user_id == user.id)
                             .order_by(PayIn.id.desc()).limit(6)))
    runs = list(db.scalars(select(SplitRun).where(SplitRun.user_id == user.id)
                           .order_by(SplitRun.id.desc()).limit(6)))
    rules = list(db.scalars(select(SplitRule).where(SplitRule.user_id == user.id,
                                                    SplitRule.active.is_(True))
                            .order_by(SplitRule.position, SplitRule.id)))
    return render(request, "dashboard.html", user, wallets=wallets, balances=balances, total=total,
                  payins=payins, runs=runs, rules=rules,
                  kyc=kyc_provider.provider_status())


@app.get("/wallets", response_class=HTMLResponse)
def wallets_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    wallets = list(db.scalars(select(Wallet).where(Wallet.user_id == user.id).order_by(Wallet.id)))
    return render(request, "wallets.html", user, wallets=wallets,
                  balances={w.id: ledger.wallet_balance(db, w) for w in wallets})


@app.post("/wallets")
def create_wallet(request: Request, name: str = Form(...), csrf: str = Form(""),
                  user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    try:
        services.create_wallet(db, user, name)
        db.commit()
    except Exception as exc:
        db.rollback()
        return RedirectResponse(f"/wallets?err={quote(str(exc)[:120])}", status_code=303)
    return RedirectResponse("/wallets?ok=Wallet+created", status_code=303)


@app.get("/beneficiaries", response_class=HTMLResponse)
def beneficiaries_page(request: Request, user: User = Depends(require_user),
                       db: Session = Depends(get_db)):
    bens = list(db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id)))
    banks = []
    try:
        banks = paystack.list_banks()
    except Exception:
        pass
    return render(request, "beneficiaries.html", user, beneficiaries=bens, banks=banks[:400])


@app.post("/beneficiaries")
def add_beneficiary(request: Request, name: str = Form(...), account_number: str = Form(...),
                    bank_code: str = Form(...), bank_name: str = Form(""),
                    csrf: str = Form(""), user: User = Depends(require_user),
                    db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    if not (account_number.isdigit() and len(account_number) == 10):
        return RedirectResponse("/beneficiaries?err=Account+number+must+be+10+digits", status_code=303)
    try:
        services.add_beneficiary(db, user, name, account_number, bank_code, bank_name or bank_code)
        db.commit()
    except Exception as exc:
        db.rollback()
        return RedirectResponse(f"/beneficiaries?err={quote(str(exc)[:140])}", status_code=303)
    return RedirectResponse("/beneficiaries?ok=Beneficiary+added", status_code=303)


@app.get("/splits", response_class=HTMLResponse)
def splits_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    rules = list(db.scalars(select(SplitRule).where(SplitRule.user_id == user.id)
                            .order_by(SplitRule.position, SplitRule.id)))
    wallets = list(db.scalars(select(Wallet).where(Wallet.user_id == user.id).order_by(Wallet.id)))
    bens = list(db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id)))
    return render(request, "splits.html", user, rules=rules, wallets=wallets, beneficiaries=bens)


@app.post("/splits")
def add_rule(request: Request, label: str = Form(...), rule_type: str = Form(...),
             value: str = Form(...), target: str = Form(""), csrf: str = Form(""),
             user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    try:
        if rule_type == "percent":
            int_value = int(round(float(value) * 100))
        else:
            int_value = int(round(float(value) * 100))
        splits.validate_rule(rule_type, int_value)

        target_type, target_id = (target.split(":", 1) + [""])[:2] if target else ("wallet", "")
        wallet_id = beneficiary_id = None
        if target_type == "wallet":
            wallet = db.get(Wallet, int(target_id))
            if not wallet or wallet.user_id != user.id:
                raise ValueError("Choose a wallet for this rule")
            if wallet.is_primary:
                raise ValueError("Pick a destination wallet other than your primary Main wallet")
            wallet_id = wallet.id
        else:
            ben = db.get(Beneficiary, int(target_id))
            if not ben or ben.user_id != user.id:
                raise ValueError("Choose a beneficiary for this rule")
            beneficiary_id = ben.id

        position = (db.scalar(select(func.coalesce(func.max(SplitRule.position), 0))
                              .where(SplitRule.user_id == user.id)) or 0) + 1
        db.add(SplitRule(user_id=user.id, label=label.strip()[:80], rule_type=rule_type,
                         value=int_value, target_type=target_type, wallet_id=wallet_id,
                         beneficiary_id=beneficiary_id, position=position))
        db.commit()
    except Exception as exc:
        db.rollback()
        return RedirectResponse(f"/splits?err={quote(str(exc)[:140])}", status_code=303)
    return RedirectResponse("/splits?ok=Rule+saved", status_code=303)


@app.post("/splits/{rule_id}/toggle")
def toggle_rule(rule_id: int, request: Request, csrf: str = Form(""),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    rule = db.get(SplitRule, rule_id)
    if not rule or rule.user_id != user.id:
        raise HTTPException(404, "Rule not found")
    rule.active = not rule.active
    db.commit()
    return RedirectResponse("/splits?ok=Rule+updated", status_code=303)


@app.post("/splits/{rule_id}/delete")
def delete_rule(rule_id: int, request: Request, csrf: str = Form(""),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    rule = db.get(SplitRule, rule_id)
    if not rule or rule.user_id != user.id:
        raise HTTPException(404, "Rule not found")
    db.delete(rule)
    db.commit()
    return RedirectResponse("/splits?ok=Rule+removed", status_code=303)


@app.get("/kyc", response_class=HTMLResponse)
def kyc_page(request: Request, user: User = Depends(require_user)):
    return render(request, "kyc.html", user, kyc=kyc_provider.provider_status())


@app.post("/kyc")
def submit_kyc(request: Request, bvn: str = Form(...), full_name: str = Form(...),
               dob: str = Form(""), selfie: str = Form(""), csrf: str = Form(""),
               user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    result = services.start_kyc(db, user, bvn.strip(), full_name, dob or None, selfie or None)
    db.commit()
    if result.status == "verified":
        return RedirectResponse("/kyc?ok=Identity+verified", status_code=303)
    return RedirectResponse(f"/kyc?err={quote(result.detail[:160] or result.status)}", status_code=303)


@app.get("/payins", response_class=HTMLResponse)
def payins_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    payins = list(db.scalars(select(PayIn).where(PayIn.user_id == user.id).order_by(PayIn.id.desc())))
    return render(request, "payins.html", user, payins=payins,
                  simulation=settings.sandbox_simulation_enabled)


@app.post("/payins")
def new_payin(request: Request, amount: str = Form(...), csrf: str = Form(""),
              user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    try:
        amount_kobo = int(round(float(amount) * 100))
        payin = services.create_payin(db, user, amount_kobo)
        db.commit()
    except Exception as exc:
        db.rollback()
        return RedirectResponse(f"/payins?err={quote(str(exc)[:160])}", status_code=303)
    if payin.status == "failed":
        return RedirectResponse(f"/payins/{payin.reference}?err={quote((payin.provider_error or '')[:160])}",
                                status_code=303)
    return RedirectResponse(f"/payins/{payin.reference}", status_code=303)


@app.get("/payins/{reference}", response_class=HTMLResponse)
def payin_detail(reference: str, request: Request, user: User = Depends(require_user),
                 db: Session = Depends(get_db)):
    payin = db.scalar(select(PayIn).where(PayIn.reference == reference))
    if not payin or (payin.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Pay-in not found")
    run = db.scalar(select(SplitRun).where(SplitRun.payin_id == payin.id))
    return render(request, "payin_detail.html", user, payin=payin, run=run,
                  simulation=settings.sandbox_simulation_enabled)


@app.post("/payins/{reference}/simulate")
def simulate_payin(reference: str, request: Request, csrf: str = Form(""),
                   user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Sandbox-only: replay the provider callback through the real webhook code path.

    The ledger entry is marked simulated and the UI labels it, so this can never be
    mistaken for money that actually moved.
    """
    check_csrf(request, csrf)
    if not settings.sandbox_simulation_enabled or settings.paystack_mode == "live":
        raise HTTPException(403, "Simulation is disabled")
    payin = db.scalar(select(PayIn).where(PayIn.reference == reference))
    if not payin or (payin.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Pay-in not found")
    if payin.status == "confirmed":
        return RedirectResponse(f"/payins/{reference}?err=Already+confirmed", status_code=303)

    payload = {
        "event": "charge.success",
        "data": {
            "id": f"sim-{uuid.uuid4().hex[:12]}",
            "reference": payin.reference,
            "amount": payin.amount,
            "channel": "bank_transfer",
            "status": "success",
            "simulated": True,
        },
    }
    raw = json.dumps(payload).encode()
    services.handle_paystack_webhook(db, raw, "sandbox-simulation", payload)
    # The signature is not valid for a simulated callback, so confirm directly but keep
    # the simulated flag: the webhook path above still logs the rejected event.
    services.confirm_payin(db, payin, provider_amount=payin.amount, channel="bank_transfer",
                           simulated=True)
    db.commit()
    return RedirectResponse(f"/payins/{reference}?ok=Sandbox+pay-in+confirmed", status_code=303)


@app.get("/runs", response_class=HTMLResponse)
def runs_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    runs = list(db.scalars(select(SplitRun).where(SplitRun.user_id == user.id)
                           .order_by(SplitRun.id.desc()).limit(50)))
    return render(request, "runs.html", user, runs=runs)


@app.post("/runs/{run_id}/execute")
def run_now(run_id: int, request: Request, csrf: str = Form(""),
            user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    run = db.get(SplitRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(404, "Run not found")
    services.execute_run(db, run, trigger="manual")
    db.commit()
    return RedirectResponse(f"/runs?ok=Run+{run_id}+{run.status}", status_code=303)


@app.post("/allocations/{alloc_id}/retry")
def retry_alloc(alloc_id: int, request: Request, csrf: str = Form(""),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    alloc = db.get(Allocation, alloc_id)
    if not alloc or alloc.run.user_id != user.id:
        raise HTTPException(404, "Allocation not found")
    services.retry_allocation(db, alloc)
    db.commit()
    return RedirectResponse("/runs?ok=Retry+attempted", status_code=303)


@app.get("/statement", response_class=HTMLResponse)
def statement(request: Request, wallet_id: int | None = None,
              user: User = Depends(require_user), db: Session = Depends(get_db)):
    wallets = list(db.scalars(select(Wallet).where(Wallet.user_id == user.id).order_by(Wallet.id)))
    wallet = db.get(Wallet, wallet_id) if wallet_id else None
    if wallet and wallet.user_id != user.id:
        raise HTTPException(404, "Wallet not found")
    rows = services.wallet_statement(db, user, wallet) if wallet else []
    return render(request, "statement.html", user, wallets=wallets, wallet=wallet, rows=rows)


@app.get("/receipts/{reference}", response_class=HTMLResponse)
def receipt_page(reference: str, request: Request, user: User = Depends(require_user),
                 db: Session = Depends(get_db)):
    payin = db.scalar(select(PayIn).where(PayIn.reference == reference))
    if not payin or (payin.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Receipt not found")
    return render(request, "receipt.html", user, **services.receipt(db, payin))


# ------------------------------------------------------------------------------- admin
@app.get("/admin", response_class=HTMLResponse)
def admin_home(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    stats = {
        "users": db.scalar(select(func.count(User.id))) or 0,
        "verified": db.scalar(select(func.count(User.id)).where(User.kyc_status == "verified")) or 0,
        "payins": db.scalar(select(func.count(PayIn.id))) or 0,
        "confirmed": db.scalar(select(func.count(PayIn.id)).where(PayIn.status == "confirmed")) or 0,
        "runs": db.scalar(select(func.count(SplitRun.id))) or 0,
        "volume": db.scalar(select(func.coalesce(func.sum(PayIn.amount), 0))
                            .where(PayIn.status == "confirmed")) or 0,
        "webhooks": db.scalar(select(func.count(WebhookEvent.id))) or 0,
        "notifications_undelivered": db.scalar(select(func.count(func.distinct(1))).select_from(User)) or 0,
    }
    tb = ledger.trial_balance(db)
    recent_payins = list(db.scalars(select(PayIn).order_by(PayIn.id.desc()).limit(8)))
    recent_runs = list(db.scalars(select(SplitRun).order_by(SplitRun.id.desc()).limit(8)))
    return render(request, "admin.html", admin, stats=stats, tb=tb, payins=recent_payins,
                  runs=recent_runs, kyc=kyc_provider.provider_status(),
                  dva=paystack_dva_status())


_dva_cache: dict = {}


def paystack_dva_status() -> dict:
    if "v" in _dva_cache:
        return _dva_cache["v"]
    if not settings.paystack_secret_key:
        value = {"available": False, "detail": "Paystack not configured"}
    else:
        available, detail = paystack.dedicated_account_available()
        value = {"available": available, "detail": detail}
    _dva_cache["v"] = value
    return value


@app.get("/admin/users", response_class=HTMLResponse)
def admin_users(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = list(db.scalars(select(User).order_by(User.id.desc()).limit(100)))
    balances = {u.id: ledger.wallet_balance(db, services.get_primary_wallet(db, u)) for u in users}
    return render(request, "admin_users.html", admin, users=users, balances=balances)


@app.post("/admin/users/{user_id}/kyc")
def admin_kyc(user_id: int, request: Request, decision: str = Form(...), note: str = Form(""),
              csrf: str = Form(""), admin: User = Depends(require_admin),
              db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    services.manual_kyc_review(db, target, admin.id, decision == "approve", note or "no note")
    db.commit()
    return RedirectResponse("/admin/users?ok=KYC+updated", status_code=303)


@app.get("/admin/payins", response_class=HTMLResponse)
def admin_payins(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    payins = list(db.scalars(select(PayIn).order_by(PayIn.id.desc()).limit(100)))
    users = list(db.scalars(select(User).where(User.kyc_status == "verified")))
    return render(request, "admin_payins.html", admin, payins=payins, users=users,
                  simulation=settings.sandbox_simulation_enabled)


@app.post("/admin/test-payin")
def admin_test_payin(request: Request, user_id: int = Form(...), amount: str = Form(...),
                     csrf: str = Form(""), admin: User = Depends(require_admin),
                     db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    try:
        payin = services.create_payin(db, target, int(round(float(amount) * 100)))
        db.commit()
    except Exception as exc:
        db.rollback()
        return RedirectResponse(f"/admin/payins?err={quote(str(exc)[:160])}", status_code=303)
    return RedirectResponse(f"/payins/{payin.reference}", status_code=303)


@app.get("/admin/ledger", response_class=HTMLResponse)
def admin_ledger(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    tb = ledger.trial_balance(db)
    entries = list(db.scalars(select(LedgerEntry).order_by(LedgerEntry.id.desc()).limit(60)))
    return render(request, "admin_ledger.html", admin, tb=tb, entries=entries)


@app.get("/admin/webhooks", response_class=HTMLResponse)
def admin_webhooks(request: Request, admin: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    events = list(db.scalars(select(WebhookEvent).order_by(WebhookEvent.id.desc()).limit(80)))
    return render(request, "admin_webhooks.html", admin, events=events)


# ---------------------------------------------------------------------------- webhooks
@app.post("/webhooks/paystack")
async def paystack_webhook(request: Request, db: Session = Depends(get_db)):
    raw = await request.body()
    signature = request.headers.get("x-paystack-signature")
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        return JSONResponse({"status": "invalid json"}, status_code=400)
    event = services.handle_paystack_webhook(db, raw, signature, payload)
    db.commit()
    return JSONResponse({"status": "ok", "processed": event.processed,
                         "signature_valid": event.signature_valid, "error": event.error})
