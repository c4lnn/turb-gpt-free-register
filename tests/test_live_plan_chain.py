# -*- coding: utf-8 -*-
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.infra.job_context import StopRequested
from core.openai.account import account_liveness, live_check_service


class FakeTransport:
    def __init__(self):
        self.closed = False
        self.close_count = 0

    def close(self):
        self.close_count += 1
        self.closed = True


class FakeBrowserSession:
    def __init__(self):
        self.proxy = "http://proxy.example:8080"
        self.device_id = "fixture-device"
        self.session = FakeTransport()

    def fingerprint_summary(self):
        return {}

    def fingerprint_summary_text(self):
        return "fixture"


class LivePlanChainTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patches = (
            patch.object(account_liveness, "_LOG_DIR", Path(tmp.name)),
            patch.object(account_liveness, "_stored_access_token", return_value=""),
            patch.object(account_liveness, "_account_totp_secret", return_value=""),
            patch.object(live_check_service.db, "mark_account_live_check_running", return_value=True),
            patch.object(live_check_service.db, "get_account", return_value={"email_source": "fixture-source"}),
            patch.object(live_check_service, "resolve_plan_check_route", return_value={"proxy": ""}),
            patch.object(live_check_service, "_append_log"),
            patch("core.openai.commerce.plan_check_service._wait_for_rate_slot"),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        live = patch.object(live_check_service.db, "update_account_liveness", return_value=True)
        plan = patch.object(live_check_service.db, "update_account_plan_check", return_value=True)
        self.save_live = live.start()
        self.save_plan = plan.start()
        self.addCleanup(live.stop)
        self.addCleanup(plan.stop)

    def run_check(self):
        live_check_service._QUEUE_SLOTS.acquire()
        return live_check_service._run_live_check(
            account_id=1, email="user@example.test", proxy="", trigger="manual",
        )

    def test_successful_live_check_queries_plan_with_new_token_and_same_open_session(self):
        env = FakeBrowserSession()
        plan_result = {"ok": True, "current_plan_type": "free"}

        def query(token, *, session, timezone_offset_min):
            self.assertEqual(token, "new-at")
            self.assertIs(session, env)
            self.assertFalse(session.session.closed)
            self.assertEqual(timezone_offset_min, "-")
            self.save_live.assert_called_once()
            self.assertEqual(self.save_live.call_args.args[1]["access_token"], "new-at")
            return plan_result

        with patch.object(account_liveness, "_login_via_full_web_flow", return_value=(env, {"accessToken": "new-at"})) as login, \
             patch.object(live_check_service, "check_account_plan", side_effect=query) as check_plan, \
             patch("core.openai.commerce.chatgpt_plan.check_account_plan") as duplicate_plan:
            result = self.run_check()
        self.assertEqual(login.call_args.kwargs["email_source"], "fixture-source")
        check_plan.assert_called_once_with("new-at", session=env, timezone_offset_min="-")
        duplicate_plan.assert_not_called()
        self.save_plan.assert_called_once_with(acc_id=1, result=plan_result)
        self.assertEqual(result["plan_check"], plan_result)
        self.assertNotIn("_browser_session", result)
        self.assertEqual(env.session.close_count, 1)

    def test_plan_failure_preserves_live_and_single_session_cleanup(self):
        env = FakeBrowserSession()
        with patch.object(account_liveness, "_login_via_full_web_flow", return_value=(env, {"accessToken": "new-at"})), \
             patch.object(live_check_service, "check_account_plan", side_effect=RuntimeError("plan timeout")) as plan:
            result = self.run_check()
        self.assertEqual(result["status"], "live")
        self.assertEqual(result["access_token"], "new-at")
        self.assertFalse(result["plan_check"]["ok"])
        self.save_live.assert_called_once()
        self.save_plan.assert_called_once()
        plan.assert_called_once()
        self.assertEqual(env.session.close_count, 1)

    def test_failed_live_check_does_not_query_plan(self):
        with patch.object(account_liveness, "_login_via_full_web_flow", side_effect=ValueError("OTP failed")), \
             patch.object(live_check_service, "check_account_plan") as check_plan:
            result = self.run_check()
        self.assertEqual(result["status"], "failed")
        self.save_live.assert_called_once_with(1, result)
        check_plan.assert_not_called()
        self.save_plan.assert_not_called()

    def test_stop_propagates_through_service_and_closes_producer_session_once(self):
        env = FakeBrowserSession()
        stop = StopRequested("fixture-stop")
        with patch.object(account_liveness, "_login_via_full_web_flow", return_value=(env, {"accessToken": "new-at"})), \
             patch.object(live_check_service, "check_account_plan", side_effect=stop) as plan:
            with self.assertRaises(StopRequested) as raised:
                self.run_check()
        self.assertIs(raised.exception, stop)
        self.save_live.assert_called_once()
        self.save_plan.assert_not_called()
        plan.assert_called_once()
        self.assertEqual(env.session.close_count, 1)
        self.assertNotIn(1, live_check_service._RUNNING)

    def test_direct_fallback_consumes_only_successful_open_session(self):
        env = FakeBrowserSession()
        with patch.object(live_check_service, "resolve_plan_check_route", return_value={
                 "proxy": "http://fixture:8080", "network_route": "proxy", "allow_direct_fallback": True,
             }), \
             patch.object(account_liveness, "_login_via_full_web_flow", side_effect=[RuntimeError("HTTP 403"), (env, {"accessToken": "new-at"})]) as login, \
             patch.object(live_check_service, "check_account_plan", return_value={"ok": True}) as plan:
            result = self.run_check()
        self.assertEqual(result["status"], "live")
        self.assertEqual([call.args[1] for call in login.call_args_list], ["http://fixture:8080", ""])
        self.save_live.assert_called_once()
        plan.assert_called_once()
        self.assertEqual(env.session.close_count, 1)


if __name__ == "__main__":
    unittest.main()
