"""LedgerCore API: the backend for the React app in web/.

Run (from the repo root):
    pip install -r api/requirements.txt
    cp api/.env.example api/.env        # fill in the two MySQL passwords
    uvicorn api.main:app --port 8000

Rules this file keeps:
  * Money and accounts change ONLY through the existing stored procedures.
    No procedure parameter was added or changed.
  * Authorization is MySQL's: each session uses the customer or admin MySQL
    login, and the procedures/views check APP_SESSION. The checks below
    (require_admin) only give a clean 403 earlier.
  * Amounts are decimal strings in and out. Never floats.
"""
import time
import logging
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import admin_queries as Q
from . import config, dbx
from .errors import translate
from .money import AmountError, account_number, parse_amount
from .sessions import COOKIE, SessionStore

settings = None
store = None


@asynccontextmanager
async def lifespan(_app):
    global settings, store
    settings = config.load()
    store = SessionStore(settings)
    yield
    store.close_all()


app = FastAPI(title="LedgerCore API", version="1.0", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")


def _origins():
    try:
        return list(config.load().allowed_origins)
    except RuntimeError:
        return []


app.add_middleware(CORSMiddleware, allow_origins=_origins(), allow_credentials=True,
                   allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "X-LedgerCore"])


# --------------------------------------------------------------------------- JSON
def clean(value):
    """Decimals -> '1500.00' strings, dates -> ISO strings, recursively."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode()
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def ok(data=None, status=200):
    return JSONResponse(clean(data if data is not None else {"ok": True}), status_code=status)


@app.exception_handler(AmountError)
async def amount_error(_req, exc):
    return JSONResponse({"code": "invalid", "message": str(exc)}, status_code=422)


@app.exception_handler(HTTPException)
async def http_error(_req, exc):
    body = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
    return JSONResponse(body, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def request_validation_error(_req, _exc):
    return JSONResponse(
        {"code": "validation", "message": "Invalid request. Check the provided fields."},
        status_code=422,
    )


@app.exception_handler(Exception)
async def unexpected_error(_req, exc):
    status, body = translate(exc)
    return JSONResponse(body, status_code=status)


# -------------------------------------------------------------------- guards
def csrf(request: Request):
    """Writes must carry a custom header. Browsers can't send it cross-site
    without a CORS preflight, which this API only allows for its own origin."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-LedgerCore") != "1":
        raise HTTPException(403, {"code": "csrf", "message": "Missing request header."})


_login_hits = defaultdict(deque)


def rate_limit_login(request: Request):
    ip = request.client.host if request.client else "?"
    q, now = _login_hits[ip], time.monotonic()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= (store.s.login_per_minute if store else 10):
        raise HTTPException(429, {"code": "rate", "message": "Too many attempts from this device. Wait a minute."})
    q.append(now)


def session(request: Request, _=Depends(csrf)):
    sess = store.get(request.cookies.get(COOKIE))
    if not sess:
        raise HTTPException(401, {"code": "session_ended", "message": "Your session ended. Sign in again."})
    return sess


def require_admin(sess=Depends(session)):
    if not sess.is_admin:
        raise HTTPException(403, {"code": "forbidden", "message": "This page is for bank staff."})
    return sess


def require_customer(sess=Depends(session)):
    if sess.is_admin:
        raise HTTPException(403, {"code": "forbidden", "message": "This is for customers."})
    return sess


def run(sess, fn):
    """Use the session's own connection, one request at a time."""
    try:
        with sess.lock:
            store.touch(sess)
            return fn(sess.conn)
    except dbx.Error as error:
        if dbx.code(error) in dbx.CONNECTION_LOST:
            store.end(sess.sid)
            raise HTTPException(401, {"code": "session_ended",
                                      "message": "The connection to the bank was lost. Sign in again."})
        status, body = translate(error)
        raise HTTPException(status, body)
    except AmountError as error:
        raise HTTPException(422, {"code": "invalid", "message": str(error)})


def first(rows):
    return rows[0] if rows else None


def call1(conn, proc, *args):
    res = dbx.call(conn, proc, *args)
    if not res or not res[0] or not isinstance(res[0][0], dict):
        raise RuntimeError(f"{proc} returned no result row")
    return dict(res[0][0])


def call_void(conn, proc, *args):
    dbx.call(conn, proc, *args)


def body_text(body, field, max_length, optional=False):
    value = body.get(field)
    if value is None and optional:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise HTTPException(422, {"code": "validation", "message": f"{field} must be text of at most {max_length} characters."})
    return value


def body_id(body, field):
    value = body.get(field)
    if isinstance(value, bool):
        value = None
    elif isinstance(value, str):
        value = value.strip()
        if not value.isascii() or not value.isdigit():
            value = None
    elif not isinstance(value, int):
        value = None
    if value is None or int(value) <= 0 or int(value) > 2_147_483_647:
        raise HTTPException(422, {"code": "validation", "message": f"{field} must be a positive integer."})
    return int(value)


def need_key(body):
    key = body.get("key")
    if not isinstance(key, str):
        raise HTTPException(422, {"code": "invalid", "message": "A request key is required."})
    key = key.strip()
    if not (8 <= len(key) <= 64):
        raise HTTPException(422, {"code": "invalid", "message": "A request key is required."})
    return key


def parse_day(raw, name):
    try:
        if not isinstance(raw, str):
            raise ValueError
        return date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(422, {"code": "invalid", "message": f"{name} must be a date like 2026-12-07"})


# ---------------------------------------------------------------------- auth

@app.post("/api/auth/login", dependencies=[Depends(csrf), Depends(rate_limit_login)])
def login(response: Response, body: dict = Body(...)):
    email = body_text(body, "email", 150)
    password = body_text(body, "password", 100)

    try:
        sess = store.sign_in(email, password)
    except Exception as error:  # noqa: BLE001
        if isinstance(error, dbx.Error) and dbx.code(error) == 1644:
            message = dbx.message(error)
            if message == "Wrong email or password":
                raise HTTPException(401, {"code": "invalid_credentials", "message": "Email or password is incorrect."})
            if message.startswith("Too many wrong attempts."):
                raise HTTPException(429, {"code": "rate", "message": message})
        logging.getLogger("ledgercore.api").exception("Login failed")
        status, data = translate(error)
        raise HTTPException(status_code=status, detail=data)

    response.set_cookie(
        COOKIE,
        sess.sid,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
        max_age=60 * 60 * 12,
        path="/"
    )
    return clean({"user": sess.user})



@app.post("/api/auth/register", dependencies=[Depends(csrf), Depends(rate_limit_login)])
def register(body: dict = Body(...)):
    full_name = body_text(body, "full_name", 100)
    email = body_text(body, "email", 150)
    phone = body_text(body, "phone", 20, optional=True)
    password = body_text(body, "password", 100)
    try:
        cid = store.sign_up(full_name, email, phone or None, password)
    except Exception as error:   # noqa: BLE001
        status, data = translate(error)
        raise HTTPException(status, data)
    return ok({"customer_id": cid}, 201)


@app.post("/api/auth/logout", dependencies=[Depends(csrf)])
def logout(request: Request, response: Response):
    store.end(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", httponly=True,
                           secure=settings.cookie_secure, samesite="strict")
    return {"ok": True}


@app.get("/api/session")
def current_session(request: Request):
    """Who is signed in on this browser, or null. Never 401, so the app can start quietly."""
    sess = store.get(request.cookies.get(COOKIE))
    return clean({"user": sess.user if sess else None})


@app.get("/api/me")
def me(sess=Depends(session)):
    return clean({"user": sess.user})


@app.get("/api/health")
def health():
    return {"ok": True, "sessions": store.count() if store else 0}


# ------------------------------------------------------------ shared reads
@app.get("/api/banks")
def banks(sess=Depends(session)):
    return ok(run(sess, lambda c: dbx.query(c, "SELECT bank_id, bank_name, bank_code FROM BANK ORDER BY bank_id")))


@app.get("/api/account-types")
def account_types(sess=Depends(session)):
    return ok(run(sess, lambda c: dbx.query(
        c, "SELECT account_type_id, type_name, daily_limit FROM ACCOUNT_TYPE WHERE type_name <> 'SYSTEM' ORDER BY account_type_id")))


@app.get("/api/lookup/{number}")
def lookup(number: str, sess=Depends(session)):
    """sp_find_account. Rate-limited per session: 30 lookups a minute (QA SEC-04)."""
    now = time.monotonic()
    sess.lookups[:] = [t for t in sess.lookups if now - t < 60]
    if len(sess.lookups) >= 30:
        raise HTTPException(429, {"code": "rate", "message": "Too many lookups. Wait a minute."})
    sess.lookups.append(now)
    try:
        num = account_number(number)
    except AmountError as error:
        raise HTTPException(422, {"code": "invalid", "message": str(error)})
    return ok(run(sess, lambda c: call1(c, "sp_find_account", num)))


# ---------------------------------------------------------------- customer
@app.get("/api/me/accounts")
def my_accounts(sess=Depends(require_customer)):
    return ok(run(sess, lambda c: dbx.query(c, "SELECT account_id, account_number, bank_name, type_name, balance, status, opened_at "
                                                "FROM v_my_accounts ORDER BY account_id")))


@app.post("/api/me/accounts")
def open_account(body: dict = Body(...), sess=Depends(require_customer)):
    return ok(run(sess, lambda c: call1(c, "sp_open_account", sess.user["customer_id"],
                                         body_id(body, "bank_id"), body_id(body, "account_type_id"))), 201)


@app.get("/api/me/activity")
def my_activity(limit: int = 200, sess=Depends(require_customer)):
    return ok(run(sess, lambda c: (dbx.call(c, "sp_my_activity", max(1, min(int(limit), 200))) or [[]])[0]))


@app.post("/api/me/activity/seen")
def activity_seen(sess=Depends(require_customer)):
    run(sess, lambda c: dbx.call(c, "sp_mark_activity_seen"))
    return ok()


@app.get("/api/me/accounts/{account_id}/history")
def history(account_id: int, start: str, end: str, page: int = 1, sess=Depends(require_customer)):
    s, e = parse_day(start, "start"), parse_day(end, "end")

    def go(c):
        res = dbx.call(c, "sp_account_history", account_id, s, e, page)
        return {"lines": res[0] if res else [], "page": first(res[1]) if len(res) > 1 else None}
    return ok(run(sess, go))


@app.get("/api/me/accounts/{account_id}/balance")
def balance_at(account_id: int, on: str, sess=Depends(require_customer)):
    d = parse_day(on, "on")
    return ok(run(sess, lambda c: call1(c, "sp_balance_at", account_id, d)))


@app.post("/api/me/transfers")
def transfer(body: dict = Body(...), sess=Depends(require_customer)):
    """Same bank -> sp_transfer_intra, other bank -> sp_transfer_inter.
    The receiver's bank comes from sp_find_account, never from the browser."""
    key = need_key(body)
    amount = parse_amount(body.get("amount"))
    to_number = account_number(body.get("to_number"))
    from_id = body_id(body, "from_id")

    def go(c):
        mine = first(dbx.query(c, "SELECT account_id, account_number, bank_name FROM v_my_accounts WHERE account_id = %s", (from_id,)))
        if not mine:
            raise HTTPException(422, {"code": "rule", "message": "You can only use your own accounts"})
        if mine["account_number"] == to_number:
            raise HTTPException(422, {"code": "rule", "message": "That is the account you are sending from."})
        to = call1(c, "sp_find_account", to_number)
        src_bank = first(dbx.query(c, "SELECT bank_id FROM BANK WHERE bank_name = %s", (mine["bank_name"],)))
        if to.get("bank_id") == (src_bank or {}).get("bank_id"):
            res = call1(c, "sp_transfer_intra", from_id, to["account_id"], amount, key)
            res["kind"] = "intra"
        else:
            res = call1(c, "sp_transfer_inter", from_id, to["bank_id"], to_number, amount, key)
            res["kind"] = "inter"
        res.update({"to_name": to.get("holder_name") or to.get("holder"), "to_bank": to.get("bank_code"), "amount": amount})
        return res
    return ok(run(sess, go), 201)


FREQUENCIES = ("DAILY", "WEEKLY", "MONTHLY")


@app.get("/api/me/scheduled")
def my_scheduled(sess=Depends(require_customer)):
    return ok(run(sess, lambda c: dbx.query(
        c, "SELECT schedule_id, from_account_id, from_account, to_account, to_bank_code, payee_name, amount, frequency, "
           "next_run_at, is_active FROM v_my_scheduled_payments ORDER BY is_active DESC, next_run_at, schedule_id")))


@app.post("/api/me/scheduled")
def create_scheduled(body: dict = Body(...), sess=Depends(require_customer)):
    """Standing payment between two accounts of the SAME bank (what
    sp_run_scheduled_payments can pay). The receiver is resolved by
    sp_find_account, never taken from the browser."""
    amount = parse_amount(body.get("amount"))
    to_number = account_number(body.get("to_number"))
    from_id = body_id(body, "from_id")
    frequency = body_text(body, "frequency", 10).strip().upper()
    if frequency not in FREQUENCIES:
        raise HTTPException(422, {"code": "invalid", "message": "Frequency must be daily, weekly or monthly."})
    start = parse_day(body.get("start"), "start")

    def go(c):
        mine = first(dbx.query(c, "SELECT account_id, account_number, bank_name FROM v_my_accounts WHERE account_id = %s", (from_id,)))
        if not mine:
            raise HTTPException(422, {"code": "rule", "message": "You can only use your own accounts"})
        if mine["account_number"] == to_number:
            raise HTTPException(422, {"code": "rule", "message": "That is the account you are paying from."})
        to = call1(c, "sp_find_account", to_number)
        src_bank = first(dbx.query(c, "SELECT bank_id FROM BANK WHERE bank_name = %s", (mine["bank_name"],)))
        if to.get("bank_id") != (src_bank or {}).get("bank_id"):
            raise HTTPException(422, {"code": "rule", "message": "Scheduled payments can only go to accounts in the same bank."})
        res = call1(c, "sp_schedule_payment", from_id, to["account_id"], amount, frequency, start)
        res.update({"to_name": to.get("holder_name"), "to_bank": to.get("bank_code"), "amount": amount})
        return res
    return ok(run(sess, go), 201)


@app.post("/api/me/scheduled/{schedule_id}/{action}")
def set_scheduled(schedule_id: int, action: str, sess=Depends(require_customer)):
    if action not in ("pause", "resume"):
        raise HTTPException(404, {"code": "not_found", "message": "Unknown action."})
    if not (0 < schedule_id <= 2_147_483_647):
        raise HTTPException(422, {"code": "validation", "message": "schedule_id must be a positive integer."})
    return ok(run(sess, lambda c: call1(c, "sp_set_scheduled_payment_active", schedule_id, 1 if action == "resume" else 0)))


@app.get("/api/me/requests")
def my_requests(sess=Depends(require_customer)):
    return ok(run(sess, lambda c: dbx.query(c, "SELECT request_id, account_id, account_number, request_type, amount, status, reason, "
                                                "requested_at, reviewed_at, txn_id, cancelled_at FROM v_my_account_requests "
                                                "ORDER BY requested_at DESC, request_id DESC LIMIT 200")))


@app.post("/api/me/requests/{kind}")
def cash_request(kind: str, body: dict = Body(...), sess=Depends(require_customer)):
    if kind not in ("deposit", "withdrawal"):
        raise HTTPException(404, {"code": "not_found", "message": "Unknown request type."})
    key, amount = need_key(body), parse_amount(body.get("amount"))
    proc = "sp_submit_deposit_request" if kind == "deposit" else "sp_submit_withdrawal_request"
    return ok(run(sess, lambda c: call1(c, proc, body_id(body, "account_id"), amount, key)), 201)


@app.delete("/api/me/requests/{request_id}")
def cancel_request(request_id: int, sess=Depends(require_customer)):
    return ok(run(sess, lambda c: call_void(c, "sp_cancel_account_request", request_id)))


@app.post("/api/me/accounts/{account_id}/freeze")
def freeze_mine(account_id: int, sess=Depends(require_customer)):
    return ok(run(sess, lambda c: call_void(c, "sp_freeze_account", account_id)))


@app.post("/api/me/accounts/{account_id}/unfreeze-request")
def unfreeze_request(account_id: int, body: dict = Body(...), sess=Depends(require_customer)):
    key = need_key(body)
    return ok(run(sess, lambda c: call1(c, "sp_request_account_unfreeze", account_id, key)), 201)


@app.post("/api/me/accounts/{account_id}/closure-request")
def closure_request(account_id: int, body: dict = Body(...), sess=Depends(require_customer)):
    key = need_key(body)
    return ok(run(sess, lambda c: call1(c, "sp_request_account_closure", account_id, key)), 201)


@app.post("/api/me/accounts/{account_id}/statement")
def statement(account_id: int, body: dict = Body(...), sess=Depends(require_customer)):
    s, e = parse_day(body.get("start"), "start"), parse_day(body.get("end"), "end")
    if e < s:
        raise HTTPException(422, {"code": "invalid", "message": "The end date is before the start date."})

    def go(c):
        res = dbx.call(c, "sp_generate_statement", account_id, s, e)
        return {"head": first(res[0]) if res else None, "lines": res[1] if len(res) > 1 else []}
    return ok(run(sess, go))


# -------------------------------------------------------------------- admin
def days_param(days: int):
    return max(1, min(int(days), 366)) - 1


@app.get("/api/admin/overview")
def overview(days: int = 7, sess=Depends(require_admin)):
    def go(c):
        vol = {r["day"]: r for r in dbx.query(c, Q.VOLUME, (days_param(days),))}
        today = first(dbx.query(c, "SELECT CURDATE() AS d"))["d"]
        series = []
        for i in range(days_param(days), -1, -1):
            d = today - timedelta(days=i)
            r = vol.get(d)
            series.append({"day": d, "n": int(r["n"]) if r else 0, "amount": r["amount"] if r else Decimal("0")})
        return {"totals": first(dbx.query(c, Q.OVERVIEW)), "volume": series,
                "by_type": dbx.query(c, Q.BY_TYPE, (29,)), "latest": dbx.query(c, Q.TXN_SELECT + " ORDER BY t.txn_id DESC LIMIT 8"),
                "last_recon": first(dbx.query(c, Q.LAST_RECON, (1,))), "today": today}
    return ok(run(sess, go))


@app.get("/api/admin/customers")
def customers(q: str = "", sess=Depends(require_admin)):
    like = f"%{q.strip()}%"
    return ok(run(sess, lambda c: dbx.query(c, Q.CUSTOMERS, (q.strip(), like, like, like))))


@app.get("/api/admin/customers/{customer_id}")
def customer(customer_id: int, sess=Depends(require_admin)):
    def go(c):
        cust = first(dbx.query(c, "SELECT customer_id, full_name, email, phone, role, created_at FROM CUSTOMER WHERE customer_id = %s", (customer_id,)))
        if not cust:
            raise HTTPException(404, {"code": "not_found", "message": "No such customer."})
        accs = dbx.query(c, Q.ACCOUNTS, ("", "%%", "%%", "%%", "All", "All", "All", "All", customer_id, customer_id))
        reqs = dbx.query(c, Q.REQUEST_SELECT + " WHERE r.customer_id = %s ORDER BY r.requested_at DESC LIMIT 20", (customer_id,))
        return {"customer": cust, "accounts": accs, "requests": reqs}
    return ok(run(sess, go))


@app.get("/api/admin/accounts")
def accounts(q: str = "", status: str = "All", kind: str = "CUSTOMER", sess=Depends(require_admin)):
    like = f"%{q.strip()}%"
    return ok(run(sess, lambda c: dbx.query(c, Q.ACCOUNTS, (q.strip(), like, like, like, status, status, kind, kind, None, None))))


@app.get("/api/admin/accounts/{account_id}")
def account(account_id: int, sess=Depends(require_admin)):
    def go(c):
        a = first(dbx.query(c, Q.ACCOUNT, (account_id,)))
        if not a:
            raise HTTPException(404, {"code": "not_found", "message": "No such account."})
        return {"account": a, "ledger": dbx.query(c, Q.ACCOUNT_LEDGER, (account_id,))}
    return ok(run(sess, go))


@app.post("/api/admin/accounts/{account_id}/freeze")
def admin_freeze(account_id: int, sess=Depends(require_admin)):
    return ok(run(sess, lambda c: call_void(c, "sp_freeze_account", account_id)))


@app.post("/api/admin/accounts/{account_id}/close")
def admin_close(account_id: int, sess=Depends(require_admin)):
    return ok(run(sess, lambda c: call_void(c, "sp_close_account", account_id)))


@app.get("/api/admin/transactions")
def transactions(q: str = "", type: str = "All", status: str = "All", days: int = 30, page: int = 1,
                 sess=Depends(require_admin)):
    page, size = max(1, page), 25

    def go(c):
        today = first(dbx.query(c, "SELECT CURDATE() AS d"))["d"]
        start = today - timedelta(days=days_param(days))
        like = f"%{q.strip()}%"
        args = (q.strip(), q.strip(), like, like, like, like, like, type, type, status, status, start, today)
        total = first(dbx.query(c, Q.TXN_COUNT + Q.TXN_WHERE, args))["n"]
        rows = dbx.query(c, Q.TXN_SELECT + Q.TXN_WHERE + " ORDER BY t.txn_id DESC LIMIT %s OFFSET %s", args + (size, (page - 1) * size))
        return {"rows": rows, "total": total, "page": page, "pages": max(1, -(-total // size))}
    return ok(run(sess, go))


@app.get("/api/admin/transactions/{txn_id}")
def transaction(txn_id: int, sess=Depends(require_admin)):
    def go(c):
        t = first(dbx.query(c, Q.TXN_SELECT + " WHERE t.txn_id = %s", (txn_id,)))
        if not t:
            raise HTTPException(404, {"code": "not_found", "message": "No such transaction."})
        return {"txn": t, "lines": dbx.query(c, Q.TXN_LINES, (txn_id,))}
    return ok(run(sess, go))


@app.get("/api/admin/requests")
def requests_list(status: str = "PENDING", sess=Depends(require_admin)):
    sql = Q.REQUEST_SELECT + (" WHERE r.status = 'PENDING' ORDER BY r.requested_at, r.request_id" if status == "PENDING"
                              else " WHERE r.status <> 'PENDING' ORDER BY COALESCE(r.reviewed_at, r.cancelled_at, r.requested_at) DESC LIMIT 50")
    return ok(run(sess, lambda c: dbx.query(c, sql)))


@app.post("/api/admin/requests/{request_id}/review")
def review(request_id: int, body: dict = Body(...), sess=Depends(require_admin)):
    action = body_text(body, "action", 10).upper()
    reason = (body_text(body, "reason", 255, optional=True).strip() or None)
    if reason and len(reason) > 255:
        raise HTTPException(422, {"code": "invalid", "message": "Keep the reason under 255 characters."})
    return ok(run(sess, lambda c: call1(c, "sp_review_account_request", request_id, action, reason)))


@app.get("/api/admin/cash/find/{number}")
def desk_find(number: str, sess=Depends(require_admin)):
    num = account_number(number) if number else ""

    def go(c):
        found = call1(c, "sp_find_account", num)
        bal = first(dbx.query(c, "SELECT a.balance, a.status, t.type_name, t.daily_limit, b.bank_name FROM ACCOUNT a "
                                 "JOIN ACCOUNT_TYPE t ON t.account_type_id = a.account_type_id JOIN BANK b ON b.bank_id = a.bank_id "
                                 "WHERE a.account_id = %s", (found["account_id"],)))
        found.update(bal or {})
        return found
    return ok(run(sess, go))


@app.post("/api/admin/cash/{kind}")
def desk_post(kind: str, body: dict = Body(...), sess=Depends(require_admin)):
    if kind not in ("deposit", "withdraw"):
        raise HTTPException(404, {"code": "not_found", "message": "Unknown cash action."})
    key, amount = need_key(body), parse_amount(body.get("amount"))
    proc = "sp_deposit" if kind == "deposit" else "sp_withdraw"
    account_id = body_id(body, "account_id")

    def go(c):
        res = call1(c, proc, account_id, amount, key)
        res["balance"] = first(dbx.query(c, "SELECT balance FROM ACCOUNT WHERE account_id = %s", (account_id,)))["balance"]
        return res
    return ok(run(sess, go), 201)


@app.get("/api/admin/settlement")
def settlement(sess=Depends(require_admin)):
    return ok(run(sess, lambda c: {"pending": dbx.query(c, Q.PENDING_SETTLEMENT), "history": dbx.query(c, Q.SETTLEMENT_HISTORY)}))


@app.post("/api/admin/settlement/run")
def settlement_run(sess=Depends(require_admin)):
    def go(c):
        res = dbx.call(c, "sp_run_settlement")
        return {"settled": res[0] if res else [], "problems": res[1] if len(res) > 1 else []}
    return ok(run(sess, go))


@app.post("/api/admin/transfers/{txn_id}/fail")
def fail_transfer(txn_id: int, body: dict = Body(...), sess=Depends(require_admin)):
    reason = body_text(body, "reason", 255).strip()
    if not reason:
        raise HTTPException(422, {"code": "invalid", "message": "Add a reason."})
    return ok(run(sess, lambda c: call1(c, "sp_fail_transfer", txn_id, reason)))


@app.get("/api/admin/recon")
def recon(sess=Depends(require_admin)):
    def go(c):
        runs = dbx.query(c, Q.LAST_RECON, (15,))
        latest = runs[0] if runs else None
        return {"runs": runs, "totals": first(dbx.query(c, Q.LEDGER_TOTALS)),
                "discrepancies": dbx.query(c, Q.DISCREPANCIES, (latest["recon_id"],)) if latest else []}
    return ok(run(sess, go))


@app.post("/api/admin/recon/run")
def recon_run(sess=Depends(require_admin)):
    def go(c):
        res = dbx.call(c, "sp_run_reconciliation")
        return {"result": [r for rs in res for r in rs]}
    return ok(run(sess, go))


@app.get("/api/admin/reports")
def reports(days: int = 30, sess=Depends(require_admin)):
    d = days_param(days)
    return ok(run(sess, lambda c: {"daily": dbx.query(c, Q.REPORT_DAILY, (d,)), "by_bank": dbx.query(c, Q.REPORT_BY_BANK, (d,)),
                                   "by_type": dbx.query(c, Q.BY_TYPE, (d,))}))


@app.get("/api/admin/scheduled")
def scheduled(sess=Depends(require_admin)):
    return ok(run(sess, lambda c: dbx.query(c, Q.SCHEDULED)))


@app.post("/api/admin/scheduled/run")
def scheduled_run(sess=Depends(require_admin)):
    return ok(run(sess, lambda c: [r for rs in dbx.call(c, "sp_run_scheduled_payments") for r in rs]))


@app.get("/api/admin/activity")
def admin_activity(limit: int = 60, sess=Depends(require_admin)):
    return ok(run(sess, lambda c: dbx.query(c, Q.ACTIVITY, (max(1, min(limit, 200)),))))


@app.get("/api/admin/settings")
def admin_settings(sess=Depends(require_admin)):
    return ok(run(sess, lambda c: {"banks": dbx.query(c, Q.BANKS_OVERVIEW),
                                   "types": dbx.query(c, "SELECT account_type_id, type_name, daily_limit FROM ACCOUNT_TYPE ORDER BY account_type_id"),
                                   "database": settings.database, "host": settings.host, "time_zone": settings.time_zone}))


# ------------------------------------------------------ built React app (optional)
DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, {"code": "not_found", "message": "Not found."})
        return FileResponse(spa_file(DIST, path))


def spa_file(root: Path, path: str) -> Path:
    root = root.resolve()
    candidate = (root / path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        candidate = root / "index.html"
    return candidate if candidate.is_file() else root / "index.html"
