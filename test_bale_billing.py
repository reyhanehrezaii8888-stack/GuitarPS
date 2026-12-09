import os
import tempfile
import time
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

import main
from bale_billing import (
    AMOUNT_RIALS, DURATION, GET_UPDATES_READ_TIMEOUT, ORDER_TTL,
    BaleClient, BaleUnavailable, BaleWorker, production_checkout_config,
)
from bale_production import ProductionBalePoller
from bale_worker import TEST_PROVIDER, transaction


class FakeBale:
    def __init__(self):
        self.calls = []
        self.updates = []
        self.inquiry = None

    def call(self, method, **args):
        self.calls.append((method, args))
        if method == 'getUpdates':
            return [update for update in self.updates if update['update_id'] >= args['offset']]
        if method == 'inquireTransaction':
            if self.inquiry is None:
                raise BaleUnavailable(method)
            return self.inquiry
        if method in ('sendInvoice', 'answerPreCheckoutQuery'):
            return True
        raise AssertionError(method)


class BaleProductionTest(unittest.TestCase):
    settings = dict(BALE_TEST_MODE='0', BALE_PAYMENTS_ENABLED='1', BALE_BOT_USERNAME='GuitarPSbot',
                    BALE_BOT_TOKEN='mock-bot-token', BALE_WALLET_PROVIDER_TOKEN='mock-wallet-provider')

    def test_production_rejects_unsafe_configuration(self):
        with patch.dict(os.environ, self.settings, clear=True):
            db = '/data/guitarps.db'
            self.assertEqual(production_checkout_config(db), ('GuitarPSbot', 'mock-bot-token', 'mock-wallet-provider'))
            self.assertIsNone(production_checkout_config('/tmp/guitarps.db'))
            for changed in ({'BALE_TEST_MODE': '1'}, {'BALE_PAYMENTS_ENABLED': '0'}, {'BALE_BOT_TOKEN': ''},
                            {'BALE_WALLET_PROVIDER_TOKEN': ''}, {'BALE_WALLET_PROVIDER_TOKEN': TEST_PROVIDER},
                            {'BALE_BOT_USERNAME': '@bad'}):
                with patch.dict(os.environ, changed):
                    self.assertIsNone(production_checkout_config(db))

    @patch('bale_billing.requests.post')
    def test_only_get_updates_receives_longer_read_timeout(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'ok': True, 'result': []}
        client = BaleClient('mock-bot-token')
        client.call('getUpdates', timeout=1)
        self.assertEqual(post.call_args.kwargs['timeout'], (3, GET_UPDATES_READ_TIMEOUT))
        self.assertEqual(post.call_args.kwargs['json'], {'timeout': 1})
        client.call('getMe')
        self.assertEqual(post.call_args.kwargs['timeout'], (3, 4))

    def test_poller_checks_identity_and_fails_closed_when_stale(self):
        poller = ProductionBalePoller('/data/guitarps.db', Mock(),
                                      ('GuitarPSbot', 'mock-bot-token', 'mock-wallet-provider'))
        poller.api = Mock()
        poller.api.call.return_value = {'username': 'differentbot'}
        with self.assertRaises(ValueError):
            poller.poll()
        poller.api.call.assert_called_once_with('getMe')
        self.assertFalse(poller.ready())
        with patch.object(poller.thread, 'is_alive', return_value=True):
            poller.last_success = time.monotonic()
            self.assertTrue(poller.ready())
            poller.last_success -= GET_UPDATES_READ_TIMEOUT
            self.assertTrue(poller.ready())
            poller.last_success -= 6
            self.assertFalse(poller.ready())


class BalePaymentTest(unittest.TestCase):
    path = '/api/billing/bale/orders'

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        db = str(Path(stack.enter_context(tempfile.TemporaryDirectory())) / 'bale-test.db')
        stack.enter_context(patch.dict(os.environ, BALE_TEST_MODE='1', BALE_PAYMENTS_ENABLED='1',
                                       DB_PATH=db, BALE_BOT_USERNAME='GuitarPSbot'))
        stack.enter_context(patch.object(main, 'DB_FILE', db))
        stack.enter_context(patch.object(main, 'SECRET_KEY', 'offline-test-secret-never-use-in-production'))
        stack.enter_context(patch.object(main, 'get_ai_client', side_effect=AssertionError('No AI calls')))
        stack.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('No network calls')))
        self.client = stack.enter_context(TestClient(main.app))
        self.fake = FakeBale()
        self.worker = BaleWorker(transaction, self.fake, TEST_PROVIDER)
        self.now = int(time.time())
        self.headers = []
        self.users = []
        with transaction() as conn:
            for phone in ('09000001111', '09000002222'):
                self.users.append(conn.execute(
                    'INSERT INTO users (phone, created_at, password_hash, free_used_analyses) VALUES (?, ?, ?, 3)',
                    (phone, '2026-01-01', 'test-hash')).lastrowid)
                self.headers.append({'Authorization': 'Bearer ' + main.create_access_token(phone, 0)})

    def order(self):
        response = self.client.post(self.path, headers=self.headers[0], json={'user_id': self.users[1], 'amount': 1})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        order = response.json()
        url = urlparse(order['bot_url'])
        self.assertEqual((url.scheme, url.netloc, url.path), ('https', 'ble.ir', '/GuitarPSbot'))
        return order['id'], parse_qs(url.query)['start'][0]

    def active(self, user=0):
        return self.client.get('/api/auth/me', headers=self.headers[user]).json()['vips_active']

    def status(self, order_id):
        return self.client.get(f'{self.path}/{order_id}', headers=self.headers[0]).json()['status']

    @staticmethod
    def message(payer=42, chat=None, mode='private', **data):
        return {'message': {'chat': {'type': mode, 'id': payer if chat is None else chat},
                            'from': {'id': payer}, **data}}

    def invoice(self, start):
        self.worker.handle(self.message(text=f'/start {start}'), self.now)
        method, invoice = self.fake.calls[-1]
        self.assertEqual(method, 'sendInvoice')
        self.assertEqual(invoice['prices'], [{'label': 'ViPS', 'amount': AMOUNT_RIALS}])
        self.assertEqual(invoice['provider_token'], TEST_PROVIDER)
        return {'invoice_payload': invoice['payload'], 'total_amount': AMOUNT_RIALS, 'currency': 'IRR'}

    def checkout(self, payment, approved, charge='tx123', payer=42, now=None):
        self.worker.handle({'pre_checkout_query': {'id': charge, 'from': {'id': payer}, **payment}},
                           self.now if now is None else now)
        method, answer = self.fake.calls[-1]
        self.assertEqual(method, 'answerPreCheckoutQuery')
        self.assertEqual(answer['ok'], approved)

    def test_disabled_unauthenticated_and_order_owner(self):
        self.assertEqual(self.client.post(self.path).status_code, 401)
        with patch.dict(os.environ, BALE_TEST_MODE='0'):
            self.assertEqual(self.client.post(self.path, headers=self.headers[0]).status_code, 503)
        order_id, token = self.order()
        self.assertEqual(self.order(), (order_id, token))
        self.assertEqual(self.client.get(f'{self.path}/{order_id}', headers=self.headers[1]).status_code, 404)
        self.assertEqual(self.status(order_id), 'pending')
        self.assertFalse(self.active())
        self.assertEqual(self.fake.calls, [])

    def test_production_orders_require_independent_sales_switch_and_healthy_poller(self):
        fake_poller = Mock(username='GuitarPSbot')
        with patch.object(main.app.state, 'bale_poller', fake_poller), patch.dict(os.environ, BALE_TEST_MODE='0'):
            with patch.dict(os.environ, BALE_ACCEPT_NEW_ORDERS='0'):
                self.assertEqual(self.client.post(self.path, headers=self.headers[0]).status_code, 503)
            with patch.dict(os.environ, BALE_ACCEPT_NEW_ORDERS='1'):
                fake_poller.ready.return_value = False
                self.assertEqual(self.client.post(self.path, headers=self.headers[0]).status_code, 503)
                fake_poller.ready.return_value = True
                self.order()

    def test_reserved_order_is_reused_even_after_purchase_window(self):
        order_id, start = self.order()
        self.checkout(self.invoice(start), True)
        with patch('main.time.time', return_value=self.now + ORDER_TTL + 1):
            self.assertEqual(self.order(), (order_id, start))
            self.assertEqual(self.status(order_id), 'pending')

    def test_only_paid_receipt_activates_and_replay_does_not_extend(self):
        order_id, start = self.order()
        with transaction() as conn:
            conn.execute("INSERT INTO billing_subscriptions (user_id, plan, started_at, ends_at) VALUES (?, 'vips', ?, ?)",
                         (self.users[0], self.now - 30, self.now - 1))
        payment = self.invoice(start)
        self.assertFalse(self.active())
        self.checkout(payment, True)
        self.checkout(payment, True)  # Retry of same checkout is safe.
        self.checkout(payment, False, charge='new-charge')
        self.assertFalse(self.active())
        self.fake.inquiry = {'id': 'tx123', 'amount': AMOUNT_RIALS, 'userID': 42, 'status': 'paid'}
        self.worker.reconcile(self.now)
        self.assertFalse(self.active())
        receipt = {'telegram_payment_charge_id': 'tx123', **payment}
        self.fake.updates = [dict(self.message(successful_payment=receipt), update_id=9)]
        self.worker.poll_once()
        self.assertEqual(self.status(order_id), 'verified')
        self.assertTrue(self.active())
        self.assertFalse(self.active(1))
        self.worker.poll_once()
        self.assertIn(('getUpdates', {'offset': 10, 'limit': 20, 'timeout': 1}), self.fake.calls)
        self.fake.updates.append(dict(self.message(successful_payment=receipt), update_id=10))
        self.worker.poll_once()
        with closing(main.get_db_connection()) as conn:
            subscriptions = conn.execute('SELECT user_id, started_at, ends_at FROM billing_subscriptions WHERE payment_id = ?',
                                         (order_id,)).fetchall()
        self.assertEqual(len(subscriptions), 1)
        self.assertEqual(subscriptions[0]['ends_at'] - subscriptions[0]['started_at'], DURATION)

    def test_mismatches_and_expired_checkout(self):
        order_id, start = self.order()
        self.worker.handle(self.message(text=f'/start {start}', mode='group'), self.now)
        self.assertEqual(self.fake.calls, [])
        payment = self.invoice(start)
        for wrong in ({'total_amount': 1}, {'currency': 'USD'}, {'invoice_payload': 'x' * 43}):
            self.checkout({**payment, **wrong}, False)
        self.checkout(payment, False, payer=43)
        self.checkout(payment, False, now=self.now + ORDER_TTL + 1)
        self.checkout(payment, True)
        receipt = {'telegram_payment_charge_id': 'tx123', **payment}
        for message in (self.message(chat=7, successful_payment=receipt), self.message(payer=43, successful_payment=receipt),
                        self.message(successful_payment={**receipt, 'telegram_payment_charge_id': 'wrong'})):
            self.worker.handle(message, self.now)
        self.worker.reconcile(self.now)
        self.assertNotIn('inquireTransaction', [method for method, _ in self.fake.calls])
        self.assertEqual(self.status(order_id), 'pending')
        self.assertFalse(self.active())

    def test_inquiry_must_match_and_transient_failure_retries(self):
        order_id, start = self.order()
        payment = self.invoice(start)
        self.checkout(payment, True)
        self.worker.handle(self.message(successful_payment={'telegram_payment_charge_id': 'tx123', **payment}), self.now)
        self.worker.reconcile(self.now)
        valid = {'id': 'tx123', 'amount': AMOUNT_RIALS, 'userID': 42, 'status': 'paid'}
        for index, wrong in enumerate(({'id': 'another'}, {'amount': 1}, {'userID': 43}, {'status': 'pending'}), 1):
            self.fake.inquiry = {**valid, **wrong}
            self.worker.reconcile(self.now + 30 * index)
            self.assertEqual(self.status(order_id), 'pending')
        self.fake.inquiry = valid
        self.worker.reconcile(self.now + 150)
        self.assertEqual(self.status(order_id), 'verified')

    def test_renewal_preserves_remaining_time(self):
        with transaction() as conn:
            conn.execute("INSERT INTO billing_subscriptions (user_id, plan, started_at, ends_at) VALUES (?, 'vips', ?, ?)",
                         (self.users[0], self.now - 1, self.now + 300))
        order_id, start = self.order()
        payment = self.invoice(start)
        self.checkout(payment, True)
        self.worker.handle(self.message(successful_payment={'telegram_payment_charge_id': 'tx123', **payment}), self.now)
        self.fake.inquiry = {'id': 'tx123', 'amount': AMOUNT_RIALS, 'userID': 42, 'status': 'paid'}
        self.worker.reconcile(self.now)
        with closing(main.get_db_connection()) as conn:
            end = conn.execute('SELECT ends_at FROM billing_subscriptions WHERE payment_id = ?', (order_id,)).fetchone()[0]
        self.assertEqual(end, self.now + 300 + DURATION)
