from fastapi.responses import FileResponse, JSONResponse
import os
import hmac
import re
import secrets
import logging
import sqlite3
import time
import requests
from contextlib import closing
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, Depends, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from openai import OpenAI
import jwt
from dotenv import load_dotenv
from contact_api import router as contact_router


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

# ---------------------------------------------------------------
# مسیر دیتابیس SQLite
# ---------------------------------------------------------------
DB_FILE = os.getenv("DB_PATH", "/data/guitarps.db")
MAX_FREE_ANALYSES = 3
OTP_TTL = 300
OTP_SEND_RULES = ((1, 60), (3, 900))
OTP_GLOBAL_SEND_RULES = ((100, 900),)
OTP_VERIFY_RULES = ((5, OTP_TTL),)
OTP_EVENT_RETENTION = max(window for rules in (
    OTP_SEND_RULES, OTP_GLOBAL_SEND_RULES, OTP_VERIFY_RULES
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
        conn.commit()
        logger.info("Database successfully initialized at %s", DB_FILE)
    finally:
        conn.close()


@app.on_event("startup")
def on_startup() -> None:
    init_db()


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


class OTPVerifyIn(BaseModel):
    phone: str = Field(..., min_length=10, max_length=15)
    code: str = Field(..., min_length=4, max_length=8)


class AnalyzeIn(BaseModel):
    problem: str = Field(..., min_length=5, max_length=2000)
    level: str = Field(default="", max_length=30)
    guitar: str = Field(default="", max_length=30)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    remaining_analyses: int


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


def create_access_token(phone: str) -> str:
    payload = {
        "sub": phone,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRE_MINUTES),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, require_auth_secret(), algorithm=JWT_ALGORITHM)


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
    if not phone:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="توکن نامعتبر است",
        )
    return phone


def verify_admin(credentials: HTTPBasicCredentials = Depends(security_basic)):
    if not ADMIN_USERNAME.strip() or ADMIN_PASSWORD.strip() in {"", "یک"}:
        raise HTTPException(503, detail="دسترسی مدیریت تنظیم نشده است")
    correct_username = secrets.compare_digest(credentials.username.encode(), ADMIN_USERNAME.encode())
    correct_password = secrets.compare_digest(credentials.password.encode(), ADMIN_PASSWORD.encode())
    if not (correct_username and correct_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="نام کاربری یا رمز عبور ادمین اشتباه است",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


@app.get("/")
def read_root():
    if os.path.exists("index.html"):
        return FileResponse("index.html")
    return {"status": "success", "message": "GuitarPS Backend is running smoothly!"}


@app.get("/api/admin/users")
def get_admin_users(admin: str = Depends(verify_admin)):
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, phone, used_analyses, created_at FROM users ORDER BY id DESC")
        rows = [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()
    return {
        "status": "success",
        "total_users": len(rows),
        "users": rows
    }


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
            (phone, otp_digest("code", f"{phone}:{code}", key), now + OTP_TTL),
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


@app.post("/api/auth/otp/verify", response_model=TokenOut)
def verify_otp(payload: OTPVerifyIn):
    phone = valid_otp_phone(payload.phone)
    code = payload.code.strip().translate(OTP_DIGIT_MAP)
    if not re.fullmatch(r"[0-9]{5}", code):
        raise HTTPException(400, detail="کد تایید باید پنج رقم باشد")

    key = require_auth_secret()
    subject = otp_digest("rate", phone, key)
    used = None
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
            row["code"].encode(), otp_digest("code", f"{phone}:{code}", key).encode()
        ):
            conn.execute("UPDATE otp_codes SET consumed = 1 WHERE id = ?", (row["id"],))
            conn.execute(
                "INSERT OR IGNORE INTO users (phone, used_analyses, created_at) VALUES (?, 0, ?)",
                (phone, datetime.now(timezone.utc).isoformat()),
            )
            used = conn.execute("SELECT used_analyses FROM users WHERE phone = ?", (phone,)).fetchone()[0]

    if used is None:
        # Commit unsuccessful attempts too, so restarting or resending cannot reset them.
        raise HTTPException(400, detail="کد تایید اشتباه است یا منقضی شده")

    token = create_access_token(phone)
    return TokenOut(
        access_token=token,
        remaining_analyses=max(0, MAX_FREE_ANALYSES - used),
    )


@app.get("/api/auth/me")
def get_account(phone: str = Depends(get_current_user)):
    conn = get_db_connection()
    try:
        user = conn.execute(
            "SELECT id, used_analyses FROM users WHERE phone = ?", (phone,)
        ).fetchone()
        if user is None:
            raise HTTPException(status_code=401, detail="حساب کاربری یافت نشد")
        challenges = conn.execute(
            """SELECT challenge_text FROM submitted_challenges
               WHERE user_id = ? ORDER BY id DESC LIMIT 50""",
            (user["id"],),
        ).fetchall()
    finally:
        conn.close()
    return JSONResponse(
        {
            "remaining_analyses": max(0, MAX_FREE_ANALYSES - user["used_analyses"]),
            "recent_challenges": [row["challenge_text"] for row in challenges],
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/analyze")
def analyze_problem(payload: AnalyzeIn, phone: str = Depends(get_current_user)):
    challenge_text = payload.problem.strip()
    if len(challenge_text) < 5:
        raise HTTPException(status_code=422, detail="متن چالش باید حداقل ۵ نویسه باشد")

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, used_analyses FROM users WHERE phone = ?", (phone,))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="کاربر در سیستم یافت نشد",
            )
        used = row["used_analyses"]
        if used >= MAX_FREE_ANALYSES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="سهمیه ۳ تحلیل رایگان شما به پایان رسیده است",
            )
        cur.execute(
            "INSERT INTO submitted_challenges (user_id, challenge_text) VALUES (?, ?)",
            (row["id"], challenge_text),
        )
        conn.commit()
    finally:
        conn.close()

    client = get_ai_client()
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
    except Exception:
        logger.exception("AI analysis request failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="خطا در ارتباط با هوش مصنوعی AvalAI. لطفا مجدد تلاش کنید",
        )

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET used_analyses = used_analyses + 1 WHERE phone = ?",
            (phone,),
        )
        cur.execute("SELECT used_analyses FROM users WHERE phone = ?", (phone,))
        used = cur.fetchone()["used_analyses"]
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "success",
        "analysis": answer,
        "remaining_analyses": max(0, MAX_FREE_ANALYSES - used),
    }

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

_STATIC_PAGES = ["about", "contact", "faq", "pricing", "privacy", "terms", "analysis", "account"]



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
