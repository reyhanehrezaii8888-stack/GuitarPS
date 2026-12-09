"""Bale wallet checkout. The web app never consumes bot updates or accepts payment claims."""
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

AMOUNT_RIALS = 3_990_000
DURATION = 30 * 86400
ORDER_TTL = 20 * 60
USERNAME = re.compile(r"[A-Za-z0-9_]{3,32}")
TEST_PROVIDER = 'WALLET-TEST-1111111111111111'  # Public value from docs.bale.ai.
START = re.compile(r"/start (vips_[A-Za-z0-9_-]{32})")
CHARGE = re.compile(r"[^\s\x00-\x1f\x7f]{1,128}")
GET_UPDATES_READ_TIMEOUT = 30


def test_checkout_enabled(db_file):
    db = Path(db_file).resolve()
    return (os.getenv('BALE_PAYMENTS_ENABLED') == '1' and os.getenv('BALE_TEST_MODE') == '1'
            and bool(os.getenv('DB_PATH')) and db != Path('/data') and Path('/data') not in db.parents)


def production_checkout_config(db_file):
    if (os.getenv('BALE_PAYMENTS_ENABLED') != '1' or os.getenv('BALE_TEST_MODE') != '0'
            or Path('/data') not in Path(db_file).resolve().parents):
        return None
    username = os.getenv('BALE_BOT_USERNAME', '')
    token = os.getenv('BALE_BOT_TOKEN', '')
    provider = os.getenv('BALE_WALLET_PROVIDER_TOKEN', '')
    if (not USERNAME.fullmatch(username) or not re.fullmatch(r'[A-Za-z0-9:_-]+', token)
            or not provider or any(c.isspace() for c in provider)
            or provider.upper().startswith('WALLET-TEST-')):
        return None
    return username, token, provider


def init_bale(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bale_orders (
            payment_id INTEGER PRIMARY KEY REFERENCES billing_payments(id),
            start_token TEXT NOT NULL UNIQUE,
            payload TEXT NOT NULL UNIQUE,
            expires_at INTEGER NOT NULL,
            chat_id INTEGER,
            payer_id INTEGER,
            invoice_sent INTEGER NOT NULL DEFAULT 0,
            checkout_id TEXT UNIQUE,
            receipt_seen INTEGER NOT NULL DEFAULT 0,
            retry_at INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bale_poll_cursor (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            next_offset INTEGER NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS bale_receipts_due ON bale_orders(retry_at) WHERE receipt_seen = 1")
    conn.execute("CREATE INDEX IF NOT EXISTS billing_payments_by_user ON billing_payments(user_id, id)")


def create_order(conn, user_id, now):
    # A reserved checkout may already have moved money. Do not issue another invoice until it is resolved.
    existing = conn.execute("""
        SELECT o.payment_id, o.start_token FROM bale_orders o JOIN billing_payments p ON p.id = o.payment_id
        WHERE p.user_id = ? AND p.status = 'pending' AND (o.expires_at > ? OR o.checkout_id IS NOT NULL)
        ORDER BY o.checkout_id IS NOT NULL DESC, p.id DESC LIMIT 1
    """, (user_id, now)).fetchone()
    if existing:
        return existing['payment_id'], existing['start_token']
    stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
    order_id = conn.execute("""
        INSERT INTO billing_payments (user_id, amount_rials, status, created_at)
        VALUES (?, ?, 'pending', ?)
    """, (user_id, AMOUNT_RIALS, stamp)).lastrowid
    token = 'vips_' + secrets.token_urlsafe(24)
    conn.execute("INSERT INTO bale_orders (payment_id, start_token, payload, expires_at) VALUES (?, ?, ?, ?)",
                 (order_id, token, secrets.token_urlsafe(32), now + ORDER_TTL))
    return order_id, token


def order_status(conn, user_id, order_id, now):
    return conn.execute("""
        SELECT CASE WHEN p.status = 'pending' AND o.expires_at <= ? AND o.checkout_id IS NULL
                    THEN 'expired' ELSE p.status END AS status
        FROM bale_orders o JOIN billing_payments p ON p.id = o.payment_id
        WHERE p.user_id = ? AND p.id = ?
    """, (now, user_id, order_id)).fetchone()


class BaleUnavailable(Exception):
    """Do not expose requests exceptions: their URLs may contain the bot token."""

    def __init__(self, method, reason='unexpected_response', http_status=None, api_code=None):
        super().__init__(method)
        self.method = method
        self.reason = reason
        self.http_status = http_status
        self.api_code = api_code


class BaleClient:
    def __init__(self, token):
        if not re.fullmatch(r"[A-Za-z0-9:_-]+", token):
            raise ValueError('Invalid Bale bot token')
        self.base = f'https://tapi.bale.ai/bot{token}/'

    def call(self, method, **data):
        # Bale's long-poll response can outlast the timeout for ordinary API calls.
        read_timeout = GET_UPDATES_READ_TIMEOUT if method == 'getUpdates' else 4
        try:
            response = requests.post(self.base + method, json=data, timeout=(3, read_timeout), allow_redirects=False)
        except requests.RequestException as exc:
            raise BaleUnavailable(method, type(exc).__name__) from None
        try:
            result = response.json()
        except ValueError:
            raise BaleUnavailable(method, 'non_json_response', response.status_code) from None
        if response.status_code == 200 and isinstance(result, dict) and result.get('ok') is True and 'result' in result:
            return result['result']
        code = result.get('error_code') if isinstance(result, dict) else None
        # Include only standard numeric status codes, never any remote error text.
        api_code = code if type(code) is int and 100 <= code <= 599 else None
        raise BaleUnavailable(method, 'api_rejected', response.status_code, api_code)


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def valid_charge(value):
    return isinstance(value, str) and CHARGE.fullmatch(value) is not None


class BaleWorker:
    def __init__(self, transaction, api, provider_token):
        self.transaction = transaction
        self.api = api
        self.provider_token = provider_token

    def poll_once(self):
        with self.transaction() as conn:
            cursor = conn.execute("SELECT next_offset FROM bale_poll_cursor WHERE singleton = 1").fetchone()
        offset = cursor[0] if cursor else 0
        updates = self.api.call('getUpdates', offset=offset, limit=20, timeout=1)
        if not isinstance(updates, list):
            raise BaleUnavailable('getUpdates')
        ordered = sorted((u for u in updates if isinstance(u, dict) and type(u.get('update_id')) is int),
                         key=lambda u: u['update_id'])
        for update in ordered:
            if update['update_id'] < offset:
                continue
            self.handle(update, int(time.time()))
            offset = update['update_id'] + 1
            with self.transaction() as conn:
                conn.execute("INSERT OR REPLACE INTO bale_poll_cursor VALUES (1, ?)", (offset,))
        self.reconcile(int(time.time()))

    def handle(self, update, now):
        checkout = object_or_empty(update.get('pre_checkout_query'))
        if checkout:
            self.pre_checkout(checkout, now)
            return
        message = object_or_empty(update.get('message'))
        chat = object_or_empty(message.get('chat'))
        payer = object_or_empty(message.get('from')).get('id')
        if chat.get('type') != 'private' or type(chat.get('id')) is not int or type(payer) is not int:
            return
        receipt = object_or_empty(message.get('successful_payment'))
        if receipt:
            self.record_receipt(receipt, chat['id'], payer)
            return
        text = message.get('text')
        start = START.fullmatch(text) if isinstance(text, str) else None
        if start:
            self.invoice(start[1], chat['id'], payer, now)

    def invoice(self, start_token, chat_id, payer_id, now):
        with self.transaction() as conn:
            order = conn.execute("""
                SELECT o.*, p.amount_rials FROM bale_orders o JOIN billing_payments p ON p.id = o.payment_id
                WHERE o.start_token = ? AND p.status = 'pending' AND o.expires_at > ?
                  AND o.invoice_sent = 0 AND o.checkout_id IS NULL
            """, (start_token, now)).fetchone()
            if not order or (order['chat_id'] is not None and
                             (order['chat_id'], order['payer_id']) != (chat_id, payer_id)):
                return
            conn.execute("UPDATE bale_orders SET chat_id = ?, payer_id = ? WHERE payment_id = ?",
                         (chat_id, payer_id, order['payment_id']))
        try:
            self.api.call('sendInvoice', chat_id=chat_id, title='اشتراک ViPS',
                          description='۳۰ روز دسترسی ViPS در GuitarPS', payload=order['payload'],
                          provider_token=self.provider_token,
                          prices=[{'label': 'ViPS', 'amount': order['amount_rials']}])
        except BaleUnavailable:
            # A permanent API error must not block other users' checkout updates.
            # Reopening the start link retries; only one transaction can be approved.
            return
        with self.transaction() as conn:
            conn.execute("UPDATE bale_orders SET invoice_sent = 1 WHERE payment_id = ?", (order['payment_id'],))

    @staticmethod
    def matched_order(conn, data, payer_id):
        payload = data.get('invoice_payload')
        amount = data.get('total_amount')
        if (not isinstance(payload, str) or len(payload) != 43 or type(payer_id) is not int
                or data.get('currency') != 'IRR' or type(amount) is not int):
            return None
        return conn.execute("""
            SELECT o.*, p.user_id, p.amount_rials FROM bale_orders o
            JOIN billing_payments p ON p.id = o.payment_id
            WHERE o.payload = ? AND o.payer_id = ? AND p.amount_rials = ? AND p.status = 'pending'
        """, (payload, payer_id, amount)).fetchone()

    def pre_checkout(self, checkout, now):
        charge = checkout.get('id')
        if not valid_charge(charge):
            return
        payer_id = object_or_empty(checkout.get('from')).get('id')
        approved = False
        with self.transaction() as conn:
            order = self.matched_order(conn, checkout, payer_id)
            if order and order['invoice_sent'] and order['expires_at'] > now:
                if order['checkout_id'] == charge:
                    approved = True
                elif order['checkout_id'] is None:
                    approved = conn.execute("""
                        UPDATE bale_orders SET checkout_id = ? WHERE payment_id = ?
                          AND NOT EXISTS (SELECT 1 FROM bale_orders WHERE checkout_id = ?)
                    """, (charge, order['payment_id'], charge)).rowcount == 1
        answer = {'pre_checkout_query_id': charge, 'ok': approved}
        if not approved:
            answer['error_message'] = 'این سفارش معتبر نیست یا قبلاً استفاده شده است.'
        # A stale checkout cannot be answered; never hold up newer updates for it.
        try:
            self.api.call('answerPreCheckoutQuery', **answer)
        except BaleUnavailable:
            # Keep the reservation: a timeout may have occurred after Bale accepted it.
            pass

    def record_receipt(self, receipt, chat_id, payer_id):
        charge = receipt.get('telegram_payment_charge_id')
        if not valid_charge(charge):
            return
        with self.transaction() as conn:
            order = self.matched_order(conn, receipt, payer_id)
            if order and order['chat_id'] == chat_id and order['checkout_id'] == charge:
                conn.execute("UPDATE bale_orders SET receipt_seen = 1 WHERE payment_id = ?", (order['payment_id'],))

    def reconcile(self, now):
        with self.transaction() as conn:
            order = conn.execute("""
                SELECT o.*, p.user_id, p.amount_rials FROM bale_orders o
                JOIN billing_payments p ON p.id = o.payment_id
                WHERE o.receipt_seen = 1 AND p.status = 'pending' AND o.retry_at <= ?
                ORDER BY o.retry_at, o.payment_id LIMIT 1
            """, (now,)).fetchone()
            if not order:
                return
            conn.execute("UPDATE bale_orders SET retry_at = ? WHERE payment_id = ?", (now + 30, order['payment_id']))
        try:
            result = object_or_empty(self.api.call('inquireTransaction', transaction_id=order['checkout_id']))
        except BaleUnavailable:
            return
        if (result.get('id') != order['checkout_id'] or type(result.get('amount')) is not int
                or result['amount'] != order['amount_rials'] or type(result.get('userID')) is not int
                or result['userID'] != order['payer_id']):
            return
        if result.get('status') in ('failed', 'rejected'):
            with self.transaction() as conn:
                conn.execute("UPDATE billing_payments SET status = 'failed' WHERE id = ? AND status = 'pending'",
                             (order['payment_id'],))
        elif result.get('status') == 'paid':
            self.activate(order, now)

    def activate(self, order, now):
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        with self.transaction() as conn:
            reference = 'bale:' + order['checkout_id']
            verified = conn.execute("""
                UPDATE billing_payments SET status = 'verified', gateway_reference = ?, verified_at = ?
                WHERE id = ? AND status = 'pending'
                  AND NOT EXISTS (SELECT 1 FROM billing_payments WHERE gateway_reference = ?)
            """, (reference, stamp, order['payment_id'], reference)).rowcount
            if not verified:
                return
            current_end = conn.execute("""
                SELECT max(ends_at) FROM billing_subscriptions WHERE user_id = ? AND plan = 'vips'
                AND revoked_at IS NULL AND started_at <= ? AND ends_at > ?
            """, (order['user_id'], now, now)).fetchone()[0]
            conn.execute("""
                INSERT INTO billing_subscriptions (user_id, payment_id, plan, started_at, ends_at)
                VALUES (?, ?, 'vips', ?, ?)
            """, (order['user_id'], order['payment_id'], now, max(now, current_end or 0) + DURATION))
