# -*- coding: utf-8 -*-
import json
import logging
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from core.infra import db
from core.infra.sqlite_store import SQLiteRuntimeStore
from core.openai.account import account_liveness
from core.openai.codex import codex_oauth
from webui.app import create_app


class _AccountStoreFixtureMixin:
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


class AccountPasswordDbTests(_AccountStoreFixtureMixin, unittest.TestCase):
    def test_json_add_overwrite_preserve_outlook_and_downstream_readers(self):
        initial = [
            {
                "id": 1,
                "email": "outlook-user@example.com",
                "password": "mailbox-only-password",
                "original_email_line": "outlook-user@example.com----mailbox-only-password----cid----rt",
                "access_token": "at-token-1",
                "totp_secret": "TOTP1234",
                "email_source": "outlook",
                "extra_json": json.dumps({"user": {"id": "u1"}, "twofa": {"status": "enabled"}}),
                "updated_at": "2026-10-01T00:00:00",
            },
            {
                "id": 2,
                "email": "legacy-top@example.com",
                "access_token": "at-token-2",
                "registration_password": "OldTopLevelPassword",
                "extra_json": json.dumps({"registration_password": "OldExtraPassword", "custom": "keep"}),
            },
            {
                "id": 3,
                "email": "pending@example.com",
                "registration_state": "password_set",
                "extra_json": json.dumps({"registration_password": "PendingPassword"}),
            },
        ]
        stack, root = self._setup_json_store(initial)
        with stack:
            self.assertTrue(db.update_account_password(1, "  MyPass123!  ", mode="add")["updated"])
            acc1 = db.get_account(1)
            self.assertEqual(acc1["password"], "mailbox-only-password")
            self.assertEqual(db._extract_registration_password(acc1), "MyPass123!")
            self.assertIn("----MyPass123!----", acc1["copy_line"])
            extra1 = json.loads(acc1["extra_json"])
            self.assertEqual(extra1["user"], {"id": "u1"})
            self.assertEqual(extra1["twofa"], {"status": "enabled"})
            self.assertEqual(extra1["registration_password"], "MyPass123!")
            self.assertNotEqual(acc1["updated_at"], "2026-10-01T00:00:00")
            self.assertIn("MyPass123!", (root / "viewer.html").read_text(encoding="utf-8"))

            creds = db.get_account_credentials("outlook-user@example.com")
            self.assertEqual(creds["registration_password"], "MyPass123!")
            self.assertEqual(codex_oauth._account_registration_password("outlook-user@example.com"), "MyPass123!")
            self.assertEqual(account_liveness._account_registration_password("outlook-user@example.com"), "MyPass123!")

            version = db.get_account(2)["password_version"]
            self.assertTrue(db.update_account_password(2, "NewSecret#2", mode="replace", expected_version=version)["updated"])
            acc2 = db.get_account(2)
            self.assertNotIn("registration_password", acc2)
            self.assertEqual(db._extract_registration_password(acc2), "NewSecret#2")
            self.assertEqual(json.loads(acc2["extra_json"])["custom"], "keep")

            for absent_id in (3, 999):
                self.assertEqual(db.update_account_password(absent_id, "NoWrite", mode="add")["reason"], "not_found")
            self.assertEqual(db.get_account_credentials("pending@example.com")["registration_password"], "PendingPassword")

            for bad in ("", "   \t\n ", None, 123):
                with self.assertRaises(ValueError):
                    db.update_account_password(1, bad, mode="add")
            self.assertEqual(db._extract_registration_password(db.get_account(1)), "MyPass123!")

    def test_sqlite_update_account_password_and_preserve_fields(self):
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
                        "email": "sqlite-acc@example.com",
                        "password": "outlook-mail-password",
                        "access_token": "at-sqlite",
                        "email_source": "outlook",
                        "extra_json": json.dumps({"note_tag": "v1"}),
                    },
                    {
                        "id": 11,
                        "email": "sqlite-pending@example.com",
                        "registration_state": "password_set",
                        "extra_json": json.dumps({"registration_password": "keep-pending"}),
                    },
                ],
            )
            with patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "sqlite"}), \
                 patch.object(db, "_RUNTIME_DB", db_path), \
                 patch.object(db, "_SQLITE_STORE", store), \
                 patch.object(db, "_ACCOUNTS_TXT", root / "accounts.txt"), \
                 patch.object(db, "_TOKENS_TXT", root / "tokens.txt"), \
                 patch.object(db, "_VIEWER_HTML", root / "viewer.html"):
                self.assertTrue(db.update_account_password(10, "  SqlitePass!9  ", mode="add")["updated"])
                self.assertEqual(db.update_account_password(11, "RejectPending", mode="add")["reason"], "not_found")
                loaded = store.load("accounts")
                row10 = next(r for r in loaded if r["id"] == 10)
                self.assertEqual(row10["password"], "outlook-mail-password")
                self.assertEqual(json.loads(row10["extra_json"])["note_tag"], "v1")
                self.assertEqual(json.loads(row10["extra_json"])["registration_password"], "SqlitePass!9")
                self.assertEqual(db.get_account_credentials("sqlite-acc@example.com")["registration_password"], "SqlitePass!9")


class AccountPasswordApiTests(_AccountStoreFixtureMixin, unittest.TestCase):
    def _client(self):
        app = create_app(auth_code="test-auth")
        client = app.test_client()
        client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"
        return client

    def test_api_password_validation_not_found_and_no_plaintext_leak(self):
        initial = [
            {
                "id": 1,
                "email": "user1@example.com",
                "password": "outlook-secret-do-not-touch",
                "access_token": "at-1",
                "totp_secret": "TOTPKEY1",
                "email_source": "outlook",
                "created_at": "2026-11-30T10:00:00",
            },
            {
                "id": 2,
                "email": "pending2@example.com",
                "registration_state": "password_set",
                "extra_json": json.dumps({"registration_password": "PendingOnly"}),
            },
        ]
        stack, _ = self._setup_json_store(initial)
        with stack:
            client = self._client()

            for payload in (
                {}, ["bad"], {"password": "ValidPassword1!"},
                {"mode": "overwrite", "password": "ValidPassword1!"},
                {"mode": "add", "expected_version": None, "password": "ValidPassword1!"},
                {"mode": "add", "password": ""}, {"mode": "add", "password": "   \t\n "},
                {"mode": "add", "password": None}, {"mode": "add", "password": 12345},
                {"mode": "replace", "password": "ValidPassword1!"},
                {"mode": "replace", "expected_version": " ", "password": "ValidPassword1!"},
                {"mode": "replace", "expected_version": 12345, "password": "ValidPassword1!"},
            ):
                resp = client.post("/api/accounts/1/password", json=payload)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")
                self.assertEqual(resp.headers.get("Pragma"), "no-cache")
                self.assertFalse(resp.get_json()["ok"])

            for missing_id in (2, 999):
                resp = client.post(f"/api/accounts/{missing_id}/password", json={"mode": "add", "password": "ValidPassword1!"})
                self.assertEqual(resp.status_code, 404)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")
                self.assertFalse(resp.get_json()["ok"])

            secret_pw = "PlainText#Secret99"
            with self.assertNoLogs(level=logging.INFO):
                resp = client.post("/api/accounts/1/password", json={"mode": "add", "password": f"  {secret_pw}  "})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")
            self.assertEqual(resp.headers.get("Pragma"), "no-cache")
            body = resp.get_json()
            self.assertEqual(body, {"ok": True, "updated": True, "unchanged": False, "id": 1})
            self.assertNotIn(secret_pw, resp.get_data(as_text=True))

            self.assertEqual(db.get_account(1)["password"], "outlook-secret-do-not-touch")

            list_resp = client.get("/api/accounts?paged=1&page=1&page_size=20")
            self.assertEqual(list_resp.status_code, 200)
            items = list_resp.get_json()["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["password"], secret_pw)
            self.assertTrue(items[0]["password_version"])
            self.assertNotIn(secret_pw, items[0]["password_version"])

            pw_secret_resp = client.get("/api/accounts/1/secret?field=password")
            self.assertEqual(pw_secret_resp.status_code, 200)
            self.assertEqual(pw_secret_resp.get_json()["value"], secret_pw)

            login_secret_resp = client.get("/api/accounts/1/secret?field=login_credentials")
            self.assertEqual(login_secret_resp.status_code, 200)
            self.assertEqual(login_secret_resp.get_json()["value"], f"user1@example.com---{secret_pw}---TOTPKEY1")

            plan_status_resp = client.get("/api/accounts/plan-check-status")
            self.assertEqual(plan_status_resp.status_code, 200)
            self.assertNotIn("password", plan_status_resp.get_json()["items"][0])

            unauth_client = create_app(auth_code="test-auth").test_client()
            unauth_resp = unauth_client.post("/api/accounts/1/password", json={"mode": "add", "password": "ValidPassword1!"})
            self.assertEqual(unauth_resp.status_code, 401)
            self.assertIn("no-store", unauth_resp.headers["Cache-Control"])

    def test_concurrent_password_adds_preserve_the_first_value(self):
        stack, _ = self._setup_json_store([{"id": 1, "email": "concurrent@example.com"}])
        with stack:
            app = create_app(auth_code="test-auth")
            ready = Barrier(2)

            def add(password):
                client = app.test_client()
                ready.wait(timeout=5)
                return client.post(
                    "/api/accounts/1/password", headers={"X-Auth-Code": "test-auth"},
                    json={"mode": "add", "password": password},
                )

            passwords = ("FirstPass1!", "SecondPass2!")
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = dict(zip(passwords, pool.map(add, passwords)))
            self.assertEqual(sorted(r.status_code for r in results.values()), [200, 409])
            winner = next(password for password, response in results.items() if response.status_code == 200)
            self.assertEqual(db.get_account_credentials("concurrent@example.com")["registration_password"], winner)
            for response in results.values():
                self.assertIn("no-store", response.headers["Cache-Control"])
                for password in passwords:
                    self.assertNotIn(password, response.get_data(as_text=True))

    def test_legacy_password_versions_are_independent_and_reject_aba(self):
        initial = [
            {"id": 1, "email": "legacy@example.com", "registration_password": "OldPass!", "totp_secret": "JBSWY3DPEHPK3PXP"},
            {"id": 2, "email": "other@example.com", "registration_password": "OldPass!", "totp_secret": "JBSWY3DPEHPK3PXP"},
        ]
        stack, _ = self._setup_json_store(initial)
        with stack:
            client = self._client()

            def versions(account_id):
                row = next(r for r in client.get("/api/accounts").get_json() if r["id"] == account_id)
                return row["password_version"], row["totp_version"]

            def replace(version, password):
                return client.post("/api/accounts/1/password", json={
                    "mode": "replace", "expected_version": version, "password": password,
                })

            password_version, totp_version = versions(1)
            self.assertNotEqual(password_version, totp_version)
            self.assertEqual(replace(totp_version, "NewPassword!").status_code, 409)
            self.assertEqual(replace(versions(2)[0], "NewPassword!").status_code, 409)
            db.update_account_note(1, "备注不影响版本")
            db.update_account_liveness(1, {"ok": True, "access_token": "refreshed"})
            self.assertEqual(versions(1), (password_version, totp_version))

            unchanged = replace(password_version, " OldPass! ")
            self.assertEqual(unchanged.get_json(), {"ok": True, "updated": False, "unchanged": True, "id": 1})
            self.assertEqual(versions(1), (password_version, totp_version))

            db.save_registration_password("legacy@example.com", "NewPass!")
            intermediate = versions(1)[0]
            self.assertNotEqual(intermediate, password_version)
            db.insert_account(email="legacy@example.com", access_token="next-token", extra={"registration_password": "OldPass!"})
            final_password_version, final_totp_version = versions(1)
            self.assertNotIn(final_password_version, (password_version, intermediate))
            self.assertEqual(final_totp_version, totp_version)
            for stale in (password_version, intermediate):
                self.assertEqual(replace(stale, "Rejected!").status_code, 409)
            self.assertEqual(db.get_account_credentials("legacy@example.com")["registration_password"], "OldPass!")
            self.assertEqual(replace(final_password_version, "Accepted!").status_code, 200)
            self.assertEqual(db.get_account_credentials("legacy@example.com")["registration_password"], "Accepted!")


if __name__ == "__main__":
    unittest.main()
