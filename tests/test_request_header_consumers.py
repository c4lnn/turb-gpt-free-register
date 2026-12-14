# -*- coding: utf-8 -*-
"""非目标消费者使用真实场景头，网络响应全部由测试提供。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from requests.cookies import RequestsCookieJar
from requests.structures import CaseInsensitiveDict

from core.openai.account import account_export, totp_enrollment
from core.openai.auth import chatgpt_bootstrap
from core.openai.codex import codex_oauth
from core.openai.commerce import chatgpt_plan
from core.openai.transport.session import BrowserSession


_HIGH_ENTROPY = {
    "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
    "sec-ch-ua-platform-version", "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-model",
}
_NAVIGATION_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/jxl,image/avif,image/webp,image/apng,"
    "*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
)


def _session():
    session = BrowserSession.__new__(BrowserSession)
    session.browser_profile = {
        "user_agent": "Synthetic Chrome/146.0.0.0",
        "accept_language": "ja-JP,ja;q=0.9",
        "navigator_language": "ja-JP",
        "send_client_hints": True,
        "sec_ch_ua": '"Chromium";v="146"',
        "sec_ch_ua_mobile": "?0",
        "sec_ch_ua_platform": '"Windows"',
        "chrome_full_version": "146.0.1234.5",
        "sec_ch_ua_full_version_list": '"Chromium";v="146.0.1234.5"',
        "sec_ch_ua_platform_version": '"15.0.0"',
        "sec_ch_ua_arch": '"x86"',
        "sec_ch_ua_bitness": '"64"',
        "sec_ch_ua_model": '""',
        "timezone_offset_minutes": 540,
        "geo": {"country": "JP"},
    }
    session.device_id = "synthetic-device"
    session.oai_session_id = "synthetic-session"
    session.datadog_origin = "rum"
    session.datadog_trace_id = "123"
    session.datadog_parent_id = "456"
    session.document_navigation_id = "synthetic-document"
    session.get = Mock()
    session.post = Mock()
    return session


def _response(payload):
    return SimpleNamespace(
        status_code=200, headers={}, text="", json=lambda: payload,
        raise_for_status=lambda: None,
    )


class AccountExportHeaderConsumerTests(unittest.TestCase):
    def test_callback_chain_and_session_keep_high_entropy_opt_in_isolated(self):
        for include in (False, True):
            with self.subTest(include=include):
                session = _session()
                callback = "https://chatgpt.com/api/auth/callback/openai?code=synthetic"
                session.get.side_effect = [
                    SimpleNamespace(status_code=302, headers={"location": callback}),
                    SimpleNamespace(status_code=302, headers={"location": "/"}),
                    SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
                    _response({"accessToken": "synthetic-token"}),
                ]
                account_export.follow_oauth_callback(
                    session, "https://auth.openai.com/authorize/continue", referer="https://auth.openai.com/",
                    user_initiated=False, include_high_entropy=include,
                    preserve_fetch_user_on_redirects=True,
                )
                result = account_export.fetch_session(session, include_high_entropy=include)
                self.assertEqual(result["accessToken"], "synthetic-token")
                expected = {
                    "sec-ch-ua-full-version": session.browser_profile["chrome_full_version"],
                    "sec-ch-ua-full-version-list": session.browser_profile["sec_ch_ua_full_version_list"],
                    "sec-ch-ua-platform-version": session.browser_profile["sec_ch_ua_platform_version"],
                    "sec-ch-ua-arch": session.browser_profile["sec_ch_ua_arch"],
                    "sec-ch-ua-bitness": session.browser_profile["sec_ch_ua_bitness"],
                    "sec-ch-ua-model": session.browser_profile["sec_ch_ua_model"],
                } if include else {}
                for index, call in enumerate(session.get.call_args_list):
                    headers = CaseInsensitiveDict(call.kwargs["headers"])
                    self.assertEqual({key: value for key, value in headers.items() if key in _HIGH_ENTROPY}, expected)
                    self.assertEqual(headers["accept"], _NAVIGATION_ACCEPT if index < 3 else "*/*")
                    self.assertEqual(headers["priority"], "u=0, i" if index < 3 else "u=1, i")
                    self.assertNotIn("sec-fetch-user", headers)
                    self.assertNotIn("traceparent", headers)
                self.assertEqual([call.kwargs["headers"]["sec-fetch-site"] for call in session.get.call_args_list],
                                 ["same-origin", "cross-site", "cross-site", "same-origin"])
                for idx, call in enumerate(session.get.call_args_list[:3]):
                    self.assertFalse(call.kwargs["allow_redirects"])
                    self.assertEqual(call.kwargs.get("stream"), True if idx in (1, 2) else None)
                session_headers = CaseInsensitiveDict(session.get.call_args_list[3].kwargs["headers"])
                self.assertNotIn("content-type", session_headers)
                nextauth_defaults = session.get_nextauth_headers()
                self.assertEqual(nextauth_defaults["content-type"], "application/json")
                self.assertFalse(_HIGH_ENTROPY.intersection(nextauth_defaults))

    def test_callback_redirect_statuses_preserve_only_enabled_navigation_chains(self):
        for direct in (False, True):
            for status in (301, 302, 303, 307, 308):
                for preserve in (False, True):
                    with self.subTest(direct=direct, status=status, preserve=preserve):
                        session = _session()
                        auth_url = "https://auth.openai.com/authorize/continue"
                        callback = "https://chatgpt.com/api/auth/callback/openai?code=synthetic"
                        start = callback if direct else auth_url
                        session.get.side_effect = (
                            [] if direct else [SimpleNamespace(status_code=status, headers={"Location": callback})]
                        ) + [
                            SimpleNamespace(status_code=status, headers={"location": "/"}),
                            SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
                            _response({"accessToken": "synthetic-token"}),
                        ]

                        info, token = account_export.complete_auth_session(
                            session, start, referer="https://auth.openai.com/",
                            include_high_entropy=True, preserve_fetch_user_on_redirects=preserve,
                        )

                        self.assertEqual(info["accessToken"], token)
                        calls = session.get.call_args_list
                        targets = ([auth_url] if not direct else []) + [callback, "https://chatgpt.com/"]
                        self.assertEqual([call.args[0] for call in calls],
                                         targets + ["https://chatgpt.com/api/auth/session"])
                        for index, call in enumerate(calls):
                            headers = CaseInsensitiveDict(call.kwargs["headers"])
                            navigate = index < len(targets)
                            self.assertEqual(headers.get("sec-fetch-user"),
                                             "?1" if navigate and (index == 0 or preserve) else None)
                            self.assertEqual(headers["sec-fetch-site"],
                                             "same-origin" if (not direct and index == 0) or not navigate else "cross-site")
                            self.assertEqual(headers["priority"], "u=0, i" if navigate else "u=1, i")
                            self.assertTrue(_HIGH_ENTROPY.issubset(headers))
                            self.assertNotIn("openai-auth-page", headers)
                            if navigate:
                                self.assertFalse(call.kwargs["allow_redirects"])
                                self.assertEqual(call.kwargs.get("stream"),
                                                 None if call.args[0] == auth_url else True)
                            else:
                                self.assertNotIn("content-type", headers)
                        session.post.assert_not_called()

    def test_user_initiated_callback_and_workspace_select_headers(self):
        for include in (False, True):
            for preserve in (False, True):
                with self.subTest(include=include, preserve=preserve):
                    session = _session()
                    session.auth_page = "workspace-auth-page"
                    session.session = SimpleNamespace(cookies={})
                    auth_url = "https://auth.openai.com/authorize/continue?state=s"
                    workspace = "https://auth.openai.com/workspace"
                    callback = "https://chatgpt.com/api/auth/callback/openai?code=ok"
                    session.get.side_effect = [
                        SimpleNamespace(status_code=302, headers={"location": workspace}),
                        SimpleNamespace(status_code=200, headers={}, url=workspace,
                                        text='{"workspace_id":"ws-consumer"}'),
                        SimpleNamespace(status_code=302, headers={"location": "/"}),
                        SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
                        _response({"accessToken": "workspace-token"}),
                    ]
                    session.post.return_value = SimpleNamespace(
                        status_code=200, headers={}, json=lambda: {"continue_url": callback},
                    )
                    requests = Mock()
                    requests.attach_mock(session.get, "get")
                    requests.attach_mock(session.post, "post")

                    account_export.complete_auth_session(
                        session, auth_url, referer="https://auth.openai.com/email-verification",
                        include_high_entropy=include, preserve_fetch_user_on_redirects=preserve,
                    )

                    self.assertEqual([(call[0], call.args[0]) for call in requests.mock_calls], [
                        ("get", auth_url), ("get", workspace),
                        ("post", "https://auth.openai.com/api/accounts/workspace/select"),
                        ("get", callback), ("get", "https://chatgpt.com/"),
                        ("get", "https://chatgpt.com/api/auth/session"),
                    ])
                    calls = session.get.call_args_list
                    self.assertEqual([c.kwargs["allow_redirects"] for c in calls[:4]], [False] * 4)
                    self.assertEqual([c.kwargs["headers"].get("sec-fetch-user") for c in calls],
                                     ["?1", "?1" if preserve else None, None, None, None])
                    self.assertEqual([c.kwargs["headers"]["sec-fetch-site"] for c in calls],
                                     ["same-origin", "same-origin", "cross-site", "cross-site", "same-origin"])
                    self.assertEqual([c.kwargs.get("stream") for c in calls], [None, None, True, True, None])
                    for index, call in enumerate(calls):
                        headers = CaseInsensitiveDict(call.kwargs["headers"])
                        self.assertEqual(_HIGH_ENTROPY.intersection(headers), _HIGH_ENTROPY if include else set())
                        self.assertEqual(headers["accept"], _NAVIGATION_ACCEPT if index < 4 else "*/*")
                        self.assertEqual(headers["referer"], "https://auth.openai.com/email-verification"
                                         if index < 4 else "https://chatgpt.com/")
                        self.assertEqual(headers["priority"], "u=0, i" if index < 4 else "u=1, i")
                        self.assertNotIn("openai-auth-page", headers)
                    session_headers = CaseInsensitiveDict(calls[-1].kwargs["headers"])
                    self.assertNotIn("content-type", session_headers)
                    post = session.post.call_args
                    self.assertEqual(json.loads(post.kwargs["data"]), {"workspace_id": "ws-consumer"})
                    self.assertFalse(post.kwargs["allow_redirects"])
                    post_headers = CaseInsensitiveDict(post.kwargs["headers"])
                    self.assertEqual(post_headers["origin"], "https://auth.openai.com")
                    self.assertEqual(post_headers["referer"], workspace)
                    self.assertEqual(post_headers["sec-fetch-site"], "same-origin")
                    self.assertEqual(post_headers["sec-fetch-mode"], "cors")
                    self.assertEqual(post_headers["sec-fetch-dest"], "empty")
                    self.assertEqual(post_headers["priority"], "u=1, i")
                    self.assertEqual(post_headers["openai-auth-page"], "workspace-auth-page")
                    self.assertEqual(post_headers["x-openai-document-navigation-id"], "synthetic-document")
                    self.assertTrue(post_headers["x-access-flow-invocation-id"])
                    self.assertEqual(post_headers["sec-ch-ua"], session.browser_profile["sec_ch_ua"])
                    self.assertEqual(post_headers["sec-ch-ua-mobile"], "?0")
                    self.assertEqual(post_headers["sec-ch-ua-platform"], '"Windows"')
                    self.assertFalse(_HIGH_ENTROPY.intersection(post_headers))
                    self.assertNotIn("sec-fetch-user", post_headers)

    def test_direct_passwordless_otp_keeps_trace_exclusion_and_auth_context(self):
        from core.openai.auth import openai_auth
        from core.openai.auth.auth_flow import AuthActions, AuthContext, AuthEntry, AuthPurpose, run_auth_flow
        from core.openai.register.registration_flow import _prepare_registration_login_otp

        for password, methods in (("", ["password", "email_otp"]), ("saved-password", ["email_otp"])):
            with self.subTest(password_available=bool(password)):
                session = _session()
                session.auth_page = "entry-auth-page"
                session.post.return_value = _response({
                    "page": {"type": "email_otp_verification"},
                    "continue_url": "https://auth.openai.com/email-verification?auth_page=otp-auth-page",
                })
                callback = "https://chatgpt.com/api/auth/callback/openai?code=fixture"
                state = {
                    "kind": "existing", "step": "otp",
                    "classification_source": "client_auth_session_dump",
                    "login_methods": methods, "passwordless_email_otp_send_pending": True,
                    "page": {"type": "email_otp_verification"},
                }
                validate = Mock(return_value={"continue_url": callback})
                finalize = Mock(return_value=({"accessToken": "fresh-token"}, "fresh-token"))
                with patch.object(openai_auth, "request_sentinel_token", return_value={"token": "fixture"}), \
                     patch.object(openai_auth, "build_sentinel_header", return_value=("validated-main", "unused-so")), \
                     patch.object(openai_auth, "verify_login_password") as verify:
                    def verify_otp(ctx):
                        current_state, after_ts = _prepare_registration_login_otp(session, ctx.state, 1.0)
                        ctx.callback_referer = "https://auth.openai.com/email-verification"
                        return validate(current_state, after_ts, None)

                    result = run_auth_flow(
                        AuthContext(session, "fixture@example.test", AuthPurpose.REGISTRATION,
                                    AuthEntry.REGISTRATION, state=state, password=password),
                        AuthActions(otp=verify_otp, finalize=lambda ctx: finalize(
                            openai_auth.get_auth_continue_url(ctx.state), ctx.callback_referer,
                        )[0]),
                    )
                self.assertEqual(result.access_token, "fresh-token")
                verify.assert_not_called()
                session.post.assert_called_once()
                self.assertEqual(session.post.call_args.args[0],
                                 "https://auth.openai.com/api/accounts/passwordless/send-otp")
                headers = CaseInsensitiveDict(session.post.call_args.kwargs["headers"])
                self.assertEqual(headers["accept"], "*/*")
                self.assertEqual(headers["origin"], "https://auth.openai.com")
                self.assertEqual(headers["referer"], "https://auth.openai.com/")
                self.assertEqual(headers["priority"], "u=1, i")
                self.assertEqual(headers["openai-auth-page"], "entry-auth-page")
                self.assertEqual(headers["x-openai-document-navigation-id"], "synthetic-document")
                self.assertTrue(headers["x-access-flow-invocation-id"])
                self.assertEqual(headers["openai-sentinel-token"], "validated-main")
                self.assertTrue(_HIGH_ENTROPY.issubset(headers))
                self.assertFalse(session.post.call_args.kwargs["allow_redirects"])
                for omitted in ("content-type", "traceparent", "tracestate", "openai-sentinel-so-token"):
                    self.assertNotIn(omitted, headers)
                self.assertFalse(any(key.startswith("x-datadog-") for key in headers))
                self.assertEqual(session.auth_page, "otp-auth-page")
                self.assertEqual(validate.call_args.args[0]["page"]["type"], "email_otp_verification")
                finalize.assert_called_once_with(callback, "https://auth.openai.com/email-verification")

    def test_reauth_preserves_standard_csrf_signin_and_token_source(self):
        for bind_device in (False, True):
            with self.subTest(bind_device=bind_device):
                session = _session()
                jar = RequestsCookieJar()
                jar.set("oai-did", "cookie-device", domain=".chatgpt.com", path="/")
                session.session = SimpleNamespace(cookies=SimpleNamespace(jar=jar))
                session.get.return_value = _response({"csrfToken": "fresh-csrf"})
                session.post.return_value = _response({"url": "https://auth.openai.com/oauth/authorize?state=test"})

                result = account_export._trigger_reauth_with_retry(
                    session, "test+tag@example.test", bind_device_from_csrf=bind_device,
                )

                self.assertEqual(result, "https://auth.openai.com/oauth/authorize?state=test")
                session.get.assert_called_once()
                session.post.assert_called_once()
                self.assertEqual(session.get.call_args.args, ("https://chatgpt.com/api/auth/csrf",))
                csrf_headers = CaseInsensitiveDict(session.get.call_args.kwargs["headers"])
                signin_headers = CaseInsensitiveDict(session.post.call_args.kwargs["headers"])
                for headers in (csrf_headers, signin_headers):
                    self.assertEqual(headers["referer"], "https://chatgpt.com/")
                    self.assertEqual(headers["priority"], "u=1, i")
                    self.assertEqual(headers["accept"], "*/*")
                    self.assertEqual(headers["sec-fetch-site"], "same-origin")
                    self.assertEqual(headers["sec-fetch-mode"], "cors")
                    self.assertEqual(headers["sec-fetch-dest"], "empty")
                    self.assertFalse(_HIGH_ENTROPY.intersection(headers))
                    for field in ("cache-control", "pragma", "authorization", "oai-device-id", "traceparent"):
                        self.assertNotIn(field, headers)
                self.assertEqual(csrf_headers["content-type"], "application/json")
                self.assertNotIn("origin", csrf_headers)
                self.assertEqual(signin_headers["content-type"], "application/x-www-form-urlencoded")
                self.assertEqual(signin_headers["origin"], "https://chatgpt.com")
                signin_url = urlparse(session.post.call_args.args[0])
                self.assertEqual(signin_url.path, "/api/auth/signin/openai")
                self.assertEqual(parse_qs(signin_url.query), {
                    "connection": ["password"], "login_hint": ["test+tag@example.test"],
                    "reauth": ["password"], "max_age": ["0"],
                    "ext-oai-did": ["cookie-device" if bind_device else "synthetic-device"],
                })
                self.assertEqual(parse_qs(session.post.call_args.kwargs["data"]), {
                    "callbackUrl": ["https://chatgpt.com/?action=enable&factor=totp"],
                    "csrfToken": ["fresh-csrf"], "json": ["true"],
                })

    def test_reauth_otp_retains_standard_auth_headers_and_validated_credentials(self):
        for so_header in (None, "validated-so"):
            with self.subTest(so_header=so_header):
                session = _session()
                session.post.return_value = _response({"continue_url": "https://chatgpt.com/callback"})
                result = account_export._validate_reauth_otp(session, "012345", "validated-main", so_header)
                self.assertEqual(result, {"continue_url": "https://chatgpt.com/callback"})
                headers = CaseInsensitiveDict(session.post.call_args.kwargs["headers"])
                self.assertEqual(headers["referer"], "https://auth.openai.com/email-verification")
                self.assertEqual(headers["origin"], "https://auth.openai.com")
                self.assertEqual(headers["priority"], "u=1, i")
                self.assertEqual(headers["openai-sentinel-token"], "validated-main")
                self.assertEqual(headers.get("openai-sentinel-so-token"), so_header)
                self.assertEqual(headers["x-openai-document-navigation-id"], "synthetic-document")
                self.assertIn("traceparent", headers)
                self.assertFalse(_HIGH_ENTROPY.intersection(headers))
                self.assertEqual(json.loads(session.post.call_args.kwargs["data"]), {"code": "012345"})

    def test_enrollment_and_activation_reuse_frontend_context(self):
        session = _session()
        session.post.side_effect = [_response({"secret": "synthetic-secret", "session_id": "enrollment"}),
                                    _response({})]
        secret, enrollment = totp_enrollment._enroll_totp(session, "synthetic-token")
        with patch.object(totp_enrollment.pyotp, "TOTP") as totp:
            totp.return_value.now.return_value = "012345"
            self.assertTrue(totp_enrollment._activate_totp(session, "synthetic-token", secret, enrollment))
        self.assertEqual([call.args[0] for call in session.post.call_args_list], [
            "https://chatgpt.com/backend-api/accounts/mfa/enroll",
            "https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment",
        ])
        for call in session.post.call_args_list:
            headers = CaseInsensitiveDict(call.kwargs["headers"])
            self.assertEqual(headers["authorization"], "Bearer synthetic-token")
            self.assertEqual(headers["origin"], "https://chatgpt.com")
            self.assertEqual(headers["content-type"], "application/json")
            self.assertEqual(headers["oai-device-id"], session.device_id)
            self.assertEqual(headers["oai-language"], "ja-JP")
            self.assertEqual(headers["oai-session-id"], session.oai_session_id)
            self.assertEqual(headers["x-datadog-trace-id"], "123")
            self.assertEqual(headers["priority"], "u=1, i")
            self.assertNotIn("openai-sentinel-token", headers)
            self.assertNotIn("traceparent", headers)
            self.assertFalse(_HIGH_ENTROPY.intersection(headers))
        self.assertEqual(json.loads(session.post.call_args_list[0].kwargs["data"]), {"factor_type": "totp"})
        self.assertEqual(json.loads(session.post.call_args_list[1].kwargs["data"]), {
            "code": "012345", "factor_type": "totp", "session_id": "enrollment",
        })

    def test_inline_setup_high_entropy_and_shared_mfa_consumer_isolation(self):
        fast_session = _session()
        expected_high = {
            "sec-ch-ua-full-version": fast_session.browser_profile["chrome_full_version"],
            "sec-ch-ua-full-version-list": fast_session.browser_profile["sec_ch_ua_full_version_list"],
            "sec-ch-ua-platform-version": fast_session.browser_profile["sec_ch_ua_platform_version"],
            "sec-ch-ua-arch": fast_session.browser_profile["sec_ch_ua_arch"],
            "sec-ch-ua-bitness": fast_session.browser_profile["sec_ch_ua_bitness"],
            "sec-ch-ua-model": fast_session.browser_profile["sec_ch_ua_model"],
        }
        fast_session.post.side_effect = [
            _response({"secret": "JBSWY3DPEHPK3PXP", "session_id": "enroll-fast"}),
            _response({"success": True}),
        ]
        fast_session.get.return_value = _response({"mfa_enabled": True})
        with patch.object(account_export, "human_delay"), \
                patch.object(totp_enrollment, "human_delay"), \
                patch.object(totp_enrollment.pyotp, "TOTP") as totp:
            totp.return_value.now.return_value = "123456"
            secret = account_export.setup_2fa_inline(
                fast_session, "fast-token", include_high_entropy=True,
            )
        self.assertEqual(secret, "JBSWY3DPEHPK3PXP")
        self.assertEqual([c.args[0] for c in fast_session.post.call_args_list], [
            "https://chatgpt.com/backend-api/accounts/mfa/enroll",
            "https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment",
        ])
        self.assertEqual([c.args[0] for c in fast_session.get.call_args_list], [
            "https://chatgpt.com/backend-api/accounts/mfa_info",
        ])
        for post_call in fast_session.post.call_args_list:
            headers = CaseInsensitiveDict(post_call.kwargs["headers"])
            self.assertEqual(headers["origin"], "https://chatgpt.com")
            self.assertEqual(headers["content-type"], "application/json")
            self.assertEqual({k: headers[k] for k in _HIGH_ENTROPY}, expected_high)
            for omitted in ("originator", "chatgpt-account-id", "oai-did"):
                self.assertNotIn(omitted, headers)
            self.assertNotIn("source", json.loads(post_call.kwargs["data"]))
        get_headers = CaseInsensitiveDict(fast_session.get.call_args.kwargs["headers"])
        self.assertNotIn("content-type", get_headers)
        self.assertNotIn("origin", get_headers)
        self.assertEqual({k: get_headers[k] for k in _HIGH_ENTROPY}, expected_high)

        standalone_session = _session()
        standalone_session.get.side_effect = [
            _response({"mfa_enabled": False}),
            _response({"mfa_enabled": True}),
        ]
        standalone_session.post.side_effect = [
            _response({"secret": "JBSWY3DPEHPK3PXP", "session_id": "enroll-standalone"}),
            _response({"success": True}),
        ]
        with patch.object(account_export, "human_delay"), \
                patch.object(totp_enrollment, "human_delay"), \
                patch.object(totp_enrollment.pyotp, "TOTP") as totp:
            totp.return_value.now.return_value = "654321"
            secret = account_export.setup_2fa(
                standalone_session,
                "standalone@example.test",
                access_token="existing-token",
                try_existing_access_token=True,
            )
        self.assertEqual(secret, "JBSWY3DPEHPK3PXP")
        for get_call in standalone_session.get.call_args_list:
            headers = CaseInsensitiveDict(get_call.kwargs["headers"])
            self.assertNotIn("content-type", headers)
            self.assertNotIn("origin", headers)
            self.assertFalse(_HIGH_ENTROPY.intersection(headers))
        for post_call in standalone_session.post.call_args_list:
            headers = CaseInsensitiveDict(post_call.kwargs["headers"])
            self.assertEqual(headers["origin"], "https://chatgpt.com")
            self.assertEqual(headers["content-type"], "application/json")
            self.assertFalse(_HIGH_ENTROPY.intersection(headers))


class CodexHeaderConsumerTests(unittest.TestCase):
    def test_json_posts_retain_auth_context_and_optional_validated_so(self):
        for so_header in (None, "validated-so"):
            with self.subTest(so_header=so_header):
                session = _session()
                codex_oauth._post_json(
                    session, "https://auth.openai.com/api/accounts/authorize/continue",
                    {"username": {"kind": "email", "value": "test@example.test"}},
                    "https://auth.openai.com/log-in", "validated-main", so_header,
                )
                headers = CaseInsensitiveDict(session.post.call_args.kwargs["headers"])
                self.assertEqual(headers["referer"], "https://auth.openai.com/log-in")
                self.assertEqual(headers["priority"], "u=1, i")
                self.assertEqual(headers["openai-sentinel-token"], "validated-main")
                self.assertEqual(headers.get("openai-sentinel-so-token"), so_header)
                self.assertEqual(headers["x-openai-document-navigation-id"], "synthetic-document")
                self.assertIn("traceparent", headers)
                self.assertFalse(_HIGH_ENTROPY.intersection(headers))
                self.assertFalse(session.post.call_args.kwargs["allow_redirects"])

    def test_code_exchange_uses_only_base_profile_and_form_semantics(self):
        session = _session()
        session.post.return_value = _response({"access_token": "synthetic-access-token"})
        result = codex_oauth.exchange_codex_token(session, "synthetic-code", "synthetic-verifier")
        self.assertEqual(result["access_token"], "synthetic-access-token")
        headers = CaseInsensitiveDict(session.post.call_args.kwargs["headers"])
        self.assertEqual({field.lower() for field in headers}, {
            "user-agent", "accept-language", "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
            "content-type", "accept",
        })
        self.assertEqual(headers["user-agent"], session.browser_profile["user_agent"])
        self.assertEqual(headers["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(headers["accept"], "application/json")
        self.assertEqual(parse_qs(session.post.call_args.kwargs["data"]), {
            "grant_type": ["authorization_code"], "client_id": [codex_oauth._cfg.CODEX_CLIENT_ID],
            "code": ["synthetic-code"], "redirect_uri": [codex_oauth._cfg.CODEX_REDIRECT_URI],
            "code_verifier": ["synthetic-verifier"],
        })


class BootstrapCommerceHeaderConsumerTests(unittest.TestCase):
    def test_anonymous_bootstrap_keeps_frontend_and_generic_fetch_scenes_distinct(self):
        session = _session()
        session.get.return_value = _response({})
        chatgpt_bootstrap.anonymous_bootstrap(session, strict=True)
        calls = session.get.call_args_list
        self.assertEqual([call.args[0] for call in calls], [
            "https://chatgpt.com/backend-anon/accounts/check/v4-2023-04-27?timezone_offset_min=-540",
            "https://chatgpt.com/ces/v1/projects/oai/settings",
            "https://chatgpt.com/backend-anon/me",
            "https://chatgpt.com/backend-anon/checkout_pricing_config/configs/JP",
        ])
        for index, call in enumerate(calls):
            headers = CaseInsensitiveDict(call.kwargs["headers"])
            self.assertEqual(headers["referer"], "https://chatgpt.com/auth/login")
            self.assertEqual(headers["priority"], "u=1, i")
            self.assertEqual(headers["content-type"], "application/json")
            self.assertFalse(_HIGH_ENTROPY.intersection(headers))
            self.assertNotIn("traceparent", headers)
            self.assertNotIn("openai-sentinel-token", headers)
            self.assertNotIn("authorization", headers)
            if index == 1:
                self.assertNotIn("oai-device-id", headers)
                self.assertNotIn("x-datadog-trace-id", headers)
            else:
                self.assertEqual(headers["oai-device-id"], session.device_id)
                self.assertEqual(headers["x-datadog-trace-id"], "123")

    def test_commerce_fetch_keeps_authorization_target_and_frontend_context(self):
        session = _session()
        headers = CaseInsensitiveDict(chatgpt_plan._common_headers(
            session, "synthetic-token", {"account_id": "synthetic-account"},
        ))
        self.assertEqual(headers["authorization"], "Bearer synthetic-token")
        self.assertEqual(headers["chatgpt-account-id"], "synthetic-account")
        self.assertEqual(headers["x-openai-target-path"], chatgpt_plan.ACCOUNTS_CHECK_PATH)
        self.assertEqual(headers["x-openai-target-route"], chatgpt_plan.ACCOUNTS_CHECK_PATH)
        self.assertEqual(headers["oai-device-id"], session.device_id)
        self.assertEqual(headers["oai-language"], "ja-JP")
        self.assertEqual(headers["x-datadog-trace-id"], "123")
        self.assertEqual(headers["priority"], "u=1, i")
        self.assertNotIn("content-type", headers)
        self.assertNotIn("traceparent", headers)
        self.assertNotIn("openai-sentinel-token", headers)
        self.assertFalse(_HIGH_ENTROPY.intersection(headers))

    def test_auth_page_does_not_leak_to_sentinel_nextauth_or_chatgpt_endpoints(self):
        session = _session()
        session.auth_page = "synthetic-ap-leak-check"
        for headers in (
            session.get_sentinel_headers(),
            session.get_nextauth_headers("https://chatgpt.com/"),
            session.get_nextauth_csrf_headers("https://chatgpt.com/"),
            session.get_nextauth_signin_headers("https://chatgpt.com/"),
            session.get_chatgpt_headers("https://chatgpt.com/"),
            session.get_auth_navigate_headers("https://chatgpt.com/"),
            session.get_chatgpt_navigate_headers("https://auth.openai.com/"),
        ):
            self.assertNotIn("openai-auth-page", CaseInsensitiveDict(headers))

        session.get.return_value = _response({})
        chatgpt_bootstrap.anonymous_bootstrap(session, strict=True)
        for call in session.get.call_args_list:
            self.assertNotIn("openai-auth-page", CaseInsensitiveDict(call.kwargs["headers"]))

        plan_headers = CaseInsensitiveDict(chatgpt_plan._common_headers(
            session, "synthetic-token", {"account_id": "synthetic-account"},
        ))
        self.assertNotIn("openai-auth-page", plan_headers)

        session.post.return_value = _response({"secret": "SECRET", "session_id": "session-1"})
        totp_enrollment._enroll_totp(session, "synthetic-token")
        enroll_headers = CaseInsensitiveDict(session.post.call_args.kwargs["headers"])
        self.assertNotIn("openai-auth-page", enroll_headers)

        standalone_session = _session()
        standalone_session.auth_page = ""
        standalone_session.post.return_value = _response({})
        codex_oauth._post_json(
            standalone_session, "https://auth.openai.com/api/accounts/authorize/continue",
            {"username": {"kind": "email", "value": "test@example.test"}},
            "https://auth.openai.com/log-in",
        )
        codex_headers = CaseInsensitiveDict(standalone_session.post.call_args.kwargs["headers"])
        self.assertNotIn("openai-auth-page", codex_headers)
