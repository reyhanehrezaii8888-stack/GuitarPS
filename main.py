from fastapi.responses import FileResponse, JSONResponse
import os
import hmac
import re
import secrets
import logging
import sqlite3
import time
import requests
from contextlib import closing, contextmanager
from datetime import datetime, timezone, timedelta
from threading import BoundedSemaphore
from typing import Literal
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import FastAPI, Depends, HTTPException, Query, Request, Response, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from openai import OpenAI
import jwt
from dotenv import load_dotenv
from contact_api import router as contact_router
from admin_billing import has_active_vips, init_billing, list_billing, record_manual_payment
from bale_billing import USERNAME as BALE_USERNAME_PATTERN
from bale_billing import create_order, init_bale, order_status, production_checkout_config, test_checkout_enabled
from bale_production import ProductionBalePoller


load_dotenv()

logger = logging.getLogger("guitarps")
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="GuitarPS Backend")
app.include_router(contact_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------
# تنظیمات اصلی، sms.ir و ادمین
# ---------------------------------------------------------------
SECRET_KEY = os.getenv("SECRET_KEY", "")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = 60 * 24 * 7  # ۷ روز

AVALAI_BASE_URL = "https://api.avalai.ir/v1"

SMS_IR_API_KEY = os.getenv("SMS_IR_API_KEY", "")
SMS_IR_TEMPLATE_ID = os.getenv("SMS_IR_TEMPLATE_ID", "")

# اطلاعات ورود به پنل ادمین
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ADMIN_PUBLIC_ORIGIN = os.getenv("ADMIN_PUBLIC_ORIGIN", "https://app.guitarreyhane.ir")

# ---------------------------------------------------------------
# مسیر دیتابیس SQLite
# ---------------------------------------------------------------
DB_FILE = os.getenv("DB_PATH", "/data/guitarps.db")
MAX_FREE_ANALYSES = 3
OTP_TTL = 300
OTP_SEND_RULES = ((1, 60), (3, 900))
OTP_GLOBAL_SEND_RULES = ((100, 900),)
OTP_VERIFY_RULES = ((5, OTP_TTL),)
PASSWORD_LOGIN_RULES = ((6, 900),)
PASSWORD_GLOBAL_RULES = ((120, 60),)
ADMIN_FAILURE_RULES = ((10, 900),)
ADMIN_PAGE_SIZE = 25
ADMIN_PRIVATE_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
PROFILE_TTL = 15 * 60
PROFILE_COOKIE = "__Host-guitarps-profile"
PASSWORD_HASHER = PasswordHasher()
PASSWORD_SLOTS = BoundedSemaphore(2)
# Verify an equivalent hash even when the account has no password.
DUMMY_PASSWORD_HASH = PASSWORD_HASHER.hash(secrets.token_urlsafe(32))
OTP_EVENT_RETENTION = max(window for rules in (
    OTP_SEND_RULES, OTP_GLOBAL_SEND_RULES, OTP_VERIFY_RULES, PASSWORD_LOGIN_RULES,
    PASSWORD_GLOBAL_RULES, ADMIN_FAILURE_RULES
) for _, window in rules)
OTP_DIGIT_MAP = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def get_db_connection() -> sqlite3.Connection:
    db_dir = os.path.dirname(os.path.abspath(DB_FILE))
    try:
        os.makedirs(db_dir, exist_ok=True)
    except OSError as exc:
        logger.warning("Could not create db directory %s: %s", db_dir, exc)
    conn = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT UNIQUE NOT NULL,
                used_analyses INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        columns = {row["name"] for row in cur.execute("PRAGMA table_info(users)")}
        if "used_analyses" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN used_analyses INTEGER NOT NULL DEFAULT 0")
        if "free_used_analyses" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN free_used_analyses INTEGER NOT NULL DEFAULT 0")
            cur.execute("UPDATE users SET free_used_analyses = used_analyses")
        if "display_name" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN display_name TEXT")
        if "password_hash" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
        if "session_version" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS profile_tickets (
                phone TEXT PRIMARY KEY REFERENCES users(phone) ON DELETE CASCADE,
                digest TEXT NOT NULL UNIQUE,
                expires_at REAL NOT NULL
            )
        """)
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS otp_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                code TEXT NOT NULL,
                expires_at REAL NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        cur.execute("""
            CREATE INDEX IF NOT EXISTS otp_codes_by_phone ON otp_codes(phone, id DESC)
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS otp_rate_events (
                action TEXT NOT NULL,
                subject TEXT NOT NULL,
                occurred_at REAL NOT NULL
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS otp_rate_by_subject
            ON otp_rate_events(action, subject, occurred_at)
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS otp_rate_by_time ON otp_rate_events(occurred_at)
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS submitted_challenges (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                challenge_text TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS submitted_challenges_by_user
            ON submitted_challenges(user_id, id DESC)
        """)
        init_billing(conn)
        init_bale(conn)
        conn.commit()
        logger.info("Database successfully initialized at %s", DB_FILE)
    finally:
        conn.close()


@contextmanager
def bale_transaction():
    with closing(get_db_connection()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        yield conn


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    config = production_checkout_config(DB_FILE)
    app.state.bale_poller = ProductionBalePoller(DB_FILE, bale_transaction, config) if config else None
    if app.state.bale_poller is not None:
        app.state.bale_poller.start()
    elif os.getenv('BALE_PAYMENTS_ENABLED') == '1' and not test_checkout_enabled(DB_FILE):
        logger.warning('Bale checkout is disabled: production configuration is incomplete or invalid.')


@app.on_event("shutdown")
def stop_bale_poller() -> None:
    poller = getattr(app.state, 'bale_poller', None)
    if poller is not None:
        poller.stop()


def get_ai_client() -> OpenAI:
    api_key = os.getenv("AVALAI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="کلید AVALAI_API_KEY در تنظیمات سرور یافت نشد",
        )
    return OpenAI(api_key=api_key, base_url=AVALAI_BASE_URL)


class OTPRequestIn(BaseModel):
    phone: str = Field(..., min_length=10, max_length=15)
    purpose: Literal["register", "reset"] = "register"


class OTPVerifyIn(OTPRequestIn):
    code: str = Field(..., min_length=4, max_length=8)


class PasswordLoginIn(BaseModel):
    phone: str = Field(..., min_length=10, max_length=15)
    password: str = Field(..., min_length=1, max_length=128)


class ProfilePasswordIn(BaseModel):
    phone: str = Field(..., min_length=10, max_length=15)
    name: str | None = Field(default=None, max_length=80)
    password: str = Field(..., min_length=8, max_length=128)



@app.exception_handler(RequestValidationError)
async def handle_validation(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/auth/"):
        # Default validation errors can include submitted values (including secrets).
        return JSONResponse(
            {"detail": "اطلاعات واردشده را بررسی کن."},
            status_code=422,
            headers={"Cache-Control": "no-store"},
        )
    return await request_validation_exception_handler(request, exc)


class AnalyzeIn(BaseModel):
    problem: str = Field(..., min_length=5, max_length=2000)
    level: str = Field(default="", max_length=30)
    guitar: str = Field(default="", max_length=30)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    remaining_analyses: int
    vips_active: bool


security = HTTPBearer(auto_error=False)
security_basic = HTTPBasic()


def normalize_phone(phone: str) -> str:
    digits = re.sub(r"[^0-9]", "", phone.translate(OTP_DIGIT_MAP))
    if digits.startswith("0098"):
        digits = digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("9"):
        digits = "0" + digits
    return digits


def valid_otp_phone(value: str) -> str:
    phone = normalize_phone(value)
    if not re.fullmatch(r"09[0-9]{9}", phone):
        raise HTTPException(400, detail="شماره موبایل وارد شده معتبر نیست")
    return phone


def require_auth_secret() -> str:
    if len(SECRET_KEY.strip().encode()) < 32:
        raise HTTPException(503, detail="سرویس ورود به‌درستی تنظیم نشده است")
    return SECRET_KEY


def otp_digest(purpose: str, value: str, key: str) -> str:
    return hmac.digest(key.encode(), f"guitarps:otp:{purpose}:{value}".encode(), "sha256").hex()


def reserve_otp_attempt(conn, action, subject, now, rules):
    # Caller holds a write transaction so simultaneous requests share one limit.
    for maximum, window in rules:
        oldest_blocking = conn.execute(
            """SELECT occurred_at FROM otp_rate_events
               WHERE action = ? AND subject = ? AND occurred_at > ?
               ORDER BY occurred_at DESC LIMIT 1 OFFSET ?""",
            (action, subject, now - window, maximum - 1),
        ).fetchone()
        if oldest_blocking is not None:
            retry_after = max(1, int(oldest_blocking[0] + window - now) + 1)
            raise HTTPException(
                429,
                detail="تعداد تلاش‌ها زیاد است. کمی صبر کن و دوباره تلاش کن.",
                headers={"Retry-After": str(retry_after)},
            )
    conn.execute("INSERT INTO otp_rate_events VALUES (?, ?, ?)", (action, subject, now))
    conn.execute("DELETE FROM otp_rate_events WHERE occurred_at <= ?", (now - OTP_EVENT_RETENTION,))


def create_access_token(phone: str, session_version: int) -> str:
    payload = {
        "sub": phone,
        "sv": session_version,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRE_MINUTES),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, require_auth_secret(), algorithm=JWT_ALGORITHM)


def analysis_quota(conn, user) -> dict:
    return {
        "remaining_analyses": max(0, MAX_FREE_ANALYSES - user["free_used_analyses"]),
        "vips_active": has_active_vips(conn, user["id"], int(time.time())),
    }


def signed_in(response: Response, phone: str, session_version: int) -> TokenOut:
    response.headers["Cache-Control"] = "no-store"
    with closing(get_db_connection()) as conn:
        user = conn.execute("SELECT id, free_used_analyses FROM users WHERE phone = ?", (phone,)).fetchone()
        quota = analysis_quota(conn, user)
    return TokenOut(access_token=create_access_token(phone, session_version), **quota)


@contextmanager
def password_slot():
    if not PASSWORD_SLOTS.acquire(blocking=False):
        raise HTTPException(503, detail="سرویس ورود شلوغ است. چند لحظه بعد دوباره تلاش کن.")
    try:
        yield
    finally:
        PASSWORD_SLOTS.release()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> str:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="توکن احراز هویت ارسال نشده است",
        )
    try:
        payload = jwt.decode(
            credentials.credentials, require_auth_secret(), algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="توکن منقضی شده است. لطفا مجدد وارد شوید",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="توکن نامعتبر است",
        )
    phone = payload.get("sub")
    with closing(get_db_connection()) as conn:
        user = conn.execute("SELECT session_version, password_hash FROM users WHERE phone = ?", (phone,)).fetchone()
    if user is None or not user["password_hash"] or user["session_version"] != payload.get("sv", 0):
        raise HTTPException(401, detail="نشست ورود معتبر نیست. دوباره وارد شو.")
    return phone


@app.middleware("http")
async def protect_private_responses(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path.rstrip('/')
    if path == '/admin' or path.startswith('/api/admin/'):
        response.headers.update(ADMIN_PRIVATE_HEADERS)
    if path.startswith('/api/billing/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/api/billing/bale/orders', status_code=201)
def create_bale_order(phone: str = Depends(get_current_user)):
    poller = getattr(app.state, 'bale_poller', None)
    if (poller is not None and os.getenv('BALE_PAYMENTS_ENABLED') == '1'
            and os.getenv('BALE_ACCEPT_NEW_ORDERS') == '1' and poller.ready()):
        username = poller.username
    elif test_checkout_enabled(DB_FILE):
        username = os.getenv('BALE_BOT_USERNAME', '')
    else:
        username = ''
    if not BALE_USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(503, detail='خرید با کیف پول بله فعلاً فعال نیست.')
    with closing(get_db_connection()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        user = conn.execute('SELECT id FROM users WHERE phone = ?', (phone,)).fetchone()
        if user is None:
            raise HTTPException(401, detail='حساب کاربری یافت نشد.')
        payment_id, start = create_order(conn, user['id'], int(time.time()))
    return {'id': payment_id, 'bot_url': f'https://ble.ir/{username}?start={start}'}


@app.get('/api/billing/bale/orders/{payment_id}')
def get_bale_order(payment_id: int, phone: str = Depends(get_current_user)):
    if not 0 < payment_id < 2**63:
        raise HTTPException(404)
    with closing(get_db_connection()) as conn:
        user = conn.execute('SELECT id FROM users WHERE phone = ?', (phone,)).fetchone()
        if user is None:
            raise HTTPException(401, detail='حساب کاربری یافت نشد.')
        order = order_status(conn, user['id'], payment_id, int(time.time()))
        if order is None:
            raise HTTPException(404, detail='سفارش پیدا نشد.')
        return {'status': order['status']}


def verify_admin(request: Request, credentials: HTTPBasicCredentials = Depends(security_basic)):
    # Compare against the public origin, not the internal HTTP URL after TLS termination.
    origin = request.headers.get('origin')
    if (request.headers.get('sec-fetch-site', 'none') not in {'none', 'same-origin'}
            or (origin is not None and origin != ADMIN_PUBLIC_ORIGIN)):
        raise HTTPException(403, detail="این درخواست مجاز نیست")
    if not ADMIN_USERNAME.strip() or len(ADMIN_PASSWORD.strip()) < 16:
        raise HTTPException(503, detail="دسترسی مدیریت تنظیم نشده است")
    correct_username = secrets.compare_digest(credentials.username.encode(), ADMIN_USERNAME.encode())
    correct_password = secrets.compare_digest(credentials.password.encode(), ADMIN_PASSWORD.encode())
    # Share the limit across workers and do not trust client-supplied IP headers.
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        reserve_otp_attempt(conn, "admin-failure", "*", time.time(), ADMIN_FAILURE_RULES)
        if correct_username and correct_password:
            conn.rollback()  # Successful navigation does not consume the attempt budget.
            return credentials.username
    raise HTTPException(
        401, detail="نام کاربری یا رمز عبور ادمین اشتباه است",
        headers={"WWW-Authenticate": "Basic realm=GuitarPS-admin"},
    )


@app.get("/")
def read_root():
    if os.path.exists("index.html"):
        return FileResponse("index.html")
    return {"status": "success", "message": "GuitarPS Backend is running smoothly!"}


@app.get("/admin", include_in_schema=False)
def admin_panel():
    return FileResponse(os.path.join(_BASE_DIR, "admin.html"), headers={
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        "Referrer-Policy": "no-referrer",
    })


@app.get("/api/admin/users", include_in_schema=False)
def get_admin_users(admin: str = Depends(verify_admin),
                    before: int | None = Query(None, ge=1, le=2**63 - 1)):
    with closing(get_db_connection()) as conn:
        conn.execute("BEGIN")
        stats = conn.execute(
            "SELECT COUNT(*) AS total_users, COALESCE(SUM(used_analyses), 0) "
            "AS total_analyses FROM users WHERE password_hash IS NOT NULL"
        ).fetchone()
        rows = conn.execute(
            """SELECT id, display_name, '•••••••' || substr(phone, -4) AS phone,
                      used_analyses, created_at
               FROM users WHERE password_hash IS NOT NULL AND id < ?
               ORDER BY id DESC LIMIT ?""",
            (before if before is not None else 2**63 - 1, ADMIN_PAGE_SIZE + 1),
        ).fetchall()
    page = rows[:ADMIN_PAGE_SIZE]
    return {"status": "success", **dict(stats), "users": [dict(row) for row in page],
            "next_before": page[-1]["id"] if len(rows) > ADMIN_PAGE_SIZE else None}


class BillingReason(BaseModel):
    reason: str = Field(min_length=3, max_length=240)


class ManualPayment(BaseModel):
    amount_rials: int = Field(strict=True, ge=1, le=2**53 - 1)
    reference: str = Field(min_length=1, max_length=64)


class SubscriptionGrant(BillingReason):
    user_id: int = Field(ge=1, le=2**63 - 1)
    days: int = Field(default=30, ge=1, le=365)
    manual_payment: ManualPayment | None = None


def billing_change(request: Request, payload: BillingReason) -> str:
    if request.headers.get('x-admin-action') != '1':
        raise HTTPException(403, detail='درخواست تغییر مجاز نیست.')
    reason = payload.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, detail='دلیل تغییر را وارد کن.')
    return reason


@app.get('/api/admin/billing/{section}', include_in_schema=False)
def get_billing(section: Literal['payments', 'subscriptions', 'audit'],
                admin: str = Depends(verify_admin), before: int | None = Query(None, ge=1, le=2**63 - 1),
                state: Literal['pending', 'verified', 'failed', 'refunded', 'active', 'expired', 'revoked'] | None = None):
    with closing(get_db_connection()) as conn:
        return list_billing(conn, section, before, state, ADMIN_PAGE_SIZE, int(time.time()))


@app.post('/api/admin/billing/subscriptions', include_in_schema=False, status_code=201)
def grant_subscription(request: Request, payload: SubscriptionGrant, admin: str = Depends(verify_admin)):
    reason = billing_change(request, payload)
    with closing(get_db_connection()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        now = int(time.time())
        if not conn.execute('SELECT 1 FROM users WHERE id = ? AND password_hash IS NOT NULL',
                            (payload.user_id,)).fetchone():
            raise HTTPException(404, detail='حساب تکمیل‌شده پیدا نشد.')
        if conn.execute('''SELECT 1 FROM billing_subscriptions
                           WHERE user_id = ? AND ends_at > ? AND revoked_at IS NULL''',
                        (payload.user_id, now)).fetchone():
            raise HTTPException(409, detail='این حساب از قبل اشتراک فعال دارد.')
        payment_id = None
        if payment := payload.manual_payment:
            reference = payment.reference.strip().translate(OTP_DIGIT_MAP)
            if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9-]*', reference):
                raise HTTPException(422, detail='شمارهٔ پیگیری باید فقط شامل حروف انگلیسی، عدد یا خط تیره باشد.')
            payment_id = record_manual_payment(conn, payload.user_id, payment.amount_rials,
                                               reference.upper(), datetime.fromtimestamp(now, timezone.utc).isoformat())
            if payment_id is None:
                raise HTTPException(409, detail='این شمارهٔ پیگیری قبلاً برای یک واریز دستی ثبت شده است.')
        sub_id = conn.execute('''INSERT INTO billing_subscriptions (user_id, payment_id, plan, started_at, ends_at)
                                 VALUES (?, ?, 'vips', ?, ?)''',
                              (payload.user_id, payment_id, now, now + payload.days * 86400)).lastrowid
        conn.execute('''INSERT INTO billing_audit (subscription_id, actor, action, reason, occurred_at)
                        VALUES (?, ?, 'grant', ?, ?)''', (sub_id, admin, reason, now))
    return {'id': sub_id, 'payment_id': payment_id}


@app.post('/api/admin/billing/subscriptions/{sub_id}/revoke', include_in_schema=False)
def revoke_subscription(sub_id: int, request: Request, payload: BillingReason, admin: str = Depends(verify_admin)):
    reason = billing_change(request, payload)
    if not 1 <= sub_id <= 2**63 - 1:
        raise HTTPException(422, detail='شناسهٔ اشتراک معتبر نیست.')
    with closing(get_db_connection()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        now = int(time.time())
        sub = conn.execute('SELECT revoked_at, ends_at FROM billing_subscriptions WHERE id = ?', (sub_id,)).fetchone()
        if sub is None:
            raise HTTPException(404, detail='اشتراک پیدا نشد.')
        if sub['revoked_at'] is not None or sub['ends_at'] <= now:
            raise HTTPException(409, detail='این اشتراک فعال نیست.')
        conn.execute('UPDATE billing_subscriptions SET revoked_at = ? WHERE id = ?', (now, sub_id))
        conn.execute('''INSERT INTO billing_audit (subscription_id, actor, action, reason, occurred_at)
                        VALUES (?, ?, 'revoke', ?, ?)''', (sub_id, admin, reason, now))
    return {'id': sub_id}


@app.post("/api/auth/otp/request")
def request_otp(payload: OTPRequestIn):
    phone = valid_otp_phone(payload.phone)
    key = require_auth_secret()
    try:
        template_id = int(SMS_IR_TEMPLATE_ID)
    except (TypeError, ValueError):
        template_id = 0
    if not SMS_IR_API_KEY.strip() or template_id <= 0:
        logger.warning("SMS provider is not configured")
        raise HTTPException(503, detail="سرویس ارسال پیامک در دسترس نیست")

    code = str(secrets.randbelow(90000) + 10000)
    subject = otp_digest("rate", phone, key)
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        reserve_otp_attempt(conn, "send", subject, now, OTP_SEND_RULES)
        reserve_otp_attempt(conn, "send", "*", now, OTP_GLOBAL_SEND_RULES)
        conn.execute("DELETE FROM otp_codes WHERE expires_at <= ?", (now,))
        cur = conn.execute(
            "INSERT INTO otp_codes (phone, code, expires_at, consumed) VALUES (?, ?, ?, 1)",
            (phone, otp_digest("code", f"{payload.purpose}:{phone}:{code}", key), now + OTP_TTL),
        )
        otp_id = cur.lastrowid

    try:
        response = requests.post(
            "https://api.sms.ir/v1/send/verify",
            json={
                "mobile": phone,
                "templateId": template_id,
                "parameters": [{"name": "Code", "value": code}],
            },
            headers={"X-API-KEY": SMS_IR_API_KEY, "Content-Type": "application/json"},
            timeout=10,
        )
        data = response.json() if response.status_code == 200 else None
        accepted = isinstance(data, dict) and type(data.get("status")) is int and data["status"] == 1
    except (requests.RequestException, ValueError):
        accepted = False
    if not accepted:
        logger.warning("SMS provider did not accept OTP delivery request")
        raise HTTPException(502, detail="ارسال کد انجام نشد. کمی بعد دوباره تلاش کن.")

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """UPDATE otp_codes SET consumed = 0 WHERE id = ? AND expires_at > ?
               AND id = (SELECT MAX(id) FROM otp_codes WHERE phone = ?)""",
            (otp_id, time.time(), phone),
        )
        if cur.rowcount != 1:
            raise HTTPException(503, detail="این کد دیگر معتبر نیست. دوباره کد بگیر.")
        conn.execute("UPDATE otp_codes SET consumed = 1 WHERE phone = ? AND id < ? AND consumed = 0",
                     (phone, otp_id))

    return {
        "status": "success",
        "message": "کد تایید با موفقیت ارسال شد",
    }


@app.post("/api/auth/otp/verify")
def verify_otp(payload: OTPVerifyIn, response: Response):
    phone = valid_otp_phone(payload.phone)
    code = payload.code.strip().translate(OTP_DIGIT_MAP)
    if not re.fullmatch(r"[0-9]{5}", code):
        raise HTTPException(400, detail="کد تایید باید پنج رقم باشد")

    key = require_auth_secret()
    subject = otp_digest("rate", phone, key)
    ticket = secrets.token_urlsafe(32)
    verified = already_registered = no_account = False
    needs_name = True
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        reserve_otp_attempt(conn, "verify", subject, now, OTP_VERIFY_RULES)
        row = conn.execute(
            """SELECT id, code FROM otp_codes
               WHERE phone = ? AND consumed = 0 AND expires_at > ?
               ORDER BY id DESC LIMIT 1""",
            (phone, now),
        ).fetchone()
        if row is not None and secrets.compare_digest(
            row["code"].encode(), otp_digest("code", f"{payload.purpose}:{phone}:{code}", key).encode()
        ):
            conn.execute("UPDATE otp_codes SET consumed = 1 WHERE id = ?", (row["id"],))
            user = conn.execute("SELECT display_name, password_hash FROM users WHERE phone = ?", (phone,)).fetchone()
            has_account = user is not None and bool(user["password_hash"])
            already_registered = payload.purpose == "register" and has_account
            no_account = payload.purpose == "reset" and not has_account
            if not (already_registered or no_account):
                needs_name = user is None or user["display_name"] is None
                if user is None:
                    conn.execute(
                        "INSERT INTO users (phone, used_analyses, created_at) VALUES (?, 0, ?)",
                        (phone, datetime.now(timezone.utc).isoformat()),
                    )
                conn.execute("DELETE FROM profile_tickets WHERE expires_at <= ?", (now,))
                conn.execute(
                    """INSERT INTO profile_tickets (phone, digest, expires_at) VALUES (?, ?, ?)
                       ON CONFLICT(phone) DO UPDATE SET digest = excluded.digest, expires_at = excluded.expires_at""",
                    (phone, otp_digest("profile", ticket, key), now + PROFILE_TTL),
                )
            verified = True

    if not verified:
        # Commit unsuccessful attempts too, so restarting or resending cannot reset them.
        raise HTTPException(400, detail="کد تایید اشتباه است یا منقضی شده")
    if already_registered:
        # Only disclose account existence after the caller has proved control of the phone.
        raise HTTPException(409, detail="برای این شماره حساب ساخته شده است. وارد شو یا رمزت را بازیابی کن.")
    if no_account:
        raise HTTPException(409, detail="برای این شماره حسابی پیدا نشد. اول ثبت‌نام کن.")

    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        PROFILE_COOKIE, ticket, max_age=PROFILE_TTL, secure=True, httponly=True, samesite="strict", path="/"
    )
    return {"status": "profile_required", "phone": phone, "needs_name": needs_name}


def get_profile_ticket(request: Request) -> str:
    ticket = request.cookies.get(PROFILE_COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
        raise HTTPException(401, detail="مهلت تأیید گذشته است. دوباره کد پیامکی بگیر.")
    return otp_digest("profile", ticket, require_auth_secret())


def read_profile_ticket(conn, digest):
    row = conn.execute(
        """SELECT u.phone, u.display_name, u.session_version
           FROM profile_tickets t JOIN users u ON u.phone = t.phone
           WHERE t.digest = ? AND t.expires_at > ?""",
        (digest, time.time()),
    ).fetchone()
    if row is None:
        raise HTTPException(401, detail="مهلت تأیید گذشته است. دوباره کد پیامکی بگیر.")
    return row


@app.get("/api/auth/profile")
def profile_status(response: Response, digest: str = Depends(get_profile_ticket)):
    with closing(get_db_connection()) as conn:
        row = read_profile_ticket(conn, digest)
    response.headers["Cache-Control"] = "no-store"
    return {"phone": row["phone"], "needs_name": row["display_name"] is None}


@app.post("/api/auth/profile", response_model=TokenOut)
def set_profile_password(
    payload: ProfilePasswordIn, response: Response, digest: str = Depends(get_profile_ticket)
):
    with closing(get_db_connection()) as conn:
        row = read_profile_ticket(conn, digest)
        if row["phone"] != valid_otp_phone(payload.phone):
            raise HTTPException(401, detail="شماره با این تأیید پیامکی همخوان نیست. دوباره کد بگیر.")
    name = row["display_name"]
    if name is None:
        name = " ".join((payload.name or "").split())
        if not name or not any(char.isalpha() for char in name):
            raise HTTPException(422, detail="نامت را وارد کن.")
    if not payload.password.strip():
        raise HTTPException(422, detail="رمز عبور نمی‌تواند فقط از فاصله تشکیل شود.")
    with password_slot():
        password_hash = PASSWORD_HASHER.hash(payload.password)
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # Recheck after hashing: expired, replaced, or consumed tickets cannot update a password.
        row = read_profile_ticket(conn, digest)
        version = row["session_version"] + 1
        conn.execute(
            "UPDATE users SET display_name = ?, password_hash = ?, session_version = ? WHERE phone = ?",
            (name, password_hash, version, row["phone"]),
        )
        conn.execute("DELETE FROM profile_tickets WHERE digest = ?", (digest,))
    response.delete_cookie(PROFILE_COOKIE, secure=True, httponly=True, samesite="strict", path="/")
    return signed_in(response, row["phone"], version)


@app.post("/api/auth/password/login", response_model=TokenOut)
def password_login(payload: PasswordLoginIn, response: Response):
    phone = valid_otp_phone(payload.phone)
    subject = otp_digest("password-rate", phone, require_auth_secret())
    with password_slot():
        with closing(get_db_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            reserve_otp_attempt(conn, "password-login", subject, now, PASSWORD_LOGIN_RULES)
            reserve_otp_attempt(conn, "password-login", "*", now, PASSWORD_GLOBAL_RULES)
            row = conn.execute(
                "SELECT password_hash, session_version FROM users WHERE phone = ?", (phone,)
            ).fetchone()
        password_hash = row["password_hash"] if row else None
        try:
            valid = PASSWORD_HASHER.verify(password_hash or DUMMY_PASSWORD_HASH, payload.password)
        except (VerificationError, InvalidHashError):
            valid = False
    if not valid or not password_hash:
        raise HTTPException(401, detail="شماره موبایل یا رمز عبور درست نیست.")
    return signed_in(response, phone, row["session_version"])


@app.get("/api/auth/me")
def get_account(phone: str = Depends(get_current_user)):
    conn = get_db_connection()
    try:
        conn.execute("BEGIN")
        user = conn.execute(
            "SELECT id, display_name, free_used_analyses FROM users WHERE phone = ?", (phone,)
        ).fetchone()
        if user is None:
            raise HTTPException(status_code=401, detail="حساب کاربری یافت نشد")
        quota = analysis_quota(conn, user)
        challenges = conn.execute(
            """SELECT challenge_text FROM submitted_challenges
               WHERE user_id = ? ORDER BY id DESC LIMIT 50""",
            (user["id"],),
        ).fetchall()
    finally:
        conn.close()
    return JSONResponse(
        {
            "name": user["display_name"],
            "phone": phone,
            **quota,
            "recent_challenges": [row["challenge_text"] for row in challenges],
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/analyze")
def analyze_problem(payload: AnalyzeIn, phone: str = Depends(get_current_user)):
    challenge_text = payload.problem.strip()
    if len(challenge_text) < 5:
        raise HTTPException(status_code=422, detail="متن چالش باید حداقل ۵ نویسه باشد")

    with closing(get_db_connection()) as conn, conn:
        # Decide entitlement and reserve a free use atomically across workers.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id, free_used_analyses FROM users WHERE phone = ?", (phone,)).fetchone()
        if row is None:
            raise HTTPException(403, detail="کاربر در سیستم یافت نشد")
        user_id = row["id"]
        free_use = not has_active_vips(conn, user_id, int(time.time()))
        if free_use:
            if row["free_used_analyses"] >= MAX_FREE_ANALYSES:
                raise HTTPException(403, detail="سهمیه ۳ تحلیل رایگان شما به پایان رسیده است")
            conn.execute("UPDATE users SET free_used_analyses = free_used_analyses + 1 WHERE id = ?", (user_id,))
    context = []
    if payload.level:
        context.append(f"سطح نوازندگی: {payload.level}")
    if payload.guitar:
        context.append(f"نوع گیتار: {payload.guitar}")
    problem = "\n".join(context) + "\n\n" + challenge_text if context else challenge_text

    system_prompt = (
        "تو یک مدرس حرفه‌ای و برجسته گیتار هستی. کاربر مشکل نوازندگی خود را مطرح می‌کند. "
        "پاسخ خود را دقیقاً و فقط در سه بخش به فارسی روان و دقیق ساختار بده:\n"
        "۱) توضیح مشکل: تحلیل ریشه فنی و بیومکانیکی مشکل در نوازندگی.\n"
        "۲) تمرین عملی: یک تمرین گام‌به‌گام و مشخص برای رفع مشکل.\n"
        "۳) ابزار مرتبط: معرفی یک ابزار استاندارد (مانند تیونر، مترونوم، نرم‌افزار آموزشی معتبر) همراه با لینک دانلود یا سایت معتبر.\n"
    )

    try:
        client = get_ai_client()
        completion = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": problem},
            ],
            temperature=0.4,
            max_tokens=900,
        )
        answer = completion.choices[0].message.content
        if not answer or not answer.strip():
            raise ValueError("Empty analysis response")
    except Exception as exc:
        if free_use:
            with closing(get_db_connection()) as conn, conn:
                conn.execute("UPDATE users SET free_used_analyses = free_used_analyses - 1 WHERE id = ?", (user_id,))
        if isinstance(exc, HTTPException):
            raise
        logger.exception("AI analysis request failed")
        raise HTTPException(502, detail="خطا در ارتباط با هوش مصنوعی AvalAI. لطفا مجدد تلاش کنید") from exc

    with closing(get_db_connection()) as conn, conn:
        conn.execute("UPDATE users SET used_analyses = used_analyses + 1 WHERE id = ?", (user_id,))
        conn.execute("INSERT INTO submitted_challenges (user_id, challenge_text) VALUES (?, ?)",
                     (user_id, challenge_text))
        user = conn.execute("SELECT id, free_used_analyses FROM users WHERE id = ?", (user_id,)).fetchone()
        quota = analysis_quota(conn, user)

    return {"status": "success", "analysis": answer, **quota}

# ---------------------------------------------------------------
# سرو کردن فرانت استاتیک (HTML + CSS + JS)
# ---------------------------------------------------------------
from fastapi.staticfiles import StaticFiles

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ASSETS_DIR = os.path.join(_BASE_DIR, "assets")

if os.path.isdir(_ASSETS_DIR):
    app.mount("/assets", StaticFiles(directory=_ASSETS_DIR), name="assets")
    logger.info("Static assets mounted from %s", _ASSETS_DIR)
else:
    logger.warning("assets directory NOT found at %s", _ASSETS_DIR)

_STATIC_PAGES = ["about", "contact", "faq", "pricing", "privacy", "terms", "analysis", "account", "free-course", "dashboard"]



def _page_response(name: str, status_code: int = 200):
    path = os.path.join(_BASE_DIR, f"{name}.html")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="صفحه یافت نشد")
    return FileResponse(path, status_code=status_code)


for _name in _STATIC_PAGES:
    app.add_api_route(
        f"/{_name}.html",
        (lambda n: (lambda: _page_response(n)))(_name),
        methods=["GET"],
        include_in_schema=False,
    )


@app.get("/404.html", include_in_schema=False)
def serve_404_page():
    return _page_response("404", status_code=404)
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException


@app.exception_handler(StarletteHTTPException)
async def show_custom_404(request: Request, exc: StarletteHTTPException):
    first_segment = request.url.path.lstrip("/").split("/", 1)[0]
    error_page = os.path.join(_BASE_DIR, "404.html")

    if (
        exc.status_code == 404
        and request.method in {"GET", "HEAD"}
        and first_segment not in {"api", "assets"}
        and os.path.isfile(error_page)
    ):
        return FileResponse(error_page, status_code=404)

    return await http_exception_handler(request, exc)
