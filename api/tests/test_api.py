"""API tests. They need a DISPOSABLE local database built with the normal build
order and loaded with sample_data/load_sample_data.sql, plus the env vars in
api/.env.example. Every money movement goes through the stored procedures.

    pytest api/tests -q
"""
import os
import uuid
from decimal import Decimal

import pytest

pytest.importorskip("fastapi")
if not os.environ.get("LEDGERCORE_DB_CUSTOMER_PASSWORD"):
    pytest.skip("set the LEDGERCORE_DB_* variables to run the API tests", allow_module_level=True)

os.environ.setdefault("LEDGERCORE_LOGIN_PER_MINUTE", "1000")  # these tests sign in often
from fastapi.testclient import TestClient  # noqa: E402

from api.main import app  # noqa: E402
from api.money import AmountError, parse_amount  # noqa: E402

H = {"X-LedgerCore": "1"}
SPAN = {"start": "2000-01-01", "end": "2099-12-31"}
DEMO = "LedgerDemo#2026"
ADMIN_PW = os.environ.get("LEDGERCORE_ADMIN_APP_PASSWORD", "Admin#2026")


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def login(c, email, pw=DEMO):
    c.cookies.clear()
    r = c.post("/api/auth/login", json={"email": email, "password": pw}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------------------------- unit
@pytest.mark.parametrize("raw,ok", [("1", "1.00"), ("1000.5", "1000.50"), ("0.01", "0.01"), ("1000000000", "1000000000.00")])
def test_parse_amount_ok(raw, ok):
    assert parse_amount(raw) == Decimal(ok)


@pytest.mark.parametrize("raw", [100.5, 1, "0", "-5", "1.005", "1e3", "abc", "1000000000.01", "", None, True])
def test_parse_amount_rejects(raw):
    with pytest.raises(AmountError):
        parse_amount(raw)


# --------------------------------------------------------------- auth
def test_health_and_signed_out_session(client):
    assert client.get("/api/health").status_code == 200
    client.cookies.clear()
    r = client.get("/api/session")
    assert r.status_code == 200 and r.json()["user"] is None
    assert client.get("/api/me/accounts").status_code == 401


def test_csrf_header_required(client):
    r = client.post("/api/auth/login", json={"email": "maya.rafiq@demo.invalid", "password": DEMO})
    assert r.status_code == 403 and r.json()["code"] == "csrf"


def test_wrong_password_is_generic(client):
    r = client.post("/api/auth/login", json={"email": "maya.rafiq@demo.invalid", "password": "nope"}, headers=H)
    assert r.status_code == 401
    assert "incorrect" in r.json()["message"].lower()


def test_cookie_is_httponly_strict(client):
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": "maya.rafiq@demo.invalid", "password": DEMO}, headers=H)
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=strict" in sc


def test_sign_up_name_rule(client):
    r = client.post("/api/auth/register", headers=H, json={"full_name": "=HYPERLINK(1)", "email": f"t{uuid.uuid4().hex[:6]}@test.invalid", "password": "Secret#2026x"})
    assert r.status_code == 422 and "Name can only use" in r.json()["message"]


# ----------------------------------------------------------- customer
def test_customer_reads(client):
    login(client, "maya.rafiq@demo.invalid")
    accts = client.get("/api/me/accounts").json()
    assert accts and all(isinstance(a["balance"], str) for a in accts)  # never floats
    a = accts[0]
    assert client.get(f"/api/me/accounts/{a['account_id']}/history", params=SPAN).status_code == 200
    assert client.get("/api/me/activity").status_code == 200
    assert client.get("/api/admin/overview").status_code == 403


def test_history_page_zero_refused(client):
    login(client, "maya.rafiq@demo.invalid")
    a = client.get("/api/me/accounts").json()[0]
    r = client.get(f"/api/me/accounts/{a['account_id']}/history", params={**SPAN, "page": 0})
    assert r.status_code == 422


def test_other_customers_account_hidden(client):
    login(client, "omar.shah@demo.invalid")
    omar_id = client.get("/api/me/accounts").json()[0]["account_id"]
    login(client, "maya.rafiq@demo.invalid")
    r = client.get(f"/api/me/accounts/{omar_id}/history", params=SPAN)
    assert r.status_code in (403, 404, 422)


def test_transfer_idempotent_and_exact(client):
    login(client, "maya.rafiq@demo.invalid")
    a = client.get("/api/me/accounts").json()[0]
    login(client, "noor.siddiqui@demo.invalid")
    noor = client.get("/api/me/accounts").json()[0]["account_number"]
    login(client, "maya.rafiq@demo.invalid")
    before = Decimal(a["balance"])
    key = f"t-{uuid.uuid4().hex}"
    body = {"from_id": a["account_id"], "to_number": noor, "amount": "12.34", "key": key}
    r1 = client.post("/api/me/transfers", json=body, headers=H)
    r2 = client.post("/api/me/transfers", json=body, headers=H)
    assert r1.status_code == 201, r1.text
    assert r2.json()["txn_id"] == r1.json()["txn_id"]
    after = Decimal(next(x for x in client.get("/api/me/accounts").json() if x["account_id"] == a["account_id"])["balance"])
    assert before - after == Decimal("12.34")


def _acct(c, email, bank):
    login(c, email)
    return next(a for a in c.get("/api/me/accounts").json() if bank in a["bank_name"])


def test_scheduled_payment_customer_flow(client):
    """Create -> list -> duplicate refused -> pause/resume -> runner pays it -> pause again."""
    from datetime import date, timedelta
    maya = client.get("/api/me/accounts").json() if login(client, "maya.rafiq@demo.invalid") else None
    src = next(a for a in maya if Decimal(a["balance"]) > 1000)
    noor_no = _acct(client, "noor.siddiqui@demo.invalid", "Habib")["account_number"]
    login(client, "maya.rafiq@demo.invalid")
    amt = f"{5 + uuid.uuid4().int % 90}.{uuid.uuid4().int % 90 + 10}"
    body = {"from_id": src["account_id"], "to_number": noor_no, "amount": amt, "frequency": "weekly", "start": date.today().isoformat()}

    r = client.post("/api/me/scheduled", json=body, headers=H)
    assert r.status_code == 201, r.text
    sid = r.json()["schedule_id"]
    assert r.json()["frequency"] == "WEEKLY"

    mine = {x["schedule_id"]: x for x in client.get("/api/me/scheduled").json()}
    assert mine[sid]["is_active"] == 1 and mine[sid]["amount"] == amt and mine[sid]["payee_name"] == "Noor S."
    assert client.post("/api/me/scheduled", json=body, headers=H).status_code == 422          # identical active one

    # another customer cannot see or change it
    login(client, "omar.shah@demo.invalid")
    assert sid not in [x["schedule_id"] for x in client.get("/api/me/scheduled").json()]
    assert client.post(f"/api/me/scheduled/{sid}/pause", headers=H).status_code == 422
    login(client, "maya.rafiq@demo.invalid")

    # paused: the runner must skip it
    assert client.post(f"/api/me/scheduled/{sid}/pause", headers=H).json()["is_active"] in (0, False)
    login(client, "admin@ledgercore.pk", ADMIN_PW)
    assert client.post("/api/admin/scheduled/run", headers=H).status_code == 200
    login(client, "maya.rafiq@demo.invalid")
    before = Decimal(next(a for a in client.get("/api/me/accounts").json() if a["account_id"] == src["account_id"])["balance"])

    # resumed with a date in the past -> brought forward, still due today, so the runner pays once
    client.post(f"/api/me/scheduled/{sid}/resume", headers=H)
    login(client, "admin@ledgercore.pk", ADMIN_PW)
    assert client.post("/api/admin/scheduled/run", headers=H).status_code == 200
    login(client, "maya.rafiq@demo.invalid")
    after = Decimal(next(a for a in client.get("/api/me/accounts").json() if a["account_id"] == src["account_id"])["balance"])
    assert before - after == Decimal(amt)
    row = next(x for x in client.get("/api/me/scheduled").json() if x["schedule_id"] == sid)
    assert row["next_run_at"][:10] == (date.today() + timedelta(days=7)).isoformat()
    client.post(f"/api/me/scheduled/{sid}/pause", headers=H)                                    # tidy up


def test_scheduled_payment_rules(client):
    from datetime import date, timedelta
    login(client, "maya.rafiq@demo.invalid")
    src = next(a for a in client.get("/api/me/accounts").json() if a["bank_name"].startswith("Habib"))
    omar_no = _acct(client, "omar.shah@demo.invalid", "Muslim")["account_number"]
    login(client, "maya.rafiq@demo.invalid")
    good = {"from_id": src["account_id"], "to_number": "1" * 16, "amount": "10.00", "frequency": "MONTHLY", "start": date.today().isoformat()}
    cases = [
        {**good, "to_number": omar_no},                                                # other bank
        {**good, "to_number": src["account_number"]},                                  # itself
        {**good, "frequency": "yearly"},
        {**good, "amount": 10.5},                                                      # float refused
        {**good, "amount": "0"},
        {**good, "start": (date.today() - timedelta(days=1)).isoformat()},             # past
        {**good, "start": "not-a-date"},
        {**good, "from_id": 999999},                                                   # not mine
    ]
    for c in cases:
        assert client.post("/api/me/scheduled", json=c, headers=H).status_code == 422, c
    assert client.post("/api/me/scheduled", json=good).status_code == 403              # CSRF header
    assert client.post("/api/me/scheduled/999999/pause", headers=H).status_code == 422
    assert client.post("/api/me/scheduled/1/delete", headers=H).status_code == 404
    login(client, "admin@ledgercore.pk", ADMIN_PW)
    assert client.get("/api/me/scheduled").status_code == 403
    assert client.post("/api/me/scheduled", json=good, headers=H).status_code == 403


def test_transfer_float_and_cap_refused(client):
    login(client, "maya.rafiq@demo.invalid")
    a = client.get("/api/me/accounts").json()[0]
    for amt in (5.5, "1000000000.01"):
        r = client.post("/api/me/transfers", headers=H, json={"from_id": a["account_id"], "to_number": "1" * 16, "amount": amt, "key": f"t-{uuid.uuid4().hex}"})
        assert r.status_code == 422


def test_lookup_rate_limited(client):
    login(client, "hamza.ali@demo.invalid")
    codes = [client.get(f"/api/lookup/{'1' * 16}").status_code for _ in range(35)]
    assert 429 in codes


# -------------------------------------------------------------- admin
def test_admin_reads(client):
    login(client, "admin@ledgercore.pk", ADMIN_PW)
    for path in ("overview", "customers", "accounts", "transactions", "requests", "settlement", "recon", "reports", "scheduled", "activity", "settings"):
        r = client.get(f"/api/admin/{path}")
        assert r.status_code == 200, (path, r.text)
    by_type = client.get("/api/admin/overview").json()["by_type"]
    assert all(t["txn_type"] != "SETTLEMENT" for t in by_type)


def test_admin_cannot_use_customer_routes(client):
    login(client, "admin@ledgercore.pk", ADMIN_PW)
    assert client.get("/api/me/accounts").status_code == 403


def test_logout_ends_session(client):
    login(client, "maya.rafiq@demo.invalid")
    assert client.post("/api/auth/logout", headers=H).status_code == 200
    assert client.get("/api/me/accounts").status_code == 401


def test_errors_do_not_leak_sql(client):
    login(client, "maya.rafiq@demo.invalid")
    r = client.get("/api/me/accounts/999999/history", params=SPAN)
    assert "SQL" not in r.text and "pymysql" not in r.text.lower()


def test_login_rate_limit_setting():
    from api import main
    assert main.store is None or main.store.s.login_per_minute >= 1
