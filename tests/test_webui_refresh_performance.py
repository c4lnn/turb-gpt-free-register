import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from core.infra import db
from core.openai.register import registration_service as service
from webui import app as web_app


class WebUiRefreshPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.recovery_patches = ExitStack()
        root = Path(self.recovery_patches.enter_context(tempfile.TemporaryDirectory()))
        self.recovery_patches.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
        for name in (
            "_ACCOUNTS_JSON", "_LEGACY_ACCOUNTS_JSON", "_OUTLOOK_JSON", "_LEGACY_OUTLOOK_JSON",
            "_GENERIC_API_EMAIL_JSON", "_DOMAIN_EMAIL_JSON", "_ICLOUD_EMAIL_JSON",
            "_JOBS_JSON", "_LEGACY_JOBS_JSON", "_EMAIL_POOL_LIFECYCLE_JSON",
            "_OUTLOOK_TXT", "_GENERIC_API_EMAIL_TXT", "_ACCOUNTS_TXT", "_TOKENS_TXT", "_LOG_DIR",
        ):
            path = root / name
            self.recovery_patches.enter_context(patch.object(db, name, path))
            if name.endswith("_JSON"):
                path.write_text("[]", encoding="utf-8")
        self.recovery_patches.enter_context(patch.object(db, "_render_static_viewer"))
        for name in (
            "recover_interrupted_plan_checks",
        ):
            self.recovery_patches.enter_context(
                patch.object(web_app.db, name, return_value=0)
            )
        self.client = web_app.create_app(auth_code="test-auth").test_client()
        self.client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"

    def tearDown(self):
        self.recovery_patches.close()

    @staticmethod
    def _jobs():
        return [
            {
                "id": 5,
                "job_type": "registration",
                "status": "failed",
                "account_id": 1,
                "email": "one@example.invalid",
            },
            {
                "id": 4,
                "job_type": "registration",
                "status": "success",
                "account_id": 2,
                "email": "two@example.invalid",
            },
            {
                "id": 3,
                "job_type": "codex_retry",
                "status": "stopped",
                "account_id": 2,
                "email": "two@example.invalid",
            },
            {
                "id": 2,
                "job_type": "registration",
                "status": "cancelled",
                "account_id": None,
                "email": "missing@example.invalid",
            },
        ]

    def test_retry_account_snapshot_is_batched_and_non_sensitive(self):
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "accounts.json"
            path.write_text(
                json.dumps(
                    [
                        {
                            "id": 1,
                            "email": "one@example.invalid",
                            "codex_status": "success",
                            "access_token": "secret-at",
                            "totp_secret": "secret-totp",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            with patch.object(db, "_ACCOUNTS_JSON", path):
                snapshot = db.get_retry_account_snapshot()

        self.assertEqual(snapshot["by_id"][1]["codex_status"], "success")
        self.assertIs(snapshot["by_id"][1], snapshot["by_email"]["one@example.invalid"])
        self.assertNotIn("access_token", snapshot["by_id"][1])
        self.assertNotIn("totp_secret", snapshot["by_id"][1])

    def test_retry_info_uses_snapshot_for_terminal_jobs(self):
        account_success = {"id": 1, "email": "one@example.invalid", "codex_status": "success"}
        account_failed = {"id": 2, "email": "two@example.invalid", "codex_status": "failed"}
        snapshot = {
            "by_id": {1: account_success, 2: account_failed},
            "by_email": {
                "one@example.invalid": account_success,
                "two@example.invalid": account_failed,
            },
        }
        account_lookup = Mock(side_effect=AssertionError("per-job account lookup"))
        with patch.object(service.db, "get_account", account_lookup), patch.object(
            service.db, "get_account_by_email", account_lookup
        ), patch.object(service.db, "get_successful_retry_for_job", return_value=None):
            success_info = service.get_retry_info(
                self._jobs()[0], account_snapshot=snapshot
            )
            failed_info = service.get_retry_info(
                self._jobs()[2], account_snapshot=snapshot
            )
            missing_info = service.get_retry_info(
                self._jobs()[3], account_snapshot=snapshot
            )

        self.assertEqual(success_info["display_status"], "success")
        self.assertFalse(success_info["retryable"])
        self.assertEqual(failed_info["retry_action"], "codex")
        self.assertTrue(failed_info["retryable"])
        self.assertIsNone(missing_info["retry_action"])
        self.assertFalse(missing_info["retryable"])
        account_lookup.assert_not_called()

    def test_registration_retry_qualification_uses_actual_pool_evidence(self):
        email = "original@example.invalid"
        claim = {"email": email, "pool_kind": "outlook_emails", "pool_id": 7,
                 "status": "available", "registration_job_id": 3, "complete_account": False, "occupied": False}
        evidence = {key: claim[key] for key in ("email", "pool_kind", "pool_id")}
        job = {"id": 3, "status": "failed", "email": email, "failure_category": "network",
               "email_acquisition": evidence}
        snapshot = {"by_id": {}, "by_email": {}}
        cases = [
            ({}, {}, True),
            ({"failure_category": "unknown"}, {"status": "failed"}, True),
            ({"failure_category": "account"}, {}, False),
            ({"failure_category": None}, {}, False),
            ({"status": "stopped"}, {}, False),
            ({"status": "cancelled"}, {}, False),
            ({"email_acquisition": None}, {}, True),
            ({"email_acquisition": None, "id": 99}, {}, False),
            ({"email_acquisition": {**evidence, "pool_id": 8}}, {}, False),
            ({"registration": {"account_kind": "existing", "authenticated": False}}, {}, False),
            ({}, {"status": "registering", "occupied": True}, False),
            ({}, {"status": "disabled"}, False),
            ({}, {"status": "used"}, False),
            ({}, {"complete_account": True}, False),
        ]
        with patch.object(db, "get_successful_retry_for_job", return_value=None), \
                patch.object(db, "get_registration_email_claim", side_effect=AssertionError("per-row pool lookup")):
            for changed_job, changed_claim, allowed in cases:
                with self.subTest(job=changed_job, claim=changed_claim):
                    info = service.get_retry_info({**job, **changed_job}, account_snapshot=snapshot,
                                                  email_snapshot={email: {**claim, **changed_claim}})
                    self.assertEqual(info["retryable"], allowed)
                    self.assertEqual(info["retry_action"], "registration" if allowed else None)
                    if not allowed:
                        self.assertTrue(info["retry_reason"])

    def test_retry_email_snapshot_is_batched_minimal_and_list_keeps_conflict_reason(self):
        rows = [{"id": i, "job_type": "registration", "status": "failed", "email": f"pool-{i}@example.invalid",
                 "failure_category": "network"} for i in range(1, 4)]
        pool = [{"id": i, "email": row["email"], "status": "available", "registration_job_id": i,
                 "password": "mail-secret", "refresh_token": "refresh-secret", "code_url": "secret-url"}
                for i, row in enumerate(rows, 1)]
        pool[-1]["status"] = "disabled"
        with patch.object(db, "_load_outlook", return_value=pool) as outlook, \
                patch.object(db, "_load_generic_api_emails", return_value=[]) as generic, \
                patch.object(db, "_load_domain_pool", return_value=[]) as domain, \
                patch.object(db, "_load_icloud_emails", return_value=[]) as icloud, \
                patch.object(db, "_load_jobs", return_value=[]), \
                patch.object(db, "_load_accounts", return_value=[]), \
                patch.object(db, "get_successful_retry_for_job", return_value=None), \
                patch.object(db, "get_registration_email_claim", side_effect=AssertionError("per-row pool scan")):
            web_app._enrich_job_rows(rows, manual_otp_required=False)
        for loader in (outlook, generic, domain, icloud):
            loader.assert_called_once_with()
        self.assertEqual([row["retryable"] for row in rows], [True, True, False])
        compact = web_app._compact_job_for_list(rows[-1])
        self.assertIn("disabled", compact["retry_reason"])
        self.assertNotIn("email_acquisition", compact)
        serialized = json.dumps(rows)
        for secret in ("mail-secret", "refresh-secret", "secret-url"):
            self.assertNotIn(secret, serialized)

    def test_pool_snapshot_does_not_expose_provider_or_account_secrets(self):
        email = "snapshot@example.invalid"
        with patch.object(db, "_load_outlook", return_value=[{"id": 1, "email": email, "status": "available",
                "password": "private-mail", "client_id": "private-client", "refresh_token": "private-refresh"}]), \
                patch.object(db, "_load_generic_api_emails", return_value=[]), \
                patch.object(db, "_load_domain_pool", return_value=[]), \
                patch.object(db, "_load_icloud_emails", return_value=[]), \
                patch.object(db, "_load_jobs", return_value=[]), \
                patch.object(db, "_load_accounts", return_value=[{"id": 2, "email": email,
                    "registration_state": "password_set", "access_token": "private-token"}]):
            snapshot = db.get_registration_email_snapshot([email])
        self.assertEqual(set(snapshot[email]), {"email", "pool_kind", "pool_id", "status", "registration_job_id",
                                               "complete_account", "occupied"})
        self.assertFalse(snapshot[email]["complete_account"])
        self.assertNotIn("private", json.dumps(snapshot))

    def test_retry_info_short_circuits_successful_retry(self):
        account_lookup = Mock(side_effect=AssertionError("account lookup should not run"))
        with patch.object(service.db, "get_successful_retry_for_job", return_value={"id": 99}), patch.object(
            service.db, "get_account", account_lookup
        ), patch.object(service.db, "get_account_by_email", account_lookup):
            info = service.get_retry_info(self._jobs()[0], account_snapshot={"by_id": {}, "by_email": {}})

        self.assertEqual(info["successful_retry_job_id"], 99)
        self.assertFalse(info["retryable"])
        account_lookup.assert_not_called()

    def test_partial_success_with_codex_done_is_terminal_for_retry(self):
        # partial_success + Codex 已完成：账号已保存但 2FA 未完成，没有自动补跑入口。
        # 只能人工补 2FA；不应退回「补跑 Codex」或「重新注册」。
        job = {
            "id": 7,
            "job_type": "registration",
            "status": "partial_success",
            "account_id": 1,
            "email": "one@example.invalid",
        }
        account = {"id": 1, "email": "one@example.invalid", "codex_status": "success"}
        snapshot = {"by_id": {1: account}, "by_email": {"one@example.invalid": account}}
        account_lookup = Mock(side_effect=AssertionError("per-job account lookup"))
        with patch.object(service.db, "get_successful_retry_for_job", return_value=None), \
                patch.object(service.db, "get_account", account_lookup), \
                patch.object(service.db, "get_account_by_email", account_lookup):
            info = service.get_retry_info(job, account_snapshot=snapshot)

        self.assertFalse(info["retryable"])
        self.assertIsNone(info["retry_action"])
        self.assertIn("2FA", info["retry_reason"])
        self.assertIn("没有自动补跑", info["retry_reason"])
        self.assertEqual(info["display_status"], "partial_success")
        account_lookup.assert_not_called()

    def test_partial_success_row_is_enriched_as_terminal(self):
        # 部分成功是终态：分页列表必须为它取账号快照并计算 retry_reason，
        # 否则前端把「2FA 未完成」显示成可重试。
        rows = [{"id": 9, "status": "partial_success", "account_id": 1}]
        snapshot = {"by_id": {}, "by_email": {}}
        retry_info = {
            "retryable": False,
            "retry_action": None,
            "retry_label": None,
            "retry_reason": "账号已保存，配置要求的 2FA 未完成；当前没有自动补跑入口",
            "display_status": "partial_success",
        }
        with patch.object(web_app.db, "get_retry_account_snapshot", return_value=snapshot) as get_snapshot, \
                patch.object(web_app.svc, "get_retry_info", return_value=retry_info) as get_info:
            web_app._enrich_job_rows(rows, manual_otp_required=True)

        get_snapshot.assert_called_once_with()
        get_info.assert_called_once_with(rows[0], account_snapshot=snapshot, email_snapshot={})
        self.assertFalse(rows[0]["retryable"])
        self.assertEqual(rows[0]["display_status"], "partial_success")
        self.assertTrue(rows[0]["manual_otp_required"])

    def test_paged_jobs_only_enrich_current_page_and_keep_counts(self):
        rows = self._jobs()
        calls = []

        def fake_retry_info(row, *, account_snapshot=None, email_snapshot=None):
            calls.append((row["id"], account_snapshot))
            return {
                "retryable": row["status"] == "failed",
                "retry_action": "registration" if row["status"] == "failed" else None,
                "retry_label": "retry" if row["status"] == "failed" else None,
                "retry_reason": None,
                "display_status": row["status"],
            }

        with patch.object(web_app.db, "list_jobs", return_value=rows) as list_jobs, patch.object(
            web_app.db,
            "get_retry_account_snapshot",
            return_value={"by_id": {}, "by_email": {}},
        ) as snapshot, patch.object(web_app.svc, "get_retry_info", side_effect=fake_retry_info):
            response = self.client.get(
                "/api/jobs?paged=1&page=1&page_size=1",
                headers={"X-Auth-Code": "test-auth"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["total"], 4)
        self.assertEqual(body["status_counts"], {"failed": 1, "success": 1, "stopped": 1, "cancelled": 1, "active": 0})
        self.assertEqual([item["id"] for item in body["items"]], [5])
        self.assertEqual([job_id for job_id, _ in calls], [5])
        self.assertIsNotNone(calls[0][1])
        snapshot.assert_called_once_with()
        list_jobs.assert_called_once_with(limit=1_000_000)

    def test_non_paged_jobs_keep_full_response_behavior(self):
        rows = self._jobs()
        calls = []

        def list_jobs(limit):
            return rows[:limit]

        def fake_retry_info(row, *, account_snapshot=None, email_snapshot=None):
            calls.append(row["id"])
            return {
                "retryable": False,
                "retry_action": None,
                "retry_label": None,
                "retry_reason": None,
                "display_status": row["status"],
            }

        with patch.object(web_app.db, "list_jobs", side_effect=list_jobs), patch.object(
            web_app.db,
            "get_retry_account_snapshot",
            return_value={"by_id": {}, "by_email": {}},
        ), patch.object(web_app.svc, "get_retry_info", side_effect=fake_retry_info):
            response = self.client.get(
                "/api/jobs?limit=2",
                headers={"X-Auth-Code": "test-auth"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertIsInstance(body, list)
        self.assertEqual([item["id"] for item in body], [5, 4])
        self.assertEqual(calls, [5, 4])

    def test_summary_response_fields_remain_compatible(self):
        response = self.client.get(
            "/api/summary",
            headers={"X-Auth-Code": "test-auth"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            {
                "accounts",
                "outlook_total",
                "outlook_available",
                "outlook_used",
                "outlook_failed",
            }.issubset(response.get_json())
        )



if __name__ == "__main__":
    unittest.main()
