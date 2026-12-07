import logging
import os
import smtplib
import ssl
import time
from collections import deque
from contextlib import closing
from email.message import EmailMessage
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

router = APIRouter()
logger = logging.getLogger("guitarps.contact")

SUPPORT_EMAIL = "info@guitarreyhane.ir"
MAX_BYTES = 24_576
WINDOW = 600
_recent = deque()
_lock = Lock()


class ContactMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    email: EmailStr | None = Field(default=None, max_length=254)
    subject: str = Field(default="", max_length=150)
    message: str = Field(min_length=1, max_length=3000)

    @field_validator("name", "email", "subject", mode="before")
    @classmethod
    def single_line(cls, value):
        if isinstance(value, str) and any(c in value for c in "\r\n\x00"):
            raise ValueError("Expected a single line")
        return value


def reserve_send(client: str) -> None:
    with _lock:
        now = time.monotonic()
        while _recent and now - _recent[0][0] >= WINDOW:
            _recent.popleft()
        if len(_recent) >= 30 or sum(ip == client for _, ip in _recent) >= 5:
            raise HTTPException(429, headers={"Retry-After": str(WINDOW)})
        _recent.append((now, client))


def deliver(message: ContactMessage, client: str) -> None:
    host = os.getenv("CONTACT_SMTP_HOST", "").strip()
    user = os.getenv("CONTACT_SMTP_USER", "").strip()
    password = os.getenv("CONTACT_SMTP_PASSWORD", "")
    sender = os.getenv("CONTACT_SMTP_FROM", "").strip() or user
    mode = os.getenv("CONTACT_SMTP_SECURITY", "ssl").strip().lower()

    if not (host and user and password and sender) or mode not in {"ssl", "starttls"}:
        logger.warning("Contact SMTP configuration is missing or invalid")
        raise HTTPException(503)

    reserve_send(client)
    try:
        port = int(os.getenv("CONTACT_SMTP_PORT") or (465 if mode == "ssl" else 587))

        mail = EmailMessage()
        mail["From"] = sender
        mail["To"] = SUPPORT_EMAIL
        mail["Subject"] = f"GuitarPS | {message.subject or 'پیام از فرم تماس'}"
        if message.email:
            mail["Reply-To"] = message.email
        mail.set_content(
            f"نام: {message.name}\nایمیل: {message.email or 'وارد نشده'}\n\n{message.message}"
        )

        tls = ssl.create_default_context()
        connection = (
            smtplib.SMTP_SSL(host, port, timeout=8, context=tls)
            if mode == "ssl"
            else smtplib.SMTP(host, port, timeout=8)
        )

        with closing(connection) as smtp:
            if mode == "starttls":
                smtp.starttls(context=tls)
            smtp.login(user, password)
            smtp.send_message(mail, from_addr=sender, to_addrs=[SUPPORT_EMAIL])
    except (OSError, smtplib.SMTPException, ValueError, UnicodeError) as exc:
        logger.warning("Contact SMTP failed (%s)", type(exc).__name__)
        raise HTTPException(503) from None


@router.post("/api/contact")
async def send_contact(request: Request):
    origin = request.headers.get("origin")
    if origin and origin not in {
        "https://app.guitarreyhane.ir",
        str(request.base_url).rstrip("/"),
    }:
        raise HTTPException(403)

    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(415)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413)
        body.extend(chunk)

    try:
        message = ContactMessage.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422) from None

    client = request.client.host if request.client else "unknown"
    await run_in_threadpool(deliver, message, client)
    return {"ok": True}
