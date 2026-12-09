import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import main


PHONE = "09000000000"
OTHER_PHONE = "09000000001"
PASSWORD = "test-only original password"
NEW_PASSWORD = "test-only replacement password"
CODE = "12345"
VALIDATION_MESSAGE = "اطلاعات واردشده را بررسی کن."


class AuthTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.now = 2_000_000_000.0
        for name, value in {
            "DB_FILE": str(Path(directory) / "test.db"),
            "SECRET_KEY": "local-only-test-" * 4,
            "SMS_IR_API_KEY": "local-only-test",
            "SMS_IR_TEMPLATE_ID": "1",
            "time": SimpleNamespace(time=lambda: self.now),
        }.items():
            stack.enter_context(patch.object(main, name, value))
        stack.enter_context(patch.object(main.secrets, "randbelow", return_value=2345))
        self.sms_response = Mock(status_code=200, **{"json.return_value": {"status": 1}})
        self.sms = stack.enter_context(patch.object(main.requests, "post", return_value=self.sms_response))
        self.ai = stack.enter_context(patch.object(main, "get_ai_client", side_effect=AssertionError("Live AI is forbidden in tests")))
        self.client = stack.enter_context(TestClient(main.app, base_url="https://testserver"))

    def post(self, endpoint, **data):
        return self.client.post(f"/api/auth/{endpoint}", json=data)

    def request_code(self, purpose="register", phone=PHONE):
        return self.post("otp/request", phone=phone, purpose=purpose)

    def verify_code(self, code=CODE, purpose="register", phone=PHONE):
        return self.post("otp/verify", phone=phone, code=code, purpose=purpose)

    def login(self, password=PASSWORD, phone=PHONE):
        return self.post("password/login", phone=phone, password=password)

    def me(self, token):
        return self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    def create_account(self):
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(self.verify_code().status_code, 200)
        response = self.post("profile", phone=PHONE, name="ریحانه", password=PASSWORD)
        self.assertEqual(response.status_code, 200)
        return response.json()["access_token"]

    def test_signup_requires_name_and_password_and_then_allows_password_login(self):
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(self.sms.call_args.kwargs["json"]["parameters"], [{"name": "Code", "value": CODE}])
        response = self.verify_code("۱۲۳۴۵")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "profile_required", "phone": PHONE, "needs_name": True})
        for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
            self.assertIn(flag, response.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.verify_code().status_code, 400)
        self.assertEqual(self.post("profile", phone=OTHER_PHONE, name="ریحانه", password=PASSWORD).status_code, 401)
        self.assertEqual(self.post("profile", phone=PHONE, password=PASSWORD).status_code, 422)
        short = self.post("profile", phone=PHONE, name="ریحانه", password="secret")
        self.assertEqual((short.status_code, short.json()), (422, {"detail": VALIDATION_MESSAGE}))
        self.assertEqual(self.post("profile", phone=PHONE, name="ریحانه", password=" " * 16).status_code, 422)
        response = self.post("profile", phone=PHONE, name="  ریحانه  ", password=PASSWORD)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIsNone(self.client.cookies.get(main.PROFILE_COOKIE))
        self.assertEqual(self.post("profile", phone=PHONE, name="ریحانه", password=NEW_PASSWORD).status_code, 401)
        self.assertEqual(self.login(NEW_PASSWORD).status_code, 401)
        logged_in = self.login(phone="۰۹۰۰۰۰۰۰۰۰۰")
        self.assertEqual(logged_in.status_code, 200)
        self.assertEqual(self.me(logged_in.json()["access_token"]).json(), {
            "name": "ریحانه", "phone": PHONE, "remaining_analyses": 3, "vips_active": False, "recent_challenges": [],
        })
        with closing(main.get_db_connection()) as conn:
            stored = conn.execute("SELECT password_hash FROM users").fetchone()[0]
            otp_stored = conn.execute("SELECT code FROM otp_codes").fetchone()[0]
        self.assertTrue(stored.startswith("$argon2id$"))
        self.assertNotIn(PASSWORD, stored)
        self.assertNotEqual(otp_stored, CODE)
        self.assertEqual(self.sms.call_count, 1)

    def test_recovery_preserves_account_and_invalidates_old_sessions(self):
        old_token = self.create_account()
        with closing(main.get_db_connection()) as conn, conn:
            conn.execute("UPDATE users SET used_analyses = 1, free_used_analyses = 1 WHERE phone = ?", (PHONE,))
            conn.execute("INSERT INTO submitted_challenges (user_id, challenge_text) SELECT id, ? FROM users WHERE phone = ?", ("چالش آزمایشی", PHONE))
        self.now += 61
        self.assertEqual(self.request_code("reset").status_code, 200)
        self.assertEqual(self.verify_code(purpose="register").status_code, 400)
        recovery = self.verify_code(purpose="reset")
        self.assertEqual(recovery.status_code, 200)
        self.assertFalse(recovery.json()["needs_name"])
        new_token = self.post("profile", phone=PHONE, password=NEW_PASSWORD).json()["access_token"]
        self.assertEqual(self.me(old_token).status_code, 401)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login(NEW_PASSWORD).status_code, 200)
        self.assertEqual(self.me(new_token).json(), {
            "name": "ریحانه", "phone": PHONE, "remaining_analyses": 2, "vips_active": False,
            "recent_challenges": ["چالش آزمایشی"],
        })
        self.ai.assert_not_called()

    def test_register_existing_and_reset_unknown_only_resolve_after_verification(self):
        self.create_account()
        self.now += 61
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(self.verify_code(code="12346").status_code, 400)
        self.assertEqual(self.verify_code().status_code, 409)
        self.assertEqual(self.client.get("/api/auth/profile").status_code, 401)
        self.assertEqual(self.request_code("reset", OTHER_PHONE).status_code, 200)
        self.assertEqual(self.verify_code(purpose="reset", phone=OTHER_PHONE).status_code, 409)
        self.assertEqual(self.client.get("/api/auth/profile").status_code, 401)
        with closing(main.get_db_connection()) as conn:
            self.assertIsNone(conn.execute("SELECT id FROM users WHERE phone = ?", (OTHER_PHONE,)).fetchone())

    def test_expired_otp_and_profile_ticket(self):
        self.assertEqual(self.request_code().status_code, 200)
        self.now += main.OTP_TTL + 1
        self.assertEqual(self.verify_code().status_code, 400)
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(self.verify_code().status_code, 200)
        self.now += main.PROFILE_TTL + 1
        self.assertEqual(self.client.get("/api/auth/profile").status_code, 401)
        self.assertEqual(self.post("profile", phone=PHONE, name="ریحانه", password=PASSWORD).status_code, 401)
        self.assertEqual(self.login().status_code, 401)

    def test_send_and_verify_rate_limits(self):
        self.assertEqual(self.request_code().status_code, 200)
        limited = self.request_code("reset")
        self.assertEqual(limited.status_code, 429)
        self.assertGreater(int(limited.headers["retry-after"]), 0)
        for _ in range(5):
            self.assertEqual(self.verify_code("12346").status_code, 400)
        self.assertEqual(self.verify_code().status_code, 429)
        for _ in range(2):
            self.now += 61
            self.assertEqual(self.request_code().status_code, 200)
        self.now += 61
        self.assertEqual(self.request_code().status_code, 429)
        self.assertEqual(self.sms.call_count, 3)

    def test_password_rate_limit_and_uniform_errors(self):
        self.create_account()
        unknown = self.login(NEW_PASSWORD, OTHER_PHONE)
        for _ in range(6):
            wrong = self.login(NEW_PASSWORD)
            self.assertEqual((wrong.status_code, wrong.json()), (401, unknown.json()))
        self.assertEqual(self.login().status_code, 429)
        self.now += 901
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.sms.call_count, 1)

    def test_provider_failure_has_no_usable_code(self):
        self.sms_response.json.return_value = {"status": 0}
        self.assertEqual(self.request_code().status_code, 502)
        self.assertEqual(self.verify_code().status_code, 400)

    def test_malformed_requests_do_not_echo_values(self):
        for endpoint, data in (
            ("otp/request", {"phone": PHONE, "purpose": "unexpected"}),
            ("otp/verify", {"phone": PHONE, "code": []}),
            ("password/login", {"phone": PHONE, "password": {"private-value": True}}),
        ):
            with self.subTest(endpoint=endpoint):
                response = self.post(endpoint, **data)
                self.assertEqual((response.status_code, response.json()), (422, {"detail": VALIDATION_MESSAGE}))
        self.sms.assert_not_called()


if __name__ == "__main__":
    unittest.main()
