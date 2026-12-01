# -*- coding: utf-8 -*-
import json
import logging
import os
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pyotp

from core.infra import db
from core.infra.sqlite_store import SQLiteRuntimeStore
from core.openai.account import twofa_service
from core.openai.codex import codex_oauth
from webui.app import create_app


VALID_SECRET_A = "JBSWY3DPEHPK3PXP"
VALID_SECRET_B = "KRSXG5CTMVRXEZLU"


class _TotpStoreFixtureMixin:
    def _setup_json_store(self, initial_accounts: list[dict]) -> tuple[ExitStack, Path]:
        tempdir = tempfile.TemporaryDirectory()
        stack = ExitStack()
        stack.enter_context(tempdir)
        root = Path(tempdir.name)
        accounts_path = root / "accounts.json"
        accounts_path.write_text(json.dumps(initial_accounts, ensure_ascii=False), encoding="utf-8")
        for attr, path in (
            ("_DATA_DIR", root),
            ("_LOG_DIR", root / "logs"),
            ("_ACCOUNTS_JSON", accounts_path),
            ("_LEGACY_ACCOUNTS_JSON", root / "legacy_accounts.json"),
            ("_ACCOUNTS_TXT", root / "accounts.txt"),
            ("_TOKENS_TXT", root / "tokens.txt"),
            ("_JOBS_JSON", root / "jobs.json"),
            ("_LEGACY_JOBS_JSON", root / "legacy_jobs.json"),
            ("_EMAIL_POOL_LIFECYCLE_JSON", root / "lifecycle.json"),
            ("_OUTLOOK_JSON", root / "outlook.json"),
            ("_LEGACY_OUTLOOK_JSON", root / "legacy_outlook.json"),
            ("_OUTLOOK_TXT", root / "outlook.txt"),
            ("_GENERIC_API_EMAIL_JSON", root / "generic.json"),
            ("_GENERIC_API_EMAIL_TXT", root / "generic.txt"),
            ("_DOMAIN_EMAIL_JSON", root / "domain.json"),
            ("_ICLOUD_EMAIL_JSON", root / "icloud.json"),
            ("_RUNTIME_DB", root / "runtime.db"),
            ("_VIEWER_HTML", root / "viewer.html"),
        ):
            stack.enter_context(patch.object(db, attr, path))
        return stack, root


class NormalizeTotpSecretTests(unittest.TestCase):
    def test_valid_base32_and_otpauth_uri(self):
        self.assertEqual(db.normalize_totp_secret("  jbsw y3dp ehp k3pxp==  "), VALID_SECRET_A)
        self.assertEqual(
            db.normalize_totp_secret(f"otpauth://totp/OpenAI:user@example.com?secret={VALID_SECRET_A}&issuer=OpenAI"),
            VALID_SECRET_A,
        )
        self.assertEqual(
            db.normalize_totp_secret("OTPAUTH://TOTP/OpenAI?issuer=OpenAI&secret=krsx%20g5ct%20mvrx%20ezlu%3D%3D"),
            VALID_SECRET_B,
        )

    def test_rejects_invalid_inputs_and_short_secrets(self):
        invalid_samples = [
            "",
            "   \t\n ",
            None,
            123,
            "NOT-BASE32!",
            "123456",
            "AAAA",
            "JBSWY3DPEHPK3PX",    # 15 chars -> 9 bytes (< 10 bytes)
            "JBSWY3DPEHPK3PXPA",  # 17 chars -> invalid Base32 padding length
            f"otpauth://hotp/OpenAI:user@example.com?secret={VALID_SECRET_A}",
            "otpauth://totp/OpenAI:user@example.com?issuer=OpenAI",
            "otpauth://totp/OpenAI:user@example.com?secret=   ",
        ]
        for sample in invalid_samples:
            with self.subTest(sample=sample):
                with self.assertRaises(ValueError):
                    db.normalize_totp_secret(sample)


class AccountTotpManualDbTests(_TotpStoreFixtureMixin, unittest.TestCase):
    def test_json_add_unchanged_overwrite_busy_and_downstream(self):
        recent_iso = datetime.now().isoformat(timespec="seconds")
        stale_iso = (datetime.now() - timedelta(seconds=5000)).isoformat(timespec="seconds")
        initial = [
            {
                "id": 1,
                "email": "already@example.com",
                "access_token": "at-1",
                "totp_setup_status": "failed",
                "totp_setup_error": "old error",
                "extra_json": json.dumps({
                    "registration_password": "KeepPassword#1",
                    "pending_tfa_secret": "STALEPENDINGSECRET",
                    "twofa": {"status": "already_enabled", "error": {"stage": "enroll", "code": "mfa_already_enabled"}},
                }),
                "updated_at": "2026-10-01T00:00:00",
            },
            {
                "id": 2,
                "email": "busy@example.com",
                "access_token": "at-2",
                "totp_setup_status": "running",
                "totp_setup_started_at": recent_iso,
            },
            {
                "id": 3,
                "email": "stale@example.com",
                "access_token": "at-3",
                "totp_setup_status": "running",
                "totp_setup_started_at": stale_iso,
            },
            {
                "id": 4,
                "email": "pending@example.com",
                "registration_state": "password_set",
                "extra_json": json.dumps({"registration_password": "PendingOnlyPassword"}),
            },
        ]
        stack, _ = self._setup_json_store(initial)
        with stack:
            res = db.set_account_totp_secret_manual(1, f"  {VALID_SECRET_A.lower()}== ")
            self.assertEqual(res, {"ok": True, "updated": True, "unchanged": False})
            acc1 = db.get_account(1)
            self.assertEqual(acc1["totp_secret"], VALID_SECRET_A)
            self.assertEqual(acc1["totp_setup_status"], "success")
            self.assertTrue(acc1["totp_setup_ok"])
            self.assertIsNone(acc1["totp_setup_error"])
            extra1 = json.loads(acc1["extra_json"])
            self.assertEqual(extra1["registration_password"], "KeepPassword#1")
            self.assertNotIn("pending_tfa_secret", extra1)
            self.assertEqual(extra1["twofa"], {"status": "enabled", "source": "manual"})
            self.assertIn(f"----{VALID_SECRET_A}", acc1["copy_line"])

            creds = db.get_account_credentials("already@example.com")
            self.assertEqual(creds["totp_secret"], VALID_SECRET_A)
            self.assertIsNone(creds["pending_tfa_secret"])
            self.assertEqual(codex_oauth._account_totp_secret("already@example.com"), VALID_SECRET_A)
            self.assertRegex(codex_oauth._account_totp_code("already@example.com"), r"^\d{6}$")

            prev_updated_at = acc1["updated_at"]
            unchanged = db.set_account_totp_secret_manual(1, f"otpauth://totp/OpenAI?secret={VALID_SECRET_A}")
            self.assertEqual(unchanged, {"ok": True, "updated": False, "unchanged": True})
            self.assertEqual(db.get_account(1)["updated_at"], prev_updated_at)

            overwritten = db.set_account_totp_secret_manual(1, VALID_SECRET_B)
            self.assertEqual(overwritten, {"ok": True, "updated": True, "unchanged": False})
            self.assertEqual(db.get_account(1)["totp_secret"], VALID_SECRET_B)

            self.assertEqual(db.set_account_totp_secret_manual(2, VALID_SECRET_A), {"ok": False, "reason": "busy"})
            self.assertEqual(db.set_account_totp_secret_manual(3, VALID_SECRET_A), {"ok": True, "updated": True, "unchanged": False})
            self.assertEqual(db.set_account_totp_secret_manual(4, VALID_SECRET_A), {"ok": False, "reason": "not_found"})
            self.assertEqual(db.set_account_totp_secret_manual(999, VALID_SECRET_A), {"ok": False, "reason": "not_found"})

    def test_sqlite_set_account_totp_secret_manual(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "runtime.db"
            store = SQLiteRuntimeStore(db_path)
            store.initialize()
            store.replace_all(
                "accounts",
                [
                    {
                        "id": 10,
                        "email": "sqlite-2fa@example.com",
                        "access_token": "at-sqlite",
                        "extra_json": json.dumps({
                            "registration_password": "SqlitePassword#1",
                            "pending_tfa_secret": "STALESECRET",
                        }),
                    },
                    {
                        "id": 11,
                        "email": "sqlite-pending@example.com",
                        "registration_state": "password_set",
                    },
                ],
            )
            with patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "sqlite"}), \
                 patch.object(db, "_RUNTIME_DB", db_path), \
                 patch.object(db, "_SQLITE_STORE", store), \
                 patch.object(db, "_ACCOUNTS_TXT", root / "accounts.txt"), \
                 patch.object(db, "_TOKENS_TXT", root / "tokens.txt"), \
                 patch.object(db, "_VIEWER_HTML", root / "viewer.html"):
                res = db.set_account_totp_secret_manual(
                    10, f"otpauth://totp/OpenAI:sqlite-2fa@example.com?secret={VALID_SECRET_A}",
                )
                self.assertEqual(res, {"ok": True, "updated": True, "unchanged": False})
                self.assertEqual(db.set_account_totp_secret_manual(11, VALID_SECRET_A), {"ok": False, "reason": "not_found"})
                row10 = next(r for r in store.load("accounts") if r["id"] == 10)
                self.assertEqual(row10["totp_secret"], VALID_SECRET_A)
                extra10 = json.loads(row10["extra_json"])
                self.assertEqual(extra10["registration_password"], "SqlitePassword#1")
                self.assertNotIn("pending_tfa_secret", extra10)
                self.assertEqual(extra10["twofa"]["status"], "enabled")


class AccountTotpManualApiTests(_TotpStoreFixtureMixin, unittest.TestCase):
    def _client(self):
        app = create_app(auth_code="test-auth")
        client = app.test_client()
        client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"
        return client

    def test_api_totp_secret_lifecycle_conflicts_and_security(self):
        recent_iso = datetime.now().isoformat(timespec="seconds")
        initial = [
            {
                "id": 1,
                "email": "user1@example.com",
                "access_token": "at-1",
                "totp_setup_status": "failed",
                "totp_setup_error": "prior error",
                "extra_json": json.dumps({
                    "registration_password": "User1Pass!",
                    "pending_tfa_secret": "STALEPENDING1234",
                    "twofa": {"status": "already_enabled"},
                }),
                "created_at": "2026-11-30T10:00:00",
            },
            {
                "id": 2,
                "email": "queued@example.com",
                "access_token": "at-2",
                "totp_setup_status": "queued",
                "totp_setup_queued_at": recent_iso,
            },
            {
                "id": 3,
                "email": "pending@example.com",
                "registration_state": "password_set",
            },
        ]
        stack, _ = self._setup_json_store(initial)
        with stack:
            client = self._client()

            unauth_client = create_app(auth_code="test-auth").test_client()
            self.assertEqual(
                unauth_client.post("/api/accounts/1/totp-secret", json={"totp_secret": VALID_SECRET_A}).status_code,
                401,
            )

            for payload in (
                {},
                {"totp_secret": ""},
                {"totp_secret": "   "},
                {"totp_secret": None},
                {"totp_secret": 123},
                ["bad"],
                {"totp_secret": "NOT-BASE32!"},
                {"totp_secret": "AAAA"},
                {"totp_secret": f"otpauth://hotp/OpenAI?secret={VALID_SECRET_A}"},
                {"totp_secret": "otpauth://totp/OpenAI?issuer=OpenAI"},
            ):
                resp = client.post("/api/accounts/1/totp-secret", json=payload)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")
                self.assertEqual(resp.headers.get("Pragma"), "no-cache")
                self.assertFalse(resp.get_json()["ok"])

            for missing_id in (3, 999):
                resp = client.post(f"/api/accounts/{missing_id}/totp-secret", json={"totp_secret": VALID_SECRET_A})
                self.assertEqual(resp.status_code, 404)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")

            self.assertTrue(db.claim_account_totp_setup(2, trigger="manual"))
            busy_resp = client.post("/api/accounts/2/totp-secret", json={"totp_secret": VALID_SECRET_A})
            self.assertEqual(busy_resp.status_code, 409)
            self.assertEqual(busy_resp.headers.get("Cache-Control"), "no-store, max-age=0")

            with patch.object(twofa_service, "is_running", return_value=True):
                running_resp = client.post("/api/accounts/1/totp-secret", json={"totp_secret": VALID_SECRET_A})
            self.assertEqual(running_resp.status_code, 409)

            with self.assertNoLogs(level=logging.INFO):
                add_resp = client.post(
                    "/api/accounts/1/totp-secret",
                    json={"totp_secret": f"  {VALID_SECRET_A.lower()}== "},
                )
            self.assertEqual(add_resp.status_code, 200)
            self.assertEqual(add_resp.headers.get("Cache-Control"), "no-store, max-age=0")
            self.assertEqual(add_resp.headers.get("Pragma"), "no-cache")
            self.assertEqual(add_resp.get_json(), {"ok": True, "updated": True, "unchanged": False, "id": 1})
            self.assertNotIn(VALID_SECRET_A, add_resp.get_data(as_text=True))

            unchanged_resp = client.post(
                "/api/accounts/1/totp-secret",
                json={"totp_secret": f"otpauth://totp/OpenAI?secret={VALID_SECRET_A}"},
            )
            self.assertEqual(unchanged_resp.status_code, 200)
            self.assertEqual(unchanged_resp.get_json(), {"ok": True, "updated": False, "unchanged": True, "id": 1})

            overwrite_resp = client.post("/api/accounts/1/totp-secret", json={"totp_secret": VALID_SECRET_B})
            self.assertEqual(overwrite_resp.status_code, 200)
            self.assertEqual(overwrite_resp.get_json(), {"ok": True, "updated": True, "unchanged": False, "id": 1})
            self.assertNotIn(VALID_SECRET_B, overwrite_resp.get_data(as_text=True))

            list_resp = client.get("/api/accounts?paged=1&page=1&page_size=20")
            self.assertEqual(list_resp.status_code, 200)
            item1 = next(x for x in list_resp.get_json()["items"] if x["id"] == 1)
            self.assertTrue(item1["totp_enabled"])
            self.assertEqual(item1["twofa_status"], "enabled")
            self.assertEqual(item1["totp_setup_status"], "success")
            self.assertNotIn("totp_setup_error", item1)
            self.assertNotIn("totp_secret", item1)
            self.assertNotIn(VALID_SECRET_B, list_resp.get_data(as_text=True))

            code_resp = client.get("/api/accounts/1/totp-code")
            self.assertEqual(code_resp.status_code, 200)
            code = code_resp.get_json()["code"]
            self.assertRegex(code, r"^\d{6}$")
            self.assertTrue(pyotp.TOTP(VALID_SECRET_B).verify(code, valid_window=1))

            export_resp = client.get("/api/accounts/1/secret?field=email_access_token_totp")
            self.assertEqual(export_resp.status_code, 200)
            self.assertEqual(export_resp.get_json()["value"], f"user1@example.com----at-1----{VALID_SECRET_B}")

            login_resp = client.get("/api/accounts/1/secret?field=login_credentials")
            self.assertEqual(login_resp.status_code, 200)
            self.assertEqual(login_resp.get_json()["value"], f"user1@example.com---User1Pass!---{VALID_SECRET_B}")


if __name__ == "__main__":
    unittest.main()
