# -*- coding: utf-8 -*-
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from core.mail import cf_temp_mail_client
from core.infra import db
from core.mail import email_provider
from core.openai.register import registration_service
from core.infra.contracts.email_pool import (
    EMAIL_POOL_STATUSES,
    can_transition,
    canonical_status,
    status_counts,
)
from core.infra.sqlite_store import SQLiteRuntimeStore
from config import email as email_config
from webui import app as web_app


class EmailPoolStatusContractTests(unittest.TestCase):
    def test_contract_and_legacy_mapping(self):
        self.assertEqual(
            EMAIL_POOL_STATUSES,
            ("available", "registering", "used", "failed", "disabled"),
        )
        self.assertEqual(canonical_status("leased"), "registering")
        self.assertEqual(canonical_status("registered"), "used")
        self.assertEqual(canonical_status("registration_failed"), "failed")
        self.assertEqual(canonical_status("deleted"), "disabled")
        self.assertEqual(canonical_status(None), "disabled")
        self.assertEqual(canonical_status("unknown-value"), "disabled")

    def test_terminal_transitions_cannot_revive_a_row(self):
        self.assertTrue(can_transition("available", "registering"))
        self.assertTrue(can_transition("registering", "used"))
        self.assertTrue(can_transition("registering", "failed"))
        self.assertFalse(can_transition("failed", "available"))
        self.assertFalse(can_transition("failed", "registering"))
        self.assertFalse(can_transition("disabled", "available"))
        self.assertEqual(
            status_counts([
                {"status": "available"},
                {"status": "registering"},
                {"status": "used"},
                {"status": "failed"},
                {"status": "disabled"},
                {"status": "not-a-status"},
            ]),
            {
                "available": 1,
                "registering": 1,
                "used": 1,
                "failed": 1,
                "disabled": 2,
                "total": 6,
            },
        )


class EmailPoolProviderStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.stack = ExitStack()
        self.stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
        self.stack.enter_context(patch.object(email_config, "EMAIL_SOURCE", "outlook"))
        for name, filename in {
            "_OUTLOOK_JSON": "outlook.json",
            "_OUTLOOK_TXT": "outlook.txt",
            "_GENERIC_API_EMAIL_JSON": "generic.json",
            "_GENERIC_API_EMAIL_TXT": "generic.txt",
            "_DOMAIN_EMAIL_JSON": "domain.json",
            "_ICLOUD_EMAIL_JSON": "icloud.json",
            "_ACCOUNTS_JSON": "accounts.json",
            "_ACCOUNTS_TXT": "accounts.txt",
            "_TOKENS_TXT": "tokens.txt",
            "_JOBS_JSON": "jobs.json",
            "_LEGACY_JOBS_JSON": "legacy-jobs.json",
            "_LEGACY_OUTLOOK_JSON": "legacy-outlook.json",
            "_LEGACY_ACCOUNTS_JSON": "legacy-accounts.json",
            "_EMAIL_POOL_LIFECYCLE_JSON": "lifecycle.json",
            "_LOG_DIR": "logs",
        }.items():
            path = root / filename
            self.stack.enter_context(patch.object(db, name, path))
            if name.endswith("_JSON"):
                path.write_text("[]", encoding="utf-8")
        self.stack.enter_context(patch.object(db, "_render_static_viewer"))

    def tearDown(self):
        self.stack.close()
        self.temp.cleanup()

    def test_persistent_sources_claim_registering_and_failed_is_not_claimable(self):
        db.import_outlook_accounts([{
            "email": "outlook@example.com",
            "password": "pw",
            "client_id": "client",
            "refresh_token": "refresh",
        }])
        db.import_generic_api_emails([{"email": "generic@example.com", "code_url": "https://code.test/1"}])
        db.import_icloud_emails(["icloud@example.com"])

        outlook = db.claim_next_outlook(job_id=1)
        generic = db.claim_next_generic_api_email(job_id=2)
        icloud = db.claim_next_icloud_email(job_id=3)
        self.assertEqual(outlook["status"], "registering")
        self.assertEqual(generic["status"], "registering")
        self.assertEqual(icloud["status"], "registering")

        self.assertTrue(db.mark_registration_failed("outlook@example.com", "OTP failed", stage="otp", job_id=1))
        self.assertTrue(db.mark_registration_failed("generic@example.com", "network", stage="create", job_id=2))
        self.assertTrue(db.mark_registration_failed("icloud@example.com", "stopped", stage="stop", job_id=3))
        self.assertIsNone(db.claim_next_outlook(job_id=4))
        self.assertIsNone(db.claim_next_generic_api_email(job_id=5))
        self.assertIsNone(db.claim_next_icloud_email(job_id=6))
        self.assertEqual(db.get_outlook_by_email("outlook@example.com")["status"], "failed")
        self.assertEqual(db.get_generic_api_email_by_email("generic@example.com")["status"], "failed")
        self.assertEqual(db.get_icloud_email_by_email("icloud@example.com")["status"], "failed")

    def test_domain_claim_success_and_failure_boundaries(self):
        domain = db.claim_next_domain_email("domain@example.com", job_id=10)
        self.assertEqual(domain["status"], "registering")
        self.assertTrue(db.release_unconsumed_domain_email("domain@example.com", note="driver failed"))
        self.assertIsNone(db.claim_next_domain_email("domain@example.com", job_id=11))

    def test_registered_account_post_failure_keeps_used(self):
        db.import_outlook_accounts([{
            "email": "saved@example.com",
            "password": "pw",
            "client_id": "client",
            "refresh_token": "refresh",
        }])
        db.claim_next_outlook(job_id=20)
        db.insert_account(email="saved@example.com", access_token="at", email_source="outlook")
        self.assertEqual(db.get_outlook_by_email("saved@example.com")["status"], "used")
        self.assertTrue(db.mark_registration_failed("saved@example.com", "Codex failed", stage="codex", job_id=20))
        self.assertEqual(db.get_outlook_by_email("saved@example.com")["status"], "used")

    class _RecordingExecutor:
        """只记录 submit 调用，不执行任务；重试子任务的邮箱在提交前就已确定。"""

        def __init__(self):
            self.calls = []

        def submit(self, fn, *args):
            self.calls.append((fn, args))

    def _import_and_claim_outlook(self, address, *, job_id):
        db._save_outlook([])
        db.import_outlook_accounts([{
            "email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh",
        }])
        claimed = db.claim_next_outlook(job_id=job_id)
        self.assertEqual(claimed["email"].lower(), address.lower(), "领到的不是目标邮箱")

    def _failed_job(self, address, *, failure_category=None):
        job = db.create_job(email_source="outlook", email=address)
        # 此夹具表示调用方已经完成过真实领取；无领取证据的场景另行构造，不走这里。
        claim = db.get_registration_email_claim(address)
        evidence = {key: claim[key] for key in ("email", "pool_kind", "pool_id")} if claim else None
        db.update_job(job["id"], status="failed", email=address, failure_category=failure_category,
                      email_acquisition=evidence)
        return db.get_job(job["id"])

    def test_service_release_marks_failed_and_missing_category_rejects_registration(self):
        address = "retry-source@example.com"
        self._import_and_claim_outlook(address, job_id=50)
        with patch.object(registration_service.job_context, "current_job_id", return_value=50):
            registration_service._release_unconsumed_job_email(
                address, "create failed", reusable=False,
            )
        self.assertEqual(db.get_outlook_by_email(address)["status"], "failed")

        source = self._failed_job(address)
        executor = self._RecordingExecutor()
        with patch.object(registration_service, "get_executor", return_value=executor):
            result = registration_service.retry_job(source["id"], workers=1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 409)
        self.assertEqual(executor.calls, [])
        self.assertEqual(len(db.list_jobs()), 1)
        self.assertEqual(db.get_outlook_by_email(address)["status"], "failed")

        account_id = db.insert_account(
            email="post@example.com", access_token="at", email_source="outlook"
        )
        post = db.create_job(email_source="outlook", email="post@example.com", account_id=account_id)
        db.update_job(post["id"], status="failed", email="post@example.com", account_id=account_id)
        with patch.object(registration_service.codex_retry_service, "reserve", return_value=True), \
                patch.object(registration_service, "get_executor", return_value=executor):
            post_result = registration_service.retry_job(post["id"], workers=1)
        self.assertTrue(post_result["ok"])
        self.assertEqual(post_result["retry_action"], "codex")

    def test_network_failure_retry_reuses_released_email(self):
        # network 类别失败：上一轮已把邮箱回池，重试子任务认领它并归到自己名下。
        address = "retry-released@example.com"
        self._import_and_claim_outlook(address, job_id=60)
        self.assertTrue(db.settle_failed_registration_email(address, reusable=True))
        self.assertEqual(db.get_outlook_by_email(address)["status"], "available")
        source = self._failed_job(address, failure_category="network")

        executor = self._RecordingExecutor()
        with patch.object(registration_service, "get_executor", return_value=executor):
            result = registration_service.retry_job(source["id"], workers=1)

        self.assertTrue(result["ok"])
        retry = db.get_job(result["job"]["id"])
        self.assertEqual(retry["email"], address)
        self.assertEqual(retry.get("failure_category"), None, "重试子任务不继承原任务的失败类别")
        row = db.get_outlook_by_email(address)
        self.assertEqual(row["status"], "registering")
        self.assertEqual(row["registration_job_id"], retry["id"])
        self.assertEqual(row["network_release_count"], 1, "回池的邮箱重新领取时保留上次的计数")
        self.assertEqual(len(executor.calls), 1)

    def test_network_failure_retry_restores_email_that_hit_release_limit(self):
        # 回池次数达上限后邮箱被标 failed；network 类别的重试仍复用它，并把计数清零。
        address = "retry-exhausted@example.com"
        self._import_and_claim_outlook(address, job_id=61)
        max_count = int(email_config.EMAIL_NETWORK_RELEASE_MAX_COUNT)
        for _ in range(max_count - 1):
            self.assertTrue(db.settle_failed_registration_email(address, reusable=True))
            self.assertEqual(db.get_outlook_by_email(address)["status"], "available")
            self.assertEqual(db.claim_next_outlook(job_id=61)["email"].lower(), address)
        # 第 max_count 次回池时计数达到上限，邮箱被标 failed 而不是回池。
        self.assertTrue(db.settle_failed_registration_email(address, reusable=True))
        self.assertEqual(db.get_outlook_by_email(address)["status"], "failed")
        self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], max_count)
        source = self._failed_job(address, failure_category="network")

        executor = self._RecordingExecutor()
        with patch.object(registration_service, "get_executor", return_value=executor):
            result = registration_service.retry_job(source["id"], workers=1)

        self.assertTrue(result["ok"])
        retry = db.get_job(result["job"]["id"])
        self.assertEqual(retry["email"], address)
        row = db.get_outlook_by_email(address)
        self.assertEqual(row["status"], "registering")
        self.assertEqual(row["registration_job_id"], retry["id"])
        self.assertEqual(row["network_release_count"], 0)
        self.assertEqual(row["status_change_source"], "retry")
        self.assertEqual(row["manual_reactivated_from"], "failed")
        self.assertEqual(row["manual_reactivated_by"], f"retry-job-{retry['id']}")

    def test_network_failure_retry_rejects_unusable_original_without_child(self):
        # 原邮箱被人工停用、已被永久删除、或被别的活动任务占用时，重试不复用它，也不改动池行。
        # 邮箱已有完整账号的情形由 get_retry_info 分流到 Codex 补跑，不经过邮箱认领。
        cases = ("disabled", "deleted", "active_job")
        for case in cases:
            with self.subTest(case=case):
                address = f"retry-{case}@example.com"
                self._import_and_claim_outlook(address, job_id=62)
                db.settle_failed_registration_email(address, reusable=True)
                if case == "disabled":
                    self.assertTrue(db.delete_outlook(address))
                elif case == "deleted":
                    self.assertTrue(db.delete_outlook(address, physical=True))
                else:
                    db.claim_next_outlook(job_id=63)
                before = db.get_outlook_by_email(address)
                source = self._failed_job(address, failure_category="network")
                self.assertEqual(source["status"], "failed")

                executor = self._RecordingExecutor()
                with patch.object(registration_service, "get_executor", return_value=executor):
                    result = registration_service.retry_job(source["id"], workers=1)

                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], 409)
                self.assertEqual(executor.calls, [])
                self.assertFalse(any(job.get("parent_job_id") == source["id"] for job in db.list_jobs()))
                after = db.get_outlook_by_email(address)
                if case == "deleted":
                    self.assertIsNone(after, "已永久删除的邮箱不能被重试复活")
                    continue
                for field in ("status", "registration_job_id", "network_release_count",
                              "status_change_source", "manual_reactivated_from"):
                    self.assertEqual(after[field], before[field], f"{case}: {field} 被改动")

    def _owned_failed_source(self, address, *, category="network", failed=False, legacy=False):
        source = db.create_job(email_source="outlook")
        self._import_and_claim_outlook(address, job_id=source["id"])
        claim = db.get_registration_email_claim(address, job_id=source["id"])
        evidence = None if legacy else {key: claim[key] for key in ("email", "pool_kind", "pool_id")}
        db.update_job(source["id"], email=address, email_acquisition=evidence)
        db.settle_failed_registration_email(address, reusable=True)
        if failed:
            db.claim_next_outlook(job_id=source["id"])
            db.settle_failed_registration_email(address, reusable=False)
        db.update_job(source["id"], status="failed", failure_category=category)
        return db.get_job(source["id"])

    def test_unknown_retry_and_legacy_owner_proof_only_reclaim_original(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                source = self._owned_failed_source(f"unknown-{legacy}@example.com",
                                                   category="unknown", failed=True, legacy=legacy)
                db.import_outlook_accounts([{"email": "spare@example.com", "password": "pw",
                                            "client_id": "c", "refresh_token": "r"}])
                executor = self._RecordingExecutor()
                with patch.object(registration_service, "get_executor", return_value=executor):
                    result = registration_service.retry_job(source["id"])
                self.assertTrue(result["ok"], result)
                child = result["job"]
                self.assertEqual(child["email"], source["email"])
                self.assertEqual(child["email_acquisition"]["email"], source["email"].casefold())
                self.assertEqual(db.get_outlook_by_email(source["email"])["network_release_count"], 0)
                self.assertEqual(db.get_outlook_by_email("spare@example.com")["status"], "available")
                registration_service.request_stop_job(child["id"])

    def test_registration_retry_requires_evidence_not_input_progress_or_password(self):
        address = "no-proof@example.com"
        self._import_and_claim_outlook(address, job_id=999)
        db.settle_failed_registration_email(address, reusable=True)
        pending_id = db.save_registration_password_candidate(address, "candidate-password")
        source = db.create_job(email_source="outlook", email=address, account_id=pending_id)
        db.update_job(source["id"], status="failed", failure_category="network",
                      registration={"email_acquired": True})
        before = db.get_outlook_by_email(address)
        with patch.object(registration_service, "get_executor") as executor:
            result = registration_service.retry_job(source["id"])
        self.assertEqual(result["status"], 409)
        self.assertIn("领取记录", result["error"])
        executor.assert_not_called()
        self.assertEqual(db.get_outlook_by_email(address), before)
        self.assertEqual(len(db.list_jobs()), 1)

    def test_registration_retry_rejects_temporary_and_wrong_pool_identity(self):
        source = self._owned_failed_source("wrong-identity@example.com")
        for evidence in (
            {"email": source["email"], "pool_kind": "temporary", "source": "cloudflare"},
            {"email": source["email"], "pool_kind": "outlook_emails", "pool_id": 9999},
        ):
            with self.subTest(evidence=evidence):
                db.update_job(source["id"], email_acquisition=evidence)
                with self.assertRaises(ValueError):
                    db.create_retry_job(source["id"], job_type="registration", email_source="outlook")
        temporary = db.create_job(email_source="cloudflare", email="temporary@example.com")
        db.update_job(temporary["id"], status="failed", failure_category="unknown",
                      email_acquisition={"email": temporary["email"], "pool_kind": "temporary", "source": "cloudflare"})
        self.assertEqual(registration_service.retry_job(temporary["id"])["status"], 409)
        self.assertEqual(len(db.list_jobs()), 2)

    def test_same_chain_duplicate_submissions_reuse_without_rescheduling(self):
        source = self._owned_failed_source("duplicate@example.com")
        executor = self._RecordingExecutor()
        with patch.object(registration_service, "get_executor", return_value=executor):
            first = registration_service.retry_job(source["id"])
            second = registration_service.retry_job(source["id"])
        self.assertTrue(first["created"])
        self.assertTrue(second["reused"])
        self.assertEqual(first["job"]["id"], second["job"]["id"])
        self.assertEqual(len(executor.calls), 1)
        self.assertEqual(len(db.list_jobs()), 2)
        self.assertEqual(db.get_outlook_by_email(source["email"])["registration_job_id"], first["job"]["id"])

    def test_automatic_and_manual_claim_race_has_one_owner(self):
        source = self._owned_failed_source("race@example.com")
        barrier = threading.Barrier(2)

        def automatic():
            barrier.wait(timeout=3)
            return db.claim_next_outlook(job_id=999)

        def manual():
            barrier.wait(timeout=3)
            try:
                return db.create_retry_job(source["id"], job_type="registration", email_source="outlook")[0]
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            auto, retry = executor.submit(automatic), executor.submit(manual)
            auto, retry = auto.result(timeout=3), retry.result(timeout=3)
        self.assertNotEqual(auto is None, retry is None)
        owner = 999 if auto is not None else retry["id"]
        self.assertEqual(db.get_outlook_by_email(source["email"])["registration_job_id"], owner)
        self.assertEqual(len(db.list_jobs()), 1 if auto else 2)

    def test_concurrent_duplicate_manual_submissions_create_one_child(self):
        source = self._owned_failed_source("manual-race@example.com")
        barrier = threading.Barrier(2)

        def retry():
            barrier.wait(timeout=3)
            return db.create_retry_job(source["id"], job_type="registration", email_source="outlook")

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.submit(retry), executor.submit(retry)
            first, second = first.result(timeout=3), second.result(timeout=3)
        self.assertEqual(first[0]["id"], second[0]["id"])
        self.assertEqual(sorted([first[1], second[1]]), [False, True])
        self.assertEqual(len(db.list_jobs()), 2)

    def test_retry_write_failure_rolls_back_pool_counters_and_child(self):
        for failed in (False, True):
            for failing_write in ("_save_jobs", "_save_pool_rows"):
                with self.subTest(failed=failed, failing_write=failing_write):
                    source = self._owned_failed_source(f"disk-{failed}-{failing_write}@example.com", failed=failed)
                    before_jobs = db.list_jobs()
                    before_pool = db.get_outlook_by_email(source["email"])
                    save = getattr(db, failing_write)
                    writes = 0

                    def write_then_fail(*args):
                        nonlocal writes
                        writes += 1
                        save(*args)
                        if writes == 1:
                            raise OSError("disk full after write")

                    with patch.object(db, failing_write, side_effect=write_then_fail), \
                            patch.object(registration_service, "get_executor") as executor:
                        result = registration_service.retry_job(source["id"])
                    self.assertEqual(result["status"], 500)
                    executor.assert_not_called()
                    self.assertEqual(db.list_jobs(), before_jobs)
                    self.assertEqual(db.get_outlook_by_email(source["email"]), before_pool)

    def test_retry_queue_failure_releases_only_its_unconsumed_reservation(self):
        for stolen in (False, True):
            with self.subTest(stolen=stolen):
                source = self._owned_failed_source(f"queue-{stolen}@example.com")

                class BrokenExecutor:
                    def submit(inner, _fn, job_id, _log):
                        if stolen:
                            db.release_stopped_registration_email(source["email"], job_id=job_id)
                            db.claim_next_outlook(job_id=999)
                        raise RuntimeError("queue closed")

                with patch.object(registration_service, "get_executor", return_value=BrokenExecutor()):
                    result = registration_service.retry_job(source["id"])
                self.assertEqual(result["status"], 500)
                row = db.get_outlook_by_email(source["email"])
                self.assertEqual(row["network_release_count"], 1)
                self.assertEqual(row["status"], "registering" if stolen else "available")
                self.assertEqual(row["registration_job_id"], 999 if stolen else None)
                self.assertEqual(result["job"]["status"], "failed")
                self.assertEqual(result["job"]["email"], source["email"])

    def test_retry_execution_owner_loss_fails_before_configuration_or_registration(self):
        source = self._owned_failed_source("execution-lost@example.com")
        child, _ = db.create_retry_job(source["id"], job_type="registration", email_source="outlook")
        db.release_stopped_registration_email(source["email"], job_id=child["id"])
        db.claim_next_outlook(job_id=999)
        with patch.object(registration_service, "_prepare_registration_args") as prepare, \
                patch.object(registration_service, "run_registration") as run:
            registration_service._run_one_job(child["id"], child["log_file"])
        prepare.assert_not_called()
        run.assert_not_called()
        self.assertEqual(db.get_job(child["id"])["status"], "failed")
        self.assertIn("预占已失效", db.get_job(child["id"])["error_message"])
        self.assertEqual(db.get_outlook_by_email(source["email"])["registration_job_id"], 999)

    def test_callback_persistence_failure_still_settles_actual_claim_once(self):
        address = "callback-failed@example.com"
        job = db.create_job(email_source="outlook")
        db.import_outlook_accounts([{"email": address, "password": "mail-secret", "client_id": "c", "refresh_token": "r"}])
        update = db.update_job
        failed = False

        def fail_evidence_once(job_id, **kwargs):
            nonlocal failed
            if kwargs.get("email_acquisition") and not failed:
                failed = True
                raise OSError("evidence write failed")
            return update(job_id, **kwargs)

        def registration(**kwargs):
            acquired = db.claim_next_outlook()["email"]
            kwargs["on_email_acquired"](acquired)
            self.fail("callback exception must end registration")

        with patch.object(registration_service, "_prepare_registration_args", return_value=(None, "Name", "1990-01-01")), \
                patch.object(registration_service, "run_registration", side_effect=registration), \
                patch.object(db, "update_job", side_effect=fail_evidence_once), \
                patch.object(db, "settle_failed_registration_email", wraps=db.settle_failed_registration_email) as settle:
            registration_service._run_one_job(job["id"], job["log_file"])
        settle.assert_called_once()
        stored = db.get_job(job["id"])
        self.assertEqual(stored["email"], address)
        self.assertEqual(stored["email_acquisition"]["pool_kind"], "outlook_emails")
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(db.get_outlook_by_email(address)["status"], "failed")
        self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], 0)
        self.assertNotIn("mail-secret", json.dumps(stored))

    def test_temporary_acquisition_is_recorded_but_never_eligible_for_pool_retry(self):
        address = "temporary-callback@example.com"
        job = db.create_job(email_source="cloudflare")

        def registration(**kwargs):
            cf_temp_mail_client._CONTEXT_CACHE[address] = cf_temp_mail_client.CFTempMailAccount(
                email=address, jwt="temporary-secret", domain="example.com")
            kwargs["on_email_acquired"](address)
            return {"success": False, "failure_category": "network", "error": "network failure"}

        try:
            with patch.object(registration_service, "_prepare_registration_args", return_value=(None, "Name", "1990-01-01")), \
                    patch.object(registration_service, "run_registration", side_effect=registration):
                registration_service._run_one_job(job["id"], job["log_file"])
            stored = db.get_job(job["id"])
            self.assertEqual(stored["email_acquisition"], {"email": address, "pool_kind": "temporary", "source": "cloudflare"})
            self.assertIsNone(cf_temp_mail_client.get_account_context(address))
            self.assertEqual(registration_service.retry_job(job["id"])["status"], 409)
            self.assertNotIn("temporary-secret", json.dumps(stored))
        finally:
            cf_temp_mail_client._CONTEXT_CACHE.pop(address, None)

    def test_single_and_bulk_retry_recheck_pool_and_preserve_response_shape(self):
        client = web_app.create_app(auth_code="test-auth").test_client()
        headers = {"X-Auth-Code": "test-auth"}
        good = self._owned_failed_source("api-good@example.com")
        # 保留两条原池行，第二个来源是明确不可领取的历史任务。
        bad = db.create_job(email_source="outlook", email="api-bad@example.com")
        db.import_outlook_accounts([{"email": bad["email"], "password": "pw", "client_id": "c", "refresh_token": "r"}])
        db.update_job(bad["id"], status="failed", failure_category="unknown")
        executor = self._RecordingExecutor()
        with patch.object(registration_service, "get_executor", return_value=executor):
            response = client.post(f"/api/jobs/{bad['id']}/retry", json={}, headers=headers)
            self.assertEqual(response.status_code, 409)
            body = client.post("/api/jobs/retry-bulk", json={"job_ids": [good["id"], bad["id"]]}, headers=headers).get_json()
            duplicate = client.post(f"/api/jobs/{good['id']}/retry", json={}, headers=headers).get_json()
        self.assertEqual((body["started_count"], body["reused_count"], body["skipped_count"]), (1, 0, 1))
        self.assertEqual(body["started"][0]["retry_action"], "registration")
        self.assertEqual(body["skipped"][0]["id"], bad["id"])
        self.assertTrue(body["skipped"][0]["reason"])
        self.assertTrue(duplicate["reused"])
        self.assertEqual(len(executor.calls), 1)

    def test_single_and_bulk_stale_registration_intent_never_turns_into_codex(self):
        client = web_app.create_app(auth_code="test-auth").test_client()
        headers = {"X-Auth-Code": "test-auth"}
        source = self._owned_failed_source("stale-action@example.com")
        db.insert_account(email=source["email"], access_token="saved-token", email_source="outlook", codex_status="failed")
        executor = self._RecordingExecutor()
        with patch.object(registration_service, "get_executor", return_value=executor), \
                patch.object(registration_service.codex_retry_service, "reserve") as reserve:
            response = client.post(f"/api/jobs/{source['id']}/retry",
                                   json={"retry_action": "registration"}, headers=headers)
            self.assertEqual(response.status_code, 409)
            self.assertIn("刷新", response.get_json()["error"])
            response = client.post("/api/jobs/retry-bulk", json={"job_ids": [source["id"]],
                "retry_actions": {str(source["id"]): "registration"}}, headers=headers)
        body = response.get_json()
        self.assertEqual((body["started_count"], body["skipped_count"]), (0, 1))
        self.assertIn("刷新", body["skipped"][0]["reason"])
        reserve.assert_not_called()
        self.assertEqual(executor.calls, [])
        self.assertEqual(len(db.list_jobs()), 1)

    def test_explicit_codex_intent_does_not_create_registration(self):
        source = self._owned_failed_source("codex-intent@example.com")
        before = db.get_outlook_by_email(source["email"])
        result = registration_service.retry_job(source["id"], retry_action="codex")
        self.assertEqual(result["status"], 409)
        self.assertIn("刷新", result["error"])
        self.assertEqual(db.get_outlook_by_email(source["email"]), before)
        self.assertEqual(len(db.list_jobs()), 1)

    def test_automatic_callback_evidence_survives_final_failure_and_retry(self):
        email = "automatic-proof@example.com"
        job = db.create_job(email_source="outlook")
        db.import_outlook_accounts([{"email": email, "password": "pw", "client_id": "c", "refresh_token": "r"}])

        def registration(**kwargs):
            kwargs["on_email_acquired"](db.claim_next_outlook()["email"])
            return {"success": False, "failure_category": "network", "error": "network failure"}

        with patch.object(registration_service, "_prepare_registration_args", return_value=(None, "Name", "1990-01-01")), \
                patch.object(registration_service, "run_registration", side_effect=registration):
            registration_service._run_one_job(job["id"], job["log_file"])
        stored = db.get_job(job["id"])
        self.assertEqual(stored["email"], email)
        self.assertEqual(stored["email_acquisition"], {"email": email, "pool_kind": "outlook_emails", "pool_id": 1})
        self.assertEqual(db.get_outlook_by_email(email)["network_release_count"], 1)
        with patch.object(registration_service, "get_executor", return_value=self._RecordingExecutor()):
            result = registration_service.retry_job(job["id"], retry_action="registration")
        self.assertTrue(result["created"])
        self.assertEqual(result["job"]["email"], email)

    def test_intermediate_saved_password_does_not_block_proven_original_retry(self):
        source = self._owned_failed_source("password-proof@example.com")
        pending_id = db.save_registration_password(source["email"], "saved-openai-password")
        db.update_job(source["id"], account_id=pending_id)
        with patch.object(registration_service, "get_executor", return_value=self._RecordingExecutor()):
            result = registration_service.retry_job(source["id"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["retry_action"], "registration")
        self.assertEqual(db.get_outlook_by_email(source["email"])["status"], "registering")
        credentials = db.get_account_credentials(source["email"])
        self.assertFalse(credentials["complete"])
        self.assertEqual(credentials["registration_password"], "saved-openai-password")

    def test_no_claim_failure_and_explicit_input_never_settle_pool(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                job = db.create_job(email_source="outlook", email="manual@example.com" if explicit else None)
                with patch.object(registration_service, "_prepare_registration_args", return_value=(None, "Name", "1990-01-01")), \
                        patch.object(registration_service, "run_registration", return_value={"success": False, "failure_category": "network"}), \
                        patch.object(registration_service, "_release_unconsumed_job_email") as release:
                    registration_service._run_one_job(job["id"], job["log_file"])
                release.assert_not_called()
                self.assertIsNone(db.get_job(job["id"])["email_acquisition"])
                self.assertFalse(registration_service.get_retry_info(db.get_job(job["id"]))["retryable"])

    def test_cancel_all_releases_preclaimed_original_without_counting_failure(self):
        source = self._owned_failed_source("cancel-all@example.com")
        child, _ = db.create_retry_job(source["id"], job_type="registration", email_source="outlook")
        self.assertEqual(registration_service.cancel_pending_jobs(), 1)
        self.assertEqual(db.get_job(child["id"])["status"], "cancelled")
        row = db.get_outlook_by_email(source["email"])
        self.assertEqual((row["status"], row["network_release_count"]), ("available", 1))
        self.assertFalse(registration_service.get_retry_info(db.get_job(child["id"]))["retryable"])

    def test_delete_keeps_disabled_tombstone_and_reimport_cannot_revive(self):
        db.import_icloud_emails(["tombstone@example.com"])
        self.assertTrue(db.delete_icloud_email("tombstone@example.com"))
        self.assertEqual(db.get_icloud_email_by_email("tombstone@example.com")["status"], "disabled")
        inserted, skipped = db.import_icloud_emails(["tombstone@example.com"])
        self.assertEqual((inserted, skipped), (0, 1))
        self.assertIsNone(db.claim_next_icloud_email(job_id=30))

    def test_temporary_email_failure_clears_context_without_persistent_row(self):
        cf_temp_mail_client._CONTEXT_CACHE.clear()
        cf_temp_mail_client._CONTEXT_CACHE["temp@example.com"] = cf_temp_mail_client.CFTempMailAccount(
            email="temp@example.com", jwt="jwt", domain="example.com"
        )
        with patch.object(email_provider, "resolve_email_source", return_value="cloudflare"):
            self.assertTrue(email_provider.release_email_if_unconsumed("temp@example.com", note="driver failed"))
        self.assertIsNone(cf_temp_mail_client.get_account_context("temp@example.com"))

    def test_active_registration_job_id_prevents_migration_reclaim(self):
        job = db.create_job(email_source="outlook")
        db.update_job(job["id"], status="running", email="active@example.com")
        rows_path = db._OUTLOOK_JSON
        rows_path.write_text(
            '[{"id": 1, "email": "active@example.com", "status": "registering", '
            f'"registration_job_id": {job["id"]}' + "}]",
            encoding="utf-8",
        )
        db.migrate_email_pool_statuses()
        self.assertEqual(db.get_outlook_by_email("active@example.com")["status"], "registering")

    # ---- settle_failed_registration_email：失败类别驱动的邮箱去向（D14 / D18）----

    def _claim_outlook(self, email, job_id, *, fresh_pool=True):
        # claim_next_outlook 不接受邮箱参数，领的是 id 最小的 available 行。
        # 多轮回池的用例要求目标邮箱是池里唯一的 available 行，所以默认先清空本池。
        if fresh_pool:
            db._save_outlook([])
        db.import_outlook_accounts([{
            "email": email, "password": "pw", "client_id": "client", "refresh_token": "refresh",
        }])
        claimed = db.claim_next_outlook(job_id=job_id)
        self.assertEqual(claimed["email"].lower(), email.lower(), "领到的不是目标邮箱")
        return claimed

    def _claim_again(self, email, claim):
        # 目标邮箱上一轮已回池：确认它确实 available，再重新领取并核对身份。
        self.assertEqual(db.get_outlook_by_email(email)["status"], "available")
        claimed = claim()
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["email"].lower(), email.lower(), "重新领到的不是目标邮箱")
        return claimed

    def test_settle_reusable_returns_email_to_available(self):
        self._claim_outlook("settle-ok@example.com", job_id=101)
        self.assertTrue(db.settle_failed_registration_email(
            "settle-ok@example.com", reusable=True, note="network failure"))
        row = db.get_outlook_by_email("settle-ok@example.com")
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["status_change_source"], "registration_failure")
        self.assertEqual(row["network_release_count"], 1)

    def test_settle_not_reusable_marks_failed(self):
        self._claim_outlook("settle-bad@example.com", job_id=102)
        self.assertTrue(db.settle_failed_registration_email(
            "settle-bad@example.com", reusable=False, note="account rejected"))
        row = db.get_outlook_by_email("settle-bad@example.com")
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["status_change_source"], "registration_failure")
        self.assertEqual(row["network_release_count"], 0)

    def test_settle_returns_false_when_account_already_complete(self):
        self._claim_outlook("settle-used@example.com", job_id=103)
        db.insert_account(email="settle-used@example.com", access_token="at", email_source="outlook")
        self.assertFalse(db.settle_failed_registration_email(
            "settle-used@example.com", reusable=True))
        self.assertEqual(db.get_outlook_by_email("settle-used@example.com")["status"], "used")

    def test_settle_returns_false_when_row_is_not_registering(self):
        self._claim_outlook("settle-failed@example.com", job_id=104)
        db.settle_failed_registration_email("settle-failed@example.com", reusable=False)
        # 已是 failed：不再迁移，也不能被 reusable=True 复活。
        self.assertFalse(db.settle_failed_registration_email(
            "settle-failed@example.com", reusable=True))
        self.assertEqual(db.get_outlook_by_email("settle-failed@example.com")["status"], "failed")

    def test_settle_returns_false_for_unknown_email(self):
        self.assertFalse(db.settle_failed_registration_email("nobody@example.com", reusable=True))
        self.assertFalse(db.settle_failed_registration_email("", reusable=True))

    def test_settle_temporary_email_without_pool_row_is_not_an_error(self):
        # 临时邮箱没有池行，上层沿用清理分支；即便误调本函数也只是返回 False。
        self.assertFalse(db.settle_failed_registration_email("temp@example.com", reusable=True))

    def test_settle_email_on_failure_delegates_to_pool_for_persisted_email(self):
        self._claim_outlook("settle-delegate@example.com", job_id=105)
        self.assertTrue(email_provider.settle_email_on_failure(
            "settle-delegate@example.com", reusable=True, note="network failure"))
        row = db.get_outlook_by_email("settle-delegate@example.com")
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["status_change_source"], "registration_failure")
        self._claim_again("settle-delegate@example.com", lambda: db.claim_next_outlook(job_id=106))
        self.assertTrue(email_provider.settle_email_on_failure(
            "settle-delegate@example.com", reusable=False, note="unknown failure"))
        row = db.get_outlook_by_email("settle-delegate@example.com")
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["network_release_count"], 1)

    def test_settle_email_on_failure_temporary_email_is_cleaned_up(self):
        # 临时邮箱没有池行：沿用 release_email_if_unconsumed 的清理分支，reusable 对它无意义。
        temp = "settle-temp@example.com"
        cf_temp_mail_client._CONTEXT_CACHE.clear()
        cf_temp_mail_client._CONTEXT_CACHE[temp] = cf_temp_mail_client.CFTempMailAccount(
            email=temp, jwt="jwt", domain="example.com"
        )
        with patch.object(email_provider, "resolve_email_source", return_value="cloudflare"):
            self.assertTrue(email_provider.settle_email_on_failure(temp, reusable=True, note="driver failed"))
        self.assertIsNone(cf_temp_mail_client.get_account_context(temp))

    def test_settle_email_on_failure_does_not_use_resolve_email_source(self):
        # 是否持久化池只能靠查四个池判断。resolve_email_source 查不到池行时会兜底返回
        # 第一个配置的来源，手动输入、未入池的地址会被误判为持久化池。
        self._claim_outlook("settle-no-resolve@example.com", job_id=107)
        with patch.object(email_provider, "resolve_email_source",
                          side_effect=AssertionError("settle_email_on_failure 不得调用 resolve_email_source")):
            self.assertTrue(email_provider.settle_email_on_failure(
                "settle-no-resolve@example.com", reusable=True))
        self.assertEqual(db.get_outlook_by_email("settle-no-resolve@example.com")["status"], "available")

    def test_settle_email_on_failure_unpooled_address_is_not_treated_as_pool_email(self):
        # 四个池都查不到的地址，即便 resolve_email_source 兜底成一个持久化来源，
        # 也不能走池迁移：池里不会凭空出现这一行。
        manual = "settle-manual@example.com"
        with patch.object(email_provider, "resolve_email_source", return_value="outlook"):
            self.assertFalse(email_provider.settle_email_on_failure(manual, reusable=True))
        self.assertIsNone(db.get_outlook_by_email(manual))

    def test_settle_works_for_every_persistent_pool(self):
        db.import_generic_api_emails([{"email": "gen@example.com", "code_url": "https://code.test/1"}])
        db.import_icloud_emails(["icloud@example.com"])
        db.claim_next_generic_api_email(job_id=110)
        db.claim_next_icloud_email(job_id=111)
        db.claim_next_domain_email("dom@example.com", job_id=112)
        for email, getter in (
            ("gen@example.com", db.get_generic_api_email_by_email),
            ("icloud@example.com", db.get_icloud_email_by_email),
            ("dom@example.com", db.get_domain_email_by_email),
        ):
            with self.subTest(email=email):
                self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
                self.assertEqual(getter(email)["status"], "available")
                self.assertEqual(getter(email)["network_release_count"], 1)


    def test_retry_creation_claims_each_persistent_pool_with_evidence_and_counters(self):
        for kind, getter in (
            ("outlook", db.get_outlook_by_email), ("generic_api", db.get_generic_api_email_by_email),
            ("domain", db.get_domain_email_by_email), ("icloud", db.get_icloud_email_by_email),
        ):
            with self.subTest(kind=kind):
                email = f"retry-{kind}@example.com"
                source = db.create_job(email_source=kind)
                if kind == "outlook":
                    db.import_outlook_accounts([{"email": email, "password": "pw", "client_id": "c", "refresh_token": "r"}])
                    claim = lambda: db.claim_next_outlook(job_id=source["id"])
                elif kind == "generic_api":
                    db.import_generic_api_emails([{"email": email, "code_url": "https://code.test/retry"}])
                    claim = lambda: db.claim_next_generic_api_email(job_id=source["id"])
                elif kind == "domain":
                    claim = lambda: db.claim_next_domain_email(email, job_id=source["id"])
                else:
                    db.import_icloud_emails([email])
                    claim = lambda: db.claim_next_icloud_email(job_id=source["id"])
                self.assertEqual(claim()["email"], email)
                fact = db.get_registration_email_claim(email, job_id=source["id"])
                evidence = {key: fact[key] for key in ("email", "pool_kind", "pool_id")}
                db.update_job(source["id"], email=email, email_acquisition=evidence,
                              status="failed", failure_category="network")
                db.settle_failed_registration_email(email, reusable=True)
                first, created = db.create_retry_job(source["id"], job_type="registration", email_source=kind)
                self.assertTrue(created)
                self.assertEqual(first["email"], email)
                self.assertEqual(first["email_acquisition"], evidence)
                pool_row = getter(email)
                self.assertEqual(pool_row["network_release_count"], 1)
                # 构造带非零计数的 failed 原池，下一次重试必须在同一临界区恢复并清零。
                db.settle_failed_registration_email(email, reusable=False)
                db.update_job(first["id"], status="failed", failure_category="unknown")
                second, created = db.create_retry_job(first["id"], job_type="registration", email_source=kind)
                self.assertTrue(created)
                pool_row = getter(email)
                self.assertEqual((pool_row["status"], pool_row["registration_job_id"], pool_row["network_release_count"]),
                                 ("registering", second["id"], 0))
                self.assertEqual(pool_row["manual_reactivated_from"], "failed")
                self.assertEqual(pool_row["manual_reactivated_by"], f"retry-job-{second['id']}")
                registration_service.request_stop_job(second["id"])

    def test_retry_creation_never_revives_unavailable_or_occupied_original(self):
        for state in ("used", "disabled", "deleted", "complete_failed", "registering", "busy_failed"):
            with self.subTest(state=state):
                source = self._owned_failed_source(f"reject-{state}@example.com", failed=state == "complete_failed")
                email = source["email"]
                if state in {"used", "complete_failed"}:
                    db.insert_account(email=email, access_token="at", email_source="outlook")
                elif state == "disabled":
                    db.delete_outlook(email)
                elif state == "deleted":
                    db.delete_outlook(email, physical=True)
                else:
                    competitor = db.create_job(email_source="outlook")
                    db.claim_next_outlook(job_id=competitor["id"])
                    if state == "busy_failed":
                        db.settle_failed_registration_email(email, reusable=False)
                before_pool = db.get_outlook_by_email(email)
                before_jobs = db.list_jobs()
                with self.assertRaises(ValueError):
                    db.create_retry_job(source["id"], job_type="registration", email_source="outlook")
                self.assertEqual(db.get_outlook_by_email(email), before_pool)
                self.assertEqual(db.list_jobs(), before_jobs)

    # ---- 回池次数上限（D18）----


    def test_network_release_count_increments_until_limit(self):
        email = "limit@example.com"
        self._claim_outlook(email, job_id=201)
        self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
        row = db.get_outlook_by_email(email)
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["network_release_count"], 1)
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=202))
        self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
        row = db.get_outlook_by_email(email)
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["network_release_count"], 2)
        # 第 3 次网络类失败：达到上限，不再回池，直接标 failed；这一次仍计入。
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=203))
        self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
        row = db.get_outlook_by_email(email)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["network_release_count"], 3)
        self.assertIn("3", row["status_change_reason"])
        self.assertIn("停止自动回池", row["status_change_reason"])

    def test_network_release_limit_disabled_when_max_count_is_zero(self):
        email = "nolimit@example.com"
        self._claim_outlook(email, job_id=211)
        with patch.object(email_config, "EMAIL_NETWORK_RELEASE_MAX_COUNT", 0):
            for round_no in (1, 2, 3, 4):
                if round_no > 1:
                    self._claim_again(email, lambda: db.claim_next_outlook(job_id=210 + round_no))
                self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
                row = db.get_outlook_by_email(email)
                self.assertEqual(row["status"], "available", "第 %d 次" % round_no)
                self.assertEqual(row["network_release_count"], round_no)

    def test_stop_releases_only_current_owner_and_keeps_previous_count(self):
        email = "stopped@example.com"
        self._claim_outlook(email, job_id=220)
        self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=221))
        job = db.create_job(email_source="outlook", email=email)
        self.assertNotEqual(job["id"], 221)
        self.assertFalse(db.release_stopped_registration_email(email, job_id=job["id"]))
        self.assertEqual(db.get_outlook_by_email(email)["registration_job_id"], 221)
        self.assertTrue(db.release_stopped_registration_email(email, job_id=221))
        self.assertFalse(db.release_stopped_registration_email(email, job_id=221))
        row = db.get_outlook_by_email(email)
        self.assertEqual((row["status"], row["network_release_count"]), ("available", 1))

    def test_cancel_pending_registration_releases_preclaimed_email(self):
        email = "queued-stop@example.com"
        job = db.create_job(email_source="outlook", email=email)
        self._claim_outlook(email, job_id=job["id"])
        self.assertEqual(registration_service.request_stop_job(job["id"])["state"], "cancelled")
        self.assertEqual(db.get_outlook_by_email(email)["status"], "available")

    def test_not_reusable_does_not_change_network_release_count(self):
        email = "mixed@example.com"
        self._claim_outlook(email, job_id=220)
        db.settle_failed_registration_email(email, reusable=True)
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=221))
        db.settle_failed_registration_email(email, reusable=False)
        row = db.get_outlook_by_email(email)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["network_release_count"], 1)

    def test_network_release_count_resets_on_manual_restore_and_success(self):
        email = "reset@example.com"
        self._claim_outlook(email, job_id=230)
        db.settle_failed_registration_email(email, reusable=True)
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=231))
        db.settle_failed_registration_email(email, reusable=False)
        self.assertEqual(db.get_outlook_by_email(email)["network_release_count"], 1)
        # 人工恢复后重新计数。
        db.restore_email_pool_entry(email, reason="manual restore", actor="tester")
        self.assertEqual(db.get_outlook_by_email(email)["network_release_count"], 0)
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=232))
        db.settle_failed_registration_email(email, reusable=True)
        self.assertEqual(db.get_outlook_by_email(email)["network_release_count"], 1)
        # 注册成功后计数清零。
        self._claim_again(email, lambda: db.claim_next_outlook(job_id=233))
        self.assertTrue(db.mark_registration_success(email, account_id=None))
        row = db.get_outlook_by_email(email)
        self.assertEqual(row["status"], "used")
        self.assertEqual(row["network_release_count"], 0)

    def _raise_network_release_count_to_two(self, email, claim):
        # 两轮网络类失败回池，计数到 2；再一次非网络类失败把池行标 failed。
        for job_id in (0, 1):
            claimed = claim(job_id)
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed["email"].lower(), email.lower(), "领到的不是目标邮箱")
            self.assertTrue(db.settle_failed_registration_email(email, reusable=True))
        claimed = claim(2)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["email"].lower(), email.lower(), "领到的不是目标邮箱")
        self.assertTrue(db.settle_failed_registration_email(email, reusable=False))

    def test_explicit_reimport_resets_network_release_count(self):
        # 四个池的显式重新导入：restore 之后调用方会用自己的旧字典再保存一次，
        # 清零必须落在那个字典上，否则会被旧计数覆盖。每池单独核对，防止只改了其中一处。
        outlook = "reimport@example.com"
        outlook_record = {"email": outlook, "password": "pw", "client_id": "c", "refresh_token": "r"}
        db._save_outlook([])
        db.import_outlook_accounts([outlook_record])
        self._raise_network_release_count_to_two(
            outlook, lambda n: db.claim_next_outlook(job_id=240 + n))
        self.assertEqual(db.get_outlook_by_email(outlook)["network_release_count"], 2)
        inserted, _ = db.import_outlook_accounts([outlook_record], reactivate_existing=True)
        self.assertEqual(inserted, 1)
        self.assertEqual(db.get_outlook_by_email(outlook)["network_release_count"], 0)

        generic = "reimport-gen@example.com"
        generic_record = {"email": generic, "code_url": "https://code.test/2"}
        db._save_generic_api_emails([])
        db.import_generic_api_emails([generic_record])
        self._raise_network_release_count_to_two(
            generic, lambda n: db.claim_next_generic_api_email(job_id=243 + n))
        self.assertEqual(db.get_generic_api_email_by_email(generic)["network_release_count"], 2)
        inserted, _ = db.import_generic_api_emails([generic_record], reactivate_existing=True)
        self.assertEqual(inserted, 1)
        self.assertEqual(db.get_generic_api_email_by_email(generic)["network_release_count"], 0)

        icloud = "reimport-icloud@example.com"
        db._save_icloud_emails([])
        db.import_icloud_emails([icloud])
        self._raise_network_release_count_to_two(
            icloud, lambda n: db.claim_next_icloud_email(job_id=246 + n))
        self.assertEqual(db.get_icloud_email_by_email(icloud)["network_release_count"], 2)
        inserted, _ = db.import_icloud_emails([icloud], reactivate_existing=True)
        self.assertEqual(inserted, 1)
        self.assertEqual(db.get_icloud_email_by_email(icloud)["network_release_count"], 0)

        # 域名邮箱的领取接受邮箱参数；池行为 failed 时 reactivate_existing=True 走 restore 分支，
        # 恢复后直接迁 registering，不停在 available。
        domain = "reimport-dom@example.com"
        db._save_domain_pool([])
        for job_id in (249, 250):
            db.claim_next_domain_email(domain, job_id=job_id)
            self.assertTrue(db.settle_failed_registration_email(domain, reusable=True))
        db.claim_next_domain_email(domain, job_id=251)
        db.settle_failed_registration_email(domain, reusable=False)
        self.assertEqual(db.get_domain_email_by_email(domain)["network_release_count"], 2)
        row = db.claim_next_domain_email(domain, job_id=252, reactivate_existing=True)
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "registering")
        self.assertEqual(db.get_domain_email_by_email(domain)["network_release_count"], 0)

    def test_legacy_pool_row_without_count_reads_as_zero(self):
        db._OUTLOOK_JSON.write_text(
            '[{"id": 1, "email": "legacy-count@example.com", "status": "available"}]', encoding="utf-8",
        )
        self.assertEqual(db.get_outlook_by_email("legacy-count@example.com")["network_release_count"], 0)

    def test_startup_migration_keeps_network_release_count(self):
        db._OUTLOOK_JSON.write_text(json.dumps([{
            "id": 1, "email": "interrupted@example.com", "status": "registering",
            "registration_job_id": None, "network_release_count": 2,
        }]), encoding="utf-8")
        db.migrate_email_pool_statuses()
        row = db.get_outlook_by_email("interrupted@example.com")
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["network_release_count"], 2)


class EmailPoolMigrationTests(unittest.TestCase):
    def test_json_and_sqlite_apply_safe_legacy_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
                stack.enter_context(patch.object(db, "_OUTLOOK_JSON", root / "outlook.json"))
                stack.enter_context(patch.object(db, "_ACCOUNTS_JSON", root / "accounts.json"))
                stack.enter_context(patch.object(db, "_JOBS_JSON", root / "jobs.json"))
                (root / "outlook.json").write_text(
                    '[{"id": 1, "email": "old@example.com", "status": "used"}, '
                    '{"id": 2, "email": "bad@example.com", "status": "mystery"}]',
                    encoding="utf-8",
                )
                result = db.migrate_email_pool_statuses()
                self.assertGreaterEqual(result["rows_failed"], 1)
                rows = {row["email"]: row for row in db.list_outlook_pool()}
                self.assertEqual(rows["old@example.com"]["status"], "failed")
                self.assertEqual(rows["bad@example.com"]["status"], "disabled")
                self.assertTrue(rows["bad@example.com"].get("status_migration_reason"))

            runtime = root / "runtime.db"
            store = SQLiteRuntimeStore(runtime)
            store.initialize()
            store.replace_all("outlook_emails", [
                {"id": 1, "email": "leased@example.com", "status": "leased"},
                {"id": 2, "email": "unknown@example.com", "status": "???"},
            ])
            bindings = dict(db._SQLITE_PATH_BINDINGS)
            with (
                patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "sqlite"}),
                patch.object(db, "_RUNTIME_DB", runtime),
                patch.object(db, "_SQLITE_STORE", store),
                patch.object(db, "_SQLITE_PATH_BINDINGS", bindings),
            ):
                db.migrate_email_pool_statuses()
                rows = {row["email"]: row for row in db.list_outlook_pool()}
                self.assertEqual(rows["leased@example.com"]["status"], "failed")
                self.assertEqual(rows["unknown@example.com"]["status"], "disabled")


    def test_startup_recovery_runs_before_pool_migration(self):
        # 迁移把 pending / running / stopping 的注册任务算作占用。上个进程遗留的任务若不先收口，
        # 它们领取的池行会永远留在 registering。本用例先复现缺口，再验证「先收口、后迁移」的顺序。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
                for name, filename in (
                    ("_OUTLOOK_JSON", "outlook.json"), ("_ACCOUNTS_JSON", "accounts.json"),
                    ("_JOBS_JSON", "jobs.json"),
                ):
                    stack.enter_context(patch.object(db, name, root / filename))
                stack.enter_context(patch.object(db, "_LOG_DIR", root / "logs"))
                stack.enter_context(patch.object(db, "_DATA_DIR", root))

                main = "interrupted@example.com"
                with_account = "has-account@example.com"
                released = "released@example.com"
                db.import_outlook_accounts([{
                    "email": address, "password": "pw", "client_id": "c", "refresh_token": "r",
                } for address in (main, with_account, released)])

                main_job = db.create_job(email_source="outlook", email=main)
                db.claim_next_outlook(job_id=main_job["id"])
                account_job = db.create_job(email_source="outlook", email=with_account)
                db.claim_next_outlook(job_id=account_job["id"])
                db.insert_account(email=with_account, access_token="at", email_source="outlook")
                # 复现中断窗口：账号已落库，任务还没来得及把池行标 used 进程就退出了。
                # insert_account 会顺手把池行标 used，这里只把状态拨回 registering，账号关联保留。
                db._save_outlook([
                    dict(row, status="registering") if row.get("email") == with_account else row
                    for row in db._load_outlook()
                ])
                released_job = db.create_job(email_source="outlook", email=released)
                db.claim_next_outlook(job_id=released_job["id"])
                db.settle_failed_registration_email(released, reusable=True)
                # 上个进程里的状态：主行与「已有账号」两行的线程在跑；已回池的那行尚未被领走，
                # 它的任务还在排队。
                db.update_job(account_job["id"], status="running")
                for address in (main, with_account):
                    self.assertEqual(db.get_outlook_by_email(address)["status"], "registering",
                                     "构造前提：两个池行应处于 registering")
                self.assertEqual(db.get_job(main_job["id"])["status"], "pending")
                self.assertEqual(db.get_job(account_job["id"])["status"], "running")
                self.assertEqual(db.get_job(released_job["id"])["status"], "pending")
                self.assertIsNotNone(db.get_outlook_by_email(with_account)["registered_account_id"],
                                     "构造前提：池行已关联本地账号")
                row = db.get_outlook_by_email(released)
                self.assertEqual((row["status"], row["network_release_count"]), ("available", 1))

                # 复现缺口：任务仍活动时，迁移不会动它领取的池行。
                db.migrate_email_pool_statuses()
                self.assertEqual(db.get_outlook_by_email(main)["status"], "registering")
                with self.assertRaises(db.EmailPoolLifecycleError) as blocked:
                    db.check_email_pool_delete(main, source="outlook")
                self.assertEqual(blocked.exception.code, "registration_busy")

                self.assertEqual(db.recover_interrupted_registration_jobs(), 3,
                                 "pending 与 running 的注册任务全部收口")
                db.migrate_email_pool_statuses()

                row = db.get_outlook_by_email(main)
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["network_release_count"], 0)
                self.assertEqual(row["status_change_reason"], "邮箱池状态启动迁移")
                # 池行不再被占用：可以删除，也可以人工恢复后重新使用。
                db.check_email_pool_delete(main, source="outlook")
                db.restore_email_pool_entry(main, source="manual", reason="重新导入", actor="test")
                self.assertEqual(db.get_outlook_by_email(main)["status"], "available")

                # 对照：已有完整账号的 registering 行迁为 used；已回池的行保持 available 且计数不变。
                self.assertEqual(db.get_outlook_by_email(with_account)["status"], "used")
                row = db.get_outlook_by_email(released)
                self.assertEqual(row["status"], "available")
                self.assertEqual(row["network_release_count"], 1)

class RegistrationJobFailureCategoryTests(unittest.TestCase):
    """任务行的 failure_category 与重启收口：新建为 None，update_job 非空才写入，旧记录读出按 None 处理；
    服务重启时把上个进程遗留的活动任务收口为已结束。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.stack = ExitStack()
        self.stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
        self.jobs_json = root / "jobs.json"
        self.stack.enter_context(patch.object(db, "_JOBS_JSON", self.jobs_json))
        # _new_job_row 会在 _LOG_DIR 下建目录；指向临时目录，不碰仓库里的真实日志目录。
        self.stack.enter_context(patch.object(db, "_LOG_DIR", root / "logs"))
        for name in (
            "_ACCOUNTS_JSON", "_LEGACY_ACCOUNTS_JSON", "_OUTLOOK_JSON", "_LEGACY_OUTLOOK_JSON",
            "_GENERIC_API_EMAIL_JSON", "_DOMAIN_EMAIL_JSON", "_ICLOUD_EMAIL_JSON", "_LEGACY_JOBS_JSON",
            "_EMAIL_POOL_LIFECYCLE_JSON", "_OUTLOOK_TXT", "_GENERIC_API_EMAIL_TXT", "_ACCOUNTS_TXT", "_TOKENS_TXT",
        ):
            path = root / name
            self.stack.enter_context(patch.object(db, name, path))
            if name.endswith("_JSON"):
                path.write_text("[]", encoding="utf-8")
        self.stack.enter_context(patch.object(db, "_render_static_viewer"))

    def tearDown(self):
        self.stack.close()
        self.temp.cleanup()

    def test_new_job_has_no_failure_category(self):
        job = db.create_job(email_source="outlook", email="job@example.com")
        self.assertIsNone(job["failure_category"])
        self.assertIsNone(db.get_job(job["id"])["failure_category"])

    def test_update_job_writes_failure_category(self):
        job = db.create_job(email_source="outlook", email="job@example.com")
        db.update_job(job["id"], status="failed", error="x", failure_category="network")
        self.assertEqual(db.get_job(job["id"])["failure_category"], "network")
        db.update_job(job["id"], failure_category="unknown")
        self.assertEqual(db.get_job(job["id"])["failure_category"], "unknown")
        db.update_job(job["id"], failure_category="account")
        self.assertEqual(db.get_job(job["id"])["failure_category"], "account")

    def test_update_job_without_failure_category_keeps_existing_value(self):
        # 与 update_job 其余参数同一语义：None 表示不改。
        job = db.create_job(email_source="outlook", email="job@example.com")
        db.update_job(job["id"], failure_category="network")
        db.update_job(job["id"], status="failed", error="x")
        row = db.get_job(job["id"])
        self.assertEqual(row["failure_category"], "network")
        self.assertEqual(row["status"], "failed")

    def test_retry_job_does_not_inherit_failure_category(self):
        # Codex 子任务不继承原任务类别；注册子任务另有真实邮箱领取前置条件。
        source = db.create_job(email_source="outlook", email="job@example.com")
        db.update_job(source["id"], status="failed", error="x", failure_category="network")
        child, created = db.create_retry_job(source["id"], job_type="codex_retry", email_source="outlook")
        self.assertTrue(created)
        self.assertIsNone(child["failure_category"])
        self.assertIsNone(db.get_job(child["id"])["failure_category"])
        # 原任务的类别不被改动。
        self.assertEqual(db.get_job(source["id"])["failure_category"], "network")

    def test_legacy_job_record_reads_as_none(self):
        # 引入该字段之前写入的任务记录没有这个键。读取方按 None 处理（不等同 unknown），
        # 所以这里断言的是读取合同 .get("failure_category")，而不是键是否存在。
        self.jobs_json.write_text(json.dumps([{
            "id": 7,
            "job_uuid": "legacy",
            "job_type": "registration",
            "parent_job_id": None,
            "root_job_id": None,
            "retry_attempt": 0,
            "retry_action": None,
            "email_source": "outlook",
            "email": "legacy@example.com",
            "status": "failed",
            "error_message": "old failure",
            "log_file": "legacy.log",
            "started_at": None,
            "completed_at": None,
            "account_id": None,
            "network_traffic": None,
            "created_at": "2020-01-01T00:00:00",
        }], ensure_ascii=False), encoding="utf-8")

        self.assertNotIn("failure_category", db.get_job(7))
        self.assertIsNone(db.get_job(7).get("failure_category"))

        # 对旧记录改别的字段，不会凭空写入该键。
        db.update_job(7, error="edited")
        self.assertNotIn("failure_category", db.get_job(7))
        self.assertEqual(db.get_job(7)["error_message"], "edited")

        # 对旧记录显式写入后即可读出。
        db.update_job(7, failure_category="network")
        self.assertEqual(db.get_job(7)["failure_category"], "network")

    def test_startup_recovery_closes_jobs_left_active_by_previous_process(self):
        active = {}
        for status in ("pending", "running", "stopping"):
            job = db.create_job(email_source="outlook", email=f"left-{status}@example.com")
            db.update_job(job["id"], status=status)
            active[status] = job["id"]
        finished = {}
        for status in ("success", "failed", "stopped", "cancelled"):
            job = db.create_job(email_source="outlook", email=f"done-{status}@example.com")
            db.update_job(job["id"], status=status, error=f"original {status}", completed_at="2026-01-01T00:00:00")
            finished[status] = db.get_job(job["id"])
        codex, created = db.create_retry_job(
            finished["failed"]["id"], job_type="codex_retry", email_source="outlook",
            email="done-failed@example.com", account_id=None,
        )
        self.assertTrue(created)
        self.assertEqual(codex["job_type"], "codex_retry")

        self.assertEqual(db.recover_interrupted_registration_jobs(), 4)

        expected = {
            "pending": "cancelled", "running": "stopped", "stopping": "stopped",
        }
        for status, target in expected.items():
            with self.subTest(status=status):
                row = db.get_job(active[status])
                self.assertEqual(row["status"], target)
                self.assertIn("WebUI 重启", row["error_message"])
                self.assertTrue(row["completed_at"])
        self.assertIn("未执行", db.get_job(active["pending"])["error_message"])
        self.assertIn("执行中断", db.get_job(active["running"])["error_message"])
        codex_row = db.get_job(codex["id"])
        self.assertEqual(codex_row["status"], "cancelled", "pending 的补跑任务同样收口")
        self.assertIn("WebUI 重启", codex_row["error_message"])
        for status, before in finished.items():
            with self.subTest(untouched=status):
                self.assertEqual(db.get_job(before["id"]), before, "已结束的任务记录不应被改动")

        # 幂等：再跑一次没有可收口的行，也不再写盘。
        self.assertEqual(db.recover_interrupted_registration_jobs(), 0)
        self.assertEqual(db.get_job(active["running"])["status"], "stopped")

    def test_startup_recovery_does_not_touch_failure_category(self):
        # 收口只改状态、说明与完成时间，不写失败类别：它不是对异常的分类结果。
        job = db.create_job(email_source="outlook", email="category@example.com")
        db.update_job(job["id"], status="running")
        self.assertEqual(db.recover_interrupted_registration_jobs(), 1)
        row = db.get_job(job["id"])
        self.assertEqual(row["status"], "stopped")
        self.assertIsNone(row.get("failure_category"))


    def test_retry_after_startup_recovery_rejects_registration(self):
        # 收口不是失败分类，不能为无类别的停止/取消任务创建新的注册任务。
        for previous, recovered in (("pending", "cancelled"), ("running", "stopped")):
            with self.subTest(previous=previous):
                # 上一轮 retry_job 留下的 pending 子任务不能进入本轮收口。
                db._save_jobs([])
                source = db.create_job(email_source="outlook", email=f"recovered-{previous}@example.com")
                db.update_job(source["id"], status=previous)
                self.assertEqual(db.recover_interrupted_registration_jobs(), 1)
                closed = db.get_job(source["id"])
                self.assertEqual(closed["status"], recovered)
                self.assertIsNone(closed.get("failure_category"))

                class _Executor:
                    def __init__(self):
                        self.calls = []

                    def submit(self, fn, *args):
                        self.calls.append((fn, args))

                executor = _Executor()
                with patch.object(registration_service, "get_executor", return_value=executor):
                    result = registration_service.retry_job(source["id"], workers=1)

                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], 409)
                self.assertEqual(len(db.list_jobs()), 1)
                self.assertEqual(executor.calls, [])
                self.assertIsNone(db.get_job(source["id"]).get("failure_category"))


class EmailPoolApiStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.stack = ExitStack()
        self.stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
        self.stack.enter_context(patch.object(email_config, "EMAIL_SOURCE", "outlook"))
        for name, filename in {
            "_OUTLOOK_JSON": "outlook.json",
            "_GENERIC_API_EMAIL_JSON": "generic.json",
            "_DOMAIN_EMAIL_JSON": "domain.json",
            "_ICLOUD_EMAIL_JSON": "icloud.json",
            "_ACCOUNTS_JSON": "accounts.json",
            "_JOBS_JSON": "jobs.json",
            "_LEGACY_JOBS_JSON": "legacy-jobs.json",
            "_LEGACY_OUTLOOK_JSON": "legacy-outlook.json",
            "_LEGACY_ACCOUNTS_JSON": "legacy-accounts.json",
            "_EMAIL_POOL_LIFECYCLE_JSON": "lifecycle.json",
            "_OUTLOOK_TXT": "outlook.txt",
            "_GENERIC_API_EMAIL_TXT": "generic.txt",
            "_ACCOUNTS_TXT": "accounts.txt",
            "_TOKENS_TXT": "tokens.txt",
            "_LOG_DIR": "logs",
        }.items():
            path = root / filename
            self.stack.enter_context(patch.object(db, name, path))
            if name.endswith("_JSON"):
                path.write_text("[]", encoding="utf-8")
        self.stack.enter_context(patch.object(db, "_render_static_viewer"))
        for name in (
            "recover_interrupted_plan_checks",
            "recover_interrupted_live_checks",
        ):
            self.stack.enter_context(patch.object(web_app.db, name, return_value=0))
        self.client = web_app.create_app(auth_code="test-auth").test_client()
        self.headers = {"X-Auth-Code": "test-auth"}

    def tearDown(self):
        self.stack.close()
        self.temp.cleanup()

    def test_api_exposes_five_state_filter_and_rejects_failed_revival(self):
        db.import_outlook_accounts([{
            "email": "api@example.com",
            "password": "pw",
            "client_id": "client",
            "refresh_token": "refresh",
        }])
        db.claim_next_outlook(job_id=40)
        db.mark_registration_failed("api@example.com", "create failed", job_id=40)

        listed = self.client.get(
            "/api/outlook?source=outlook&status=failed",
            headers=self.headers,
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.get_json()[0]["status"], "failed")

        revive = self.client.post(
            "/api/outlook/status",
            json={"email": "api@example.com", "source": "outlook", "status": "available"},
            headers=self.headers,
        )
        self.assertEqual(revive.status_code, 409)
        self.assertEqual(db.get_outlook_by_email("api@example.com")["status"], "failed")

        summary = self.client.get("/api/summary", headers=self.headers)
        self.assertEqual(summary.status_code, 200)
        pool = summary.get_json()["email_pool"]
        self.assertEqual(set(EMAIL_POOL_STATUSES), set(pool) - {"total"})
        self.assertEqual(pool["failed"], 1)


if __name__ == "__main__":
    unittest.main()
