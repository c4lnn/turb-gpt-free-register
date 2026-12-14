# -*- coding: utf-8 -*-
import json
import logging
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pyotp
from requests import Response
from requests.exceptions import Timeout

from core.infra import db
from core.infra.job_context import StopRequested
from core.infra.sqlite_store import SQLiteRuntimeStore
from core.openai.account import account_export, totp_enrollment, twofa_service
from core.openai.auth.sentinel_runner import SentinelSDKError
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
        old_stamp = "2000-01-01T00:00:00"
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
                "totp_setup_status": "queued",
                "totp_setup_queued_at": old_stamp,
            },
            {
                "id": 3,
                "email": "stale@example.com",
                "access_token": "at-3",
                "totp_setup_status": "running",
                "totp_setup_started_at": old_stamp,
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
            res = db.set_account_totp_secret_manual(1, f"  {VALID_SECRET_A.lower()}== ", mode="add")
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

            version = acc1["totp_version"]
            unchanged = db.set_account_totp_secret_manual(
                1, f"otpauth://totp/OpenAI?secret={VALID_SECRET_A}", mode="replace", expected_version=version,
            )
            self.assertEqual(unchanged, {"ok": True, "updated": False, "unchanged": True})
            self.assertEqual(db.get_account(1), acc1)

            overwritten = db.set_account_totp_secret_manual(1, VALID_SECRET_B, mode="replace", expected_version=version)
            self.assertEqual(overwritten, {"ok": True, "updated": True, "unchanged": False})
            self.assertEqual(db.get_account(1)["totp_secret"], VALID_SECRET_B)

            for busy_id in (2, 3):
                before = db.get_account(busy_id)
                self.assertIsNone(db.claim_account_totp_setup(busy_id))
                self.assertEqual(db.set_account_totp_secret_manual(busy_id, VALID_SECRET_A, mode="add")["reason"], "busy")
                self.assertEqual(db.get_account(busy_id), before)
            for absent_id in (4, 999):
                self.assertEqual(db.set_account_totp_secret_manual(absent_id, VALID_SECRET_A, mode="add")["reason"], "not_found")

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
                    10, f"otpauth://totp/OpenAI:sqlite-2fa@example.com?secret={VALID_SECRET_A}", mode="add",
                )
                self.assertEqual(res, {"ok": True, "updated": True, "unchanged": False})
                self.assertEqual(db.set_account_totp_secret_manual(11, VALID_SECRET_A, mode="add")["reason"], "not_found")
                row10 = next(r for r in store.load("accounts") if r["id"] == 10)
                self.assertEqual(row10["totp_secret"], VALID_SECRET_A)
                extra10 = json.loads(row10["extra_json"])
                self.assertEqual(extra10["registration_password"], "SqlitePassword#1")
                self.assertNotIn("pending_tfa_secret", extra10)
                self.assertEqual(extra10["twofa"]["status"], "enabled")
                self.assertEqual(db.get_account(10)["totp_version"], row10["totp_version"])

    def test_totp_version_tracks_real_writes_and_rejects_aba(self):
        email = "legacy@example.com"
        initial = [{"id": 1, "email": email, "totp_secret": VALID_SECRET_A, "registration_password": "OldPass!"}]
        stack, _ = self._setup_json_store(initial)
        with stack:
            before = db.get_account(1)
            legacy = before["totp_version"]
            self.assertEqual(db.get_account(1)["totp_version"], legacy)
            db.save_pending_totp_secret(email, VALID_SECRET_B)
            self.assertEqual(db.get_account(1)["totp_version"], legacy)
            db.promote_pending_totp_secret(email)
            middle = db.get_account(1)["totp_version"]
            self.assertNotEqual(middle, legacy)
            db.insert_account(email=email, access_token="new-token", totp_secret=VALID_SECRET_A)
            final = db.get_account(1)
            self.assertNotIn(final["totp_version"], (legacy, middle))
            self.assertEqual(final["password_version"], before["password_version"])
            stale = db.set_account_totp_secret_manual(1, VALID_SECRET_B, mode="replace", expected_version=legacy)
            self.assertEqual(stale["reason"], "conflict")
            self.assertEqual(db.get_account_credentials(email)["totp_secret"], VALID_SECRET_A)

    def test_startup_recovery_releases_only_the_interrupted_claim(self):
        stack, _ = self._setup_json_store([{"id": 1, "email": "restart@example.com"}])
        with stack:
            original_version = db.get_account(1)["totp_version"]
            interrupted = db.claim_account_totp_setup(1)
            self.assertIsNotNone(interrupted)
            self.assertTrue(db.mark_account_totp_setup_running(1, claim_id=interrupted))
            self.assertEqual(db.recover_interrupted_totp_setups(), 1)
            self.assertEqual(db.get_account(1)["totp_setup_status"], "failed")
            self.assertEqual(db.get_account(1)["totp_version"], original_version)
            new_claim = db.claim_account_totp_setup(1)
            self.assertIsNotNone(new_claim)
            self.assertFalse(db.update_account_totp_secret(1, {"ok": True, "totp_secret": VALID_SECRET_A}, claim_id=interrupted))
            self.assertEqual(db.get_account(1)["totp_setup_status"], "queued")
            self.assertIsNone(db.get_account_credentials("restart@example.com")["totp_secret"])


class AccountTotpManualApiTests(_TotpStoreFixtureMixin, unittest.TestCase):
    def _client(self):
        app = create_app(auth_code="test-auth")
        client = app.test_client()
        client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"
        return client

    def test_api_totp_secret_lifecycle_conflicts_and_security(self):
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
            unauthorized = unauth_client.post("/api/accounts/1/totp-secret", json={"mode": "add", "totp_secret": VALID_SECRET_A})
            self.assertEqual(unauthorized.status_code, 401)
            self.assertIn("no-store", unauthorized.headers["Cache-Control"])

            for payload in (
                {},
                ["bad"], {"totp_secret": VALID_SECRET_A},
                {"mode": "override", "totp_secret": VALID_SECRET_A},
                {"mode": "replace", "totp_secret": VALID_SECRET_A},
                {"mode": "replace", "expected_version": "", "totp_secret": VALID_SECRET_A},
                {"mode": "replace", "expected_version": [], "totp_secret": VALID_SECRET_A},
                {"mode": "add", "expected_version": None, "totp_secret": VALID_SECRET_A},
                *({"mode": "add", "totp_secret": value} for value in (
                    "", "   ", None, 123, "NOT-BASE32!", "AAAA",
                    f"otpauth://hotp/OpenAI?secret={VALID_SECRET_A}",
                    f"otpauth://{VALID_SECRET_A}＠invalid/OpenAI", "otpauth://totp/OpenAI?issuer=OpenAI",
                )),
            ):
                resp = client.post("/api/accounts/1/totp-secret", json=payload)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")
                self.assertEqual(resp.headers.get("Pragma"), "no-cache")
                self.assertFalse(resp.get_json()["ok"])
                self.assertNotIn(VALID_SECRET_A, resp.get_data(as_text=True))

            for missing_id in (3, 999):
                resp = client.post(f"/api/accounts/{missing_id}/totp-secret", json={"mode": "add", "totp_secret": VALID_SECRET_A})
                self.assertEqual(resp.status_code, 404)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store, max-age=0")

            payload = {"mode": "add", "totp_secret": VALID_SECRET_A}
            claim_id = db.claim_account_totp_setup(2, trigger="manual")
            self.assertIsNotNone(claim_id)
            busy_resp = client.post("/api/accounts/2/totp-secret", json=payload)
            self.assertEqual(busy_resp.status_code, 409)
            self.assertIn("no-store", busy_resp.headers["Cache-Control"])
            self.assertTrue(db.mark_account_totp_setup_running(2, claim_id=claim_id))
            self.assertEqual(client.post("/api/accounts/2/totp-secret", json=payload).status_code, 409)
            row2 = db.get_account(2)
            self.assertTrue(db.update_account_totp_secret(2, {"ok": True, "totp_secret": VALID_SECRET_B}, claim_id=claim_id))
            stale_add = client.post("/api/accounts/2/totp-secret", json=payload)
            self.assertEqual(stale_add.status_code, 409)
            self.assertNotIn(VALID_SECRET_B, stale_add.get_data(as_text=True))
            self.assertNotEqual(db.get_account(2)["totp_version"], row2["totp_version"])
            self.assertEqual(db.get_account_credentials("queued@example.com")["totp_secret"], VALID_SECRET_B)

            with self.assertNoLogs(level=logging.INFO):
                add_resp = client.post(
                    "/api/accounts/1/totp-secret",
                    json={"mode": "add", "totp_secret": f"  {VALID_SECRET_A.lower()}== "},
                )
            self.assertEqual(add_resp.status_code, 200)
            self.assertEqual(add_resp.headers.get("Cache-Control"), "no-store, max-age=0")
            self.assertEqual(add_resp.headers.get("Pragma"), "no-cache")
            self.assertEqual(add_resp.get_json(), {"ok": True, "updated": True, "unchanged": False, "id": 1})
            self.assertNotIn(VALID_SECRET_A, add_resp.get_data(as_text=True))
            self.assertIsNone(db.claim_account_totp_setup(1))
            opened_row = next(r for r in client.get("/api/accounts").get_json() if r["id"] == 1)
            replace = {"mode": "replace", "expected_version": opened_row["totp_version"]}

            unchanged_resp = client.post(
                "/api/accounts/1/totp-secret",
                json={**replace, "totp_secret": f"otpauth://totp/OpenAI?secret={VALID_SECRET_A}"},
            )
            self.assertEqual(unchanged_resp.status_code, 200)
            self.assertEqual(unchanged_resp.get_json(), {"ok": True, "updated": False, "unchanged": True, "id": 1})

            overwrite_resp = client.post("/api/accounts/1/totp-secret", json={**replace, "totp_secret": VALID_SECRET_B})
            self.assertEqual(overwrite_resp.status_code, 200)
            self.assertEqual(overwrite_resp.get_json(), {"ok": True, "updated": True, "unchanged": False, "id": 1})
            self.assertNotIn(VALID_SECRET_B, overwrite_resp.get_data(as_text=True))
            stale_replace = client.post("/api/accounts/1/totp-secret", json={**replace, "totp_secret": VALID_SECRET_B})
            self.assertEqual(stale_replace.status_code, 409)
            self.assertIn("no-store", stale_replace.headers["Cache-Control"])
            self.assertNotIn(VALID_SECRET_B, stale_replace.get_data(as_text=True))

            list_resp = client.get("/api/accounts?paged=1&page=1&page_size=20")
            self.assertEqual(list_resp.status_code, 200)
            item1 = next(x for x in list_resp.get_json()["items"] if x["id"] == 1)
            self.assertTrue(item1["totp_enabled"])
            self.assertEqual(item1["twofa_status"], "enabled")
            self.assertEqual(item1["totp_setup_status"], "success")
            self.assertNotIn("totp_setup_error", item1)
            self.assertNotIn("totp_secret", item1)
            self.assertNotEqual(item1["totp_version"], opened_row["totp_version"])
            self.assertEqual(item1["password_version"], opened_row["password_version"])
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


class AccountTotpQueueFailureTests(_TotpStoreFixtureMixin, unittest.TestCase):
    def setUp(self):
        self.email = "queue-failure@example.com"
        stack, root = self._setup_json_store([{
            "id": 1, "email": self.email, "access_token": "at-1",
            "extra_json": json.dumps({"pending_tfa_secret": VALID_SECRET_A}),
        }])
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(twofa_service, "_LOG_DIR", root / "twofa-logs"))
        stack.enter_context(patch.object(twofa_service._email_cfg, "USE_EMAIL_SERVICE", True))
        self.version = db.get_account(1)["totp_version"]
        self.outstanding = twofa_service.queue_settings()["outstanding"]

    def _enqueue(self):
        return twofa_service.enqueue_account_totp_setup(account_id=1, email=self.email, access_token="at-1")

    def _assert_released(self):
        after = db.get_account(1)
        self.assertEqual(after["totp_setup_status"], "failed")
        self.assertEqual(after["totp_version"], self.version)
        credentials = db.get_account_credentials(self.email)
        self.assertIsNone(credentials["totp_secret"])
        self.assertEqual(credentials["pending_tfa_secret"], VALID_SECRET_A)
        self.assertEqual(twofa_service.queue_settings()["outstanding"], self.outstanding)

    def test_queue_initialization_or_submission_failure_releases_claim(self):
        for target, attribute in ((twofa_service, "_append_log"), (twofa_service._EXECUTOR, "submit")):
            with self.subTest(stage=attribute), patch.object(target, attribute, side_effect=OSError(VALID_SECRET_A)):
                result = self._enqueue()
                self.assertFalse(result["accepted"])
                self.assertNotIn(VALID_SECRET_A, result["error"])
                self._assert_released()
        self.assertTrue(db.set_account_totp_secret_manual(1, VALID_SECRET_B, mode="add")["updated"])

    def test_worker_failure_diagnostics_are_safe_and_do_not_schedule_retries(self):
        sentinel = "fixture-private-marker"
        context_diagnostics = {
            f"{field}_{check}": field != "id" or check != "match"
            for field in ("c", "id", "flow") for check in ("present", "type_match", "match")
        }
        context_diagnostics.update({
            "input_device_id_changed": True, "input_flow_changed": False,
            "input_cookie_changed": False, "input_profile_changed": False,
            "cookie_device_id_present": True, "cookie_device_id_matches_input": False,
            "projected_cookie_device_id_present": True, "token_id_matches_projected_cookie": True,
        })
        mismatch = SentinelSDKError(sentinel, "token_context_mismatch", "solve", diagnostics={
            **context_diagnostics, "raw_token": sentinel,
        })
        # 即使异常属性被其他调用方污染，也不能将原始值带入任务错误或日志。
        mismatch.diagnostics["raw_token"] = sentinel
        mismatch.diagnostics["input_flow_changed"] = sentinel
        for status, failure, stage, category, retryable in (
            (403, None, "mfa_initial", "forbidden", False), (429, None, "mfa_initial", "rate_limit", True),
            (503, None, "mfa_initial", "server", True), (None, Timeout(sentinel), "mfa_initial", "transport", True),
            (401, SentinelSDKError(sentinel, "sdk_exec_failed", "requirements"), "reauth", "sdk", False),
            (401, SentinelSDKError(sentinel, sentinel, sentinel), "reauth", "sdk", False),
            (401, mismatch, "reauth", "sdk", False),
            (200, Timeout(sentinel), "enroll", "write_unknown", False),
            (200, None, "enroll", "write_unknown", False),
        ):
            response = Response()
            response.status_code = status
            response._content = b'{"mfa_enabled":false}' if status == 200 else sentinel.encode()
            session = Mock(device_id=sentinel)
            session.get_chatgpt_headers.return_value = {}
            session.get.side_effect = [response if status is not None else failure]
            session.post.side_effect = [failure or response]
            with self.subTest(status=status, category=category), \
                    patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, None, "test")), \
                    patch.object(twofa_service, "BrowserSession", return_value=session), \
                    patch.object(account_export, "run_auth_flow", side_effect=failure) as auth, \
                    patch.object(twofa_service, "close_browser_session", side_effect=OSError(sentinel)) as close, \
                    self.assertLogs("core.openai.account", level="INFO") as logged:
                result = self._enqueue()["future"].result(timeout=5)
                self.assertEqual(result["error_stage"], stage)
                self.assertEqual(result["failure_category"], category)
                self.assertEqual(result["error_code"], f"{stage}_{category}")
                self.assertIs(result["retryable"], retryable)
                if status == 401:
                    self.assertEqual(result["exception_type"], "SentinelSDKError")
                    self.assertEqual(result["sdk_stage"], "unknown" if failure.stage == sentinel else failure.stage)
                    self.assertEqual(result["sdk_category"], "unknown" if failure.category == sentinel else failure.category)
                    if failure is mismatch:
                        for key, value in context_diagnostics.items():
                            if key != "input_flow_changed":
                                self.assertIs(result[f"sdk_{key}"], value)
                                self.assertIn(f"sdk_{key}={value}", result["error"])
                        self.assertNotIn("sdk_input_flow_changed", result)
                        self.assertNotIn("sdk_raw_token", result)
                if status == 401 or isinstance(failure, Timeout):
                    self.assertNotIn("http_status", result)
                else:
                    self.assertEqual(result["http_status"], status)
                summary = db.get_account(1)["totp_setup_error"]
                self.assertEqual(summary, result["error"])
                task_log = twofa_service.log_path(self.email).read_text(encoding="utf-8")
                self.assertIn("[INFO] [2FA] 使用现有 AT 初查 MFA 状态", task_log)
                self.assertIn(f"[ERROR] [2FA] {summary}", task_log)
                self.assertEqual(task_log.count(summary), 1)
                if status == 401:
                    self.assertIn("MFA 初查收到 HTTP 401", task_log)
                if status == 200:
                    self.assertIn("[INFO] [2FA] 注册 TOTP", task_log)
                output = str(result) + task_log + str(logged.output)
                for private in (sentinel, self.email, VALID_SECRET_A):
                    self.assertNotIn(private, output)
                session.get.assert_called_once()
                self.assertEqual(session.post.call_count, int(status == 200))
                self.assertEqual(auth.call_count, int(status == 401))
                close.assert_called_once_with(session)
                self._assert_released()

    def test_device_context_failure_preserves_credentials_and_safe_diagnostics(self):
        private = "fixture-private-device-cookie"
        for reason in ("cookie_unavailable", "identity_changed", private):
            with self.subTest(reason=reason):
                failure = account_export.TwofaDeviceContextError("cookie_unavailable")
                failure.reason = reason
                failure.args = (private,)
                failure.raw_cookie = private
                failure.device_id = private
                response = Response()
                response.status_code = 401
                response._content = private.encode()
                session = Mock(device_id=private)
                session.get_chatgpt_headers.return_value = {}
                session.get.return_value = response
                relay = Mock()
                with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, relay, "test")), \
                        patch.object(twofa_service, "BrowserSession", return_value=session), \
                        patch.object(account_export, "run_auth_flow", side_effect=failure) as auth, \
                        patch.object(db, "update_account_access_token", wraps=db.update_account_access_token) as persist_at, \
                        patch.object(twofa_service, "close_browser_session") as close, \
                        self.assertLogs("core.openai.account", level="INFO") as logged:
                    result = self._enqueue()["future"].result(timeout=5)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_stage"], "reauth")
                self.assertEqual(result["failure_category"], "device_context")
                self.assertEqual(result["error_code"], "reauth_device_context")
                self.assertIs(result["retryable"], False)
                self.assertEqual(result["exception_type"], "TwofaDeviceContextError")
                if reason == private:
                    self.assertNotIn("device_context_reason", result)
                else:
                    self.assertEqual(result["device_context_reason"], reason)
                    self.assertIn(f"device_context_reason={reason}", result["error"])
                self.assertNotIn("http_status", result)
                self.assertNotIn("sdk_stage", result)
                self.assertNotIn("sdk_category", result)
                summary = db.get_account(1)["totp_setup_error"]
                self.assertEqual(summary, result["error"])
                task_log = twofa_service.log_path(self.email).read_text(encoding="utf-8")
                self.assertIn(f"[ERROR] [2FA] {summary}", task_log)
                self.assertEqual(task_log.count(summary), 1)
                for sensitive in (private, self.email, VALID_SECRET_A):
                    self.assertNotIn(sensitive, str(result) + task_log + str(logged.output))
                persist_at.assert_not_called()
                self.assertEqual(db.get_account(1)["access_token"], "at-1")
                auth.assert_called_once()
                session.get.assert_called_once()
                session.post.assert_not_called()
                close.assert_called_once_with(session)
                relay.close.assert_called_once_with()
                self._assert_released()

    def test_binding_failure_keeps_the_reauthenticated_access_token(self):
        initial, recheck, refused = Response(), Response(), Response()
        initial.status_code, initial._content = 401, b"fixture"
        recheck.status_code, recheck._content = 200, b'{"mfa_enabled":false}'
        refused.status_code, refused._content = 403, b"fixture"
        session = Mock()
        session.get_chatgpt_headers.return_value = {}
        session.get.side_effect = [initial, recheck]
        session.post.return_value = refused
        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, None, "test")), \
                patch.object(twofa_service, "BrowserSession", return_value=session), \
                patch.object(account_export, "run_auth_flow", return_value=SimpleNamespace(access_token="fresh-at")) as auth, \
                patch.object(totp_enrollment, "human_delay"), \
                patch.object(twofa_service, "close_browser_session") as close:
            result = self._enqueue()["future"].result(timeout=5)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_stage"], "enroll")
        self.assertEqual(db.get_account(1)["access_token"], "fresh-at")
        auth.assert_called_once()
        self.assertEqual(session.get.call_count, 2)
        session.post.assert_called_once()
        close.assert_called_once_with(session)
        self._assert_released()

    def test_worker_start_failure_releases_claim(self):
        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, None, "test")), \
             patch.object(twofa_service, "BrowserSession", side_effect=OSError(VALID_SECRET_A)):
            queued = self._enqueue()
            self.assertTrue(queued["accepted"])
            self.assertFalse(queued["future"].result(timeout=5)["ok"])
        self._assert_released()
        self.assertNotIn(VALID_SECRET_A, twofa_service.log_path(self.email).read_text(encoding="utf-8"))

    def test_expired_worker_claim_does_not_overwrite_manual_result_and_closes_once(self):
        session = SimpleNamespace(proxy=None, device_id="device", fingerprint_summary_text=lambda: "test")
        relay = Mock()

        def expire_and_replace(_session, _email, **kwargs):
            self.assertNotIn("on_pending_secret", kwargs)
            db.recover_interrupted_totp_setups()
            db.set_account_totp_secret_manual(1, VALID_SECRET_B, mode="add")
            return VALID_SECRET_A

        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, relay, "test")), \
                patch.object(twofa_service, "BrowserSession", return_value=session), \
                patch.object(twofa_service, "setup_2fa", side_effect=expire_and_replace), \
                patch.object(twofa_service, "close_browser_session", side_effect=OSError("fixture cleanup failure")) as close:
            queued = self._enqueue()
            result = queued["future"].result(timeout=5)
        self.assertFalse(result["ok"])
        self.assertEqual(db.get_account_credentials(self.email)["totp_secret"], VALID_SECRET_B)
        self.assertEqual(db.get_account(1)["totp_setup_status"], "success")
        close.assert_called_once_with(session)
        relay.close.assert_called_once_with()
        self.assertEqual(twofa_service.queue_settings()["outstanding"], self.outstanding)

    def test_expired_device_failure_does_not_overwrite_manual_credentials(self):
        session = SimpleNamespace(proxy=None, device_id="device", fingerprint_summary_text=lambda: "test")
        relay = Mock()

        def fail_after_replacement(_session, _email, **kwargs):
            db.recover_interrupted_totp_setups()
            db.set_account_totp_secret_manual(1, VALID_SECRET_B, mode="add")
            raise account_export.TwofaDeviceContextError("identity_changed")

        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, relay, "test")), \
                patch.object(twofa_service, "BrowserSession", return_value=session), \
                patch.object(twofa_service, "setup_2fa", side_effect=fail_after_replacement), \
                patch.object(twofa_service, "close_browser_session") as close:
            result = self._enqueue()["future"].result(timeout=5)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "reauth_device_context")
        credentials = db.get_account_credentials(self.email)
        self.assertEqual(credentials["totp_secret"], VALID_SECRET_B)
        self.assertEqual(db.get_account(1)["access_token"], "at-1")
        self.assertEqual(db.get_account(1)["totp_setup_status"], "success")
        close.assert_called_once_with(session)
        relay.close.assert_called_once_with()
        self.assertEqual(twofa_service.queue_settings()["outstanding"], self.outstanding)

    def test_progress_log_excludes_other_threads_and_session_details(self):
        def progress(*args, **kwargs):
            other = threading.Thread(target=account_export.logger.warning, args=("[2FA] 其他任务",),
                                     name=threading.current_thread().name)
            other.start()
            other.join()
            account_export.logger.info("[Session] %s", VALID_SECRET_B)
            account_export.logger.warning("[2FA] 当前任务临时失败，稍后重试")
            return VALID_SECRET_A

        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, None, "test")), \
                patch.object(twofa_service, "BrowserSession"), \
                patch.object(twofa_service, "setup_2fa", side_effect=progress), \
                self.assertLogs("core.openai.account", level="INFO"):
            result = self._enqueue()["future"].result(timeout=5)
        self.assertTrue(result["ok"])
        log = twofa_service.log_path(self.email).read_text(encoding="utf-8")
        self.assertIn("[WARNING] [2FA] 当前任务临时失败，稍后重试", log)
        self.assertIn("[INFO] [2FA] 设置完成", log)
        self.assertNotIn("其他任务", log)
        self.assertNotIn(VALID_SECRET_B, log)

    def test_worker_cleanup_failure_does_not_replace_success(self):
        session = SimpleNamespace(proxy=None, device_id="device", fingerprint_summary_text=lambda: "test")
        relay = Mock()
        relay.close.side_effect = OSError("fixture relay cleanup failure")
        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, relay, "test")), \
                patch.object(twofa_service, "BrowserSession", return_value=session), \
                patch.object(twofa_service, "setup_2fa", return_value=VALID_SECRET_A), \
                patch.object(twofa_service, "close_browser_session", side_effect=OSError("fixture cleanup failure")) as close:
            queued = self._enqueue()
            result = queued["future"].result(timeout=5)
        self.assertTrue(result["ok"])
        self.assertEqual(db.get_account_credentials(self.email)["totp_secret"], VALID_SECRET_A)
        close.assert_called_once_with(session)
        relay.close.assert_called_once_with()
        self.assertEqual(twofa_service.queue_settings()["outstanding"], self.outstanding)

    def test_worker_stop_propagates_and_releases_session_once(self):
        session = SimpleNamespace(proxy=None, device_id="device", fingerprint_summary_text=lambda: "test")
        stop = StopRequested("fixture-stop")
        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, None, "test")), \
                patch.object(twofa_service, "BrowserSession", return_value=session), \
                patch.object(twofa_service, "setup_2fa", side_effect=stop), \
                patch.object(twofa_service, "close_browser_session", side_effect=OSError("cleanup")) as close:
            queued = self._enqueue()
            with self.assertRaises(StopRequested) as caught:
                queued["future"].result(timeout=5)
        self.assertIs(caught.exception, stop)
        self.assertEqual(db.get_account(1)["totp_setup_status"], "failed")
        self.assertIn("[WARNING] [2FA] 设置已停止", twofa_service.log_path(self.email).read_text(encoding="utf-8"))
        close.assert_called_once_with(session)
        self.assertEqual(twofa_service.queue_settings()["outstanding"], self.outstanding)

    def test_failed_worker_commit_preserves_existing_pending_secret(self):
        session = SimpleNamespace(proxy=None, device_id="device", fingerprint_summary_text=lambda: "test")
        persist = db.update_account_totp_secret

        def update(account_id, result, *, claim_id):
            if result.get("ok"):
                raise OSError("cannot persist the success result")
            return persist(account_id, result, claim_id=claim_id)

        def recover(_session, _email, **kwargs):
            return kwargs["on_already_enabled"]()

        with patch.object(twofa_service, "_resolve_twofa_proxy", return_value=(None, None, "test")), \
             patch.object(twofa_service, "BrowserSession", return_value=session), \
             patch.object(twofa_service, "setup_2fa", side_effect=recover), \
             patch.object(db, "update_account_totp_secret", side_effect=update):
            queued = self._enqueue()
            self.assertTrue(queued["accepted"])
            self.assertFalse(queued["future"].result(timeout=5)["ok"])
        self._assert_released()


if __name__ == "__main__":
    unittest.main()
