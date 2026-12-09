import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main


class AdminTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.auth = ("local-admin", "test-only-do-not-deploy-42")
        for key, value in {
            "DB_FILE": str(Path(directory) / "admin-test.db"),
            "ADMIN_USERNAME": self.auth[0],
            "ADMIN_PASSWORD": self.auth[1],
        }.items():
            stack.enter_context(patch.object(main, key, value))
        for owner, method in [(main, "get_ai_client"), (main.requests, "post")]:
            stack.enter_context(patch.object(owner, method, side_effect=AssertionError("Live service called")))
        # Model TLS termination: Uvicorn sees HTTP while the browser sends the public HTTPS origin.
        self.client = stack.enter_context(TestClient(main.app, base_url="http://internal.test"))
        self.path = "/api/admin/users"

    def test_panel_shell_and_access_control(self):
        page = self.client.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
        self.assertEqual(self.client.get("/assets/admin.js").status_code, 200)
        denied = self.client.get(self.path)
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get(self.path, auth=self.auth, params={"before": 0}).status_code, 422)
        self.assertEqual(self.client.get(self.path, headers={"Authorization": "Bearer test-user"}).status_code, 401)
        self.assertEqual(self.client.get(self.path, auth=self.auth, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        with patch.object(main, "ADMIN_PASSWORD", "short"):
            self.assertEqual(self.client.get(self.path, auth=self.auth).status_code, 503)

    def test_empty_stats_and_paginated_masked_results(self):
        result = self.client.get(self.path, auth=self.auth)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), {"status": "success", "total_users": 0,
                         "total_analyses": 0, "users": [], "next_before": None})
        with closing(main.get_db_connection()) as conn, conn:
            conn.executemany("INSERT INTO users (phone, used_analyses, created_at, display_name, password_hash) "
                             "VALUES (?, ?, ?, ?, ?)", [
                (f"0900000{i:04}", 2, "2026-12-09T17:00:00+00:00", f"Test {i}", "private-hash")
                for i in range(26)
            ] + [("09000009999", 0, "2026-12-09T17:00:00+00:00", None, None)])
        response = self.client.get(self.path, auth=self.auth)
        self.assertNotIn("09000000025", response.text)
        self.assertNotIn("private-hash", response.text)
        first = response.json()
        self.assertEqual((first["total_users"], first["total_analyses"], len(first["users"])), (26, 52, 25))
        self.assertEqual(first["users"][0]["phone"], "•••••••0025")
        second = self.client.get(self.path, auth=self.auth, params={"before": first["next_before"]}).json()
        self.assertEqual(len(second["users"]), 1)
        self.assertEqual(second["users"][0]["display_name"], "Test 0")
        self.assertIsNone(second["next_before"])

    def test_payments_are_private_filtered_and_read_only(self):
        path = '/api/admin/billing/payments'
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, auth=self.auth).json(), {'items': [], 'next_before': None})
        self.assertEqual(self.client.post(path, auth=self.auth, json={}).status_code, 405)
        with closing(main.get_db_connection()) as conn, conn:
            user = conn.execute("INSERT INTO users (phone, display_name, password_hash, created_at) VALUES (?, ?, ?, '2026-12-09')",
                                ('09000001111', 'Billing test', 'private-hash')).lastrowid
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO billing_payments (user_id, amount_rials, status, created_at) "
                             "VALUES (?, 3990000, 'verified', '2026-12-09')", (user,))
            conn.executemany("INSERT INTO billing_payments (user_id, amount_rials, status, gateway_reference, "
                             "verified_at, created_at) VALUES (?, 3990000, ?, ?, ?, '2026-12-09')", [
                (user, 'pending', None, None), (user, 'verified', 'test-reference', '2026-12-09'),
                (user, 'failed', None, None), (user, 'pending', None, None),
            ])
        with patch.object(main, 'ADMIN_PAGE_SIZE', 1):
            response = self.client.get(path, auth=self.auth, params={'state': 'pending'})
            self.assertEqual(response.headers['cache-control'], 'no-store')
            first = response.json()
            self.assertEqual(first['items'][0]['status'], 'pending')
            self.assertNotIn('09000001111', response.text)
            self.assertNotIn('private-hash', response.text)
            second = self.client.get(path, auth=self.auth, params={'state': 'pending', 'before': first['next_before']}).json()
            self.assertLess(second['items'][0]['id'], first['items'][0]['id'])
            self.assertIsNone(second['next_before'])
        verified = self.client.get(path, auth=self.auth, params={'state': 'verified'}).json()['items']
        self.assertEqual([item['gateway_reference'] for item in verified], ['test-reference'])

    def test_subscription_changes_require_admin_and_record_audit(self):
        path = '/api/admin/billing/subscriptions'
        with closing(main.get_db_connection()) as conn, conn:
            user = conn.execute("INSERT INTO users (phone, display_name, password_hash, used_analyses, created_at) "
                                "VALUES (?, ?, ?, ?, '2026-12-09')", ('09000001111', 'Billing test', 'private-hash', 2)).lastrowid
        grant = {'user_id': user, 'days': 30, 'reason': '  Local test grant  '}
        headers = {'X-Admin-Action': '1', 'Origin': 'https://app.guitarreyhane.ir', 'Sec-Fetch-Site': 'same-origin'}
        self.assertEqual(self.client.post(path, json=grant, headers=headers).status_code, 401)
        self.assertEqual(self.client.post(path, auth=self.auth, json=grant).status_code, 403)
        for origin in ('https://other.test', 'http://internal.test', 'http://app.guitarreyhane.ir'):
            with self.subTest(origin=origin):
                self.assertEqual(self.client.post(path, auth=self.auth, json=grant,
                                                 headers={**headers, 'Origin': origin}).status_code, 403)
        self.assertEqual(self.client.post(path, auth=self.auth, json={**grant, 'reason': '   '}, headers=headers).status_code, 422)
        self.assertEqual(self.client.post(path, auth=self.auth, json={**grant, 'user_id': user + 1}, headers=headers).status_code, 404)
        response = self.client.post(path, auth=self.auth, json=grant, headers=headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        sub = response.json()['id']
        self.assertEqual(self.client.post(path, auth=self.auth, json=grant, headers=headers).status_code, 409)
        active = self.client.get(path, auth=self.auth, params={'state': 'active'}).json()['items']
        self.assertEqual([item['id'] for item in active], [sub])
        self.assertEqual(active[0]['ends_at'] - active[0]['started_at'], 30 * 86400)
        self.assertIsNone(active[0]['payment_id'])
        revoke_path = f'{path}/{sub}/revoke'
        revoke = {'reason': 'Local test revoke'}
        self.assertEqual(self.client.post(revoke_path, auth=self.auth, headers=headers, json=revoke).status_code, 200)
        self.assertEqual(self.client.post(revoke_path, auth=self.auth, headers=headers, json=revoke).status_code, 409)
        self.assertEqual(self.client.get(path, auth=self.auth, params={'state': 'active'}).json()['items'], [])
        self.assertEqual(self.client.get(path, auth=self.auth, params={'state': 'revoked'}).json()['items'][0]['id'], sub)
        audit = self.client.get('/api/admin/billing/audit', auth=self.auth).json()['items']
        self.assertEqual([(item['action'], item['actor'], item['reason']) for item in audit], [
            ('revoke', self.auth[0], 'Local test revoke'), ('grant', self.auth[0], 'Local test grant'),
        ])
        self.assertEqual(self.client.get('/api/admin/billing/payments', auth=self.auth).json()['items'], [])
        self.assertEqual(self.client.get(self.path, auth=self.auth).json()['total_analyses'], 2)

    def test_admin_rate_limit_counts_failures_not_successes(self):
        for _ in range(12):
            self.assertEqual(self.client.get(self.path, auth=self.auth).status_code, 200)
        for _ in range(10):
            self.assertEqual(self.client.get(self.path, auth=(self.auth[0], "wrong")).status_code, 401)
        blocked = self.client.get(self.path, auth=self.auth)
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["retry-after"]), 0)
        with closing(main.get_db_connection()) as conn, conn:
            conn.execute("UPDATE otp_rate_events SET occurred_at = occurred_at - 901")
        self.assertEqual(self.client.get(self.path, auth=self.auth).status_code, 200)
