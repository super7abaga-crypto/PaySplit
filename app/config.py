"""Central configuration. All secrets come from the environment; nothing is hard-coded."""
import os


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    app_name: str = "PaySplit"
    env: str = os.getenv("APP_ENV", "development")

    # Database: SQLite by default, any SQLAlchemy URL (e.g. Postgres) when DATABASE_URL is set.
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./paysplit.db")

    # Session signing
    secret_key: str = os.getenv("SECRET_KEY", "")
    session_cookie: str = "ps_session"
    session_max_age: int = 60 * 60 * 12

    # Paystack (sandbox)
    paystack_secret_key: str = os.getenv("PAYSTACK_SECRET_KEY", "")
    paystack_public_key: str = os.getenv("PAYSTACK_PUBLIC_KEY", "")
    paystack_base_url: str = os.getenv("PAYSTACK_BASE_URL", "https://api.paystack.co")
    paystack_webhook_secret: str = os.getenv("PAYSTACK_WEBHOOK_SECRET", "") or os.getenv("PAYSTACK_SECRET_KEY", "")
    allow_live_paystack: bool = _bool("ALLOW_LIVE_PAYSTACK", False)

    # KYC / liveness (Dojah sandbox by default)
    kyc_provider: str = os.getenv("KYC_PROVIDER", "dojah")
    dojah_app_id: str = os.getenv("DOJAH_APP_ID", "")
    dojah_secret_key: str = os.getenv("DOJAH_SECRET_KEY", "")
    dojah_base_url: str = os.getenv("DOJAH_BASE_URL", "https://sandbox.dojah.io")

    # Email delivery
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = int(os.getenv("SMTP_PORT", "587"))
    smtp_user: str = os.getenv("SMTP_USER", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from: str = os.getenv("SMTP_FROM", "no-reply@paysplit.test")
    smtp_starttls: bool = _bool("SMTP_STARTTLS", True)

    # Behaviour
    auto_execute_splits: bool = _bool("AUTO_EXECUTE_SPLITS", True)
    split_fee_bps: int = int(os.getenv("SPLIT_FEE_BPS", "0"))  # 0 = no platform fee
    sandbox_simulation_enabled: bool = _bool("SANDBOX_SIMULATION_ENABLED", True)
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000")

    def validate(self) -> None:
        if not self.secret_key:
            # Deterministic per-process fallback keeps local dev running, but is never
            # acceptable in production. main.py refuses to boot in production without it.
            self.secret_key = "dev-only-insecure-key-change-me"
        if self.paystack_secret_key.startswith("sk_live_") and not self.allow_live_paystack:
            raise RuntimeError(
                "Refusing to start with a LIVE Paystack key. PaySplit must never move real money "
                "in this environment. Use sk_test_ keys or set ALLOW_LIVE_PAYSTACK=true deliberately."
            )

    @property
    def paystack_mode(self) -> str:
        if self.paystack_secret_key.startswith("sk_test_"):
            return "test"
        if self.paystack_secret_key.startswith("sk_live_"):
            return "live"
        return "unconfigured"


settings = Settings()
settings.validate()
