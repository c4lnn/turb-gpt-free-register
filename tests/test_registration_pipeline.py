# -*- coding: utf-8 -*-
"""注册编排的资料分流、初始化错误及任务资源边界。"""
import base64
import os
import tempfile
import json
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
import requests
from requests.exceptions import TooManyRedirects

from core.openai.account import account_export, totp_enrollment
from core.openai.codex import codex_oauth
from core.openai.auth import chatgpt_auth, openai_auth
from core.infra import db, job_context
from core.mail import email_provider
from core.link import flow_trigger
from core.openai.register import registration_flow as registration
from core.openai.transport.session import BrowserSession, HeaderProfile
from core.openai.register import registration_service
from config import register as register_config


class _Session(BrowserSession):
    proxy = ""
    device_id = "device-for-test"
    auth_session_logging_id = "logging-for-test"
    browser_profile = {
        "send_client_hints": True,
        "chrome_full_version": "146.0.4321.9",
        "sec_ch_ua_full_version_list": '"Chromium";v="146.0.4321.9"',
        "sec_ch_ua_platform_version": '"15.2.0"',
        "sec_ch_ua_arch": '"arm"', "sec_ch_ua_bitness": '"64"', "sec_ch_ua_model": '""',
    }

    def __init__(self):
        self.closed = False
        self.close_count = 0
        self.document_navigation_id = "synthetic-document"
        self.datadog_origin = "rum"

    def close(self):
        self.close_count += 1
        self.closed = True


class RegistrationPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
        for name in (
            "_OUTLOOK_JSON", "_OUTLOOK_TXT", "_GENERIC_API_EMAIL_JSON", "_GENERIC_API_EMAIL_TXT",
            "_ICLOUD_EMAIL_JSON", "_DOMAIN_EMAIL_JSON", "_ACCOUNTS_JSON", "_ACCOUNTS_TXT",
            "_TOKENS_TXT", "_JOBS_JSON", "_VIEWER_HTML", "_EMAIL_POOL_LIFECYCLE_JSON",
            "_LEGACY_ACCOUNTS_JSON", "_LEGACY_OUTLOOK_JSON", "_LEGACY_JOBS_JSON", "_LEGACY_SQLITE",
        ):
            self.stack.enter_context(patch.object(db, name, self.root / name))
        self.stack.enter_context(patch.object(db, "_DATA_DIR", self.root))
        self.stack.enter_context(patch.object(db, "_LOG_DIR", self.root / "logs"))
        self.stack.enter_context(patch.object(register_config, "AUTO_PLAN_CHECK_AFTER_REGISTER", False))

    @contextmanager
    def _pipeline(self, otp_result, kind="new_password", step="password", *, email="user@example.com"):
        session = _Session()
        observed = {
            "created": False, "saved": False, "flows": [],
            # 按注入顺序抛错的 Sentinel flow：{flow: [异常, ...]}，用完即空。
            "sentinel_failures": {},
        }

        def request_sentinel(_session, flow, *, header_profile=HeaderProfile.STANDARD):
            observed["flows"].append(flow)
            pending = observed["sentinel_failures"].get(flow)
            if pending:
                raise pending.pop(0)
            return {
                "token": "challenge", "_sentinel_flow": flow,
                "_sentinel_device_id": session.device_id,
                "_sentinel_header": json.dumps({
                    "p": "proof", "c": "challenge",
                    "id": session.device_id, "flow": flow,
                }),
                "_sentinel_so_header": None,
            }


        def register_user(*_args, include_high_entropy=False):
            return {"continue_url": "/api/accounts/email-otp/send"}

        def navigate_email_otp_send(*_args, include_high_entropy=False):
            return None

        def validate_email_otp(*_args, referer="", include_high_entropy=False):
            return otp_result

        def create_account(*_args, include_high_entropy=False):
            observed["created"] = True
            return {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}

        original_save = registration.save_account_data

        def save_account(**kwargs):
            observed["saved"] = True
            kwargs["batch_dir"] = self.root / "batch"
            return original_save(**kwargs)

        with ExitStack() as stack:
            for name, value in {
                "_prepare_persisted_email_registration": False,
                "BrowserSession": session,
                "registration_preflight": None,
                "human_delay": None,
                "get_csrf_token": "csrf",
                "signin_openai": "https://auth.openai.com/authorize",
                "follow_authorize": "https://auth.openai.com/create-account/password",
                "get_registration_state": {"kind": kind, "step": step,
                    "page": {"type": "login_password" if kind == "existing" else "signup_password"},
                    "continue_url": "https://auth.openai.com/log-in/password" if kind == "existing"
                    else "https://auth.openai.com/create-account/password"},
                "generate_registration_password": "Test-only-password!",
                "_finalize_registration_session": ({
                    "accessToken": "test-access", "user": {"id": "test-user", "email": email},
                    "account": {"planType": "free"}, "expires": "2030-01-01T00:00:00Z",
                }, "test-access"),
                "get_mfa_enabled": False,
                "settle_email_on_failure": False,
            }.items():
                stack.enter_context(patch.object(registration, name, return_value=value))
            stack.enter_context(patch.object(registration, "register_user", side_effect=register_user))
            stack.enter_context(patch.object(registration, "validate_email_otp", side_effect=validate_email_otp))
            stack.enter_context(patch.object(registration, "navigate_email_otp_send", side_effect=navigate_email_otp_send))
            stack.enter_context(patch.object(registration, "request_sentinel_token", side_effect=request_sentinel))
            stack.enter_context(patch.object(account_export, "human_delay", return_value=None))
            stack.enter_context(patch.object(totp_enrollment, "human_delay", return_value=None))
            stack.enter_context(patch.object(registration, "create_account", side_effect=create_account))
            stack.enter_context(patch.object(registration, "save_account_data", side_effect=save_account))
            stack.enter_context(patch.object(registration._twofa_cfg, "ENABLE_2FA", False))
            # 整轮重试的轮间等待不在用例里真等；需要断言等待参数的用例自己再 patch 一次取 Mock。
            stack.enter_context(patch.object(registration, "interruptible_sleep", return_value=None))
            stack.enter_context(patch.multiple(
                registration._protocol_cfg, CHATGPT_ANON_BOOTSTRAP_ENABLED=False,
                CHATGPT_AUTH_BOOTSTRAP_ENABLED=False, SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE=False,
            ))
            stack.enter_context(patch.object(codex_oauth, "run_codex_oauth", return_value={"status": "skipped"}))
            stack.enter_context(patch.object(flow_trigger, "trigger_flow", return_value={"status": "skipped"}))
            stack.enter_context(patch.object(email_provider, "resolve_email_source", return_value="manual"))
            yield session, observed

    @contextmanager
    def _rounds(self, proxies=("socks5h://exit-a:1", "socks5h://exit-b:2"), otp_result=None,
                sentinel_failures=None, *, kind="new_password", email="user@example.com"):
        """在 _pipeline 之上让每轮真正新建会话，并控制每轮抽到的出口。

        _pipeline 把 BrowserSession 换成固定对象；这里再换成工厂，每次构造返回新的 _Session，
        出口仍由真实的 config.proxy.pick_proxy() 抽取，只把 random.choice 换成按轮次取值。
        ``sentinel_failures`` 形如 {flow: [异常, ...]}：指定 flow 的 Sentinel 采集按顺序抛出这些异常，
        用完后恢复为成功；proof 的其余字段仍由 _pipeline 的桩按合法格式生成。
        """
        from config import proxy as proxy_config

        created = []
        # OTP 验证后直接进回调才会成功；需要走到回调之后才失败的用例自行传入。
        if otp_result is None:
            otp_result = {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}
        sentinel_failures = {flow: list(errors) for flow, errors in (sentinel_failures or {}).items()}

        def build_session(proxy=None, **kwargs):
            # proxy=None 表示调用方没有指定出口，由 pick_proxy 从代理池抽；与真实构造函数一致。
            chosen = proxy_config.pick_proxy() if proxy is None else proxy
            session = _Session()
            session.proxy = chosen
            created.append(session)
            return session

        with self._pipeline(otp_result, kind=kind, email=email) as (_, observed), \
                patch.object(proxy_config, "PROXY_POOL", list(proxies)), \
                patch.object(proxy_config.random, "choice",
                             side_effect=lambda pool: pool[len(created) % len(pool)]), \
                patch.object(registration, "BrowserSession", side_effect=build_session) as constructor, \
                patch.object(registration, "interruptible_sleep") as sleep:
            observed["sentinel_failures"].update(sentinel_failures)
            yield SimpleNamespace(created=created, constructor=constructor, sleep=sleep,
                                  flows=observed["flows"])

    @contextmanager
    def _landing_rounds(self, *paths, email="user@example.com"):
        urls = ["https://auth.example.test" + path for path in paths]
        with self._rounds(email=email) as rounds, \
                patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                patch.object(registration, "follow_authorize", side_effect=urls):
            yield rounds

    def _country_script(self, observations, warmups=None):
        """使用真实地域校验；各会话可观测同一 IP，路由变化不代表 IP 已变化。"""
        from core.openai.register.registration_geo import validate_session_geo
        pending = iter(observations)

        def preflight(session, *, target_country):
            value = next(pending)
            if isinstance(value, Exception):
                raise value
            session.server_device_id = True
            session.geo_frozen = False
            session.browser_profile = dict(session.browser_profile)
            session._enforce_proxy_quality = Mock()
            validate_session_geo(session, {"loc": value, "ip": "203.0.113.7"}, target_country=target_country)
            if warmups is not None:
                warmups.append(session)
        return preflight

    def test_country_first_or_third_match_keeps_matched_session_and_defers_email(self):
        for countries in (("BR",), ("JP", "US", "BR")):
            with self.subTest(countries=countries):
                db._save_outlook([])
                address = "user@example.com"
                db.import_outlook_accounts([{
                    "email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh",
                }])
                events = []
                warmed = []
                prepare = registration._prepare_persisted_email_registration
                with self._rounds() as rounds, patch.object(
                    registration, "registration_preflight", side_effect=self._country_script(countries, warmed),
                ), patch.object(registration, "_prepare_persisted_email_registration", prepare), patch.object(
                    registration, "acquire_email", side_effect=lambda **_: events.append("claim") or db.claim_next_outlook()["email"],
                ) as acquire, patch.object(registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR"), patch.object(
                    registration._email_cfg, "USE_EMAIL_SERVICE", True,
                ), patch.object(registration, "get_csrf_token", side_effect=lambda session, **_: events.append(session) or "csrf"):
                    result = registration.run_registration(None, "Test User", "1995-01-01", otp_code="123456")
                self.assertTrue(result["success"], result.get("error"))
                self.assertEqual(result["registration"]["country_check_attempts"], len(countries))
                self.assertEqual(rounds.constructor.call_count, len(countries))
                self.assertEqual(warmed, [rounds.created[-1]])
                self.assertEqual(events, ["claim", rounds.created[-1]])
                acquire.assert_called_once_with(direct=True)
                rounds.sleep.assert_not_called()
                self.assertTrue(all(session.closed for session in rounds.created))

    def test_three_mismatches_never_acquire_or_authenticate_and_keep_safe_terminal(self):
        with self._rounds() as rounds, patch.object(
            registration, "registration_preflight", side_effect=self._country_script(["DE", "DE", "DE"]),
        ), patch.object(registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR"), patch.object(
            registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 8,
        ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
            registration, "acquire_email",
        ) as acquire, patch.object(registration, "get_csrf_token") as csrf, patch.object(
            registration, "settle_email_on_failure",
        ) as settle:
            result = registration.run_registration(None, "Test User")
        self.assertEqual((result["error_code"], result["error_stage"], result["failure_category"]),
                         ("registration_country_mismatch", "validate", "unknown"))
        self.assertEqual(result["registration"]["country_check_attempts"], 3)
        self.assertIn("BR", result["error"])
        self.assertIn("DE", result["error"])
        self.assertIn("3/3", result["error"])
        for secret in ("203.0.113.7", "socks5h", "exit-a", "exit-b"):
            self.assertNotIn(secret, result["error"])
        self.assertEqual(rounds.constructor.call_count, 3)
        self.assertTrue(all(session.closed for session in rounds.created))
        rounds.sleep.assert_not_called()
        acquire.assert_not_called()
        csrf.assert_not_called()
        settle.assert_not_called()

    def test_mismatch_cannot_override_fixed_direct_or_insufficient_routes(self):
        for proxy, pool in (("fixed://allowed", ("pool://other",)), ("", ("pool://other",)),
                            (None, ()), (None, ("only://candidate",))):
            with self.subTest(proxy=proxy, pool=pool), self._rounds(proxies=pool) as rounds, patch.object(
                registration, "registration_preflight", side_effect=self._country_script(["JP"]),
            ), patch.object(registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR"):
                result = registration.run_registration("manual@example.test", "Test User", proxy=proxy)
            self.assertEqual(result["error_code"], "registration_country_mismatch")
            self.assertEqual(rounds.constructor.call_count, 1)
            self.assertEqual(result["registration"]["country_check_attempts"], 1)
            self.assertEqual(rounds.created[0].proxy, proxy if proxy is not None else (pool[0] if pool else ""))
            rounds.sleep.assert_not_called()
            self.assertTrue(rounds.created[0].closed)

    def test_country_budget_does_not_multiply_rounds_or_replace_last_business_error(self):
        for limit, observations, business, expected_rounds, waits in (
            (1, ["JP", "US", "BR"], requests.Timeout(), 3, []),
            (8, ["JP", "US", "BR"], requests.Timeout(), 3, []),
            (8, [requests.Timeout(), "JP", "BR"], requests.Timeout(), 3, [call(5.0)]),
            (1, [requests.Timeout()], None, 1, []),
            (8, ["JP", requests.Timeout(), "BR"], RuntimeError("last business failure"), 3, [call(5.0)]),
        ):
            with self.subTest(limit=limit, observations=observations), self._rounds() as rounds, patch.object(
                registration, "registration_preflight", side_effect=self._country_script(observations),
            ), patch.object(registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR"), patch.object(
                registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", limit,
            ), patch.object(registration, "get_csrf_token", side_effect=business):
                result = self._run()
            self.assertEqual(rounds.constructor.call_count, expected_rounds)
            self.assertEqual(result["registration"]["country_check_attempts"], expected_rounds)
            self.assertEqual(rounds.sleep.call_args_list, waits)
            self.assertNotEqual(result["error_code"], "registration_country_mismatch")
            self.assertEqual(result["failure_category"], "network" if business is None or isinstance(business, requests.Timeout) else "unknown")
            self.assertTrue(all(session.closed for session in rounds.created))

    def test_country_choice_is_frozen_for_all_rounds_and_unknown_landing_uses_same_budget(self):
        targets = []
        script = self._country_script(["BR", "JP", "BR"])
        def preflight(session, *, target_country):
            targets.append(target_country)
            registration._proxy_cfg.REGISTRATION_IP_COUNTRY = "US"
            script(session, target_country=target_country)

        with self._landing_rounds("/unknown", "/unknown") as rounds, patch.object(
            registration, "registration_preflight", side_effect=preflight,
        ), patch.object(registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR"), patch.object(
            registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 8,
        ):
            result = self._run()
        self.assertEqual(targets, ["BR", "BR", "BR"])
        self.assertEqual(result["error_code"], "authorize_landing_unknown")
        self.assertEqual(result["failure_category"], "unknown")
        self.assertEqual(result["registration"]["country_check_attempts"], 3)
        self.assertEqual(rounds.sleep.call_args_list, [call(5.0)])

    def test_preflight_failure_never_allocates_temporary_email_or_settles(self):
        for failure in (requests.Timeout(), RuntimeError("warmup failed")):
            with self.subTest(failure=type(failure).__name__), self._rounds() as rounds, patch.object(
                registration, "registration_preflight", side_effect=failure,
            ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
                registration, "acquire_email",
            ) as acquire, patch.object(registration, "settle_email_on_failure") as settle:
                result = registration.run_registration(None, "Test User")
            self.assertFalse(result["success"])
            self.assertIsNone(result["email"])
            self.assertFalse(result["registration"]["email_acquired"])
            acquire.assert_not_called()
            settle.assert_not_called()
            self.assertTrue(all(session.closed for session in rounds.created))

    def test_acquisition_and_binding_failure_do_not_retry_and_release_the_real_claim(self):
        for failure_at in ("claim", "binding"):
            with self.subTest(failure_at=failure_at):
                db._save_outlook([])
                address = "owned@example.test"
                db.import_outlook_accounts([{"email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh"}])
                prepare = registration._prepare_persisted_email_registration
                def claim(**_kwargs):
                    if failure_at == "claim":
                        raise requests.Timeout("secret-provider-body")
                    return db.claim_next_outlook()["email"]
                with self._rounds(email=address) as rounds, patch.object(
                    registration, "_prepare_persisted_email_registration", prepare,
                ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
                    registration, "acquire_email", side_effect=claim,
                ), patch.object(registration, "settle_email_on_failure", email_provider.settle_email_on_failure), patch.object(
                    registration, "get_csrf_token",
                ) as csrf:
                    result = registration.run_registration(None, "Test User", on_email_acquired=Mock(side_effect=RuntimeError("secret-binding")))
                self.assertEqual(result["error_stage"], "email_acquisition" if failure_at == "claim" else "email_binding")
                self.assertEqual(rounds.constructor.call_count, 1)
                self.assertEqual(result["failure_category"], "unknown")
                self.assertNotIn("secret", result["error"])
                self.assertEqual(db.get_outlook_by_email(address)["status"], "available" if failure_at == "claim" else "failed")
                self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], 0)
                csrf.assert_not_called()
                rounds.sleep.assert_not_called()
                self.assertTrue(rounds.created[0].closed)

    def test_claim_survives_rounds_and_country_exhaustion_settles_once_for_cli(self):
        address = "retained@example.test"
        db.import_outlook_accounts([{"email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh"}])
        prepare = registration._prepare_persisted_email_registration
        during_wait = []
        with self._rounds(email=address) as rounds, patch.object(
            registration, "_prepare_persisted_email_registration", prepare,
        ), patch.object(registration, "registration_preflight", side_effect=self._country_script(["BR", "JP", "JP"])), patch.object(
            registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR",
        ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
            registration, "acquire_email", side_effect=lambda **_: db.claim_next_outlook()["email"],
        ) as acquire, patch.object(registration, "get_csrf_token", side_effect=requests.Timeout()), patch.object(
            registration, "settle_email_on_failure", email_provider.settle_email_on_failure,
        ), patch.object(db, "settle_failed_registration_email", wraps=db.settle_failed_registration_email) as settle:
            rounds.sleep.side_effect = lambda _: during_wait.append(db.get_outlook_by_email(address)["status"])
            result = registration.run_registration(None, "Test User")
        self.assertEqual(result["error_code"], "registration_country_mismatch")
        self.assertEqual(result["registration"]["country_check_attempts"], 3)
        self.assertEqual(during_wait, ["registering"])
        self.assertEqual(db.get_outlook_by_email(address)["status"], "failed")
        self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], 0)
        acquire.assert_called_once()
        settle.assert_called_once()

    def test_first_network_preflight_failure_defers_claim_until_next_complete_preflight(self):
        address = "delayed@example.test"
        db.import_outlook_accounts([{"email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh"}])
        prepare = registration._prepare_persisted_email_registration
        observed = []
        with self._rounds(email=address) as rounds, patch.object(
            registration, "_prepare_persisted_email_registration", prepare,
        ), patch.object(registration, "registration_preflight", side_effect=self._country_script([requests.Timeout(), "BR"])), patch.object(
            registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR",
        ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
            registration, "acquire_email", side_effect=lambda **_: db.claim_next_outlook()["email"],
        ) as acquire:
            rounds.sleep.side_effect = lambda _: observed.append(db.get_outlook_by_email(address)["status"])
            result = registration.run_registration(None, "Test User", "1995-01-01", otp_code="123456")
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(observed, ["available"])
        self.assertEqual(result["registration"]["country_check_attempts"], 2)
        self.assertEqual(db.get_outlook_by_email(address)["status"], "used")
        acquire.assert_called_once()

    def test_cli_stop_between_rounds_releases_only_own_claim_without_counting(self):
        address = "cli-stopped@example.test"
        db.import_outlook_accounts([{"email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh"}])
        prepare = registration._prepare_persisted_email_registration
        with self._rounds(email=address) as rounds, patch.object(
            registration, "_prepare_persisted_email_registration", prepare,
        ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
            registration, "acquire_email", side_effect=lambda **_: db.claim_next_outlook()["email"],
        ) as acquire, patch.object(registration, "get_csrf_token", side_effect=requests.Timeout()):
            rounds.sleep.side_effect = job_context.StopRequested("stopped")
            with self.assertRaises(job_context.StopRequested):
                registration.run_registration(None, "Test User")
        row = db.get_outlook_by_email(address)
        self.assertEqual((row["status"], row["network_release_count"], row["registration_job_id"]), ("available", 0, None))
        self.assertEqual(rounds.constructor.call_count, 1)
        acquire.assert_called_once()

    def test_background_initial_preflight_failure_has_no_claim_and_cannot_retry(self):
        job = db.create_job(email_source="outlook")
        with self._rounds() as rounds, patch.object(
            registration, "registration_preflight", side_effect=requests.Timeout(),
        ), patch.object(registration, "acquire_email") as acquire, patch.object(
            registration_service, "_release_unconsumed_job_email",
        ) as settle:
            self._run_one_job(job["id"], "no-email-before-preflight")
        stored = db.get_job(job["id"])
        self.assertEqual((stored["status"], stored["failure_category"]), ("failed", "network"))
        self.assertFalse(stored.get("email") or stored.get("email_acquisition"))
        self.assertEqual(stored["registration"]["country_check_attempts"], 3)
        self.assertFalse(registration_service.get_retry_info(stored)["retryable"])
        self.assertEqual(rounds.constructor.call_count, 3)
        acquire.assert_not_called()
        settle.assert_not_called()

    def test_automatic_to_manual_original_retry_chain_keeps_claim_and_rejects_lost_owner(self):
        address = "chain-owned@example.test"
        db.import_outlook_accounts([{"email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh"}])
        job = db.create_job(email_source="outlook")
        prepare = registration._prepare_persisted_email_registration
        observed = []
        with self._rounds(email=address) as rounds, patch.object(
            registration, "_prepare_persisted_email_registration", prepare,
        ), patch.object(registration, "acquire_email", side_effect=lambda **_: db.claim_next_outlook(job_id=job_context.current_job_id())["email"]) as acquire, patch.object(
            registration, "get_csrf_token", side_effect=requests.Timeout(),
        ):
            rounds.sleep.side_effect = lambda _: observed.append(db.get_outlook_by_email(address)["registration_job_id"])
            self._run_one_job(job["id"], "failed-original")
        source = db.get_job(job["id"])
        self.assertEqual(source["registration"]["country_check_attempts"], 3)
        self.assertEqual(source["failure_category"], "network")
        self.assertEqual(observed, [job["id"], job["id"]])
        self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], 1)
        acquire.assert_called_once()
        executor = Mock()
        with patch.object(registration_service, "get_executor", return_value=executor):
            retried = registration_service.retry_job(job["id"], retry_action="registration")
        self.assertTrue(retried["ok"], retried)
        child = retried["job"]
        self.assertEqual(child["email"], address)
        self.assertEqual(child["parent_job_id"], job["id"])
        self.assertEqual(db.get_outlook_by_email(address)["registration_job_id"], child["id"])
        self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], 1)
        executor.submit.assert_called_once()
        db.release_stopped_registration_email(address, job_id=child["id"])
        self.assertEqual(db.claim_next_outlook(job_id=999)["email"], address)
        with patch.object(registration_service, "run_registration") as run, patch.object(registration, "acquire_email") as acquire:
            self._run_one_job(child["id"], "owner-lost-before-execution")
        stored = db.get_job(child["id"])
        self.assertEqual(stored["status"], "failed")
        self.assertIn("原邮箱", stored["error_message"])
        self.assertEqual(db.get_outlook_by_email(address)["registration_job_id"], 999)
        self.assertEqual(db.get_outlook_by_email(address)["network_release_count"], 1)
        run.assert_not_called()
        acquire.assert_not_called()

    def test_stop_after_mismatch_wins_without_allocating_or_new_session(self):
        with self._rounds() as rounds, patch.object(
            registration, "registration_preflight", side_effect=self._country_script(["JP"]),
        ), patch.object(registration._proxy_cfg, "REGISTRATION_IP_COUNTRY", "BR"), patch.object(
            registration, "is_stop_requested", return_value=True,
        ), patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), patch.object(
            registration, "acquire_email",
        ) as acquire, patch.object(registration, "settle_email_on_failure") as settle:
            with self.assertRaises(job_context.StopRequested):
                registration.run_registration(None, "Test User")
        self.assertEqual(rounds.constructor.call_count, 1)
        self.assertTrue(rounds.created[0].closed)
        acquire.assert_not_called()
        settle.assert_not_called()
        rounds.sleep.assert_not_called()

    def test_unknown_then_success_keeps_one_claim_and_only_last_result(self):
        email = "user@example.com"
        self._claimed_job(email)
        acquired = Mock()
        observed = []

        def during_wait(delay):
            row = db.get_outlook_by_email(email)
            observed.append((delay, row["status"], row["network_release_count"]))

        with self._landing_rounds("/first", "/create-account/password") as rounds, \
                patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), \
                patch.object(registration, "acquire_email", return_value=email) as claim, \
                patch.object(registration, "settle_email_on_failure") as settle:
            rounds.sleep.side_effect = during_wait
            result = registration.run_registration(None, "Test User", "1995-01-01", otp_code="123456",
                                                   on_email_acquired=acquired)
        self.assertTrue(result["success"], result.get("error"))
        self.assertFalse(result.get("error") or result.get("error_code") or result.get("failure_category"))
        self.assertEqual(result["registration"]["account_kind"], "new_password")
        self.assertNotIn("failure_category", result["registration"])
        self.assertEqual(observed, [(5.0, "registering", 0)])
        self.assertEqual(rounds.constructor.call_count, 2)
        self.assertIsNot(rounds.created[0], rounds.created[1])
        self.assertTrue(all(session.closed for session in rounds.created))
        claim.assert_called_once_with(direct=True)
        acquired.assert_called_once_with(email)
        settle.assert_not_called()

    def test_unknown_and_network_failures_share_one_round_budget(self):
        for network_first in (False, True):
            with self.subTest(network_first=network_first), \
                    self._landing_rounds("/first", "/second", "/last") as rounds, \
                    patch.object(registration, "settle_email_on_failure") as settle:
                if network_first:
                    registration.get_csrf_token.side_effect = [requests.Timeout(), "csrf", "csrf"]
                result = self._run()
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "authorize_landing_unknown")
                self.assertEqual(result["failure_category"], "unknown")
                self.assertEqual(rounds.constructor.call_count, 3)
                self.assertEqual(rounds.sleep.call_args_list, [call(5.0), call(10.0)])
                settle.assert_not_called()

    def test_unclassified_round_does_not_inherit_new_account_kind(self):
        failure = requests.ConnectionError()
        failure.request_not_sent = True
        with self._landing_rounds("/create-account") as rounds, \
                patch.object(registration, "register_user", side_effect=failure), \
                patch.object(registration, "get_csrf_token", side_effect=["csrf", RuntimeError()]):
            result = self._run()
        self.assertEqual(rounds.constructor.call_count, 2)
        self.assertEqual(result["registration"]["account_kind"], "unknown")
        self.assertEqual(result["registration"]["password_state"], "not_attempted")
        self.assertEqual(result["error_stage"], "initialize")

    def test_existing_password_failure_replaces_unknown_landing(self):
        db.save_registration_password("user@example.com", "stored-password")
        response = requests.Response()
        response.status_code = 401
        with self._landing_rounds("/first", "/log-in/password") as rounds, \
                patch.object(openai_auth, "verify_login_password", side_effect=requests.HTTPError(response=response)), \
                patch.object(registration, "settle_email_on_failure") as settle:
            result = self._run()
        self.assertEqual(rounds.constructor.call_count, 2)
        rounds.sleep.assert_called_once_with(5.0)
        self.assertEqual(result["registration"]["account_kind"], "existing")
        self.assertEqual(result["error_stage"], "password")
        self.assertNotEqual(result["error_code"], "authorize_landing_unknown")
        self.assertIn("status=401", result["error"])
        self.assertNotIn("/first", result["error"])
        self.assertFalse(result["retryable_round"])
        settle.assert_not_called()

    def test_round_retry_rebuilds_session_with_new_exit_and_succeeds(self):
        # 11.4：第 1 轮正式 CSRF 因传输异常失败，第 2 轮成功。
        with self._rounds() as rounds, patch.object(
            registration, "get_csrf_token",
            side_effect=[requests.ConnectionError("connection reset"), "csrf"],
        ) as csrf:
            result = self._run()

        self.assertTrue(result["success"])
        self.assertEqual(rounds.constructor.call_count, 2)
        self.assertEqual([session.proxy for session in rounds.created],
                         ["socks5h://exit-a:1", "socks5h://exit-b:2"])
        self.assertEqual(csrf.call_count, 2)
        # 第 1 轮失败后等「基础间隔 × 轮次」= 5.0 × 1。
        rounds.sleep.assert_called_once_with(5.0)
        # 成功返回的是第 2 轮的结果，不保留第 1 轮的失败类别。
        self.assertNotIn("failure_category", result["registration"])
        self.assertTrue(all(session.closed for session in rounds.created))

    def test_round_retry_accepts_repeated_draw_from_multi_proxy_pool(self):
        pool = ["socks5h://exit-a:1", "socks5h://exit-b:2"]
        with self._rounds(proxies=pool) as rounds, patch(
            "config.proxy.random.choice", return_value=pool[0],
        ) as choose, patch.object(
            registration, "get_csrf_token",
            side_effect=[requests.ConnectionError("connection reset"), "csrf"],
        ):
            result = self._run()

        self.assertTrue(result["success"])
        self.assertEqual(choose.call_args_list, [call(pool), call(pool)])
        self.assertEqual([session.proxy for session in rounds.created], [pool[0], pool[0]])

    def test_round_retry_gives_up_after_max_attempts_and_releases_email_once(self):
        failure = requests.ConnectionError("connection could not be established")
        failure.request_not_sent = True
        with self._rounds() as rounds, patch.object(
            registration, "register_user", side_effect=failure,
        ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(rounds.constructor.call_count, 3)
        self.assertEqual(result["failure_category"], "network")
        self.assertEqual(result["registration"]["password_state"], "not_attempted")
        settle.assert_not_called()
        self.assertEqual(rounds.sleep.call_count, 2)
        self.assertEqual([call.args[0] for call in rounds.sleep.call_args_list], [5.0, 10.0])

    def test_round_retry_stops_when_later_round_fails_with_unknown_category(self):
        # 11.4：第 1 轮网络类、第 2 轮是不带 cf-mitigated 的 403，不再重试。
        plain_forbidden = requests.HTTPError("403 Client Error: Forbidden for url: https://chatgpt.com/api/auth/csrf")
        with self._rounds() as rounds, patch.object(
            registration, "get_csrf_token",
            side_effect=[requests.ConnectionError("connection reset"), plain_forbidden],
        ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(rounds.constructor.call_count, 2)
        self.assertEqual(result["failure_category"], "unknown")
        self.assertFalse(result["retryable_round"])
        settle.assert_not_called()

    def test_round_retry_keeps_same_exit_when_pool_has_one_candidate(self):
        # 11.4：代理池只有一个候选时，重试照常进行，出口不变。
        with self._rounds(proxies=("socks5h://only-exit:1",)) as rounds, patch.object(
            registration, "get_csrf_token",
            side_effect=[requests.ConnectionError("connection reset"), "csrf"],
        ):
            result = self._run()

        self.assertTrue(result["success"])
        self.assertEqual(rounds.constructor.call_count, 2)
        self.assertEqual([session.proxy for session in rounds.created],
                         ["socks5h://only-exit:1", "socks5h://only-exit:1"])

    def test_round_retry_preserves_fixed_and_direct_routes(self):
        for route, pool, proxy, expected in (
            ("fixed", ("socks5h://pool:1",), "socks5h://fixed:2", "socks5h://fixed:2"),
            ("direct", ("socks5h://pool:1",), "", ""),
            ("empty-pool", (), None, ""),
        ):
            address = f"{route}@example.com"
            with self.subTest(route=route), self._rounds(proxies=pool, email=address) as rounds, patch.object(
                registration, "get_csrf_token",
                side_effect=[requests.ConnectionError("connection reset"), "csrf"],
            ):
                result = registration.run_registration(
                    address, "Test User", "1995-01-01", proxy=proxy, otp_code="123456",
                )
            self.assertTrue(result["success"])
            self.assertEqual([session.proxy for session in rounds.created], [expected, expected])

    def test_registration_business_requests_use_profile_hints_through_session(self):
        expected = {
            "sec-ch-ua-full-version": _Session.browser_profile["chrome_full_version"],
            "sec-ch-ua-full-version-list": _Session.browser_profile["sec_ch_ua_full_version_list"],
            "sec-ch-ua-platform-version": _Session.browser_profile["sec_ch_ua_platform_version"],
            "sec-ch-ua-arch": _Session.browser_profile["sec_ch_ua_arch"],
            "sec-ch-ua-bitness": _Session.browser_profile["sec_ch_ua_bitness"],
            "sec-ch-ua-model": _Session.browser_profile["sec_ch_ua_model"],
        }
        from urllib.parse import urlsplit

        def response(url, payload=None, status=200, location=None):
            return SimpleNamespace(
                url=url, status_code=status, headers={"location": location} if location else {},
                json=lambda: payload or {}, text="", raise_for_status=lambda: None,
            )

        def get(url, **kwargs):
            path = urlsplit(url).path
            if path == "/api/auth/csrf":
                return response(url, {"csrfToken": "formal-csrf"})
            if path == "/oauth/authorize":
                return response(url, status=302, location=landing)
            if path == "/api/accounts/email-otp/send":
                return response("https://auth.openai.com/email-verification")
            if path == "/api/auth/callback/openai":
                return response(url, status=302, location="/")
            if path == "/api/auth/session":
                return response(url, {
                    "accessToken": "test-access",
                    "user": {"id": "test-user", "email": "user@example.com"},
                    "account": {"id": "test-account", "planType": "free"},
                    "expires": "2030-01-01T00:00:00Z",
                })
            self.assertIn(path, ("/", landing))
            return response(url)

        def post(url, **kwargs):
            path = urlsplit(url).path
            payload = {
                "/api/auth/signin/openai": {"url": "https://auth.openai.com/oauth/authorize?state=test"},
                "/api/accounts/user/register": {"continue_url": "/api/accounts/email-otp/send"},
                "/api/accounts/email-otp/validate": {"page": {"type": "about_you"}, "continue_url": "/about-you"},
                "/api/accounts/create_account": {"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
            }
            return response(url, payload[path])

        real_steps = {
            "get_csrf_token": chatgpt_auth.get_csrf_token, "signin_openai": chatgpt_auth.signin_openai,
            "follow_authorize": openai_auth.follow_authorize, "register_user": openai_auth.register_user,
            "navigate_email_otp_send": openai_auth.navigate_email_otp_send,
            "validate_email_otp": openai_auth.validate_email_otp, "create_account": openai_auth.create_account,
            "_finalize_registration_session": registration._finalize_registration_session,
        }
        for landing in ("/create-account/password", "/about-you"):
            with self.subTest(landing=landing), self._pipeline({}) as (session, _), patch.multiple(
                registration, get_registration_state=openai_auth.get_registration_state, **real_steps,
            ), patch.object(
                session, "get", side_effect=get,
            ) as gets, patch.object(session, "post", side_effect=post) as posts:
                result = self._run()
            self.assertTrue(result["success"], msg=result)
            self.assertEqual(len(gets.call_args_list), 7)
            self.assertEqual(len(posts.call_args_list), 4)
            for call in gets.call_args_list + posts.call_args_list:
                headers = call.kwargs["headers"]
                self.assertEqual({key: headers.get(key) for key in expected}, expected)
            for request in gets.call_args_list:
                headers = request.kwargs["headers"]
                if urlsplit(request.args[0]).path in ("/api/auth/csrf", "/api/auth/session"):
                    self.assertEqual(headers["accept"], "*/*")
                else:
                    self.assertIn("image/jxl", headers["accept"].split(","))
            callback_gets = [call for call in gets.call_args_list
                             if urlsplit(call.args[0]).path in ("/api/auth/callback/openai", "/")]
            self.assertEqual([call.args[0] for call in callback_gets], [
                "https://chatgpt.com/api/auth/callback/openai", "https://chatgpt.com/",
            ])
            for call in callback_gets:
                self.assertEqual(call.kwargs["headers"]["sec-fetch-user"], "?1")
            session_headers = gets.call_args_list[-1].kwargs["headers"]
            self.assertNotIn("sec-fetch-user", session_headers)
            self.assertNotIn("content-type", session_headers)

    def test_registration_otp_recovery_keeps_high_entropy_on_resend(self):
        for include in (False, True):
            session = _Session()
            bad = SimpleNamespace(status_code=400, text="invalid otp", json=lambda: {})
            ok = SimpleNamespace(status_code=200, text="", json=lambda: {
                "continue_url": "https://chatgpt.com/api/auth/callback/openai",
            }, raise_for_status=lambda: None)
            with self.subTest(include=include), patch.object(session, "post", side_effect=[bad, ok, ok]) as post, \
                    patch.object(registration, "human_delay"), \
                    patch.object(registration, "wait_for_otp", return_value="654321"), \
                    patch.object(registration._protocol_cfg, "SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE", False):
                result = registration._validate_registration_otp(
                    session, "user@example.com", 0, "123456",
                    {"page": {"type": "email_otp_verification"}}, include_high_entropy=include,
                )
            self.assertIn("continue_url", result)
            self.assertEqual([call.args[0].rsplit("/", 1)[-1] for call in post.call_args_list],
                             ["validate", "resend", "validate"])
            for call in post.call_args_list:
                headers = call.kwargs["headers"]
                self.assertEqual(headers.get("sec-ch-ua-full-version"),
                                 session.browser_profile["chrome_full_version"] if include else None)
                self.assertEqual(headers["priority"], "u=1, i")
                self.assertEqual(headers["sec-fetch-site"], "same-origin")

    def test_registration_handoff_preserves_classification_without_another_handshake(self):
        entry = {
            "kind": "existing", "step": "otp", "classification_source": "client_auth_session_dump",
            "page": {"type": "email_otp_verification", "payload": {"fixture_evidence": "preserved"}},
            "continue_url": "https://auth.openai.com/email-verification",
            "login_methods": ["email_otp"],
        }
        real_flow = registration.run_auth_flow

        def continue_classification(ctx, actions):
            self.assertIs(ctx.state, entry)
            self.assertEqual(ctx.state["page"]["payload"], {"fixture_evidence": "preserved"})
            return real_flow(ctx, actions)

        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}, kind="existing") as (session, _), \
                patch.object(registration, "get_registration_state", return_value=entry), \
                patch.object(registration, "run_auth_flow", side_effect=continue_classification), \
                patch.object(openai_auth, "probe_registration_state") as strict_probe:
            result = self._run()
            registration.get_csrf_token.assert_called_once()
            registration.signin_openai.assert_called_once()
            registration.follow_authorize.assert_called_once()
            registration.register_user.assert_not_called()
            registration.create_account.assert_not_called()
        self.assertTrue(result["success"], result)
        strict_probe.assert_not_called()
        self.assertEqual(db.get_account_by_email("user@example.com")["access_token"], "test-access")
        self.assertTrue(session.closed)

    def test_continuation_evidence_at_each_observation_remains_registration_only(self):
        profile = {"page": {"type": "about_you"}, "continue_url": "/about-you"}
        for source in ("entry", "password", "otp"):
            for mode in ("post_signup", "onboarding", ""):
                for complete in (False, True):
                    with self.subTest(source=source, mode=mode, complete=complete):
                        email = f"continuation-{source}-{mode}-{complete}@example.test"
                        db.save_registration_password(email, "saved-password")
                        if complete:
                            db.insert_account(email=email, access_token="old-token")
                        entry = {"kind": "existing", "page": {"type": "login_password", "payload": {}},
                                 "continue_url": "/log-in/password"}
                        password_state = {"page": {"type": "email_otp_verification", "payload": {}},
                                          "continue_url": "/email-verification"}
                        otp_state = {"page": {"type": "about_you", "payload": {}}, "continue_url": "/about-you"}
                        evidence = {"entry": entry, "password": password_state, "otp": otp_state}[source]
                        evidence["page"]["payload"]["email_verification_mode"] = mode
                        with self._pipeline(otp_state, kind="existing", email=email) as (session, _), \
                                patch.object(registration, "get_registration_state", return_value=entry), \
                                patch.object(openai_auth, "verify_login_password", return_value=password_state) as password:
                            create = registration.create_account
                            finalize = registration._finalize_registration_session
                            result = registration.run_registration(email, "Test User", "1995-01-01", otp_code="123456")
                            registration.register_user.assert_not_called()
                            registration.signin_openai.assert_called_once()
                        password.assert_called_once()
                        allowed = bool(mode) and not complete
                        self.assertEqual(result["success"], allowed, result)
                        self.assertEqual(create.call_count, int(allowed))
                        self.assertEqual(finalize.call_count, int(allowed))
                        if not allowed:
                            self.assertEqual(result["error_code"], "existing_profile_unexpected")
                            self.assertEqual(db.get_account_credentials(email)["registration_password"], "saved-password")
                            if complete:
                                self.assertEqual(db.get_account_by_email(email)["access_token"], "old-token")
                        self.assertTrue(session.closed)

    def test_repeated_registration_steps_never_write_or_finalize_twice(self):
        for step, state in (
            ("otp", {"page": {"type": "email_otp_verification"}, "continue_url": "/email-verification"}),
            ("profile", {"page": {"type": "about_you"}, "continue_url": "/about-you"}),
        ):
            with self.subTest(step=step), self._pipeline(state) as (session, observed):
                if step == "profile":
                    registration.create_account.side_effect = None
                    registration.create_account.return_value = state
                result = self._run()
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "auth_step_unknown")
                self.assertEqual(registration.validate_email_otp.call_count, 1)
                self.assertEqual(registration.create_account.call_count, int(step == "profile"))
                registration._finalize_registration_session.assert_not_called()
                self.assertFalse(observed["saved"])
                self.assertEqual(result["registration"]["credential_persistence"], "saved")
                self.assertTrue(session.closed)

    def test_refreshed_session_and_failed_binding_do_not_hide_account_save_failure(self):
        reauth = _Session()

        def binding_failure(_session, _email, *, on_access_token, **_kwargs):
            on_access_token("refreshed-before-binding-failed")
            raise RuntimeError("enroll fixture failure")

        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}) as (session, _), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration, "BrowserSession", side_effect=[session, reauth]), \
                patch.object(registration, "initialize_server_device"), \
                patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required")), \
                patch.object(registration, "setup_2fa", side_effect=binding_failure), \
                patch.object(registration, "save_account_data", side_effect=OSError("disk full")) as save:
            result = self._run()
        self.assertFalse(result["success"] or result["partial"])
        self.assertEqual(result["error_stage"], "account_persistence")
        self.assertTrue(result["registration"]["authenticated"])
        self.assertFalse(result["registration"]["account_saved"])
        self.assertEqual(save.call_args.kwargs["access_token"], "refreshed-before-binding-failed")
        self.assertFalse(db.get_account_credentials("user@example.com")["complete"])
        self.assertEqual(session.close_count, 1)
        self.assertEqual(reauth.close_count, 1)

    def test_registration_totp_stop_never_starts_child_and_cleanup_keeps_original_error(self):
        stop = job_context.StopRequested("fixture stop")
        with patch.object(registration, "setup_2fa_inline", side_effect=stop), \
                patch.object(registration, "BrowserSession") as factory:
            with self.assertRaises(job_context.StopRequested) as caught:
                registration._setup_registration_totp(_Session(), "fixture@example.test", "token", "password")
        self.assertIs(caught.exception, stop)
        factory.assert_not_called()
        failure = RuntimeError("reauth fixture failure")
        child = _Session()
        with patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required")), \
                patch.object(registration, "BrowserSession", return_value=child), \
                patch.object(registration, "initialize_server_device"), \
                patch.object(registration, "setup_2fa", side_effect=failure), \
                patch.object(registration, "close_browser_session", side_effect=RuntimeError("cleanup failure")) as close:
            with self.assertRaises(RuntimeError) as caught:
                registration._setup_registration_totp(_Session(), "fixture@example.test", "token", "password")
        self.assertIs(caught.exception, failure)
        close.assert_called_once_with(child)

    def test_direct_callback_does_not_submit_profile_or_request_its_proof(self):
        with self._pipeline({
            "page": {"type": "external_url"},
            "continue_url": "https://chatgpt.com/api/auth/callback/openai",
        }) as (session, observed):
            result = registration.run_registration(
                "user@example.com", "Test User", "1995-01-01", otp_code="123456",
            )
        self.assertTrue(result["success"])
        self.assertTrue(observed["saved"])
        self.assertFalse(observed["created"])
        self.assertTrue(session.closed)
        batch = self.root / "batch"
        self.assertEqual(
            {path.name for path in batch.iterdir()},
            {"注册成功的邮箱.txt", "注册成功的token.txt", "注册成功整行.txt", "注册成功账号.json"},
        )
        self.assertEqual((batch / "注册成功的邮箱.txt").read_text(encoding="utf-8").splitlines(), ["user@example.com"])
        self.assertEqual((batch / "注册成功的token.txt").read_text(encoding="utf-8").splitlines(), ["test-access"])
        archived = json.loads((batch / "注册成功账号.json").read_text(encoding="utf-8"))[0]
        self.assertEqual(archived["email"], "user@example.com")
        self.assertEqual(archived["access_token"], "test-access")

    def test_profile_branch_submits_once_after_validation_without_an_extra_navigation(self):
        with self._pipeline({
            "page": {"type": "about_you"}, "continue_url": "/about-you",
        }) as (session, observed):
            result = registration.run_registration(
                "user@example.com", "Test User", "1995-01-01", otp_code="123456",
            )
        self.assertTrue(result["success"])
        self.assertTrue(observed["created"])
        self.assertTrue(observed["saved"])
        self.assertTrue(session.closed)

    def test_registration_callback_uses_root_referer_and_preserves_branch_headers(self):
        finalize = registration._finalize_registration_session
        high_entropy_keys = {
            "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version", "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-model",
        }
        for kind in ("new_password", "existing"):
            email = f"callback-{kind}@example.test"
            session_info = {
                "accessToken": "test-access", "user": {"id": "test-user", "email": email},
                "account": {"id": "test-account", "planType": "free"}, "expires": "2030-01-01T00:00:00Z",
            }
            new_account = kind != "existing"
            otp_result = ({"page": {"type": "about_you"}, "continue_url": "/about-you"}
                          if new_account else
                          {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            with self.subTest(kind=kind), self._pipeline(
                otp_result, kind=kind, step="password" if new_account else "otp", email=email,
            ) as (session, _), patch.object(
                registration, "_finalize_registration_session", finalize,
            ), patch.object(registration, "get_registration_state", return_value={
                "kind": kind, "step": "password" if new_account else "otp",
                "page": {"type": "signup_password" if new_account else "email_otp"},
                "continue_url": "https://auth.openai.com/create-account/password" if new_account
                else "https://auth.openai.com/email-verification",
            }), patch.object(registration, "wait_for_otp", return_value="654321"), patch.object(session, "get", side_effect=[
                SimpleNamespace(url="https://chatgpt.com/api/auth/callback/openai", status_code=302,
                                headers={"Location": "/"}),
                SimpleNamespace(url="https://chatgpt.com/", status_code=200, headers={}),
                SimpleNamespace(url="https://chatgpt.com/api/auth/session", status_code=200, headers={},
                                json=lambda: session_info, raise_for_status=lambda: None),
            ]) as requests_sent:
                result = registration.run_registration(email, "Test User", "1995-01-01", otp_code="123456")

            self.assertTrue(result["success"], msg=result)
            self.assertEqual([request.args[0] for request in requests_sent.call_args_list], [
                "https://chatgpt.com/api/auth/callback/openai", "https://chatgpt.com/",
                "https://chatgpt.com/api/auth/session",
            ])
            for index, request in enumerate(requests_sent.call_args_list):
                headers = {key.lower(): value for key, value in request.kwargs["headers"].items()}
                self.assertTrue(high_entropy_keys.issubset(headers))
                self.assertNotIn("content-type", headers)
                if index < 2:
                    self.assertEqual(headers["referer"], "https://auth.openai.com/")
                    self.assertEqual(headers.get("sec-fetch-user"), "?1" if new_account or index == 0 else None)
                    self.assertEqual(headers["sec-fetch-site"], "cross-site")
                    self.assertEqual(headers["priority"], "u=0, i")
                    self.assertFalse(request.kwargs["allow_redirects"])
                else:
                    self.assertNotIn("sec-fetch-user", headers)
                    self.assertEqual(headers["referer"], "https://chatgpt.com/")
                    self.assertEqual(headers["sec-fetch-site"], "same-origin")
                    self.assertEqual(headers["priority"], "u=1, i")
            self.assertEqual(db.get_account_by_email(email)["access_token"], session_info["accessToken"])

    def test_sdk_failure_preserves_its_stage_and_prevents_password_submission(self):
        from core.openai.auth.sentinel_runner import SentinelSDKError
        with self._pipeline({}) as (session, observed), patch.object(
            registration, "request_sentinel_token",
            side_effect=SentinelSDKError("SDK collection failed", "sdk_exec_failed", "requirements"),
        ), patch.object(registration, "register_user") as submit:
            result = registration.run_registration(
                "user@example.com", "Test User", "1995-01-01", otp_code="123456",
            )
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "sdk_exec_failed")
        self.assertEqual(result["error_stage"], "requirements")
        submit.assert_not_called()
        self.assertFalse(observed["saved"])
        self.assertTrue(session.closed)

    def test_constructor_failure_reaches_task_error_without_attempting_authentication(self):
        class InitializationFailure(RuntimeError):
            category = "geo_incomplete"
            stage = "validate"

        with patch.object(registration, "_prepare_persisted_email_registration", return_value=False), patch.object(
            registration, "BrowserSession", side_effect=InitializationFailure("地域信息不完整")
        ), patch.object(registration, "settle_email_on_failure", return_value=False), patch.object(
            registration, "signin_openai", side_effect=AssertionError("must not authenticate")
        ):
            result = registration.run_registration("user@example.com", "Test User", "1995-01-01")
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "geo_incomplete")
        self.assertEqual(result["error_stage"], "validate")

    def test_unknown_landing_stops_before_credentials_or_business_requests(self):
        email = "user@example.com"
        db.save_registration_password(email, "saved-password")
        before = db.get_account_by_email(email)
        with self._pipeline({}) as (session, observed), \
                patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1), \
                patch.object(registration, "follow_authorize", return_value="https://auth.example.test/unclassified"), \
                patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                patch.object(db, "get_account_credentials") as lookup, \
                patch.object(registration, "run_auth_flow") as login, \
                patch.object(registration, "fetch_client_auth_session_dump") as dump, \
                patch.object(session, "post") as post:
            session.registration_authorize_state = {
                "status": 200, "page": {"type": "login_password", "continue_url": "/log-in/password"},
            }
            result = self._run()
            registration.register_user.assert_not_called()
            registration.navigate_email_otp_send.assert_not_called()
            registration.validate_email_otp.assert_not_called()
            registration._finalize_registration_session.assert_not_called()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "authorize_landing_unknown")
        self.assertEqual(result["error_stage"], "classification")
        self.assertEqual(result["registration"]["account_kind"], "unknown")
        self.assertEqual(result["failure_category"], "unknown")
        self.assertEqual(db.get_account_by_email(email), before)
        self.assertEqual(observed["flows"], [])
        self.assertFalse(observed["created"] or observed["saved"])
        lookup.assert_not_called()
        login.assert_not_called()
        dump.assert_not_called()
        post.assert_not_called()
        self.assertTrue(session.closed)

    def test_email_otp_sentinel_failure_stops_before_validation(self):
        from core.openai.auth.openai_auth import SentinelRequestError

        error = SentinelRequestError("Sentinel challenge 请求失败（Timeout，HTTP=None）", "sentinel_network_failed")
        with self._pipeline({
            "page": {"type": "external_url"},
            "continue_url": "https://chatgpt.com/api/auth/callback/openai",
        }) as (session, observed):
            def fail_sentinel(current_session, flow):
                observed["flows"].append(flow)
                if flow == "email_otp_validate":
                    raise error
                return {
                    "token": "challenge", "_sentinel_flow": flow,
                    "_sentinel_device_id": current_session.device_id,
                    "_sentinel_header": json.dumps({
                        "p": "proof", "c": "challenge",
                        "id": current_session.device_id, "flow": flow,
                    }),
                    "_sentinel_so_header": None,
                }

            with patch.object(registration._protocol_cfg, "SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE", True), \
                    patch.object(registration, "request_sentinel_token", side_effect=fail_sentinel), \
                    patch.object(registration, "validate_email_otp") as validate:
                result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "sentinel_network_failed")
        self.assertEqual(result["error_stage"], "sentinel_challenge")
        self.assertEqual(observed["flows"], ["username_password_create", "email_otp_validate"])
        validate.assert_not_called()
        self.assertFalse(observed["saved"])
        self.assertTrue(session.closed)

    def test_profile_sentinel_failure_stops_before_create_account(self):
        from core.openai.auth.openai_auth import SentinelRequestError

        error = SentinelRequestError("Sentinel challenge 响应缺少有效 token", "sentinel_challenge_failed")
        otp_result = {
            "page": {"type": "about_you"},
            "continue_url": "https://auth.openai.com/about-you",
        }

        def request_sentinel(current_session, flow):
            observed["flows"].append(flow)
            if flow == "oauth_create_account":
                raise error
            return {
                "token": "challenge", "_sentinel_flow": flow,
                "_sentinel_device_id": current_session.device_id,
                "_sentinel_header": json.dumps({
                    "p": "proof", "c": "challenge",
                    "id": current_session.device_id, "flow": flow,
                }),
                "_sentinel_so_header": None,
            }

        with self._pipeline(otp_result) as (session, observed), \
                patch.object(registration, "request_sentinel_token", side_effect=request_sentinel), \
                patch.object(registration, "create_account") as create:
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "sentinel_challenge_failed")
        self.assertEqual(result["error_stage"], "sentinel_challenge")
        self.assertEqual(observed["flows"], ["username_password_create", "oauth_create_account"])
        create.assert_not_called()
        self.assertFalse(observed["saved"])
        self.assertTrue(session.closed)

    def test_sentinel_failure_task_log_has_safe_reason_stage_and_category(self):
        from core.openai.auth.openai_auth import SentinelRequestError

        secrets = (
            "sentinel-token-fixture", "sentinel-so-fixture", "challenge-fixture",
            "cookie-fixture", "otp-fixture", "device-fixture",
            "proxy-user-fixture:proxy-pass-fixture@proxy.example",
        )
        error = SentinelRequestError(
            "sensitive " + " ".join(secrets), "sentinel_network_failed",
        )
        job = db.create_job(email_source="manual", email="user@example.com")

        with self._pipeline({}), \
                patch.object(registration_service, "_prepare_registration_args",
                    return_value=("user@example.com", "Test User", "1995-01-01")), \
                patch.object(registration, "request_sentinel_token", side_effect=error):
            registration_service._run_one_job(job["id"], job["log_file"])

        stored_job = db.get_job(job["id"])
        task_log = registration_service.read_job_log(job["id"])
        self.assertEqual(stored_job["status"], "failed")
        self.assertEqual(stored_job["error_code"], "sentinel_network_failed")
        self.assertEqual(stored_job["error_stage"], "sentinel_challenge")
        self.assertIn("Sentinel flow 执行失败", stored_job["error_message"])
        self.assertIn("stage=sentinel_challenge", task_log)
        self.assertIn("error_code=sentinel_network_failed", task_log)
        self.assertIn("reason=Sentinel flow 执行失败", task_log)
        for secret in secrets:
            self.assertNotIn(secret, task_log)
            self.assertNotIn(secret, stored_job["error_message"])

    def test_http_failure_diagnostics_keep_status_and_path_without_sensitive_values(self):
        response = requests.Response()
        response.status_code = 502
        response.url = "https://private-user:private-pass@auth.openai.com/authorize?auth_page=private-ap#private-fragment"
        try:
            raise ValueError("private-cookie private-otp")
        except ValueError as cause:
            error = requests.HTTPError(response.url, response=response)
            error.__cause__ = cause
        job = db.create_job(email_source="manual", email="user@example.com")
        with self._pipeline({}), patch.object(registration, "get_csrf_token", side_effect=error):
            self._run_one_job(job["id"], "safe-http-error")
        stored = db.get_job(job["id"])
        log = (self.root / "safe-http-error.log").read_text(encoding="utf8")
        for output in (stored["error_message"], log):
            for fragment in ("HTTPError", "status=502", "auth.openai.com/authorize", "ValueError"):
                self.assertIn(fragment, output)
            self.assertNotIn("private-", output)

    def test_log_in_landing_sends_otp_before_validation(self):
        events = []

        def send_otp(*_args, **_kwargs):
            events.append("send")

        def validate(*_args, **_kwargs):
            self.assertEqual(events, ["send"])
            return {
                "page": {"type": "external_url"},
                "continue_url": "https://chatgpt.com/api/auth/callback/openai",
            }

        with self._pipeline({}) as (session, _), \
                patch.object(registration, "follow_authorize", return_value="https://auth.openai.com/log-in"), \
                patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                patch.object(openai_auth, "send_email_otp", side_effect=send_otp) as send, \
                patch.object(registration, "validate_email_otp", side_effect=validate) as validate_otp, \
                patch.object(registration, "register_user") as register:
            result = self._run()

        self.assertTrue(result["success"])
        send.assert_called_once_with(
            session,
            referer="https://auth.openai.com/create-account/password",
            include_high_entropy=True,
        )
        validate_otp.assert_called_once_with(
            session, "123456", None, None,
            referer="https://auth.openai.com/", include_high_entropy=True,
        )
        register.assert_not_called()
        self.assertTrue(session.closed)

    def _run(self):
        return registration.run_registration(
            "user@example.com", "Test User", "1995-01-01", otp_code="123456",
        )

    def test_password_is_logged_before_submission_and_survives_later_otp_failure(self):
        def submit(*args, **_kwargs):
            self.assertIn("Test-only-password!", "\n".join(captured.output))
            return {"continue_url": "/api/accounts/email-otp/send"}

        def send(*args, include_high_entropy=False):
            credentials = db.get_account_credentials("user@example.com")
            self.assertEqual(credentials["registration_password"], "Test-only-password!")
            self.assertFalse(credentials["complete"])
            self.assertEqual(db.count_accounts(), 0)
            raise TimeoutError("OTP delivery failed")

        with self._pipeline({}) as (session, _), self.assertLogs(registration.logger, level="INFO") as captured, \
                patch.object(registration, "register_user", side_effect=submit), \
                patch.object(registration, "navigate_email_otp_send", side_effect=send):
            result = self._run()
        self.assertFalse(result["success"])
        self.assertTrue(result["registration"]["password_effective"])
        self.assertEqual(result["registration"]["credential_persistence"], "saved")
        self.assertEqual(result["error_stage"], "otp")
        self.assertFalse(result["registration"]["authenticated"])
        self.assertEqual(db.get_account_credentials("user@example.com")["account_id"], result["account_id"])
        self.assertTrue(session.closed)

    def test_confirmed_password_survives_profile_submission_failure(self):
        with self._pipeline({"page": {"type": "about_you"}, "continue_url": "/about-you"}), \
                patch.object(registration, "create_account", side_effect=requests.HTTPError("HTTP 500")):
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_stage"], "profile")
        creds = db.get_account_credentials("user@example.com")
        self.assertEqual(creds["registration_password"], "Test-only-password!")
        self.assertFalse(creds["complete"])

    def test_password_persistence_failure_stops_all_later_authentication(self):
        with self._pipeline({}) as (session, _), \
                patch.object(db, "save_registration_password", side_effect=OSError("disk full")), \
                patch.object(registration, "navigate_email_otp_send") as send, \
                patch.object(registration, "validate_email_otp") as validate, \
                patch.object(registration, "setup_2fa") as enroll:
            result = self._run()
        self.assertEqual(result["error_stage"], "credential_persistence")
        self.assertTrue(result["registration"]["password_effective"])
        self.assertEqual(result["registration"]["credential_persistence"], "failed")
        self.assertFalse(result["registration"]["authenticated"])
        send.assert_not_called()
        validate.assert_not_called()
        enroll.assert_not_called()
        self.assertTrue(session.closed)

    def test_candidate_save_failure_prevents_submitting_password(self):
        with self._pipeline({}), patch.object(
            db, "_save_accounts_backend_only", side_effect=OSError("disk full"),
        ), patch.object(registration, "register_user") as register:
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "credential_write_failed")
        self.assertEqual(result["registration"]["password_state"], "not_attempted")
        register.assert_not_called()

    def test_uncertain_submission_keeps_candidate_for_next_login(self):
        with self._pipeline({}) as (session, _), \
                patch.object(registration, "register_user", side_effect=TimeoutError("connection lost")), \
                patch.object(openai_auth, "request_login_otp") as fallback:
            result = self._run()
        self.assertFalse(result["success"])
        self.assertEqual(result["registration"]["password_state"], "submission_unknown")
        self.assertFalse(result["registration"]["password_effective"])
        credentials = db.get_account_credentials("user@example.com")
        self.assertEqual(credentials["registration_password_candidate"], "Test-only-password!")
        self.assertFalse(credentials["registration_password"])
        self.assertFalse(credentials["complete"])
        fallback.assert_not_called()
        self.assertTrue(session.closed)

        with self._pipeline({}, kind="existing") as (session, _), patch.object(
            openai_auth, "verify_login_password",
            return_value={"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
        ) as verify:
            retry = self._run()

        self.assertTrue(retry["success"], retry.get("error"))
        verify.assert_called_once_with(
            session, "Test-only-password!", header_profile=HeaderProfile.STANDARD, include_high_entropy=True,
        )
        credentials = db.get_account_credentials("user@example.com")
        self.assertEqual(credentials["registration_password"], "Test-only-password!")
        self.assertFalse(credentials["registration_password_candidate"])

    def test_existing_dump_result_never_submits_password_or_profile(self):
        with self._pipeline({
            "continue_url": "https://chatgpt.com/api/auth/callback/openai",
        }) as (session, _), \
                patch.object(registration, "follow_authorize", return_value="https://auth.openai.com/email-verification"), \
                patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                patch.object(registration, "fetch_client_auth_session_dump", return_value={
                    "email_verification_mode": "passwordless_login",
                }) as dump, \
                patch.object(registration, "register_user") as password, \
                patch.object(registration, "create_account") as profile:
            result = self._run()
        self.assertTrue(result["success"])
        dump.assert_called_once_with(session, include_high_entropy=True)
        password.assert_not_called()
        profile.assert_not_called()
        self.assertTrue(session.closed)

    def test_existing_password_login_preserves_original_identity_and_credentials(self):
        original_id = db.insert_account(email="user@example.com", access_token="old-token",
            totp_secret="JBSWY3DPEHPK3PXP", extra={"registration_password": "stored-password", "note": "keep"})
        with self._pipeline({}, kind="existing") as (session, _), \
                patch.object(registration, "follow_authorize", return_value="https://auth.openai.com/log-in/password"), \
                patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                patch.object(openai_auth, "verify_login_password", return_value={
                    "continue_url": "https://chatgpt.com/api/auth/callback/openai"}) as verify, \
                patch.object(registration, "register_user") as create:
            result = self._run()
        self.assertTrue(result["success"])
        self.assertEqual(result["account_id"], original_id)
        self.assertEqual(result["registration"]["password_state"], "verified")
        verify.assert_called_once_with(
            session, "stored-password",
            header_profile=HeaderProfile.STANDARD, include_high_entropy=True,
        )
        row = db.get_account_by_email("user@example.com")
        self.assertEqual(row["access_token"], "test-access")
        self.assertEqual(json.loads(row["extra_json"])["note"], "keep")
        credentials = db.get_account_credentials("user@example.com")
        self.assertEqual(credentials["registration_password"], "stored-password")
        self.assertEqual(credentials["totp_secret"], "JBSWY3DPEHPK3PXP")
        create.assert_not_called()
        self.assertTrue(session.closed)


    def test_existing_password_deactivated_error_skips_otp_and_preserves_account(self):
        original_id = db.insert_account(
            email="user@example.com", access_token="old-token",
            extra={"registration_password": "stored-password"},
        )
        error = registration.AccountUnusableError(
            "account_deactivated", error_code="account_deactivated",
        )
        with self._pipeline({}, kind="existing") as (session, _), \
                patch.object(openai_auth, "verify_login_password", side_effect=error) as verify, \
                patch.object(openai_auth, "request_login_otp") as otp, \
                patch.object(registration, "_finalize_registration_session") as callback, \
                patch.object(registration, "settle_email_on_failure") as release:
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "account_deactivated")
        self.assertEqual(result["error_stage"], "password")
        verify.assert_called_once_with(
            session, "stored-password",
            header_profile=HeaderProfile.STANDARD, include_high_entropy=True,
        )
        otp.assert_not_called()
        callback.assert_not_called()
        release.assert_not_called()
        self.assertEqual(db.get_account_by_email("user@example.com")["id"], original_id)
        self.assertEqual(db.get_account_by_email("user@example.com")["access_token"], "old-token")

    def test_existing_mfa_deactivated_error_skips_callback_and_preserves_account(self):
        original_id = db.insert_account(
            email="user@example.com", access_token="old-token", totp_secret="secret-placeholder",
            extra={"registration_password": "stored-password"},
        )
        error = registration.AccountUnusableError(
            "account_deactivated", error_code="account_deactivated",
        )
        mfa_state = {
            "page": {"type": "mfa_challenge", "payload": {"factor_id": "factor-placeholder"}},
            "continue_url": "https://auth.openai.com/mfa-challenge/factor-placeholder",
        }
        with self._pipeline({}, kind="existing") as (session, _), \
                patch.object(openai_auth, "verify_login_password", return_value=mfa_state), \
                patch.object(openai_auth, "verify_login_totp", side_effect=error) as verify, \
                patch.object(openai_auth, "request_login_otp") as otp, \
                patch.object(registration, "_finalize_registration_session") as callback, \
                patch.object(registration, "settle_email_on_failure") as release:
            result = self._run()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "account_deactivated")
        self.assertEqual(result["error_stage"], "totp")
        verify.assert_called_once_with(
            session, mfa_state, "secret-placeholder",
            header_profile=HeaderProfile.STANDARD, include_high_entropy=True,
        )
        otp.assert_not_called()
        callback.assert_not_called()
        release.assert_not_called()
        self.assertEqual(db.get_account_by_email("user@example.com")["id"], original_id)
        self.assertEqual(db.get_account_by_email("user@example.com")["access_token"], "old-token")
    def test_existing_otp_can_create_local_record_without_inventing_password(self):
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
                kind="existing", step="otp") as (session, _), \
                patch.object(registration, "get_registration_state", return_value={
                    "kind": "existing", "step": "otp", "page": {"type": "email_otp"},
                    "continue_url": "https://auth.openai.com/email-verification"}), \
                patch.object(openai_auth, "verify_login_password") as password:
            result = self._run()
        self.assertTrue(result["success"])
        self.assertTrue(result["registration"]["authenticated"])
        self.assertFalse(db.get_account_credentials("user@example.com")["registration_password"])
        password.assert_not_called()
        self.assertTrue(session.closed)

    def test_existing_workspace_uses_personal_candidate_after_password_otp_or_totp(self):
        finalize = registration._finalize_registration_session
        workspace = {
            "page": {"type": "workspace", "payload": {"workspaces": [
                {"id": "org-first", "kind": "organization"},
                {"id": "personal-target", "kind": "personal"},
                {"id": "personal-target", "kind": "personal"},
            ]}},
        }
        next_url = "https://auth.openai.com/authorize/continue?state=fixture"
        for route in ("password", "otp", "totp"):
            with self.subTest(route=route):
                email = f"workspace-{route}@example.test"
                session_info = {
                    "accessToken": "workspace-at", "user": {"id": "test-user", "email": email},
                    "account": {"planType": "free"}, "expires": "2030-01-01T00:00:00Z",
                }
                if route != "otp":
                    db.insert_account(email=email, access_token="old-token",
                                      totp_secret="JBSWY3DPEHPK3PXP" if route == "totp" else None,
                                      extra={"registration_password": "stored-password"})
                entry = {
                    "kind": "existing",
                    "page": {"type": "email_otp_verification" if route == "otp" else "login_password"},
                    "continue_url": "https://auth.openai.com/email-verification" if route == "otp"
                    else "https://auth.openai.com/log-in/password",
                }
                password_result = workspace if route == "password" else {
                    "page": {"type": "mfa_challenge", "payload": {"factor_id": "fixture-factor"}},
                }
                document_id = ""

                def follow_authorize(current_session, *_args, **_kwargs):
                    nonlocal document_id
                    current_session.auth_page = "current-auth-page"
                    document_id = current_session.document_navigation_id
                    return entry["continue_url"]

                with self._pipeline(workspace, kind="existing", email=email) as (session, _), \
                        patch.object(registration, "follow_authorize", side_effect=follow_authorize), \
                        patch.object(registration, "get_registration_state", return_value=entry), \
                        patch.object(openai_auth, "verify_login_password", return_value=password_result), \
                        patch.object(openai_auth, "verify_login_totp", return_value=workspace), \
                        patch.object(openai_auth, "request_sentinel_token", side_effect=registration.request_sentinel_token), \
                        patch.object(registration, "_finalize_registration_session", finalize):
                    session.oai_session_id = "fixture-session"
                    session.datadog_trace_id = "1"
                    session.datadog_parent_id = "2"
                    session.get = Mock(side_effect=[
                        SimpleNamespace(status_code=302, headers={
                            "Location": "https://chatgpt.com/api/auth/callback/openai",
                        }),
                        SimpleNamespace(status_code=302, headers={"Location": "/"}),
                        SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
                        SimpleNamespace(status_code=200, headers={}, json=lambda: session_info,
                                        raise_for_status=lambda: None),
                    ])
                    session.post = Mock(return_value=SimpleNamespace(
                        status_code=200, headers={}, json=lambda: {"continue_url": next_url},
                    ))
                    result = registration.run_registration(email, "Test User", "1995-01-01", otp_code="123456")

                self.assertTrue(result["success"], result)
                self.assertEqual(db.get_account_by_email(email)["access_token"], "workspace-at")
                session.post.assert_called_once()
                request = session.post.call_args
                self.assertEqual(request.args[0], "https://auth.openai.com/api/accounts/workspace/select")
                self.assertEqual(json.loads(request.kwargs["data"]), {"workspace_id": "personal-target"})
                headers = request.kwargs["headers"]
                self.assertEqual(headers["openai-auth-page"], "current-auth-page")
                self.assertEqual(headers["x-openai-document-navigation-id"], document_id)
                self.assertEqual(headers["priority"], "u=1, i")
                self.assertTrue({
                    "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
                    "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
                }.isdisjoint({name.lower() for name in headers}))
                self.assertTrue({"sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform"}.issubset(headers))
                self.assertEqual(json.loads(headers["openai-sentinel-token"])["flow"], "authorize_continue")
                self.assertEqual([request.args[0] for request in session.get.call_args_list], [
                    next_url, "https://chatgpt.com/api/auth/callback/openai", "https://chatgpt.com/",
                    "https://chatgpt.com/api/auth/session",
                ])
                for index, request in enumerate(session.get.call_args_list):
                    self.assertEqual(request.kwargs["headers"]["referer"], "https://auth.openai.com/"
                                     if index < 3 else "https://chatgpt.com/")

    def test_existing_workspace_failure_never_starts_callback_or_saves_account(self):
        cases = [
            ([{"id": "org-only", "kind": "organization"}], "", 200, {"continue_url": "https://chatgpt.com/"}),
            ([{"id": "one", "kind": "personal"}, {"id": "two", "kind": "personal"}], "", 200, {}),
            ([{"id": "", "kind": "personal"}], "", 200, {}),
            ([{"id": "one", "kind": "personal"}], "https://chatgpt.com/callback", 200, {}),
            ([{"id": "one", "kind": "personal"}], "", 502, {}),
            ([{"id": "one", "kind": "personal"}], "", 200, {}),
            ([{"id": "one", "kind": "personal"}], "", 200, {"continue_url": "https://auth.openai.com/about-you"}),
        ]
        for candidates, url, status, reply in cases:
            with self.subTest(candidates=candidates, url=url, status=status, reply=reply):
                state = {"page": {"type": "workspace", "payload": {"workspaces": candidates}}, "continue_url": url}
                with self._pipeline(state, kind="existing") as (session, _), \
                        patch.object(registration, "get_registration_state", return_value={
                            "kind": "existing", "page": {"type": "email_otp_verification"},
                        }), \
                        patch.object(openai_auth, "request_sentinel_token", side_effect=registration.request_sentinel_token), \
                        patch.object(registration, "_finalize_registration_session") as finalize:
                    session.auth_page = "current-auth-page"
                    session.oai_session_id = "fixture-session"
                    session.datadog_trace_id = "1"
                    session.datadog_parent_id = "2"
                    session.post = Mock(return_value=SimpleNamespace(
                        status_code=status, headers={}, json=lambda: reply,
                    ))
                    result = self._run()
                self.assertFalse(result["success"])
                self.assertFalse(result["registration"]["authenticated"])
                self.assertFalse(result["registration"]["account_saved"])
                finalize.assert_not_called()
                self.assertIsNone(db.get_account_by_email("user@example.com"))

    def test_login_callback_workspace_requires_typed_personal_cookie_for_both_entries(self):
        finalize = registration._finalize_registration_session
        for entry in ("registration", "reauth"):
            for typed in (False, True):
                with self.subTest(entry=entry, typed=typed), self._pipeline({}) as (session, _), \
                        patch.object(openai_auth, "request_sentinel_token", side_effect=registration.request_sentinel_token), \
                        patch.object(account_export, "human_delay"):
                    candidates = [{"id": "org-first", "kind": "organization"},
                                  {"id": "personal-second", **({"kind": "personal"} if typed else {})}]
                    payload = base64.urlsafe_b64encode(json.dumps({"workspaces": candidates}).encode()).decode().rstrip("=")
                    session.session = SimpleNamespace(cookies={"oai-client-auth-session": f"{payload}.sig.sig"})
                    session.oai_session_id = "fixture-session"
                    session.datadog_trace_id = "1"
                    session.datadog_parent_id = "2"
                    session.get = Mock(side_effect=[
                        SimpleNamespace(status_code=200, headers={}, url="https://auth.openai.com/workspace", text=""),
                        SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/api/auth/callback/openai"),
                        SimpleNamespace(status_code=200, headers={}, raise_for_status=lambda: None,
                                        json=lambda: {"accessToken": "personal-session-at"}),
                    ])
                    session.post = Mock(return_value=SimpleNamespace(
                        status_code=200, headers={},
                        json=lambda: {"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
                    ))

                    def complete():
                        if entry == "registration":
                            return finalize(session, "https://auth.openai.com/workspace", "user@example.com",
                                            include_high_entropy=True, personal_workspace=True)
                        return account_export.complete_auth_session(
                            session, "https://auth.openai.com/workspace", referer="https://auth.openai.com/email-verification",
                            personal_workspace=True,
                        )

                    if typed:
                        info, token = complete()
                        self.assertEqual(info["accessToken"], token)
                        self.assertEqual(token, "personal-session-at")
                        self.assertEqual(json.loads(session.post.call_args.kwargs["data"]),
                                         {"workspace_id": "personal-second"})
                        self.assertEqual(session.get.call_args_list[-1].args[0], "https://chatgpt.com/api/auth/session")
                        self.assertEqual([request.args[0] for request in session.get.call_args_list], [
                            "https://auth.openai.com/workspace", "https://chatgpt.com/api/auth/callback/openai",
                            "https://chatgpt.com/api/auth/session",
                        ])
                        self.assertEqual(session.post.call_args.kwargs["headers"]["referer"],
                                         "https://auth.openai.com/workspace")
                        high_entropy_keys = {
                            "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
                            "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
                        }
                        selection_headers = session.post.call_args.kwargs["headers"]
                        self.assertTrue(high_entropy_keys.isdisjoint({name.lower() for name in selection_headers}))
                        callback_referer = ("https://auth.openai.com/" if entry == "registration"
                                            else "https://auth.openai.com/email-verification")
                        for index, request in enumerate(session.get.call_args_list):
                            headers = request.kwargs["headers"]
                            self.assertEqual(headers["referer"], callback_referer
                                             if index < 2 else "https://chatgpt.com/")
                            self.assertEqual(high_entropy_keys.issubset(headers), entry == "registration")
                            if entry == "reauth":
                                self.assertTrue(high_entropy_keys.isdisjoint(headers))
                    else:
                        with self.assertRaises(ValueError):
                            complete()
                        session.post.assert_not_called()
                        self.assertEqual(session.get.call_count, 1)

    def test_new_and_approved_profile_continuation_keep_generic_workspace_callback(self):
        finalize = registration._finalize_registration_session
        cookie_payload = base64.urlsafe_b64encode(json.dumps({
            "workspaces": [{"id": "untyped-profile-workspace"}],
        }).encode()).decode().rstrip("=")
        for kind, mode in (("new_password", ""),
                           ("existing", "post_signup"), ("existing", "onboarding")):
            email = f"profile-workspace-{kind}-{mode}@example.test"
            session_info = {"accessToken": "profile-at", "user": {"id": "test-user", "email": email},
                            "account": {"planType": "free"}, "expires": "2030-01-01T00:00:00Z"}
            with self.subTest(kind=kind, mode=mode), self._pipeline({
                "page": {"type": "about_you"}, "continue_url": "/about-you",
            }, kind=kind, email=email) as (session, _), patch.object(registration, "create_account", return_value={
                "continue_url": "https://auth.openai.com/authorize/continue",
            }), patch.object(registration, "_finalize_registration_session", finalize), \
                    patch.object(registration, "wait_for_otp", return_value="654321"), \
                    patch.object(session, "get", side_effect=[
                        SimpleNamespace(status_code=302, headers={"Location": "/workspace"},
                                        url="https://auth.openai.com/authorize/continue"),
                        SimpleNamespace(status_code=200, headers={}, url="https://auth.openai.com/workspace", text=""),
                        SimpleNamespace(status_code=302, headers={"Location": "/"},
                                        url="https://chatgpt.com/api/auth/callback/openai"),
                        SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
                        SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/api/auth/session",
                                        json=lambda: session_info, raise_for_status=lambda: None),
                    ]) as gets, patch.object(session, "post", return_value=SimpleNamespace(
                        status_code=200, headers={},
                        json=lambda: {"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
                    )) as post:
                session.session = SimpleNamespace(cookies={"oai-client-auth-session": f"{cookie_payload}.sig.sig"})
                if kind == "existing":
                    entry = {"kind": kind, "page": {"type": "email_otp_verification", "payload": {
                        "email_verification_mode": mode,
                    }}, "continue_url": "https://auth.openai.com/email-verification"}
                    with patch.object(registration, "get_registration_state", return_value=entry):
                        result = registration.run_registration(email, "Test User", "1995-01-01", otp_code="123456")
                else:
                    result = registration.run_registration(email, "Test User", "1995-01-01", otp_code="123456")
            self.assertTrue(result["success"], result)
            self.assertEqual(db.get_account_by_email(email)["access_token"], "profile-at")
            self.assertEqual(json.loads(post.call_args.kwargs["data"]), {"workspace_id": "untyped-profile-workspace"})
            self.assertEqual([request.args[0] for request in gets.call_args_list], [
                "https://auth.openai.com/authorize/continue", "https://auth.openai.com/workspace",
                "https://chatgpt.com/api/auth/callback/openai", "https://chatgpt.com/",
                "https://chatgpt.com/api/auth/session",
            ])
            self.assertEqual([request.kwargs["headers"].get("sec-fetch-user") for request in gets.call_args_list],
                             ["?1", "?1" if kind != "existing" else None, None, None, None])
            high_entropy_keys = {
                "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
                "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
            }
            selection_headers = post.call_args.kwargs["headers"]
            self.assertTrue(high_entropy_keys.isdisjoint(selection_headers))
            self.assertEqual(selection_headers["referer"], "https://auth.openai.com/workspace")
            self.assertNotIn("sec-fetch-user", selection_headers)
            for index, request in enumerate(gets.call_args_list):
                self.assertTrue(high_entropy_keys.issubset(request.kwargs["headers"]))
                self.assertEqual(request.kwargs["headers"]["referer"], "https://auth.openai.com/"
                                 if index < 4 else "https://chatgpt.com/")

    def test_existing_profile_transition_is_rejected_without_modification(self):
        db.insert_account(email="user@example.com", access_token="old-token",
            extra={"registration_password": "stored-password"})
        with self._pipeline({}, kind="existing") as (session, _), \
                patch.object(openai_auth, "verify_login_password", return_value={
                    "page": {"type": "about_you"}, "continue_url": "/about-you"}), \
                patch.object(registration, "create_account") as create, \
                patch.object(registration, "settle_email_on_failure") as release:
            result = self._run()
        self.assertEqual(result["error_code"], "existing_profile_unexpected")
        self.assertEqual(db.get_account_by_email("user@example.com")["access_token"], "old-token")
        create.assert_not_called()
        release.assert_not_called()
        self.assertTrue(session.closed)

    def test_callback_failure_is_not_reported_as_authenticated(self):
        finalize = registration._finalize_registration_session
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}), \
                patch.object(registration, "_finalize_registration_session", finalize), \
                patch.object(account_export, "follow_oauth_callback", side_effect=requests.ConnectionError("reset")), \
                patch.object(registration, "settle_email_on_failure") as settle:
            result = self._run()
        self.assertFalse(result["success"])
        self.assertFalse(result["registration"]["authenticated"])
        self.assertEqual(result["registration"]["credential_persistence"], "saved")
        self.assertFalse(db.get_account_credentials("user@example.com")["complete"])
        self.assertEqual(result["failure_category"], "unknown")
        self.assertFalse(result["retryable_round"])
        settle.assert_not_called()

    def test_finalize_registration_session_does_not_replay_failed_callback(self):
        start = "https://auth.openai.com/authorize/continue"
        target = "https://chatgpt.com/api/auth/callback/openai"
        reset = requests.ConnectionError("connection reset after request")
        redirect = SimpleNamespace(status_code=302, headers={"location": target})
        errors = [reset]
        for status in (403, 502):
            response = requests.Response()
            response.status_code = status
            response.url = target
            if status == 403:
                response.headers["cf-mitigated"] = "challenge"
            errors.append(response)

        for error in errors:
            with self.subTest(error=error):
                session = _Session()
                session.reset_circuit_breaker = Mock(wraps=session.reset_circuit_breaker)
                with patch.object(session, "get", side_effect=[redirect, error]) as get, \
                        patch.object(account_export, "human_delay") as delay, \
                        patch.object(registration.time, "sleep") as sleep:
                    with self.assertRaisesRegex(RuntimeError, "OAuth 回调失败") as caught:
                        registration._finalize_registration_session(session, start, "user@example.com")
                cause = caught.exception.__cause__
                if error is reset:
                    self.assertIs(cause, reset)
                else:
                    self.assertIsInstance(cause, requests.HTTPError)
                    self.assertIs(cause.response, error)
                self.assertEqual(registration.classify_failure(caught.exception), "unknown")
                self.assertEqual([attempt.args[0] for attempt in get.call_args_list], [start, target])
                session.reset_circuit_breaker.assert_not_called()
                delay.assert_not_called()
                sleep.assert_not_called()

    def test_finalize_registration_session_retries_only_fetch_session_without_replaying_callback(self):
        session = _Session()
        session.reset_circuit_breaker = Mock(wraps=session.reset_circuit_breaker)
        session_info = {
            "accessToken": "final-at",
            "user": {"id": "u1", "email": "user@example.com"},
            "account": {"id": "a1", "planType": "free"},
            "expires": "2030-01-01T00:00:00Z",
        }
        start = "https://chatgpt.com/api/auth/callback/openai"
        session_url = "https://chatgpt.com/api/auth/session"
        unavailable = requests.Response()
        unavailable.status_code = 502
        unavailable.url = session_url
        responses = [
            SimpleNamespace(status_code=200, url="https://chatgpt.com/", headers={}),
            unavailable,
            SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"user": {}}),
            SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: session_info),
        ]
        with patch.object(session, "get", side_effect=responses) as get, \
                patch.object(account_export, "human_delay") as delay, \
                patch.object(registration.time, "sleep") as sleep:
            info, token = registration._finalize_registration_session(session, start, "user@example.com")

        self.assertEqual(info, session_info)
        self.assertEqual(token, "final-at")
        delay.assert_called_once_with("post_auth")
        self.assertEqual([attempt.args[0] for attempt in get.call_args_list], [start] + [session_url] * 3)
        for attempt in get.call_args_list[1:]:
            self.assertNotIn("content-type", {key.lower() for key in attempt.kwargs["headers"]})
        self.assertEqual(session.reset_circuit_breaker.call_count, 2)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1.0, 2.0])

    def test_finalize_registration_session_non_retryable_and_exhaustion_boundaries(self):
        session = _Session()
        session.reset_circuit_breaker = Mock(wraps=session.reset_circuit_breaker)

        # 空 continue_url 立即失败且不重试。
        with patch.object(account_export, "follow_oauth_callback") as callback, \
                patch.object(registration.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "缺少 continue_url"):
                registration._finalize_registration_session(session, "   ", "user@example.com")
        callback.assert_not_called()
        sleep.assert_not_called()

        # 阶段 1 直接传播停止、重定向超限和输入错误。
        for exc in (TooManyRedirects("too many"), job_context.StopRequested("stop-1"), ValueError("bad URL")):
            with self.subTest(stage=1, exc=type(exc).__name__), \
                    patch.object(account_export, "follow_oauth_callback", side_effect=exc) as cb, \
                    patch.object(registration.time, "sleep") as sleep:
                session.reset_circuit_breaker.reset_mock()
                with self.assertRaises(type(exc)):
                    registration._finalize_registration_session(
                        session, "https://auth.openai.com/authorize/continue", "user@example.com",
                    )
                cb.assert_called_once()
                sleep.assert_not_called()
                session.reset_circuit_breaker.assert_not_called()

        # StopRequested 在 post_auth 阶段立即穿透，不进入 fetch_session。
        with patch.object(account_export, "follow_oauth_callback", return_value="https://chatgpt.com/"), \
                patch.object(account_export, "human_delay", side_effect=job_context.StopRequested("stop-delay")), \
                patch.object(account_export, "fetch_session") as fetch:
            with self.assertRaises(job_context.StopRequested):
                registration._finalize_registration_session(
                    session, "https://auth.openai.com/authorize/continue", "user@example.com",
                )
        fetch.assert_not_called()

        # StopRequested / TooManyRedirects 在阶段 2 立即抛出且不重放回调。
        for exc in (job_context.StopRequested("stop-2"), TooManyRedirects("session redirects")):
            with self.subTest(stage=2, exc=type(exc).__name__), \
                    patch.object(account_export, "follow_oauth_callback", return_value="https://chatgpt.com/") as cb, \
                    patch.object(account_export, "human_delay"), \
                    patch.object(account_export, "fetch_session", side_effect=exc) as fetch, \
                    patch.object(registration.time, "sleep") as sleep:
                session.reset_circuit_breaker.reset_mock()
                with self.assertRaises(type(exc)):
                    registration._finalize_registration_session(
                        session, "https://auth.openai.com/authorize/continue", "user@example.com",
                    )
                cb.assert_called_once()
                fetch.assert_called_once()
                sleep.assert_not_called()
                session.reset_circuit_breaker.assert_not_called()

        # 阶段 2 耗尽仍保持既有异常语义，且不重放回调。
        with patch.object(account_export, "follow_oauth_callback", return_value="https://chatgpt.com/") as cb, \
                patch.object(account_export, "human_delay"), \
                patch.object(account_export, "fetch_session", side_effect=TimeoutError("still down")) as fetch, \
                patch.object(registration.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "拉取 Session Token 重试耗尽") as caught:
                registration._finalize_registration_session(
                    session, "https://auth.openai.com/authorize/continue", "user@example.com",
                )
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)
        cb.assert_called_once()
        self.assertEqual(fetch.call_count, 5)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1.0, 2.0, 4.0, 8.0])

    def test_create_account_missing_continue_url_uses_cookie_workspace_select_or_fails_without_reauth(self):
        payload = base64.urlsafe_b64encode(json.dumps({"workspaces": [{"id": "ws-cookie"}]}).encode()).decode().rstrip("=")
        with self._pipeline({"page": {"type": "about_you"}, "continue_url": "/about-you"}) as (session, _), \
                patch.object(registration, "create_account", return_value={}), \
                patch.object(registration, "_finalize_registration_session", return_value=({
                    "accessToken": "ws-access", "user": {"id": "u1", "email": "user@example.com"},
                    "account": {"planType": "free"}, "expires": "2030-01-01T00:00:00Z",
                }, "ws-access")) as finalize:
            session.oai_session_id = "sess-ws"
            session.datadog_trace_id = "1"
            session.datadog_parent_id = "2"
            session.session = SimpleNamespace(cookies={"oai-client-auth-session": f"{payload}.sig.sig"})
            session.post = Mock(return_value=SimpleNamespace(
                status_code=200,
                headers={},
                json=lambda: {"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ws"},
            ))
            result = self._run()

        self.assertTrue(result["success"], msg=result)
        session.post.assert_called_once()
        self.assertEqual(session.post.call_args.args[0], "https://auth.openai.com/api/accounts/workspace/select")
        self.assertEqual(json.loads(session.post.call_args.kwargs["data"]), {"workspace_id": "ws-cookie"})
        self.assertTrue({
            "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
            "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
        }.isdisjoint(session.post.call_args.kwargs["headers"]))
        self.assertEqual(finalize.call_args.args[1], "https://chatgpt.com/api/auth/callback/openai?code=ws")

        # 无可用 workspace_id 且缺少 continue_url 时按原边界失败；existing 不补 _reauthorize_for_session。
        with self._pipeline({"page": {"type": "about_you"}, "continue_url": "/about-you"}) as (empty_sess, _), \
                patch.object(registration, "create_account", return_value={}):
            empty_sess.session = SimpleNamespace(cookies={})
            empty_sess.post = Mock()
            failed = self._run()
        self.assertFalse(failed["success"])
        self.assertEqual(failed["error_code"], "auth_step_unknown")
        empty_sess.post.assert_not_called()

        finalize = registration._finalize_registration_session
        db.insert_account(
            email="user@example.com", access_token="old-token",
            extra={"registration_password": "stored-password"},
        )
        with self._pipeline({}, kind="existing") as (existing_sess, _), \
                patch.object(registration, "_finalize_registration_session", finalize), \
                patch.object(openai_auth, "verify_login_password", return_value={"page": {"type": "external_url"}}):
            existing_sess.get = Mock()
            existing_failed = self._run()
        self.assertFalse(existing_failed["success"])
        self.assertIn("缺少 continue_url", existing_failed["error"])
        existing_sess.get.assert_not_called()

    def test_codex_failure_does_not_affect_saved_registration(self):
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}), \
                patch.object(codex_oauth, "run_codex_oauth", return_value={"ok": False, "status": "failed"}) as codex:
            result = self._run()
        self.assertTrue(result["success"])
        self.assertTrue(result["registration"]["authenticated"])
        self.assertTrue(result["registration"]["account_saved"])
        self.assertEqual(result["codex"]["status"], "not_started")
        codex.assert_not_called()
        self.assertTrue(db.get_account_credentials("user@example.com")["complete"])

    def test_twofa_only_enrolls_when_server_disabled_and_config_enabled(self):
        def enroll_inline(_session, _token, *, on_pending_secret, include_high_entropy=False):
            self.assertTrue(include_high_entropy)
            secret = "JBSWY3DPEHPK3PXP"
            on_pending_secret(secret)
            return secret

        for server_state, enabled, expected in (
            (True, True, "failed"), (False, False, "disabled_by_config"),
            (False, True, "enabled"), (None, True, "enabled"),
        ):
            with self.subTest(server_state=server_state, config=enabled), \
                    self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}), \
                    patch.object(registration._twofa_cfg, "ENABLE_2FA", enabled), \
                    patch.object(registration, "get_mfa_enabled", return_value=server_state,
                        side_effect=RuntimeError("unknown state") if server_state is None else None) as mfa_query, \
                    patch.object(registration, "setup_2fa_inline", side_effect=enroll_inline) as enroll:
                result = self._run()
            if server_state is True:
                self.assertFalse(result["success"])
            else:
                self.assertTrue(result["success"])
            self.assertEqual(result["registration"]["twofa_status"], expected)
            if enabled:
                mfa_query.assert_called_once()
                self.assertTrue(mfa_query.call_args.kwargs["include_high_entropy"])
            else:
                mfa_query.assert_not_called()
    def test_existing_login_failure_preserves_claim_and_stop_releases_it(self):
        for outcome in ("failure", "stop", "exception"):
            with self.subTest(outcome=outcome):
                address = f"{outcome}@example.com"
                job = self._claimed_job(address)

                def fail_login(*args, **kwargs):
                    if outcome == "stop":
                        job_context.request_stop(job["id"])
                        raise job_context.StopRequested("stopped during existing login")
                    raise TimeoutError("/log-in/password OTP timeout")

                def raise_after_classification(*args, **kwargs):
                    job_context.record_progress({"account_kind": "existing"})
                    raise RuntimeError("/log-in/password authentication failed")

                with self._pipeline({}, kind="existing", step="otp"), \
                        patch.object(registration, "get_registration_state", return_value={
                            "kind": "existing", "step": "otp", "page": {"type": "email_otp"},
                            "continue_url": "https://auth.openai.com/email-verification"}), \
                        patch.object(registration_service, "_prepare_registration_args",
                            return_value=(address, "Test User", "1995-01-01")), \
                        patch.object(registration, "wait_for_otp", return_value="123456"), \
                        patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), \
                        patch.object(registration, "validate_email_otp", side_effect=fail_login), \
                        patch.object(registration, "settle_email_on_failure",
                            wraps=email_provider.settle_email_on_failure) as settle_in_flow, \
                        patch.object(email_provider, "settle_email_on_failure",
                            wraps=email_provider.settle_email_on_failure) as settle_in_provider:
                    if outcome == "exception":
                        with patch.object(registration_service, "run_registration", side_effect=raise_after_classification):
                            registration_service._run_one_job(job["id"], str(self.root / f"{outcome}.log"))
                    else:
                        registration_service._run_one_job(job["id"], str(self.root / f"{outcome}.log"))
                stored_job = db.get_job(job["id"])
                self.assertEqual(stored_job["status"], "stopped" if outcome == "stop" else "failed")
                self.assertEqual(stored_job["registration"]["account_kind"], "existing")
                self.assertEqual(db.get_outlook_by_email(address)["status"], "available" if outcome == "stop" else "registering")
                self.assertIsNone(db.get_account_by_email(address))
                # 两处都未调用：registration_flow 是单轮内部的收口，email_provider 是任务层
                # _release_unconsumed_job_email 实际导入的那一个。
                settle_in_flow.assert_not_called()
                settle_in_provider.assert_not_called()

    def test_new_signup_rejection_ends_job_even_with_otp_route(self):
        response = Mock(status_code=409, text="")
        response.json.return_value = {
            "error": {"code": "registration_disallowed"},
            "page": {"type": "email_otp_verification"},
            "continue_url": "/api/accounts/email-otp/send",
        }
        for landing in ("create-account", "email-verification"):
            with self.subTest(landing=landing):
                address = f"{landing}@example.com"
                job = self._claimed_job(address)
                row = db.get_outlook_by_email(address)
                db._save_outlook([{**row, "network_release_count": 1}])
                with self._pipeline({}) as (session, observed), \
                        patch.object(registration, "follow_authorize", return_value=f"https://auth.openai.com/{landing}"), \
                        patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                        patch.object(registration, "fetch_client_auth_session_dump", return_value={
                            "email_verification_mode": "passwordless_signup",
                        }), \
                        patch.object(registration, "register_user", openai_auth.register_user), \
                        patch.object(session, "post", return_value=response), \
                        patch.object(openai_auth, "request_login_otp") as fallback, \
                        patch.object(registration, "navigate_email_otp_send") as send, \
                        patch.object(registration, "validate_email_otp") as validate:
                    self._run_one_job(job["id"], landing)

                stored = db.get_job(job["id"])
                self.assertEqual(stored["status"], "failed")
                self.assertEqual(stored["failure_category"], "unknown")
                self.assertEqual(stored["registration"]["auth_step"], "password")
                self.assertEqual(stored["registration"]["password_state"], "rejected")
                credentials = db.get_account_credentials(address)
                self.assertEqual(credentials["registration_password_candidate"], "Test-only-password!")
                self.assertFalse(credentials["registration_password"])
                self.assertFalse(credentials["complete"])
                fallback.assert_not_called()
                send.assert_not_called()
                validate.assert_not_called()
                self.assertFalse(observed["created"])
                settled = db.get_outlook_by_email(address)
                self.assertEqual((settled["status"], settled["network_release_count"]), ("failed", 1))

                with self._pipeline({}, email=address), patch.object(
                    registration, "register_user", return_value={
                        "continue_url": "https://chatgpt.com/api/auth/callback/openai",
                    },
                ) as register, patch.object(
                    registration, "generate_registration_password", return_value="different-password",
                ):
                    result = registration.run_registration(address, "Test User", "1995-01-01")
                self.assertTrue(result["success"], result.get("error"))
                self.assertEqual(register.call_args.args[2], "Test-only-password!")
                credentials = db.get_account_credentials(address)
                self.assertEqual(credentials["registration_password"], "Test-only-password!")
                self.assertFalse(credentials["registration_password_candidate"])

    def test_dump_signup_confirms_password_then_uses_supplied_otp(self):
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}), \
                patch.object(registration, "follow_authorize", return_value="https://auth.openai.com/email-verification"), \
                patch.object(registration, "get_registration_state", openai_auth.get_registration_state), \
                patch.object(registration, "fetch_client_auth_session_dump", return_value={
                    "email_verification_mode": "passwordless_signup",
                }), patch.object(registration, "wait_for_otp") as wait:
            result = self._run()
            self.assertEqual(registration.validate_email_otp.call_args.args[1], "123456")
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(result["registration"]["account_kind"], "new_password")
        self.assertEqual(db.get_account_credentials("user@example.com")["registration_password"],
                         "Test-only-password!")
        wait.assert_not_called()

    def test_registration_uses_inline_totp_and_promotes_persisted_secret(self):
        def bind_inline(session, token, *, on_pending_secret, include_high_entropy=False):
            self.assertEqual(session.device_id, "device-for-test")
            self.assertEqual(token, "test-access")
            self.assertTrue(include_high_entropy)
            on_pending_secret("fast-secret")
            return "fast-secret"

        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}) as (session, _), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration, "setup_2fa_inline", side_effect=bind_inline) as fast:
            result = self._run()
        self.assertTrue(result["success"])
        fast.assert_called_once()
        credentials = db.get_account_credentials("user@example.com")
        self.assertEqual(credentials["totp_secret"], "fast-secret")
        self.assertIsNone(credentials["pending_tfa_secret"])
        self.assertTrue(session.closed)

    def test_registration_totp_fallback_uses_independent_session_and_same_proxy(self):
        reauth_session = _Session()
        reauth_session.proxy = "http://proxy.example:8080"
        reauth_session.device_id = ""

        def bind_slow(session, email, *, on_pending_secret, **_kwargs):
            self.assertIs(session, reauth_session)
            self.assertEqual(email, "user@example.com")
            self.assertEqual(session.device_id, "server-device")
            initialize.assert_called_once_with(session)
            on_pending_secret("slow-secret")
            return "slow-secret"

        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}) as (session, _), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration, "BrowserSession", side_effect=[session, reauth_session]) as session_factory, \
                patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("fast path rejected")), \
                patch.object(registration, "initialize_server_device", side_effect=lambda current: setattr(current, "device_id", "server-device")) as initialize, \
                patch.object(registration, "setup_2fa", side_effect=bind_slow):
            session.proxy = reauth_session.proxy
            result = self._run()
        self.assertTrue(result["success"])
        self.assertEqual(session_factory.call_args_list[1].kwargs["proxy"], reauth_session.proxy)
        self.assertTrue(reauth_session.closed)
        credentials = db.get_account_credentials("user@example.com")
        self.assertEqual(credentials["totp_secret"], "slow-secret")
        self.assertIsNone(credentials["pending_tfa_secret"])

    def test_registration_reauth_binds_device_before_signin_and_probe(self):
        original = _Session()
        reauth = _Session()
        reauth.device_id = ""
        events = []

        def trigger(current, _email, *, bind_device_from_csrf=False):
            self.assertFalse(bind_device_from_csrf)
            self.assertEqual(current.device_id, "bound-server-device")
            events.append("signin")
            return "https://auth.openai.com/authorize"

        def probe(current, _email):
            self.assertEqual(current.device_id, "bound-server-device")
            events.append("probe")
            return {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}

        with patch.object(registration, "BrowserSession", return_value=reauth), \
                patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required")), \
                patch.object(reauth, "get", side_effect=lambda *_args, **_kwargs: (
                    events.append("warmup") or SimpleNamespace(raise_for_status=lambda: None)
                )), \
                patch.object(reauth, "get_server_device_id", return_value="bound-server-device"), \
                patch.object(account_export, "_trigger_reauth_with_retry", side_effect=trigger), \
                patch.object(account_export, "_follow_reauth_with_retry"), \
                patch.object(openai_auth, "probe_registration_state", side_effect=probe), \
                patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "fresh-at"}, "fresh-at")), \
                patch.object(openai_auth, "get_mfa_enabled", return_value=False), \
                patch.object(totp_enrollment, "_enroll_totp", return_value=("reauth-secret", "enrollment")), \
                patch.object(totp_enrollment, "_activate_totp"), \
                patch.object(totp_enrollment, "_verify_mfa_after_activation"), \
                patch.object(account_export, "human_delay"), \
                patch.object(totp_enrollment, "human_delay"):
            secret = registration._setup_registration_totp(original, "device@example.test", "old-at", "saved-password")

        self.assertEqual(secret, "reauth-secret")
        self.assertEqual(events, ["warmup", "signin", "probe"])
        self.assertTrue(reauth.closed)

    def test_registration_reauth_device_failure_or_stop_never_starts_signin(self):
        for failure in (RuntimeError("missing server device"), job_context.StopRequested("stop")):
            reauth = _Session()
            with self.subTest(failure=type(failure).__name__), \
                    patch.object(registration, "BrowserSession", return_value=reauth), \
                    patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required")), \
                    patch.object(registration, "initialize_server_device", side_effect=failure), \
                    patch.object(registration, "setup_2fa") as slow:
                with self.assertRaises(type(failure)) as caught:
                    registration._setup_registration_totp(_Session(), "device@example.test", "old-at", "saved-password")
            self.assertIs(caught.exception, failure)
            slow.assert_not_called()
            self.assertTrue(reauth.closed)

    def test_registration_saves_refreshed_at_when_reauth_binding_fails(self):
        reauth = _Session()

        def bind(_session, _email, *, on_access_token, **_kwargs):
            on_access_token("fresh-before-binding-failed")
            raise RuntimeError("enroll failed")

        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}) as (session, _), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration, "BrowserSession", side_effect=[session, reauth]), \
                patch.object(registration, "initialize_server_device"), \
                patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required")), \
                patch.object(registration, "setup_2fa", side_effect=bind):
            result = self._run()
        self.assertTrue(result["partial"])
        self.assertFalse(result["success"])
        self.assertEqual(db.get_account_by_email("user@example.com")["access_token"], "fresh-before-binding-failed")
        self.assertEqual(result["registration"]["twofa_status"], "failed")
        self.assertTrue(reauth.closed)

    def test_pending_secret_persistence_failure_stops_before_slow_path(self):
        session = _Session()
        with patch.object(
            registration, "setup_2fa_inline",
            side_effect=lambda _session, _token, *, on_pending_secret, **_kwargs: on_pending_secret("pending-secret"),
        ), patch.object(
            db, "save_pending_totp_secret", side_effect=db.CredentialPersistenceError("disk full"),
        ), patch.object(registration, "setup_2fa") as slow_path, patch.object(
            registration, "BrowserSession",
        ) as session_factory:
            with self.assertRaises(db.CredentialPersistenceError):
                registration._setup_registration_totp(
                    session, "user@example.com", "access-token", "registration-password",
                )
        slow_path.assert_not_called()
        session_factory.assert_not_called()
    def test_activation_failure_recovers_pending_secret_without_reenrolling(self):
        session = _Session()
        with patch.object(
            registration, "setup_2fa_inline",
            side_effect=lambda _session, _token, *, on_pending_secret, **_kwargs: (
                on_pending_secret("pending-after-timeout") or (_ for _ in ()).throw(TimeoutError("activation response lost"))
            ),
        ), patch.object(
            registration, "setup_2fa",
            side_effect=lambda _session, _email, *, on_already_enabled, **_kwargs: on_already_enabled(),
        ) as slow_path, patch.object(
            registration, "BrowserSession", return_value=_Session(),
        ), patch.object(registration, "initialize_server_device"):
            secret = registration._setup_registration_totp(
                session, "recovery@example.test", "access-token", "login-password",
            )
        self.assertEqual(secret, "pending-after-timeout")
        slow_path.assert_called_once()
        credentials = db.get_account_credentials("recovery@example.test")
        self.assertEqual(credentials["totp_secret"], "pending-after-timeout")
        self.assertIsNone(credentials["pending_tfa_secret"])

    def test_activation_non_200_recovers_pending_or_keeps_partial_with_fresh_at(self):
        for recover in (True, False):
            email = f"activation-{recover}@example.test"
            reauth = _Session()
            reauth.proxy = "http://proxy.example:8080"
            reauth.device_id = ""
            with self.subTest(recover=recover), self._pipeline({
                "continue_url": "https://chatgpt.com/api/auth/callback/openai",
            }, email=email) as (session, _):
                session.proxy = reauth.proxy
                for current, status in ((session, 201), (reauth, 302)):
                    response = requests.Response()
                    response.status_code = status
                    response.url = "https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment"
                    response._content = b"{}"
                    current.get_chatgpt_headers = Mock(return_value={})
                    current.post = Mock(return_value=response)
                with patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                        patch.object(registration, "BrowserSession", side_effect=[session, reauth]) as factory, \
                        patch.object(registration, "initialize_server_device",
                                     side_effect=lambda current: setattr(current, "device_id", "server-device")), \
                        patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                        patch.object(account_export, "_follow_reauth_with_retry"), \
                        patch.object(openai_auth, "probe_registration_state", return_value={}), \
                        patch("core.openai.account.account_export.run_auth_flow",
                              return_value=SimpleNamespace(access_token="fresh-at")) as reauthenticate, \
                        patch.object(openai_auth, "get_mfa_enabled", return_value=recover), \
                        patch.object(totp_enrollment, "_enroll_totp", side_effect=[
                            ("fast-secret", "fast-enrollment"), ("slow-secret", "slow-enrollment"),
                        ]) as enroll, \
                        patch.object(totp_enrollment.pyotp, "TOTP") as totp:
                    totp.return_value.now.return_value = "123456"
                    result = registration.run_registration(email, "Test User", "1995-01-01", otp_code="123456")
            credentials = db.get_account_credentials(email)
            self.assertEqual(db.get_account_by_email(email)["access_token"], "fresh-at")
            self.assertEqual(factory.call_args_list[1].kwargs["proxy"], session.proxy)
            self.assertTrue(factory.call_args_list[1].kwargs["server_device_id"])
            self.assertEqual(reauth.device_id, "server-device")
            reauthenticate.assert_called_once()
            session.post.assert_called_once()
            self.assertTrue(session.closed)
            self.assertTrue(reauth.closed)
            if recover:
                self.assertTrue(result["success"], result)
                self.assertFalse(result["partial"])
                self.assertEqual(credentials["totp_secret"], "fast-secret")
                self.assertIsNone(credentials["pending_tfa_secret"])
                self.assertEqual(enroll.call_count, 1)
                reauth.post.assert_not_called()
            else:
                self.assertTrue(result["partial"], result)
                self.assertFalse(result["success"])
                self.assertEqual(result["registration"]["twofa_status"], "failed")
                self.assertIsNone(credentials["totp_secret"])
                self.assertEqual(credentials["pending_tfa_secret"], "slow-secret")
                self.assertEqual(enroll.call_count, 2)
                reauth.post.assert_called_once()

    def test_registration_fast_2fa_headers_respect_account_kind_and_observation_boundaries(self):
        import core.openai.account.account_export as account_export
        from requests.structures import CaseInsensitiveDict

        high_entropy_keys = {
            "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version", "sec-ch-ua-arch",
            "sec-ch-ua-bitness", "sec-ch-ua-model",
        }
        cases = (
            ("new_password", "password", True),
            ("existing", "otp", True),
        )
        for kind, step, expect_high_entropy in cases:
            with self.subTest(kind=kind):
                get_calls = []
                post_calls = []
                get_responses = iter([
                    SimpleNamespace(status_code=200, headers={}, json=lambda: {"mfa_enabled": False}, raise_for_status=lambda: None),
                    SimpleNamespace(status_code=200, headers={}, json=lambda: {"mfa_enabled": True}, raise_for_status=lambda: None),
                ])
                post_responses = iter([
                    SimpleNamespace(status_code=200, headers={}, json=lambda: {"secret": "JBSWY3DPEHPK3PXP", "session_id": "sess-1"}, raise_for_status=lambda: None),
                    SimpleNamespace(status_code=200, headers={}, json=lambda: {"success": True}, raise_for_status=lambda: None),
                ])

                with ExitStack() as sub_stack:
                    session, _ = sub_stack.enter_context(self._pipeline(
                        {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}, kind=kind, step=step,
                    ))
                    if kind == "existing":
                        sub_stack.enter_context(patch.object(
                            registration, "get_registration_state",
                            return_value={
                                "kind": "existing", "step": "otp",
                                "page": {"type": "email_otp"},
                                "continue_url": "https://auth.openai.com/email-verification",
                            },
                        ))
                    sub_stack.enter_context(patch.object(registration._twofa_cfg, "ENABLE_2FA", True))
                    mfa_spy = sub_stack.enter_context(patch.object(
                        registration, "get_mfa_enabled", wraps=openai_auth.get_mfa_enabled,
                    ))
                    inline_spy = sub_stack.enter_context(patch.object(
                        registration, "setup_2fa_inline", wraps=account_export.setup_2fa_inline,
                    ))
                    sub_stack.enter_context(patch.object(registration, "wait_for_otp", return_value="123456"))
                    sub_stack.enter_context(patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True))
                    totp = sub_stack.enter_context(patch.object(totp_enrollment.pyotp, "TOTP"))
                    totp.return_value.now.return_value = "654321"
                    session.browser_profile = {
                        **session.browser_profile,
                        "user_agent": "Synthetic Chrome/152",
                        "accept_language": "en-US,en;q=0.9",
                        "navigator_language": "en-US",
                        "sec_ch_ua": '"Chromium";v="152"',
                        "sec_ch_ua_mobile": "?0",
                        "sec_ch_ua_platform": '"macOS"',
                    }
                    session.oai_session_id = "oai-sess-1"
                    session.datadog_trace_id = "111"
                    session.datadog_parent_id = "222"

                    def fake_get(url, *, headers, **_kwargs):
                        get_calls.append((url, CaseInsensitiveDict(headers)))
                        return next(get_responses)

                    def fake_post(url, *, headers, data=None, **_kwargs):
                        post_calls.append((url, CaseInsensitiveDict(headers), json.loads(data or "{}")))
                        return next(post_responses)

                    session.get = fake_get
                    session.post = fake_post
                    result = self._run()

                self.assertTrue(result["success"])
                mfa_spy.assert_called_once()
                self.assertEqual(mfa_spy.call_args.kwargs["include_high_entropy"], expect_high_entropy)
                inline_spy.assert_called_once()
                self.assertEqual(inline_spy.call_args.kwargs["include_high_entropy"], expect_high_entropy)

                self.assertEqual([url for url, _ in get_calls], [
                    "https://chatgpt.com/backend-api/accounts/mfa_info",
                    "https://chatgpt.com/backend-api/accounts/mfa_info",
                ])
                self.assertEqual([url for url, _, _ in post_calls], [
                    "https://chatgpt.com/backend-api/accounts/mfa/enroll",
                    "https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment",
                ])
                for _, headers in get_calls:
                    self.assertNotIn("content-type", headers)
                    self.assertNotIn("origin", headers)
                    self.assertNotIn("originator", headers)
                    self.assertNotIn("chatgpt-account-id", headers)
                    self.assertNotIn("oai-did", headers)
                    self.assertEqual(high_entropy_keys.issubset(headers), expect_high_entropy)
                    if not expect_high_entropy:
                        self.assertTrue(high_entropy_keys.isdisjoint(headers))
                for _, headers, body in post_calls:
                    self.assertEqual(headers["origin"], "https://chatgpt.com")
                    self.assertEqual(headers["content-type"], "application/json")
                    self.assertNotIn("originator", headers)
                    self.assertNotIn("chatgpt-account-id", headers)
                    self.assertNotIn("oai-did", headers)
                    self.assertNotIn("source", body)
                    self.assertEqual(high_entropy_keys.issubset(headers), expect_high_entropy)
                    if not expect_high_entropy:
                        self.assertTrue(high_entropy_keys.isdisjoint(headers))
    def test_totp_slow_path_without_openai_password_fails_explicitly(self):
        session = _Session()
        with patch.object(
            registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required"),
        ), patch.object(registration, "setup_2fa") as slow_path, patch.object(
            registration, "BrowserSession",
        ) as session_factory:
            with self.assertRaisesRegex(RuntimeError, "需要已保存的 OpenAI 登录密码"):
                registration._setup_registration_totp(session, "user@example.test", "token", None)
        slow_path.assert_not_called()
        session_factory.assert_not_called()


    def test_existing_password_failure_stops_job_without_consuming_otp_hints(self):
        from config import browser as browser_config

        for complete in (False, True):
            for candidate in (False, True):
                for pending, send_url in ((False, True), (True, False), (True, True)):
                    with self.subTest(complete=complete, candidate=candidate, pending=pending, send_url=send_url):
                        email = f"failed-{complete}-{candidate}-{pending}-{send_url}@example.test"
                        job = self._claimed_job(email)
                        if complete:
                            db.insert_account(email=email, access_token="old-token", extra={"note": "keep"})
                        save_password = (db.save_registration_password_candidate if candidate
                                         else db.save_registration_password)
                        save_password(email, "stored-password")
                        account_before = db.get_account_by_email(email)
                        pool_before = db.get_outlook_by_email(email)
                        state = {
                            "kind": "existing", "step": "otp",
                            "page": {"type": "email_otp_verification"},
                            "classification_source": "client_auth_session_dump",
                            "login_methods": [{"type": "password"}, {"type": "passwordless_otp"}],
                            "passwordless_email_otp_send_pending": pending,
                            "continue_url": "https://auth.openai.com/email-verification",
                            "email_verification_mode": "post_signup" if not complete else "passwordless_login",
                        }
                        response = requests.Response()
                        response.status_code = 401
                        response.url = "https://auth.openai.com/api/accounts/password/verify"
                        response._content = json.dumps({
                            "error": {"code": "incorrect_password"},
                            "page": {"type": "email_otp_verification"},
                            "continue_url": ("/api/accounts/email-otp/send" if send_url
                                             else "/email-verification") + "?auth_page=failed-page",
                        }).encode()
                        with self._pipeline({}, kind="existing", email=email) as (session, observed), \
                                patch.object(registration, "get_registration_state", return_value=state), \
                                patch.object(openai_auth, "request_sentinel_token",
                                             side_effect=registration.request_sentinel_token), \
                                patch.object(registration, "_finalize_registration_session") as finalize, \
                                patch.object(registration, "settle_email_on_failure") as settle, \
                                patch.object(registration, "interruptible_sleep") as sleep, \
                                patch.object(registration_service, "_prepare_registration_args",
                                             return_value=(email, "Test User", "1995-01-01")), \
                                patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 3):
                            session.browser_profile = {**browser_config.build_browser_environment(), **session.browser_profile}
                            session.oai_session_id = "fixture-session"
                            session.datadog_trace_id, session.datadog_parent_id = "1", "2"
                            session.post = Mock(return_value=response)
                            session.get = Mock()
                            registration_service._run_one_job(job["id"], str(self.root / f"{job['id']}.log"))
                        stored = db.get_job(job["id"])
                        self.assertEqual(stored["status"], "failed")
                        self.assertEqual(stored["failure_category"], "unknown")
                        self.assertEqual(stored["registration"]["auth_step"], "password")
                        self.assertFalse(stored["registration"]["password_effective"])
                        self.assertFalse(stored["registration"]["authenticated"])
                        self.assertFalse(stored["registration"]["account_saved"])
                        self.assertEqual(session.post.call_count, 1)
                        self.assertEqual(session.post.call_args.args[0], response.url)
                        self.assertEqual(json.loads(session.post.call_args.kwargs["data"]), {"password": "stored-password"})
                        session.get.assert_not_called()
                        finalize.assert_not_called()
                        settle.assert_not_called()
                        sleep.assert_not_called()
                        self.assertFalse(observed["created"])
                        self.assertFalse(observed["saved"])
                        self.assertEqual(db.get_account_by_email(email), account_before)
                        self.assertEqual(db.get_outlook_by_email(email), pool_before)

    def test_existing_password_transport_retries_do_not_restart_authentication(self):
        import wreq
        from config import browser as browser_config
        from core.infra.wreq_session import WreqSession
        from unittest.mock import MagicMock

        cases = [
            ("connect-success", wreq.ConnectionError, 200, 1, False),
            ("tls-success", wreq.TlsError, 200, 1, False),
            ("proxy-success", wreq.ProxyConnectionError, 200, 1, False),
            ("timeout-success", wreq.TimeoutError, 200, 1, False),
            ("connect-401", wreq.ConnectionError, 401, 1, False),
            ("timeout-challenge", wreq.TimeoutError, 403, 1, True),
            ("timeout-429", wreq.TimeoutError, 429, 1, False),
            ("timeout-503", wreq.TimeoutError, 503, 1, False),
            ("connect-exhausted", wreq.ConnectionError, None, 3, False),
            ("tls-exhausted", wreq.TlsError, None, 3, False),
            ("proxy-exhausted", wreq.ProxyConnectionError, None, 3, False),
            ("timeout-exhausted", wreq.TimeoutError, None, 3, False),
            ("reset", wreq.ConnectionResetError, None, 1, False),
            ("request-error", wreq.RequestError, None, 1, False),
        ]
        for label, error_type, status, failures, challenge in cases:
            with self.subTest(case=label):
                db.insert_account(email="user@example.com", access_token="old-token",
                                  extra={"registration_password": "stored-password"})
                before = db.get_account_by_email("user@example.com")
                transport = WreqSession("chrome152", retry_max_attempts=2, retry_base_delay=0)
                errors = [error_type("fixture transport failure") for _ in range(failures)]
                if status is not None:
                    raw = SimpleNamespace(
                        history=[], url="https://auth.openai.com/api/accounts/password/verify",
                        headers=[(b"cf-mitigated", b"challenge")] if challenge else [],
                        status=SimpleNamespace(as_int=lambda: status),
                        bytes=lambda: json.dumps({
                            "continue_url": "https://chatgpt.com/api/auth/callback/openai",
                        }).encode(),
                    )
                    response = MagicMock()
                    response.__enter__.return_value = raw
                    errors.append(response)
                try:
                    with self._pipeline({}, kind="existing") as (session, observed), \
                            patch.object(registration, "BrowserSession", return_value=session) as factory, \
                            patch.object(openai_auth, "request_sentinel_token",
                                         side_effect=registration.request_sentinel_token) as sentinel, \
                            patch.object(registration, "_finalize_registration_session",
                                         wraps=registration._finalize_registration_session) as finalize, \
                            patch.object(registration, "interruptible_sleep") as round_sleep, \
                            patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 3), \
                            patch.object(transport, "_client") as client, \
                            patch("core.infra.wreq_session.time.sleep") as transport_sleep:
                        session.browser_profile = {**browser_config.build_browser_environment(), **session.browser_profile}
                        session.oai_session_id = "fixture-session"
                        session.datadog_trace_id, session.datadog_parent_id = "1", "2"
                        session.post = transport.post
                        client.request.side_effect = errors
                        result = self._run()
                    self.assertEqual(client.request.call_count, failures + (status is not None))
                    self.assertEqual(transport_sleep.call_count, min(failures, 2) if status is not None or failures == 3 else 0)
                    for request in client.request.call_args_list:
                        self.assertEqual(request, client.request.call_args_list[0])
                        self.assertEqual(request.args[1], "https://auth.openai.com/api/accounts/password/verify")
                        self.assertEqual(json.loads(request.kwargs["body"]), {"password": "stored-password"})
                    sentinel.assert_called_once()
                    factory.assert_called_once()
                    round_sleep.assert_not_called()
                    self.assertEqual(result["success"], status == 200, result)
                    if status == 200:
                        self.assertEqual(result["registration"]["password_state"], "verified")
                        self.assertEqual(db.get_account_by_email("user@example.com")["access_token"], "test-access")
                        finalize.assert_called_once()
                    else:
                        self.assertEqual(result["failure_category"], "network" if status is None or challenge else "unknown")
                        self.assertFalse(result["retryable_round"])
                        self.assertFalse(result["registration"]["password_effective"])
                        self.assertFalse(observed["created"])
                        self.assertFalse(observed["saved"])
                        finalize.assert_not_called()
                        self.assertEqual(db.get_account_by_email("user@example.com"), before)
                finally:
                    transport.close()

    def test_otp_to_totp_requires_saved_factor_secret_before_final_session(self):
        factor = {"page": {"type": "mfa_challenge", "payload": {"factor_id": "factor-test"}}}
        for has_secret in (False, True):
            with self.subTest(has_secret=has_secret):
                if has_secret:
                    db.insert_account(email="user@example.com", access_token="old-token",
                        totp_secret="JBSWY3DPEHPK3PXP")
                issued = []

                def post(url, **kwargs):
                    payload = json.loads(kwargs["data"])
                    self.assertEqual(payload["id"], "factor-test")
                    if url.endswith("/issue_challenge"):
                        issued.append("challenge")
                        reply = {}
                    else:
                        self.assertEqual(issued, ["challenge"])
                        self.assertEqual(payload["code"], "678901")
                        issued.append("verified")
                        reply = {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}
                    return SimpleNamespace(
                        status_code=200, json=lambda: reply, raise_for_status=lambda: None,
                    )

                sentinel_flows = []

                def sentinel_response(current_session, flow, *, header_profile=HeaderProfile.STANDARD):
                    self.assertIs(header_profile, HeaderProfile.STANDARD)
                    sentinel_flows.append(flow)
                    return {
                        "token": "sentinel-challenge",
                        "so": {"required": False},
                        "_sentinel_flow": flow,
                        "_sentinel_device_id": current_session.device_id,
                        "_sentinel_header": json.dumps({
                            "p": "sentinel-proof", "c": "sentinel-challenge",
                            "id": current_session.device_id, "flow": flow,
                        }),
                        "_sentinel_so_header": None,
                    }

                with self._pipeline(factor, kind="existing", step="otp") as (session, _), \
                        patch.object(registration, "get_registration_state", return_value={
                            "kind": "existing", "page": {"type": "email_otp_verification"},
                            "continue_url": "https://auth.openai.com/email-verification"}), \
                        patch.object(session, "get_auth_headers", create=True, return_value={}), \
                        patch.object(session, "post", create=True, side_effect=post), \
                        patch("core.openai.auth.openai_auth.request_sentinel_token", side_effect=sentinel_response), \
                        patch("core.openai.auth.openai_auth._totp_code", return_value="678901"):
                    result = self._run()
                self.assertEqual(result["success"], has_secret)
                self.assertEqual(result["registration"]["authenticated"], has_secret)
                self.assertEqual(sentinel_flows, ["verify_mfa"] if has_secret else [])
                self.assertTrue(session.closed)

    def test_existing_branch_full_segment_uses_high_entropy_except_sentinel(self):
        from config import browser as browser_config
        from requests.structures import CaseInsensitiveDict

        real_finalize = registration._finalize_registration_session
        real_validate_otp = registration.validate_email_otp
        real_request_sentinel = registration.request_sentinel_token
        real_get_mfa_enabled = registration.get_mfa_enabled
        high_entropy_keys = {
            "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version", "sec-ch-ua-arch",
            "sec-ch-ua-bitness", "sec-ch-ua-model",
        }
        session_info = {
            "accessToken": "test-access",
            "user": {"id": "test-user", "email": "user@example.com"},
            "account": {"id": "test-account", "planType": "free"},
            "expires": "2030-01-01T00:00:00Z",
        }

        def configure_session(session):
            synthetic = dict(session.browser_profile)
            session.browser_profile = browser_config.build_browser_environment()
            session.browser_profile.update({
                **synthetic,
                "user_agent": "Synthetic Chrome/158",
                "accept_language": "en-US,en;q=0.9",
                "navigator_language": "en-US",
                "sec_ch_ua": '"Chromium";v="158"',
                "sec_ch_ua_mobile": "?0",
                "sec_ch_ua_platform": '"Windows"',
            })
            session.client_build_number = "build-1"
            session.client_version = "ver-1"
            session.oai_session_id = "oai-sess-1"
            session.datadog_trace_id = "111"
            session.datadog_parent_id = "222"
            session.auth_cookie_header = lambda: "oai-did=device-for-test"

        def fake_sdk(*, flow, device_id, **_kwargs):
            ctx = Mock()
            ctx.requirements.return_value = "proof"
            ctx.solve.side_effect = lambda challenge: (
                json.dumps({"flow": flow, "id": device_id, "c": challenge.get("token"), "p": "proof"}),
                None,
            )
            cm = Mock()
            cm.__enter__ = Mock(return_value=ctx)
            cm.__exit__ = Mock(return_value=False)
            return cm

        db.insert_account(
            email="user@example.com",
            access_token="old-token",
            totp_secret="JBSWY3DPEHPK3PXP",
            extra={"registration_password": "stored-password"},
        )
        post_records = []
        get_records = []
        validate_attempts = 0

        def fake_post(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            nonlocal validate_attempts
            post_records.append((url, CaseInsensitiveDict(headers), data))
            if url.endswith("/sentinel/req"):
                return SimpleNamespace(
                    status_code=200, text="{}", headers={},
                    json=lambda: {"token": "challenge"}, raise_for_status=lambda: None,
                )
            if url.endswith("/passwordless/send-otp"):
                return SimpleNamespace(
                    status_code=200, text="{}", headers={},
                    json=lambda: {"page": {"type": "email_otp_verification"},
                                  "continue_url": "https://auth.openai.com/email-verification"},
                    raise_for_status=lambda: None,
                )
            if url.endswith("/email-otp/validate"):
                validate_attempts += 1
                if validate_attempts == 1:
                    return SimpleNamespace(status_code=401, text="invalid otp", headers={}, json=lambda: {}, raise_for_status=lambda: None)
                return SimpleNamespace(
                    status_code=200, text="{}", headers={},
                    json=lambda: {
                        "page": {"type": "mfa_challenge", "payload": {"factor_id": "factor-1"}},
                        "continue_url": "/mfa-challenge/factor-1",
                    },
                    raise_for_status=lambda: None,
                )
            if url.endswith(("/email-otp/resend", "/mfa/issue_challenge")):
                return SimpleNamespace(status_code=200, text="{}", headers={}, json=lambda: {}, raise_for_status=lambda: None)
            if url.endswith("/mfa/verify"):
                return SimpleNamespace(
                    status_code=200, text="{}", headers={},
                    json=lambda: {"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
                    raise_for_status=lambda: None,
                )
            raise AssertionError(f"unexpected POST: {url}")

        def fake_get(url, *, headers, allow_redirects=True, **_kwargs):
            get_records.append((url, CaseInsensitiveDict(headers)))
            if url.endswith("/email-otp/send"):
                return SimpleNamespace(status_code=200, url="https://auth.openai.com/email-verification", headers={}, raise_for_status=lambda: None)
            if "/api/auth/callback/openai" in url or url == "https://chatgpt.com/":
                return SimpleNamespace(status_code=200, url="https://chatgpt.com/", headers={}, close=lambda: None, raise_for_status=lambda: None)
            if url.endswith("/api/auth/session"):
                return SimpleNamespace(status_code=200, url=url, headers={}, json=lambda: session_info, raise_for_status=lambda: None)
            if url.endswith("/backend-api/accounts/mfa_info"):
                return SimpleNamespace(status_code=200, url=url, headers={}, json=lambda: {"mfa_enabled": True}, raise_for_status=lambda: None)
            raise AssertionError(f"unexpected GET: {url}")

        with self._pipeline({}, kind="existing", step="otp") as (session, _), \
                patch.object(registration, "get_registration_state", return_value={
                    "kind": "existing", "step": "otp", "page": {"type": "email_otp_verification"},
                    "classification_source": "client_auth_session_dump",
                    "login_methods": [{"type": "passwordless_otp"}],
                    "passwordless_email_otp_send_pending": True,
                }), \
                patch.object(registration, "_finalize_registration_session", real_finalize), \
                patch.object(registration, "validate_email_otp", real_validate_otp), \
                patch.object(registration, "request_sentinel_token", real_request_sentinel), \
                patch.object(registration, "get_mfa_enabled", real_get_mfa_enabled), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), \
                patch.object(registration, "wait_for_otp", return_value="123456"), \
                patch("core.openai.auth.openai_auth.SentinelSDK", side_effect=fake_sdk), \
                patch("core.openai.auth.openai_auth._totp_code", return_value="654321"):
            configure_session(session)
            session.post = fake_post
            session.get = fake_get
            result = self._run()

        self.assertTrue(result["success"], msg=result)
        self.assertEqual(
            [url for url, _, _ in post_records],
            [
                "https://sentinel.openai.com/backend-api/sentinel/req",
                "https://auth.openai.com/api/accounts/passwordless/send-otp",
                "https://auth.openai.com/api/accounts/email-otp/validate",
                "https://auth.openai.com/api/accounts/email-otp/resend",
                "https://auth.openai.com/api/accounts/email-otp/validate",
                "https://auth.openai.com/api/accounts/mfa/issue_challenge",
                "https://sentinel.openai.com/backend-api/sentinel/req",
                "https://auth.openai.com/api/accounts/mfa/verify",
            ],
        )
        self.assertEqual(
            [url for url, _ in get_records],
            [
                "https://chatgpt.com/api/auth/callback/openai",
                "https://chatgpt.com/api/auth/session",
                "https://chatgpt.com/backend-api/accounts/mfa_info",
            ],
        )
        for url, headers, _ in post_records:
            self.assertEqual(headers.get("priority"), "u=1, i", msg=url)
            if url.endswith("/sentinel/req"):
                self.assertTrue(high_entropy_keys.isdisjoint(headers), msg=url)
            else:
                self.assertTrue(high_entropy_keys.issubset(headers), msg=url)
            if url.endswith("/passwordless/send-otp"):
                self.assertNotIn("traceparent", headers)
                self.assertNotIn("tracestate", headers)
                self.assertFalse(any(name.lower().startswith("x-datadog-") for name in headers))
        for url, headers in get_records:
            self.assertTrue(high_entropy_keys.issubset(headers), msg=url)

        # Slow-path setup_2fa fallback still creates a fresh BrowserSession and does not inherit include_high_entropy.
        reauth_session = _Session()
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}, kind="existing", step="otp") as (session, _), \
                patch.object(registration, "BrowserSession", side_effect=[session, reauth_session]), \
                patch.object(registration, "get_registration_state", return_value={
                    "kind": "existing", "step": "otp", "page": {"type": "email_otp"},
                    "continue_url": "https://auth.openai.com/email-verification",
                }), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration, "get_mfa_enabled", return_value=False) as mfa_spy, \
                patch.object(registration, "setup_2fa_inline", side_effect=RuntimeError("recent_auth_required")) as inline_spy, \
                patch.object(registration, "initialize_server_device", return_value=reauth_session.device_id), \
                patch.object(registration, "setup_2fa", return_value="slow-secret") as slow_spy:
            db.insert_account(
                email="user@example.com", access_token="old-token",
                extra={"registration_password": "stored-password"},
            )
            slow_result = self._run()
        self.assertTrue(slow_result["success"], msg=slow_result)
        mfa_spy.assert_called_once()
        self.assertTrue(mfa_spy.call_args.kwargs["include_high_entropy"])
        inline_spy.assert_called_once()
        self.assertTrue(inline_spy.call_args.kwargs["include_high_entropy"])
        slow_spy.assert_called_once()
        self.assertNotIn("include_high_entropy", slow_spy.call_args.kwargs)

    def test_write_exception_with_confirmed_readback_does_not_lose_password(self):
        original_save = db.save_registration_password

        def partial_write(*args, **kwargs):
            original_save(*args, **kwargs)
            raise OSError("failure after authoritative commit")

        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}), \
                patch.object(db, "save_registration_password", side_effect=partial_write):
            result = self._run()
        self.assertTrue(result["success"])
        self.assertEqual(result["registration"]["credential_persistence"], "saved")
        self.assertEqual(db.get_account_credentials("user@example.com")["registration_password"],
            "Test-only-password!")

    def test_unreadable_partial_write_stops_without_claiming_not_saved(self):
        original_save = db.save_registration_password
        original_read = db.get_account_credentials
        committed = False

        def partial_write(*args, **kwargs):
            nonlocal committed
            original_save(*args, **kwargs)
            committed = True
            raise OSError("failure after commit")

        def read_credentials(email):
            if committed:
                raise OSError("readback unavailable")
            return original_read(email)

        with self._pipeline({}) as (session, _), \
                patch.object(db, "save_registration_password", side_effect=partial_write), \
                patch.object(db, "get_account_credentials", side_effect=read_credentials), \
                patch.object(registration, "navigate_email_otp_send") as send:
            result = self._run()
        self.assertEqual(result["error_stage"], "credential_persistence")
        self.assertTrue(result["registration"]["password_effective"])
        self.assertEqual(result["registration"]["credential_persistence"], "unknown")
        self.assertFalse(db.get_account_credentials("user@example.com")["complete"])
        send.assert_not_called()
        self.assertTrue(session.closed)

    # ---- 整轮重试的边界（D12）：哪些失败不重试，邮箱各怎么处理 ----

    def _assert_no_retry(self, rounds, settle, category, constructed=1):
        self.assertFalse(self.result["success"])
        self.assertEqual(rounds.constructor.call_count, constructed)
        self.assertEqual(rounds.sleep.call_count, 0)
        self.assertEqual(self.result["failure_category"], category)
        self.assertFalse(self.result["retryable_round"])
        settle.assert_not_called()

    @contextmanager
    def _password_endpoint(self, script):
        from tests.test_wreq_session import _FaultServer

        class PasswordServer(_FaultServer):
            def _reply(self, tls):
                super()._reply(tls, b'{"continue_url":"/api/accounts/email-otp/send"}')

        server = PasswordServer(script)

        def post(_session, _url, **kwargs):
            transport = server.make_session(timeout=0.5)
            transport.retry_base_delay = 0
            try:
                return transport.post(server.url, **kwargs)
            finally:
                transport.close()

        try:
            with patch.object(registration, "register_user", openai_auth.register_user), \
                    patch.object(_Session, "post", post):
                yield server
        finally:
            server.close()

    def test_round_retry_after_unsent_password_request_reuses_candidate(self):
        address = "new-password@example.com"

        def before_retry(_delay):
            credentials = db.get_account_credentials(address)
            self.assertEqual(credentials["registration_password_candidate"], "first-round-password")
            self.assertFalse(credentials["registration_password"])

        def send(*_args, **_kwargs):
            self.assertEqual(db.get_account_credentials(address)["registration_password"],
                             "first-round-password")

        with self._rounds(email=address) as rounds, \
                self._password_endpoint(["close_before_handshake"] * 3) as server, \
                patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), \
                patch.object(registration, "wait_for_otp", return_value="123456"), \
                patch.object(registration, "generate_registration_password",
                             side_effect=["first-round-password", "second-round-password"]), \
                patch.object(registration, "navigate_email_otp_send", side_effect=send) as send_otp:
            rounds.sleep.side_effect = before_retry
            result = registration.run_registration(address, "Test User", "1995-01-01", otp_code="123456")

        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(server.connections, 4)
        self.assertEqual(server.requests, 1)
        self.assertEqual(rounds.constructor.call_count, 2)
        rounds.sleep.assert_called_once()
        send_otp.assert_called_once_with(rounds.created[1], "/api/accounts/email-otp/send",
                                         include_high_entropy=True)
        self.assertTrue(db.get_account_credentials(address)["complete"])

    def test_no_round_retry_after_password_timeout_then_connect_failure(self):
        with self._rounds() as rounds, self._password_endpoint(
            ["hang_after_request", "close_before_handshake", "close_before_handshake"],
        ) as server, patch.object(registration, "settle_email_on_failure") as settle, \
                patch.object(registration, "navigate_email_otp_send") as send_otp, \
                patch.object(registration, "create_account") as create_account:
            self.result = self._run()

        self._assert_no_retry(rounds, settle, "network")
        self.assertEqual(server.connections, 3)
        self.assertEqual(server.requests, 1)
        self.assertEqual(self.result["registration"]["password_state"], "submission_unknown")
        self.assertFalse(db.get_account_credentials("user@example.com")["registration_password"])
        self.assertEqual(db.get_account_credentials("user@example.com")["registration_password_candidate"],
                         "Test-only-password!")
        send_otp.assert_not_called()
        create_account.assert_not_called()

    def test_no_round_retry_after_register_user_transport_failure(self):
        # 11.5：user/register 已发出、结果未知（password_state == submission_unknown），不能重来。
        for error in (requests.ConnectionError("connection reset"), requests.Timeout("timed out")):
            with self.subTest(error=type(error).__name__), self._rounds() as rounds, patch.object(
                registration, "register_user", side_effect=error,
            ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
                self.result = self._run()
            self._assert_no_retry(rounds, settle, "network")
            self.assertEqual(self.result["registration"]["password_state"], "submission_unknown")

    def test_no_round_retry_after_register_user_plain_http_error(self):
        # 11.5：同一位置的 HTTPError 不带 cf-mitigated，类别 unknown。
        with self._rounds() as rounds, patch.object(
            registration, "register_user",
            side_effect=requests.HTTPError("500 Server Error for url: https://auth.openai.com/api/accounts/user/register"),
        ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            self.result = self._run()
        self._assert_no_retry(rounds, settle, "unknown")
        self.assertEqual(self.result["registration"]["password_state"], "submission_unknown")

    def test_no_round_retry_for_existing_account_network_failure(self):
        # 11.5：已有账号登录失败只影响任务，邮箱不动。
        # 本地存有登录密码才会走 verify_login_password；没有密码会改走 OTP，量不到这里要的失败。
        db.insert_account(email="user@example.com", access_token="old-token",
            extra={"registration_password": "stored-password"})
        with self._rounds() as rounds, patch.object(
            registration, "get_registration_state",
            return_value={"kind": "existing", "step": "password",
                "page": {"type": "login_password"},
                "continue_url": "https://auth.openai.com/log-in/password"},
        ), patch.object(
            openai_auth, "verify_login_password",
            side_effect=requests.ConnectionError("connection reset"),
        ) as verify, patch.object(
            registration, "settle_email_on_failure", return_value=True,
        ) as settle:
            self.result = self._run()
        self.assertFalse(self.result["success"])
        verify.assert_called_once()
        self.assertEqual(rounds.constructor.call_count, 1)
        self.assertEqual(rounds.sleep.call_count, 0)
        self.assertEqual(self.result["failure_category"], "network")
        self.assertEqual(self.result["registration"]["account_kind"], "existing")
        self.assertFalse(self.result["retryable_round"])
        settle.assert_not_called()

    def test_no_round_retry_for_registration_failure(self):
        # 11.5：_RegistrationFailure 是流程自己判定的终止，类别 unknown。
        with self._rounds() as rounds, patch.object(
            registration, "get_registration_state",
            return_value={"kind": "conflicting", "step": "password"},
        ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            self.result = self._run()
        self._assert_no_retry(rounds, settle, "unknown")
        self.assertEqual(self.result["error_code"], "account_state_unknown")

    def test_unrelated_unknown_states_cannot_use_landing_retry(self):
        for path, source, persisted, code in (
            ("/other", "conflict", None, "account_state_unknown"),
            ("/other", "unclassified_landing", "used", "email_state_conflict"),
            ("/email-verification", "landing_url", None, "account_state_unknown"),
        ):
            with self.subTest(path=path, source=source), self._rounds() as rounds, \
                    patch.object(registration, "_prepare_persisted_email_registration", return_value=persisted), \
                    patch.object(registration, "follow_authorize", return_value="https://auth.openai.com" + path), \
                    patch.object(registration, "get_registration_state", return_value={
                        "kind": "unknown", "classification_source": source,
                    }), patch.object(registration, "fetch_client_auth_session_dump", return_value={
                        "email_verification_mode": "passwordless_signup", "login_methods": ["password"],
                    }):
                result = self._run()
                self.assertEqual(result["error_code"], code)
                self.assertEqual(result["failure_category"], "unknown")
                self.assertFalse(result["retryable_round"])
                self.assertEqual(rounds.constructor.call_count, 1)
                rounds.sleep.assert_not_called()

    def test_no_round_retry_when_user_stops_inside_round(self):
        # 停止信号直达任务层，单轮不执行失败结算。
        with self._rounds() as rounds, patch.object(
            registration, "get_csrf_token", side_effect=job_context.StopRequested("stopped by user"),
        ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            with self.assertRaises(job_context.StopRequested):
                self._run()
        self.assertEqual(rounds.constructor.call_count, 1)
        rounds.sleep.assert_not_called()
        settle.assert_not_called()

    def test_cf_challenge_403_retries_in_session_before_switching_round(self):
        # 11.6：正式 CSRF 的同会话重试先于换轮。第 1 轮 3 次都是 CF 403，第 2 轮成功。
        challenge = requests.Response()
        challenge.status_code = 403
        challenge.headers["cf-mitigated"] = "challenge"
        challenge._content = b""
        challenge.url = "https://chatgpt.com/api/auth/csrf"
        ok = requests.Response()
        ok.status_code = 200
        ok._content = json.dumps({"csrfToken": "csrf"}).encode("utf-8")
        ok.url = "https://chatgpt.com/api/auth/csrf"
        responses = [challenge, challenge, challenge, ok]
        gets = []

        class CountingSession(_Session):
            def get(self, url, **kwargs):
                gets.append(self)
                return responses[len(gets) - 1]

        with self._rounds() as rounds, patch.object(
            registration, "BrowserSession", side_effect=lambda **kwargs: CountingSession(),
        ) as constructor, patch.object(
            registration, "get_csrf_token", chatgpt_auth.get_csrf_token,
        ), patch.object(job_context, "interruptible_sleep") as csrf_sleep:
            self.result = self._run()

        self.assertTrue(self.result["success"])
        self.assertEqual(constructor.call_count, 2)
        # 第 1 轮 3 次（同会话重试耗尽）+ 第 2 轮 1 次。
        self.assertEqual(len(gets), 4)
        self.assertEqual(len({id(session) for session in gets[:3]}), 1, "第 1 轮的三次请求应在同一会话内")
        self.assertIsNot(gets[0], gets[3], "第 2 轮应使用新会话")
        csrf_sleep.assert_has_calls([call(5.0), call(10.0)])
        rounds.sleep.assert_called_once_with(5.0)

    def test_sentinel_failure_before_register_user_retries_whole_round(self):
        # 11.6：username_password_create 的 Sentinel 失败发生在 user/register 之前，换出口重来。
        from core.openai.auth.openai_auth import SentinelRequestError

        failure = SentinelRequestError("Sentinel challenge 请求失败（Timeout，HTTP=None）", "sentinel_network_failed")
        with self._rounds(sentinel_failures={"username_password_create": [failure]}) as rounds:
            self.result = self._run()
        self.assertTrue(self.result["success"])
        self.assertEqual(rounds.constructor.call_count, 2)
        self.assertEqual(rounds.flows, ["username_password_create", "username_password_create"])
        self.assertNotIn("failure_category", self.result["registration"])

    def test_sentinel_failure_after_register_user_does_not_retry_round(self):
        # 11.6：oauth_create_account 在 user/register 成功之后，不重试，邮箱回池。
        from core.openai.auth.openai_auth import SentinelRequestError

        failure = SentinelRequestError("Sentinel challenge 请求失败（Timeout，HTTP=None）", "sentinel_network_failed")
        with self._rounds(
            sentinel_failures={"oauth_create_account": [failure]},
            # OTP 验证后进入资料页，才会走到 oauth_create_account 的 Sentinel 采集。
            otp_result={"page": {"type": "about_you"}, "continue_url": "https://auth.openai.com/about-you"},
        ) as rounds, patch.object(
            registration, "settle_email_on_failure", return_value=True,
        ) as settle:
            self.result = self._run()
        self._assert_no_retry(rounds, settle, "network")
        self.assertEqual(rounds.flows, ["username_password_create", "oauth_create_account"])
        self.assertEqual(self.result["registration"]["password_state"], "confirmed")
        self.assertEqual(self.result["registration"]["credential_persistence"], "saved")

    def test_email_otp_sentinel_failure_propagates_without_otp_retry(self):
        # 11.7：OTP 验证阶段的 Sentinel 失败直接抛出，不被循环内的 EmailOtpInvalidError 重试吞掉。
        from core.openai.auth.openai_auth import SentinelRequestError

        failure = SentinelRequestError("Sentinel challenge 请求失败（Timeout，HTTP=None）", "sentinel_network_failed")
        with self._rounds(
            sentinel_failures={"email_otp_validate": [failure]},
            otp_result={"continue_url": "https://chatgpt.com/api/auth/callback/openai"},
        ) as rounds, patch.object(
            registration._protocol_cfg, "SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE", True,
        ), patch.object(registration, "validate_email_otp") as validate, patch.object(
            registration, "request_login_otp",
        ) as resend, patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            self.result = self._run()
        self._assert_no_retry(rounds, settle, "network")
        self.assertEqual(rounds.flows[-1], "email_otp_validate")
        self.assertEqual(self.result["registration"]["auth_step"], "otp")
        self.assertEqual(self.result["error_code"], "sentinel_network_failed")
        validate.assert_not_called()
        resend.assert_not_called()

    def test_email_otp_invalid_code_still_retries_after_resend(self):
        # 11.7 对照：现有的 OTP 重发重试不受整轮重试改动的影响。
        from core.openai.auth.openai_auth import EmailOtpInvalidError

        with self._rounds() as rounds, patch.object(
            registration, "validate_email_otp",
            side_effect=[EmailOtpInvalidError("invalid code"),
                         {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}],
        ) as validate, patch.object(
            registration, "request_login_otp", return_value={"continue_url": "/api/accounts/email-otp/validate"},
        ) as resend, patch.object(
            registration, "wait_for_otp", return_value="654321",
        ) as wait, patch.object(registration, "settle_email_on_failure") as settle:
            self.result = self._run()
        self.assertTrue(self.result["success"])
        self.assertEqual(rounds.constructor.call_count, 1)
        self.assertEqual(validate.call_count, 2)
        self.assertEqual(resend.call_count, 1)
        # 重发之后取的是新验证码，不是入参带进来的旧验证码。
        self.assertEqual(validate.call_args_list[1].args[1], "654321")
        wait.assert_called_once()
        settle.assert_not_called()

    def test_no_round_retry_for_transport_failure_after_register_user_succeeds(self):
        # 11.8：user/register 成功返回之后的传输异常，与「请求已发出结果未知」是不同状态。
        with self._rounds() as rounds, patch.object(
            registration, "navigate_email_otp_send",
            side_effect=requests.ConnectionError("connection reset"),
        ), patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            self.result = self._run()
        self._assert_no_retry(rounds, settle, "network")
        self.assertEqual(self.result["registration"]["password_state"], "confirmed")
        self.assertEqual(self.result["registration"]["credential_persistence"], "saved")

    def test_stop_during_round_wait_propagates_without_new_round(self):
        with self._rounds() as rounds, patch.object(
            registration, "get_csrf_token", side_effect=requests.ConnectionError("connection reset"),
        ), patch.object(registration, "settle_email_on_failure") as settle:
            rounds.sleep.side_effect = job_context.StopRequested("stopped between rounds")
            with self.assertRaises(job_context.StopRequested):
                self._run()
        self.assertEqual(rounds.constructor.call_count, 1)
        settle.assert_not_called()

    def test_stop_before_next_round_propagates_without_new_round(self):
        # 等待结束后收到停止请求，不再创建下一轮会话。
        waiting_finished = False
        def check_stop():
            if waiting_finished:
                raise job_context.StopRequested("stopped before next round")
        def after_wait(_delay):
            nonlocal waiting_finished
            waiting_finished = True
        with self._rounds() as rounds, patch.object(
            registration, "get_csrf_token", side_effect=requests.ConnectionError("connection reset"),
        ), patch.object(registration, "settle_email_on_failure") as settle, patch.object(
            registration, "check_stop_requested", side_effect=check_stop,
        ):
            rounds.sleep.side_effect = after_wait
            with self.assertRaises(job_context.StopRequested):
                self._run()
        self.assertEqual(rounds.constructor.call_count, 1)
        settle.assert_not_called()

    # ---- 任务层收口（12.1b / 12.6 / 12.7）：_run_one_job 与停止路径对真实池行的处理 ----

    def _claimed_job(self, address):
        """把 address 导入空池，建任务并用它的 id 领取：池行为 registering 且归属该任务。"""
        db._save_outlook([])
        db.import_outlook_accounts([{
            "email": address, "password": "pw", "client_id": "client", "refresh_token": "refresh",
        }])
        job = db.create_job(email_source="outlook", email=address)
        db.claim_next_outlook(job_id=job["id"])
        row = db.get_outlook_by_email(address)
        self.assertEqual(row["status"], "registering", "构造前提：邮箱应已被该任务领取")
        self.assertEqual(row["registration_job_id"], job["id"], "构造前提：池行应归属该任务")
        self.assertEqual(row["network_release_count"], 0, "构造前提：新领取的邮箱尚未回池过")
        return job

    def _assert_email_stopped_without_counting(self, address):
        """停止释放占用，保持本用例的初始计数。"""
        row = db.get_outlook_by_email(address)
        self.assertEqual(row["status"], "available")
        self.assertIsNone(row["registration_job_id"])
        self.assertEqual(row["network_release_count"], 0)

    def _run_one_job(self, job_id, label):
        # _prepare_registration_args 在手动模式下要求配置邮箱；这里只关心任务行上的邮箱。
        with patch.object(registration._email_cfg, "USE_EMAIL_SERVICE", True), \
                patch.object(registration_service, "_prepare_registration_args",
                             return_value=(None, "Test User", "1995-01-01")):
            registration_service._run_one_job(job_id, str(self.root / f"{label}.log"))

    def test_missing_session_token_with_warning_banner_settles_as_unknown(self):
        address = "session-warning@example.com"
        job = self._claimed_job(address)
        row = db.get_outlook_by_email(address)
        db._save_outlook([{**row, "network_release_count": 1}])
        response = Mock(status_code=200, headers={})
        response.json.return_value = {"warning": "WARNING_BANNER"}
        finalize = registration._finalize_registration_session
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}) as (session, _), \
                patch.object(registration, "wait_for_otp", return_value="123456"), \
                patch.object(registration, "_finalize_registration_session", finalize), \
                patch.object(account_export, "follow_oauth_callback", return_value="https://chatgpt.com/"), \
                patch.object(session, "get", return_value=response) as get, \
                patch.object(registration.time, "sleep"):
            self._run_one_job(job["id"], "session-warning")

        stored = db.get_job(job["id"])
        self.assertEqual((stored["status"], stored["failure_category"], stored["error_stage"]),
                         ("failed", "unknown", "session"))
        self.assertEqual([c.args[0] for c in get.call_args_list], ["https://chatgpt.com/api/auth/session"] * 5)
        row = db.get_outlook_by_email(address)
        self.assertEqual((row["status"], row["network_release_count"]), ("failed", 1))

    def test_legacy_disabling_message_keeps_network_failure_settlement(self):
        for message in (
            "/log-in/password",
            "等待 /api/auth/session accessToken 超时，最后响应: {'_http_status': 200, 'warning': 'WARNING_BANNER'}",
        ):
            with self.subTest(message=message):
                address = "network-error@example.com"
                job = self._claimed_job(address)
                with self._pipeline({}), \
                        patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1), \
                        patch.object(registration, "get_csrf_token", side_effect=requests.ConnectionError(message)):
                    self._run_one_job(job["id"], "network-error")

                self.assertEqual(db.get_job(job["id"])["failure_category"], "network")
                row = db.get_outlook_by_email(address)
                self.assertEqual((row["status"], row["network_release_count"]), ("available", 1))

    def test_stop_request_without_running_instance_releases_claimed_email(self):
        address = "stop-no-instance@example.com"
        job = self._claimed_job(address)
        db.update_job(job["id"], status="running")
        result = registration_service.request_stop_job(job["id"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "stopped")
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "stopped")
        self.assertIn("任务实例不存在", stored["error_message"])
        self._assert_email_stopped_without_counting(address)

    def test_stop_request_without_instance_ignores_email_released_by_last_round(self):
        # 最后一轮已回池的邮箱不会被停止路径改成 failed：settle 只对 registering 行生效。
        address = "stop-released@example.com"
        job = self._claimed_job(address)
        self.assertTrue(db.settle_failed_registration_email(address, reusable=True))
        db.update_job(job["id"], status="running")
        self.assertTrue(registration_service.request_stop_job(job["id"])["ok"])
        row = db.get_outlook_by_email(address)
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["network_release_count"], 1)

    def test_stop_request_for_partial_success_job_reports_finished_without_side_effects(self):
        # 部分成功是终态：停止接口只回报已结束，不改任务行、不动邮箱，
        # 也不把它当成可停止的 running/stopping。
        address = "stop-partial@example.com"
        job = self._claimed_job(address)
        db.update_job(
            job["id"], status="partial_success",
            error="账号已保存，配置要求的 2FA 未完成",
        )
        result = registration_service.request_stop_job(job["id"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "partial_success")
        self.assertIn("已结束", result["message"])
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "partial_success")
        self.assertEqual(stored["error_message"], "账号已保存，配置要求的 2FA 未完成")
        row = db.get_outlook_by_email(address)
        self.assertEqual(row["status"], "registering")
        self.assertEqual(row["network_release_count"], 0)

    def test_registration_submission_failures_persist_unknown_category(self):
        executor = Mock()
        executor.submit.side_effect = RuntimeError("fixture executor rejected job")
        with patch.object(registration_service, "get_executor", return_value=executor), \
             self.assertLogs(registration_service.logger, level="ERROR"):
            (first_job,) = registration_service.submit_registration(count=1, email_source="outlook")
            retry = registration_service.retry_job(first_job["id"])

        self.assertEqual(retry["status"], 409)
        self.assertEqual([job["id"] for job in db.list_jobs()], [first_job["id"]])
        stored = db.get_job(first_job["id"])
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(stored["failure_category"], "unknown")

    def test_retry_job_with_unusable_pool_row_fails_without_acquiring_or_registering(self):
        # 12.6：重试子任务带着任务行上的邮箱执行，但池行已不是 registering（这里被人工停用）。
        # 不领新邮箱、不建会话、以失败结束，错误说明指向池行状态。
        real_prepare = registration._prepare_persisted_email_registration
        for state, setup in (
            ("disabled", lambda address: db.delete_outlook(address)),
            ("failed", lambda address: db.settle_failed_registration_email(address, reusable=False)),
        ):
            with self.subTest(state=state):
                db._save_outlook([])
                address = f"retry-unusable-{state}@example.com"
                job = self._claimed_job(address)
                setup(address)
                self.assertEqual(db.get_outlook_by_email(address)["status"], state)
                with self._pipeline({}), patch.object(
                    registration, "_prepare_persisted_email_registration", real_prepare,
                ), patch.object(registration, "BrowserSession") as ctor, patch.object(
                    email_provider, "acquire_email",
                ) as acquire:
                    self._run_one_job(job["id"], f"unusable-{state}")
                stored = db.get_job(job["id"])
                self.assertEqual(stored["status"], "failed")
                self.assertIn("邮箱池条目不可用于注册", stored["error_message"])
                self.assertIn(f"status={state}", stored["error_message"])
                self.assertEqual(stored["failure_category"], "unknown")
                ctor.assert_not_called()
                acquire.assert_not_called()
                # 不可用的行保持原样：不回池、不改计数。
                row = db.get_outlook_by_email(address)
                self.assertEqual(row["status"], state)
                self.assertEqual(row["network_release_count"], 0)

    def _stop_then_raise(self, job_id, exc):
        """先置停止位再抛异常，与真实检查点一致：StopRequested 只在停止位已置时才会出现。"""
        def raise_after_stop(*_args, **_kwargs):
            job_context.request_stop(job_id)
            raise exc

        return raise_after_stop

    def test_stop_inside_round_releases_claimed_email(self):
        address = "stop-inside@example.com"
        job = self._claimed_job(address)
        with self._pipeline({}), patch.object(
            registration, "get_csrf_token",
            side_effect=self._stop_then_raise(job["id"], job_context.StopRequested("stopped by user")),
        ):
            self._run_one_job(job["id"], "stop-inside")
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "stopped")
        self._assert_email_stopped_without_counting(address)

    def test_stop_between_unknown_landings_releases_claim_without_counting(self):
        address = "stop-landing@example.test"
        job = self._claimed_job(address)
        with self._landing_rounds("/first", "/last", email=address) as rounds:
            rounds.sleep.side_effect = self._stop_then_raise(job["id"], job_context.StopRequested())
            self._run_one_job(job["id"], "stop-landing")
        self.assertEqual(rounds.constructor.call_count, 1)
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "stopped")
        self.assertIsNone(stored.get("error_code"))
        self.assertIsNone(stored.get("failure_category"))
        self.assertNotIn("failure_category", stored["registration"])
        self._assert_email_stopped_without_counting(address)

    def test_stop_during_round_wait_releases_claimed_email(self):
        address = "stop-between@example.com"
        job = self._claimed_job(address)
        failure = requests.ConnectionError("connection could not be established")
        failure.request_not_sent = True
        with self._rounds() as rounds, patch.object(registration, "register_user", side_effect=failure):
            rounds.sleep.side_effect = self._stop_then_raise(
                job["id"], job_context.StopRequested("stopped between rounds"),
            )
            self._run_one_job(job["id"], "stop-between")
        self.assertEqual(rounds.constructor.call_count, 1)
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "stopped")
        self.assertEqual(stored["registration"]["password_state"], "not_attempted")
        self._assert_email_stopped_without_counting(address)

    def test_transport_error_while_stop_requested_is_treated_as_stop(self):
        # 已接收的停止请求优先于最后一轮失败结算。
        address = "stop-during-error@example.com"
        job = self._claimed_job(address)

        def stop_then_fail(*_args, **_kwargs):
            job_context.request_stop(job["id"])
            raise requests.ConnectionError("connection reset")

        with self._pipeline({}), patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1), \
                patch.object(registration, "get_csrf_token", side_effect=stop_then_fail), \
                patch.object(email_provider, "settle_email_on_failure", wraps=email_provider.settle_email_on_failure) as settle:
            self._run_one_job(job["id"], "stop-during-error")
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "stopped")
        self.assertIsNone(stored["failure_category"])
        self._assert_email_stopped_without_counting(address)
        settle.assert_not_called()

    def test_stop_during_password_submission_or_after_confirmed_password(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                address = f"password-stop-{confirmed}@example.com"
                job = self._claimed_job(address)
                stop = self._stop_then_raise(job["id"], job_context.StopRequested("stopped"))
                with self._pipeline({}), patch.object(
                    registration, "register_user", side_effect=None if confirmed else stop,
                    return_value={"continue_url": "/api/accounts/email-otp/send"},
                ), patch.object(registration, "navigate_email_otp_send", side_effect=stop):
                    self._run_one_job(job["id"], f"password-stop-{confirmed}")
                stored = db.get_job(job["id"])
                self.assertEqual(stored["status"], "stopped")
                self.assertEqual(stored["registration"]["password_state"], "confirmed" if confirmed else "submission_unknown")
                self._assert_email_stopped_without_counting(address)
                credentials = db.get_account_credentials(address)
                self.assertEqual(bool(credentials["registration_password"]), confirmed)
                self.assertEqual(bool(credentials["registration_password_candidate"]), not confirmed)
                self.assertFalse(credentials["complete"])

    def test_partial_success_when_account_saved_but_2fa_not_completed(self):
        # 账号已保存、配置要求 2FA 但设置未完成：任务记 partial_success 而非 failed，
        # 失败类别为空，邮箱不回池；重试走账号分支而不是重新注册。
        address = "user@example.com"
        job = self._claimed_job(address)
        with self._pipeline({"continue_url": "https://chatgpt.com/api/auth/callback/openai"}), \
                patch.object(registration, "wait_for_otp", return_value="123456"), \
                patch.object(registration._twofa_cfg, "ENABLE_2FA", True), \
                patch.object(registration, "_setup_registration_totp", return_value=""), \
                patch.object(registration_service, "_release_unconsumed_job_email") as release:
            self._run_one_job(job["id"], "partial-2fa")
        release.assert_not_called()
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "partial_success")
        self.assertIn("2FA", stored["error_message"])
        self.assertIsNone(stored["failure_category"])
        self.assertIsNotNone(stored["account_id"])
        row = db.get_outlook_by_email(address)
        self.assertNotEqual(row["status"], "available")
        self.assertEqual(row["network_release_count"], 0)
        info = registration_service.get_retry_info(stored)
        self.assertTrue(info["retryable"])
        self.assertEqual(info["retry_action"], "codex")

    def test_unknown_landing_exhaustion_settles_only_once_for_cli_and_job(self):
        prepare = registration._prepare_persisted_email_registration
        for background, limit in ((False, 1), (True, 3)):
            with self.subTest(background=background, limit=limit):
                address = f"exhausted-{limit}@example.test"
                job = self._claimed_job(address)
                if not background:
                    db.settle_failed_registration_email(address, reusable=True)
                    db.claim_next_outlook()
                row = db.get_outlook_by_email(address)
                db._save_outlook([{**row, "network_release_count": 1}])
                with self._landing_rounds(*(["/unknown"] * limit), email=address) as rounds, \
                        patch.object(registration, "_prepare_persisted_email_registration", prepare), \
                        patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", limit), \
                        patch.object(registration, "settle_email_on_failure", email_provider.settle_email_on_failure), \
                        patch.object(db, "settle_failed_registration_email", wraps=db.settle_failed_registration_email) as settle:
                    if background:
                        self._run_one_job(job["id"], "exhausted")
                        result = db.get_job(job["id"])
                        self.assertEqual(result["status"], "failed")
                    else:
                        result = registration.run_registration(address, "Test User", "1995-01-01")
                        self.assertFalse(result["success"])
                self.assertEqual(rounds.constructor.call_count, limit)
                self.assertEqual(rounds.sleep.call_count, limit - 1)
                self.assertEqual(result["error_stage"], "classification")
                self.assertEqual(result["error_code"], "authorize_landing_unknown")
                self.assertEqual(result["failure_category"], "unknown")
                settle.assert_called_once()
                row = db.get_outlook_by_email(address)
                self.assertEqual((row["status"], row["network_release_count"]), ("failed", 1))

    def test_unknown_landing_cannot_settle_released_transferred_or_complete_email(self):
        for change in ("released", "transferred", "complete", "other-job"):
            with self.subTest(change=change):
                address = f"protected-{change}@example.test"
                job = self._claimed_job(address)
                if change == "complete":
                    db.insert_account(email=address, access_token="previous-session")
                elif change != "other-job":
                    db.release_stopped_registration_email(address, job_id=job["id"])
                    if change == "transferred":
                        db.claim_next_outlook(job_id=job["id"] + 1)
                before = db.get_outlook_by_email(address)
                with self._landing_rounds("/unknown", email=address), \
                        patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1), \
                        patch.object(registration, "settle_email_on_failure", email_provider.settle_email_on_failure):
                    if change == "other-job":
                        result = registration.run_registration(address, "Test User", "1995-01-01")
                    else:
                        self._run_one_job(job["id"], change)
                        result = db.get_job(job["id"])
                        self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], "authorize_landing_unknown")
                self.assertEqual(db.get_outlook_by_email(address), before)

    def test_job_keeps_only_the_outcome_after_unknown_landing(self):
        for success in (True, False):
            with self.subTest(success=success):
                address = f"next-round-{success}@example.test"
                job = self._claimed_job(address)
                path = "/create-account" if success else "/log-in/password"
                if not success:
                    db.save_registration_password(address, "saved-password")
                with self._landing_rounds("/first", path, email=address), \
                        patch.object(registration, "wait_for_otp", return_value="123456"), \
                        patch.object(openai_auth, "verify_login_password", side_effect=RuntimeError("rejected")):
                    self._run_one_job(job["id"], "later-result")
                stored = db.get_job(job["id"])
                self.assertEqual(stored["status"], "success" if success else "failed")
                self.assertEqual(stored.get("error_stage"), None if success else "password")
                self.assertNotEqual(stored.get("error_code"), "authorize_landing_unknown")
                self.assertNotIn("/first", stored.get("error_message") or "")
                self.assertEqual(stored.get("failure_category"), None if success else "unknown")
                if not success:
                    self.assertEqual(db.get_outlook_by_email(address)["status"], "registering")

    def test_cli_manual_address_without_claim_does_not_settle_email(self):
        with self._pipeline({}), \
                patch.object(registration, "get_csrf_token",
                             side_effect=requests.ConnectionError("connection reset")), \
                patch.object(registration, "settle_email_on_failure", return_value=True) as settle:
            result = self._run()
        settle.assert_not_called()
        self.assertFalse(result["success"])

    def test_late_stop_cannot_replace_failed_job_or_count_again(self):
        address = "settled-task@example.com"
        job = self._claimed_job(address)
        with self._pipeline({}), patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1), \
                patch.object(registration, "get_csrf_token", side_effect=requests.ConnectionError("connection reset")):
            self._run_one_job(job["id"], "settled-task")
        self.assertEqual(registration_service.request_stop_job(job["id"])["state"], "failed")
        stored = db.get_job(job["id"])
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(stored["failure_category"], "network")
        row = db.get_outlook_by_email(address)
        self.assertEqual((row["status"], row["network_release_count"]), ("available", 1))


class ClientAuthSessionClassificationPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {"RUNTIME_STORAGE_BACKEND": "json"}))
        for name in (
            "_OUTLOOK_JSON", "_OUTLOOK_TXT", "_GENERIC_API_EMAIL_JSON", "_GENERIC_API_EMAIL_TXT",
            "_ICLOUD_EMAIL_JSON", "_DOMAIN_EMAIL_JSON", "_ACCOUNTS_JSON", "_ACCOUNTS_TXT",
            "_TOKENS_TXT", "_JOBS_JSON", "_VIEWER_HTML", "_EMAIL_POOL_LIFECYCLE_JSON",
            "_LEGACY_ACCOUNTS_JSON", "_LEGACY_OUTLOOK_JSON", "_LEGACY_JOBS_JSON", "_LEGACY_SQLITE",
        ):
            self.stack.enter_context(patch.object(db, name, self.root / name))
        self.stack.enter_context(patch.object(db, "_DATA_DIR", self.root))
        self.stack.enter_context(patch.object(db, "_LOG_DIR", self.root / "logs"))
        self.stack.enter_context(patch.object(register_config, "AUTO_PLAN_CHECK_AFTER_REGISTER", False))

    def _new_real_session(self):
        from config import browser as browser_config

        session = _Session()
        profile = browser_config.build_browser_environment()
        profile.update({
            "user_agent": "Synthetic Chrome/158.0.0.0",
            "accept_language": "zh-CN,zh;q=0.9",
            "navigator_language": "zh-CN",
            "send_client_hints": True,
            "sec_ch_ua": '"Chromium";v="158", "Google Chrome";v="158"',
            "sec_ch_ua_mobile": "?0",
            "sec_ch_ua_platform": '"Windows"',
            "chrome_full_version": '"158.0.0.0"',
            "sec_ch_ua_full_version_list": '"Chromium";v="158.0.0.0", "Google Chrome";v="158.0.0.0"',
            "sec_ch_ua_platform_version": '"19.0.0"',
            "sec_ch_ua_arch": '"x86"',
            "sec_ch_ua_bitness": '"64"',
            "sec_ch_ua_model": '""',
        })
        session.browser_profile = profile
        session.auth_page = ""
        session.oai_session_id = "oai-sess-1"
        session.datadog_trace_id = "111"
        session.datadog_parent_id = "222"
        session.client_build_number = "build-1"
        session.client_version = "ver-1"
        session.auth_cookie_header = lambda: "oai-did=device-for-test"
        return session

    @staticmethod
    def _resp(url="", payload=None, status=200, headers=None, text=""):
        hdrs = dict(headers or {})
        def raise_for_status():
            if status >= 400:
                resp = requests.Response()
                resp.status_code = status
                resp.url = url
                for k, v in hdrs.items():
                    resp.headers[k] = v
                raise requests.HTTPError(f"HTTP {status}", response=resp)

        return SimpleNamespace(
            status_code=status,
            url=url,
            headers=hdrs,
            text=text,
            json=(lambda: payload if payload is not None else {}),
            raise_for_status=raise_for_status,
            close=lambda: None,
        )

    @staticmethod
    def _fake_sdk(*, flow, device_id, **_kwargs):
        ctx = Mock()
        ctx.requirements.return_value = "req-proof"
        ctx.solve.side_effect = lambda challenge: (
            json.dumps({"flow": flow, "id": device_id, "c": challenge.get("token"), "p": "solved-proof"}),
            None,
        )
        cm = Mock()
        cm.__enter__ = Mock(return_value=ctx)
        cm.__exit__ = Mock(return_value=False)
        return cm

    @contextmanager
    def _e2e_harness(self, session_factory):
        original_save = registration.save_account_data
        with ExitStack() as stack:
            stack.enter_context(patch.object(registration, "BrowserSession", side_effect=session_factory))
            stack.enter_context(patch.object(registration, "registration_preflight", return_value=None))
            stack.enter_context(patch.object(registration, "human_delay", return_value=None))
            stack.enter_context(patch.object(account_export, "human_delay", return_value=None))
            stack.enter_context(patch.object(totp_enrollment, "human_delay", return_value=None))
            stack.enter_context(patch.object(registration, "wait_for_otp", return_value="123456"))
            stack.enter_context(patch.object(registration, "generate_registration_password", return_value="Generated-Pass-1!"))
            stack.enter_context(patch.object(registration, "settle_email_on_failure", return_value=True))
            stack.enter_context(patch.object(registration._twofa_cfg, "ENABLE_2FA", False))
            stack.enter_context(patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 2))
            stack.enter_context(patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_RETRY_DELAY", 0.0))
            stack.enter_context(patch.object(registration, "save_account_data", side_effect=lambda **kw: original_save(**{**kw, "batch_dir": self.root / "batch"})))
            stack.enter_context(patch("core.openai.auth.openai_auth.SentinelSDK", side_effect=self._fake_sdk))
            stack.enter_context(patch("core.openai.auth.openai_auth._totp_code", return_value="654321"))
            yield

    def test_e2e_blank_email_uses_dump_passwordless_signup_skips_create_account_password_and_propagates_auth_page(self):
        from requests.structures import CaseInsensitiveDict

        session = self._new_real_session()
        gets = []
        posts = []
        session_info = {
            "accessToken": "blank-access-token",
            "user": {"id": "user-blank", "email": "blank@example.com"},
            "account": {"id": "acct-blank", "planType": "free"},
            "expires": "2030-01-01T00:00:00Z",
        }

        def get(url, *, headers, allow_redirects=True, **_kwargs):
            gets.append((url, CaseInsensitiveDict(headers)))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-blank"})
            if path == "/oauth/authorize":
                return self._resp(url, status=302, headers={"location": "https://auth.openai.com/email-verification?auth_page=ap-1"})
            if path == "/email-verification":
                return self._resp(url, text="<html></html>")
            if path == "/api/accounts/client_auth_session_dump":
                return self._resp(url, {
                    "client_auth_session": {
                        "email_verification_mode": "passwordless_signup",
                        "signup_mode": "email_signup",
                        "passwordless_signup_from_default_redirect": True,
                    },
                    "session_id": "sess-blank",
                })
            if path == "/api/accounts/email-otp/send":
                return self._resp("https://auth.openai.com/email-verification?auth_page=ap-2", text="<html></html>")
            if path == "/api/auth/callback/openai":
                return self._resp(url, status=302, headers={"location": "https://chatgpt.com/"})
            if path == "/" or url == "https://chatgpt.com/":
                return self._resp("https://chatgpt.com/")
            if path == "/api/auth/session":
                return self._resp(url, session_info)
            raise AssertionError(f"unexpected GET: {url}")

        def post(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            posts.append((url, CaseInsensitiveDict(headers), data))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s1"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/user/register":
                return self._resp(url, {"continue_url": "/api/accounts/email-otp/send", "page": {"type": "email_otp_send"}})
            if path == "/api/accounts/email-otp/validate":
                return self._resp(url, {"continue_url": "https://auth.openai.com/about-you?auth_page=ap-3", "page": {"type": "about_you"}})
            if path == "/api/accounts/create_account":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        session.get = get
        session.post = post

        with self._e2e_harness(lambda **_kw: session):
            result = registration.run_registration("blank@example.com", "Blank User", "1995-01-01")

        self.assertTrue(result["success"], msg=result)
        self.assertEqual(result["registration"]["account_kind"], "new_password")
        get_paths = [requests.utils.urlparse(u).path for u, _ in gets]
        post_paths = [requests.utils.urlparse(u).path for u, _, _ in posts]
        self.assertEqual(get_paths, [
            "/api/auth/csrf",
            "/oauth/authorize",
            "/email-verification",
            "/api/accounts/client_auth_session_dump",
            "/api/accounts/email-otp/send",
            "/api/auth/callback/openai",
            "/",
            "/api/auth/session",
        ])
        self.assertNotIn("/create-account/password", get_paths)
        self.assertEqual(post_paths, [
            "/api/auth/signin/openai",
            "/backend-api/sentinel/req",
            "/api/accounts/user/register",
            "/backend-api/sentinel/req",
            "/api/accounts/email-otp/validate",
            "/backend-api/sentinel/req",
            "/api/accounts/create_account",
        ])
        dump_headers = gets[3][1]
        self.assertEqual(dump_headers["openai-auth-page"], "ap-1")
        self.assertNotIn("content-type", dump_headers)
        self.assertNotIn("origin", dump_headers)
        self.assertEqual(posts[2][1]["openai-auth-page"], "ap-1")
        self.assertEqual(posts[4][1]["openai-auth-page"], "ap-2")
        self.assertEqual(posts[6][1]["openai-auth-page"], "ap-3")
        for sentinel_post in (posts[1], posts[3], posts[5]):
            self.assertNotIn("openai-auth-page", sentinel_post[1])
            self.assertNotIn("sec-ch-ua-full-version", sentinel_post[1])
        for post_cb_get in (gets[4], gets[5], gets[6], gets[7]):
            self.assertNotIn("openai-auth-page", post_cb_get[1])

    def test_e2e_auth_password_semi_finished_account_continues_post_signup_to_create_account(self):
        from requests.structures import CaseInsensitiveDict

        db.save_registration_password("semi@example.com", "Saved-Pass-1!")
        session = self._new_real_session()
        posts = []
        gets = []

        def get(url, *, headers, allow_redirects=True, **_kwargs):
            gets.append((url, CaseInsensitiveDict(headers)))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-semi"})
            if path in ("/oauth/authorize", "/email-verification", "/", "/api/auth/callback/openai"):
                return self._resp(
                    "https://auth.openai.com/email-verification?auth_page=semi-ap-1" if path == "/oauth/authorize" else url
                )
            if path == "/api/accounts/client_auth_session_dump":
                return self._resp(url, {
                    "client_auth_session": {
                        "email_verification_mode": "passwordless_login",
                        "passwordless_email_otp_send_pending": True,
                        "login_methods": [{"type": "passwordless_otp"}, {"type": "password"}],
                    },
                })
            if path == "/api/auth/session":
                return self._resp(url, {
                    "accessToken": "semi-access-token",
                    "user": {"id": "user-semi", "email": "semi@example.com"},
                    "account": {"id": "acct-semi", "planType": "free"},
                    "expires": "2030-01-01T00:00:00Z",
                })
            raise AssertionError(f"unexpected GET: {url}")

        def post(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            posts.append((url, CaseInsensitiveDict(headers), data))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s2"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/password/verify":
                return self._resp(url, {
                    "page": {"type": "email_otp_verification", "payload": {"email_verification_mode": "post_signup"}},
                    "continue_url": "https://auth.openai.com/email-verification?auth_page=semi-ap-2",
                })
            if path == "/api/accounts/email-otp/validate":
                return self._resp(url, {
                    "page": {"type": "about_you"},
                    "continue_url": "https://auth.openai.com/about-you?auth_page=semi-ap-3",
                })
            if path == "/api/accounts/create_account":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        session.get = get
        session.post = post

        with self._e2e_harness(lambda **_kw: session):
            result = registration.run_registration("semi@example.com", "Semi User", "1995-01-01")

        self.assertTrue(result["success"], msg=result)
        self.assertEqual(result["registration"]["account_kind"], "existing")
        post_paths = [requests.utils.urlparse(u).path for u, _, _ in posts]
        self.assertEqual(post_paths, [
            "/api/auth/signin/openai",
            "/backend-api/sentinel/req",
            "/api/accounts/password/verify",
            "/backend-api/sentinel/req",
            "/api/accounts/email-otp/validate",
            "/backend-api/sentinel/req",
            "/api/accounts/create_account",
        ])
        self.assertNotIn("/api/accounts/passwordless/send-otp", post_paths)
        self.assertEqual(posts[2][1]["openai-auth-page"], "semi-ap-1")
        self.assertEqual(posts[4][1]["openai-auth-page"], "semi-ap-2")
        self.assertEqual(posts[6][1]["openai-auth-page"], "semi-ap-3")
        self.assertEqual(db.get_account_by_email("semi@example.com")["access_token"], "semi-access-token")

    def test_e2e_complete_existing_account_password_2fa_and_direct_otp(self):
        from requests.structures import CaseInsensitiveDict

        # 1) client_auth_session_dump 完整老号：优先 password/verify -> MFA challenge/verify（不预先 send-otp）。
        db.insert_account(
            email="existing2fa@example.com",
            access_token="old-token",
            totp_secret="JBSWY3DPEHPK3PXP",
            extra={"registration_password": "Existing-Pass-1!"},
        )
        session = self._new_real_session()
        posts = []

        def get_complete(url, *, headers, allow_redirects=True, **_kwargs):
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-2fa"})
            if path == "/oauth/authorize":
                return self._resp("https://auth.openai.com/email-verification?auth_page=login-ap-1")
            if path == "/api/accounts/client_auth_session_dump":
                return self._resp(url, {
                    "client_auth_session": {
                        "email_verification_mode": "passwordless_login",
                        "passwordless_email_otp_send_pending": True,
                        "login_methods": [{"type": "passwordless_otp"}, {"type": "password"}],
                    },
                })
            if path in ("/api/auth/callback/openai", "/"):
                return self._resp("https://chatgpt.com/")
            if path == "/api/auth/session":
                return self._resp(url, {
                    "accessToken": "refreshed-access",
                    "user": {"id": "u-exist", "email": "existing2fa@example.com"},
                    "account": {"id": "a-exist", "planType": "free"},
                    "expires": "2030-01-01T00:00:00Z",
                })
            raise AssertionError(f"unexpected GET: {url}")

        def post_complete(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            posts.append((url, CaseInsensitiveDict(headers), data))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s3"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/password/verify":
                return self._resp(url, {
                    "page": {"type": "mfa_challenge", "payload": {"factor_id": "fac-2fa"}},
                    "continue_url": "https://auth.openai.com/mfa-challenge/fac-2fa?auth_page=login-ap-2",
                })
            if path == "/api/accounts/mfa/issue_challenge":
                return self._resp(url, {})
            if path == "/api/accounts/mfa/verify":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        session.get = get_complete
        session.post = post_complete
        with self._e2e_harness(lambda **_kw: session):
            result = registration.run_registration("existing2fa@example.com", "Old User", "1995-01-01")

        self.assertTrue(result["success"], msg=result)
        post_paths = [requests.utils.urlparse(u).path for u, _, _ in posts]
        self.assertEqual(post_paths, [
            "/api/auth/signin/openai",
            "/backend-api/sentinel/req",
            "/api/accounts/password/verify",
            "/api/accounts/mfa/issue_challenge",
            "/backend-api/sentinel/req",
            "/api/accounts/mfa/verify",
        ])
        self.assertEqual(posts[2][1]["openai-auth-page"], "login-ap-1")
        self.assertEqual(posts[3][1]["openai-auth-page"], "login-ap-2")
        self.assertEqual(posts[5][1]["openai-auth-page"], "login-ap-2")

        # 2) 无本地密码时，按 pending 标志直接 passwordless/send-otp -> email-otp/validate。
        db.insert_account(email="no-password@example.com", access_token="old-token")
        otp_session = self._new_real_session()
        otp_posts = []

        def post_direct_otp(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            otp_posts.append((url, CaseInsensitiveDict(headers), data))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s4"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/passwordless/send-otp":
                return self._resp(url, {
                    "page": {"type": "email_otp_verification"},
                    "continue_url": "https://auth.openai.com/email-verification?auth_page=otp-ap-2",
                })
            if path == "/api/accounts/email-otp/validate":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        otp_session.get = lambda url, **kw: get_complete(url, **kw) if "/api/auth/session" not in url else self._resp(url, {
            "accessToken": "direct-otp-access",
            "user": {"id": "u-otp", "email": "no-password@example.com"},
            "account": {"id": "a-otp", "planType": "free"},
            "expires": "2030-01-01T00:00:00Z",
        })
        otp_session.post = post_direct_otp
        with self._e2e_harness(lambda **_kw: otp_session):
            otp_result = registration.run_registration("no-password@example.com", "OTP User", "1995-01-01")

        self.assertTrue(otp_result["success"], msg=otp_result)
        self.assertEqual(otp_result["registration"]["password_state"], "not_attempted")
        self.assertFalse(db.get_account_credentials("no-password@example.com")["registration_password"])
        otp_paths = [requests.utils.urlparse(u).path for u, _, _ in otp_posts]
        self.assertEqual(otp_paths, [
            "/api/auth/signin/openai",
            "/backend-api/sentinel/req",
            "/api/accounts/passwordless/send-otp",
            "/backend-api/sentinel/req",
            "/api/accounts/email-otp/validate",
        ])
        self.assertNotIn("content-type", otp_posts[2][1])
        self.assertEqual(otp_posts[2][1]["openai-auth-page"], "login-ap-1")
        self.assertEqual(otp_posts[4][1]["openai-auth-page"], "otp-ap-2")
        passwordless_headers = otp_posts[2][1]
        self.assertNotIn("traceparent", passwordless_headers)
        self.assertNotIn("tracestate", passwordless_headers)
        self.assertFalse(any(name.lower().startswith("x-datadog-") for name in passwordless_headers))
        self.assertIn("traceparent", otp_posts[4][1])
        self.assertIn("tracestate", otp_posts[4][1])
        self.assertIn("x-datadog-trace-id", otp_posts[4][1])
        self.assertEqual(passwordless_headers["x-openai-document-navigation-id"],
                         otp_posts[4][1]["x-openai-document-navigation-id"])
        self.assertNotEqual(passwordless_headers["x-access-flow-invocation-id"],
                            otp_posts[4][1]["x-access-flow-invocation-id"])

        # 3) 直接落到 /log-in（不走 dump）且本地已有密码时，同样优先 verify_login_password 且不预先 send_email_otp。
        db.insert_account(
            email="loginlanding@example.com",
            access_token="old-token",
            extra={"registration_password": "Login-Landing-Pass-1!"},
        )
        login_session = self._new_real_session()
        login_gets = []
        login_posts = []

        def get_login_landing(url, *, headers, allow_redirects=True, **_kwargs):
            login_gets.append(requests.utils.urlparse(url).path)
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-ll"})
            if path == "/oauth/authorize":
                return self._resp("https://auth.openai.com/log-in?auth_page=ll-ap-1")
            if path in ("/api/auth/callback/openai", "/"):
                return self._resp("https://chatgpt.com/")
            if path == "/api/auth/session":
                return self._resp(url, {
                    "accessToken": "ll-access",
                    "user": {"id": "u-ll", "email": "loginlanding@example.com"},
                    "account": {"id": "a-ll", "planType": "free"},
                    "expires": "2030-01-01T00:00:00Z",
                })
            raise AssertionError(f"unexpected GET on /log-in priority flow: {url}")

        def post_login_landing(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            login_posts.append(requests.utils.urlparse(url).path)
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s_ll"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/password/verify":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        login_session.get = get_login_landing
        login_session.post = post_login_landing
        with self._e2e_harness(lambda **_kw: login_session):
            ll_result = registration.run_registration("loginlanding@example.com", "Login User", "1995-01-01")

        self.assertTrue(ll_result["success"], msg=ll_result)
        self.assertNotIn("/api/accounts/client_auth_session_dump", login_gets)
        self.assertNotIn("/api/accounts/email-otp/send", login_gets)
        self.assertEqual(login_posts, [
            "/api/auth/signin/openai",
            "/backend-api/sentinel/req",
            "/api/accounts/password/verify",
        ])

        # 4) 完整老号在 dump -> password/verify 后若意外返回 about_you（无 post_signup），继续被 existing_profile_unexpected 阻断。
        unexpected_session = self._new_real_session()
        unexpected_posts = []

        def post_unexpected(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            unexpected_posts.append(requests.utils.urlparse(url).path)
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s_unexp"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/password/verify":
                return self._resp(url, {"page": {"type": "about_you"}, "continue_url": "https://auth.openai.com/about-you"})
            raise AssertionError(f"unexpected POST: {url}")

        unexpected_session.get = get_complete
        unexpected_session.post = post_unexpected
        with self._e2e_harness(lambda **_kw: unexpected_session):
            unexpected_result = registration.run_registration("existing2fa@example.com", "Old User", "1995-01-01")

        self.assertFalse(unexpected_result["success"])
        self.assertEqual(unexpected_result["error_code"], "existing_profile_unexpected")
        self.assertNotIn("/api/accounts/create_account", unexpected_posts)

    def test_e2e_existing_passwordless_only_uses_passwordless_send_otp(self):
        from requests.structures import CaseInsensitiveDict

        # 即使本地存有密码，只要 login_methods 不包含 password，就直接跳过 password/verify 并调用 passwordless/send-otp。
        db.insert_account(
            email="otp-only@example.com",
            access_token="old-token",
            extra={"registration_password": "Stale-Pass-1!"},
        )
        session = self._new_real_session()
        posts = []

        def get(url, *, headers, allow_redirects=True, **_kwargs):
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-otponly"})
            if path == "/oauth/authorize":
                return self._resp("https://auth.openai.com/email-verification?auth_page=otp-ap-1")
            if path == "/api/accounts/client_auth_session_dump":
                return self._resp(url, {
                    "client_auth_session": {
                        "email_verification_mode": "passwordless_login",
                        "passwordless_email_otp_send_pending": True,
                        "login_methods": [{"type": "passwordless_otp"}],
                    },
                })
            if path in ("/api/auth/callback/openai", "/"):
                return self._resp("https://chatgpt.com/")
            if path == "/api/auth/session":
                return self._resp(url, {
                    "accessToken": "otponly-access",
                    "user": {"id": "u-otp", "email": "otp-only@example.com"},
                    "account": {"id": "a-otp", "planType": "free"},
                    "expires": "2030-01-01T00:00:00Z",
                })
            raise AssertionError(f"unexpected GET: {url}")

        def post(url, *, headers, data=None, allow_redirects=False, **_kwargs):
            posts.append((url, CaseInsensitiveDict(headers), data))
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=s5"})
            if path == "/backend-api/sentinel/req":
                flow = json.loads(data)["flow"]
                return self._resp(url, {"token": f"tok-{flow}", "so": {"required": False}})
            if path == "/api/accounts/passwordless/send-otp":
                return self._resp(url, {
                    "page": {"type": "email_otp_verification"},
                    "continue_url": "https://auth.openai.com/email-verification?auth_page=otp-ap-2",
                })
            if path == "/api/accounts/email-otp/validate":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        session.get = get
        session.post = post
        with self._e2e_harness(lambda **_kw: session):
            result = registration.run_registration("otp-only@example.com", "Otp User", "1995-01-01")

        self.assertTrue(result["success"], msg=result)
        post_paths = [requests.utils.urlparse(u).path for u, _, _ in posts]
        self.assertNotIn("/api/accounts/password/verify", post_paths)
        self.assertIn("/api/accounts/passwordless/send-otp", post_paths)
        self.assertEqual(posts[2][1]["openai-auth-page"], "otp-ap-1")
        self.assertEqual(posts[4][1]["openai-auth-page"], "otp-ap-2")
        passwordless_headers = posts[2][1]
        self.assertNotIn("traceparent", passwordless_headers)
        self.assertNotIn("tracestate", passwordless_headers)
        self.assertFalse(any(name.lower().startswith("x-datadog-") for name in passwordless_headers))
        self.assertIn("traceparent", posts[4][1])
        self.assertEqual(passwordless_headers["x-openai-document-navigation-id"],
                         posts[4][1]["x-openai-document-navigation-id"])
        self.assertNotEqual(passwordless_headers["x-access-flow-invocation-id"],
                            posts[4][1]["x-access-flow-invocation-id"])

    def _authorize_session(self, final_response, *, target=None):
        session = self._new_real_session()
        session.get = Mock(side_effect=[
            self._resp("https://chatgpt.com/api/auth/csrf", {"csrfToken": "csrf"}),
            self._resp("https://auth.openai.com/oauth/authorize", status=302,
                       headers={"location": "/intermediate"}),
            self._resp("https://auth.openai.com/intermediate", status=302,
                       headers={"location": target or getattr(final_response, "url", "") or "/landing"}),
            final_response,
        ])
        session.post = Mock(return_value=self._resp(
            "https://chatgpt.com/api/auth/signin/openai", {"url": "https://auth.openai.com/oauth/authorize"},
        ))
        return session

    def test_unclassified_redirect_chain_ends_without_probe_or_credentials(self):
        email = "unknown@example.test"
        db.save_registration_password_candidate(email, "prior-candidate")
        before = db.get_account_by_email(email)
        final = self._resp("https://auth.openai.com/unclassified", {
            "page": {"type": "create_account_password"}, "continue_url": "/create-account/password",
        }, headers={"Content-Type": "application/json"})
        session = self._authorize_session(final)
        with self._e2e_harness(lambda **kwargs: session), \
                patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1):
            result = registration.run_registration(email, "Test User", "1995-01-01")
        self.assertEqual(result["error_code"], "authorize_landing_unknown")
        self.assertEqual(result["registration"]["password_state"], "not_attempted")
        self.assertEqual([requests.utils.urlparse(c.args[0]).path for c in session.get.call_args_list], [
            "/api/auth/csrf", "/oauth/authorize", "/intermediate", "/unclassified",
        ])
        session.post.assert_called_once()
        self.assertTrue(session.post.call_args.args[0].startswith("https://chatgpt.com/api/auth/signin/openai"))
        self.assertEqual(db.get_account_by_email(email), before)
        self.assertTrue(session.closed)

    def test_landing_diagnostics_follow_each_final_response_and_last_job_error(self):
        email = "redirect@example.test"
        job = db.create_job(email_source="manual", email=email)
        sessions = [self._authorize_session(self._resp(
            f"https://private-user:private-pass@auth.example.test/{path}?state=private-state#private-fragment",
            {"page": {"type": "private-payload"}}, status=status,
            headers={"Set-Cookie": "id=private-cookie", "Content-Type": "application/json"}, text="private-body",
        )) for path, status in (("first", 200), ("last/mfa-challenge/private-value", 202))]
        pending = iter(sessions)
        with self._e2e_harness(lambda **kwargs: next(pending)), self.assertLogs(level="INFO") as logs, \
                patch.object(registration_service, "_prepare_registration_args",
                             return_value=(email, "Test User", "1995-01-01")):
            registration_service._run_one_job(job["id"], job["log_file"])
        stored = db.get_job(job["id"])
        task_log = registration_service.read_job_log(job["id"])
        warnings = [line for line in task_log.splitlines()
                    if "[WARNING]" in line and "authorize_landing_unknown" in line]
        self.assertEqual(len(warnings), 2, task_log)
        for expected in ("1/2", "status=200", "auth.example.test/first", "未匹配已知路径", "将整轮重试"):
            self.assertIn(expected, warnings[0])
        for expected in ("2/2", "status=202", "auth.example.test/last/mfa-challenge/<redacted>", "轮次或国家校验额度耗尽"):
            self.assertIn(expected, warnings[1])
        self.assertNotIn("将整轮重试", warnings[1])
        self.assertEqual(stored["status"], "failed")
        self.assertIn("auth.example.test/last", stored["error_message"])
        self.assertIn("未匹配已知路径", stored["error_message"])
        self.assertNotIn("/first", stored["error_message"])
        self.assertIn("最终落点: auth.example.test/first", task_log)
        for output in (task_log, "\n".join(logs.output), stored["error_message"], str(stored["registration"])):
            self.assertNotIn("private-", output)
        for session in sessions:
            self.assertEqual(session.get.call_count, 4)
            session.post.assert_called_once()

    def test_unsafe_landing_or_missing_status_still_has_safe_diagnostics(self):
        for url, safe in (
            ("", "<unknown-url>"), ("https://[invalid/private-path", "<unknown-url>"),
            ("not a valid url", "<unknown-url>"),
            ("https://auth.example.test/page\r\nprivate-injected", "<unknown-url>"),
            ("https://auth.example.test/a/private-user@example.test", "auth.example.test/a/<redacted>"),
            ("https://auth.example.test/a/private%40example.test", "auth.example.test/a/<redacted>"),
            ("https://auth.example.test/a/123456", "auth.example.test/a/<redacted>"),
            ("https://auth.example.test/token/private-token", "auth.example.test/token/<redacted>"),
        ):
            response = self._resp(url, text="private-body")
            del response.status_code
            session = self._authorize_session(response, target="/landing")
            with self.subTest(url=url), self._e2e_harness(lambda **kwargs: session), \
                    patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1), \
                    self.assertLogs(level="INFO") as logs:
                result = registration.run_registration("redacted@example.test", "Test User", "1995-01-01")
            self.assertEqual(result["error_code"], "authorize_landing_unknown")
            self.assertIn(f"status=unknown landing={safe}", result["error"])
            output = "\n".join(logs.output)
            self.assertIn("1/1", output)
            self.assertIn("轮次或国家校验额度耗尽", output)
            self.assertNotIn("private", output + result["error"])
            self.assertEqual(session.get.call_count, 4)
            session.post.assert_called_once()

    def test_authorize_navigation_errors_keep_original_classification(self):
        url = "https://auth.openai.com/unclassified?state=private-query"
        for failure, category in (
            (requests.ConnectionError(), "network"), (requests.Timeout(), "network"),
            (requests.exceptions.ProxyError(), "network"),
            (self._resp(url, status=403), "unknown"), (self._resp(url, status=502), "unknown"),
            (self._resp(url, status=403, headers={"cf-mitigated": "challenge"}), "network"),
            (self._resp(url, status=502, headers={"cf-mitigated": "challenge"}), "network"),
        ):
            with self.subTest(failure=failure):
                sessions = []

                def new_session(**kwargs):
                    sessions.append(self._authorize_session(failure))
                    return sessions[-1]

                with self._e2e_harness(new_session):
                    result = registration.run_registration("nav@example.test", "Test User", "1995-01-01")
                self.assertEqual(len(sessions), 2 if category == "network" else 1)
                self.assertEqual(result["error_stage"], "authorize")
                self.assertIsNone(result["error_code"])
                self.assertEqual(result["failure_category"], category)
                self.assertNotIn("private-query", result["error"])
                for session in sessions:
                    self.assertEqual(session.get.call_count, 4)
                    session.post.assert_called_once()

    def test_authorize_rejection_or_unfinished_redirect_is_not_an_unknown_landing(self):
        url = "https://auth.openai.com/other"
        for response in (
            self._resp(url, status=302), self._resp(url, headers={"cf-mitigated": "challenge"}),
            self._resp(url + "?error=access_denied"),
            self._resp(url, {"error": {"code": "access_denied"}}, headers={"Content-Type": "application/json"}),
            self._resp(url, {"success": False}, headers={"Content-Type": "application/json"}),
        ):
            session = self._authorize_session(response)
            with self.subTest(response=response), self._e2e_harness(lambda **kwargs: session):
                result = registration.run_registration("denied@example.test", "Test User", "1995-01-01")
            self.assertEqual(result["error_stage"], "authorize")
            self.assertNotEqual(result["error_code"], "authorize_landing_unknown")
            self.assertFalse(result["retryable_round"])
            self.assertEqual(session.get.call_count, 4)
            session.post.assert_called_once()

    def test_dump_non_200_does_not_advance_registration(self):
        for status, category in ((201, "unknown"), (302, "unknown"), (403, "unknown"), (502, "unknown"),
                                 (410, "account"), (None, "network")):
            with self.subTest(status=status):
                session = self._new_real_session()
                posts = []

                def get(url, **_kwargs):
                    path = requests.utils.urlparse(url).path
                    if path == "/api/auth/csrf":
                        return self._resp(url, {"csrfToken": "csrf"})
                    if path == "/oauth/authorize":
                        return self._resp("https://auth.openai.com/email-verification?auth_page=initial")
                    if path == "/api/accounts/client_auth_session_dump":
                        if status is None:
                            raise requests.ConnectionError("connection reset")
                        payload = {"client_auth_session": {"email_verification_mode": "passwordless_signup"},
                                   "continue_url": "/email-verification?auth_page=ignored"}
                        if status == 410:
                            payload["error"] = {"code": "account_deactivated"}
                        return self._resp(url, payload, status=status)
                    self.fail(f"Unexpected GET {path}")

                def post(url, **_kwargs):
                    posts.append(requests.utils.urlparse(url).path)
                    return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize"})

                session.get = get
                session.post = post
                with self._e2e_harness(lambda **_kw: session), \
                        patch.object(registration._protocol_cfg, "OPENAI_REGISTRATION_ROUND_MAX_ATTEMPTS", 1):
                    result = registration.run_registration("non-200@example.com", "Test User", "1995-01-01")
                self.assertFalse(result["success"])
                self.assertEqual(result["failure_category"], category)
                if status in (201, 302):
                    self.assertEqual(result["error_code"], "account_state_unknown")
                self.assertEqual(result["error_stage"], "classification_probe")
                self.assertEqual(session.auth_page, "initial")
                self.assertEqual(posts, ["/api/auth/signin/openai"])

    def test_e2e_client_auth_session_dump_failure_stops_or_retries_without_blind_register(self):
        # 1) 非预期 JSON/缺失 mode：不回退 new_password，不调 user/register，归类 unknown。
        bad_session = self._new_real_session()
        bad_posts = []

        def get_bad(url, *, headers, allow_redirects=True, **_kwargs):
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-bad"})
            if path == "/oauth/authorize":
                return self._resp("https://auth.openai.com/email-verification?auth_page=bad-ap-1")
            if path == "/api/accounts/client_auth_session_dump":
                return self._resp(url, {"client_auth_session": {}})
            raise AssertionError(f"unexpected GET: {url}")

        bad_session.get = get_bad
        bad_session.post = lambda url, *, headers, data=None, **_kw: (
            bad_posts.append(requests.utils.urlparse(url).path)
            or self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=bad"})
        )
        with self._e2e_harness(lambda **_kw: bad_session):
            bad_result = registration.run_registration("bad-dump@example.com", "Bad User", "1995-01-01")

        self.assertFalse(bad_result["success"])
        self.assertEqual(bad_result["error_stage"], "classification_probe")
        self.assertEqual(bad_result["error_code"], "account_state_unknown")
        self.assertEqual(bad_result["failure_category"], "unknown")
        self.assertFalse(bad_result["retryable_round"])
        self.assertEqual(bad_posts, ["/api/auth/signin/openai"])

        # 2) pre-account dump 遇到 CF 403 -> 第 1 轮归 network 并换新会话重跑成功。
        round1 = self._new_real_session()
        round2 = self._new_real_session()

        def get_cf_then_ok(cur_session, url, allow_cf=False):
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/csrf":
                return self._resp(url, {"csrfToken": "csrf-retry"})
            if path == "/oauth/authorize":
                return self._resp("https://auth.openai.com/email-verification?auth_page=retry-ap-1")
            if path == "/api/accounts/client_auth_session_dump":
                if allow_cf:
                    return self._resp(url, status=403, headers={"cf-mitigated": "challenge"})
                return self._resp(url, {"client_auth_session": {"email_verification_mode": "passwordless_signup"}})
            if path == "/api/accounts/email-otp/send":
                return self._resp("https://auth.openai.com/email-verification?auth_page=retry-ap-2")
            if path in ("/api/auth/callback/openai", "/"):
                return self._resp("https://chatgpt.com/")
            if path == "/api/auth/session":
                return self._resp(url, {
                    "accessToken": "retry-access",
                    "user": {"id": "u-retry", "email": "retry@example.com"},
                    "account": {"id": "a-retry", "planType": "free"},
                    "expires": "2030-01-01T00:00:00Z",
                })
            raise AssertionError(f"unexpected GET: {url}")

        def post_round2(url, *, headers=None, data=None, allow_redirects=False, **_kw):
            path = requests.utils.urlparse(url).path
            if path == "/api/auth/signin/openai":
                return self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=r2"})
            if path == "/backend-api/sentinel/req":
                return self._resp(url, {"token": f"tok-{json.loads(data)['flow']}", "so": {"required": False}})
            if path == "/api/accounts/user/register":
                return self._resp(url, {"continue_url": "/api/accounts/email-otp/send"})
            if path == "/api/accounts/email-otp/validate":
                return self._resp(url, {"continue_url": "https://auth.openai.com/about-you?auth_page=retry-ap-3", "page": {"type": "about_you"}})
            if path == "/api/accounts/create_account":
                return self._resp(url, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        round1.get = lambda url, **_kw: get_cf_then_ok(round1, url, allow_cf=True)
        round1.post = lambda url, **_kw: self._resp(url, {"url": "https://auth.openai.com/oauth/authorize?state=r1"})
        round2.get = lambda url, **_kw: get_cf_then_ok(round2, url, allow_cf=False)
        round2.post = post_round2
        sessions = iter([round1, round2])
        with self._e2e_harness(lambda **_kw: next(sessions)):
            retry_result = registration.run_registration("retry@example.com", "Retry User", "1995-01-01")

        self.assertTrue(retry_result["success"], msg=retry_result)
        self.assertEqual(retry_result["access_token"], "retry-access")


if __name__ == "__main__":
    unittest.main()
