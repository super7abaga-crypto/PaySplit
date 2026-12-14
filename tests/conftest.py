import os
import tempfile

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("PAYSTACK_SECRET_KEY", "sk_test_unittest")
os.environ.setdefault("PAYSTACK_WEBHOOK_SECRET", "sk_test_unittest")
os.environ.setdefault("SEED_DEMO", "false")
os.environ.setdefault("ADMIN_EMAIL", "admin@test.local")
os.environ.setdefault("ADMIN_PASSWORD", "AdminPass123!")

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.environ["DATABASE_URL"] = f"sqlite:///{_db_path}"

from app import services  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.security import hash_password  # noqa: E402


@pytest.fixture()
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    try:
        from app import ledger
        ledger.ensure_system_accounts(session)
        session.commit()
        yield session
    finally:
        session.close()


@pytest.fixture()
def user(db):
    u = services.create_user(db, "worker@test.local", "Ada Worker", "Passw0rd!23", email_verified=True)
    db.commit()
    return u


@pytest.fixture()
def verified_user(db, user):
    user.kyc_status = "verified"
    db.commit()
    return user


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        yield c
