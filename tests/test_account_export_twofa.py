# -*- coding: utf-8 -*-
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from requests import Response
from requests.cookies import RequestsCookieJar, create_cookie
from requests.exceptions import ConnectionError, HTTPError, ProxyError, Timeout

from config import browser as browser_config
import core.openai.account.account_export as account_export
import core.openai.account.totp_enrollment as totp_enrollment
import core.openai.auth.openai_auth as openai_auth
from core.openai.transport.session import HeaderProfile
from core.infra.job_context import StopRequested
from core.openai.auth.auth_flow import AuthFlowError
from core.openai.transport.session import BrowserSession

class _CircuitSession:
    def __init__(self):
        self.blocked_until = 0.0
        self.blocked_reason = ""
        self.reset_count = 0

    def reset_circuit_breaker(self):
        self.reset_count += 1
        self.blocked_until = 0.0
        self.blocked_reason = ""


class _Response:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code = status
        self.payload = payload if payload is not None else {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            exc = RuntimeError(f"HTTP {self.status_code}")
            exc.response = self
            raise exc


class _OtpSession(_CircuitSession):
    def __init__(self, responses):
        super().__init__()
        self.responses = iter(responses)
        self.calls = []

    def get_auth_headers(self, **kwargs):
        return {"referer": kwargs["referer"]}

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        if response.status_code in (403, 429):
            self.blocked_until = 9999999999.0
        return response


class _ReauthSession(_CircuitSession):
    def __init__(self, navigation_responses, post_responses=()):
        super().__init__()
        self.document_navigation_id = "document-1"
        self.navigation_responses = iter(navigation_responses)
        self.post_responses = iter(post_responses)
        self.gets = []
        self.posts = []
        self.rotation_history = []

    def get_auth_navigate_headers(self, referer="", **_kwargs):
        return {"referer": referer}

    def get_auth_headers(self, referer="", *, include_high_entropy=False, accept="application/json",
                         header_profile=HeaderProfile.STANDARD, include_trace=True):
        return {
            "referer": referer,
            "x-openai-document-navigation-id": self.document_navigation_id,
        }

    def rotate_document_navigation_id(self):
        old = self.document_navigation_id
        self.document_navigation_id = old + "-next"
        self.rotation_history.append((old, self.document_navigation_id))
        return self.document_navigation_id

    def get(self, url, *, headers, allow_redirects=True):
        self.gets.append((url, self.document_navigation_id))
        if url.endswith("/log-in"):
            return _Response(200)
        response = next(self.navigation_responses)
        if isinstance(response, Exception):
            raise response
        response.url = "https://auth.openai.com/email-verification"
        return response

    def post(self, url, *, headers, data=None, allow_redirects=False):
        self.posts.append((url, headers, data, allow_redirects))
        response = next(self.post_responses)
        if isinstance(response, Exception):
            raise response
        return response

def _activation_response(status, body=b"{}"):
    response = Response()
    response.status_code = status
    response.url = "https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment"
    response.headers["X-Activation-Test"] = "fixture"
    response._content = body
    return response


class AccountExportTwofaTests(unittest.TestCase):
    def test_activation_rejects_non_200_without_http_error(self):
        for status in (201, 204, 301, 302, 303, 307, 308):
            response = _activation_response(status, b'{"secret":"fixture-sensitive"}')
            response.url += "?state=fixture-sensitive"
            response.headers["Set-Cookie"] = "fixture-sensitive"
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.return_value = response
            with self.subTest(status=status), patch.object(totp_enrollment.pyotp, "TOTP") as totp:
                totp.return_value.now.return_value = "123456"
                with self.assertRaises(HTTPError) as caught:
                    totp_enrollment._activate_totp(session, "fixture-at", "fixture-secret", "fixture-enrollment")
            self.assertIs(caught.exception.response, response)
            self.assertEqual(caught.exception.response.status_code, status)
            self.assertEqual(caught.exception.response.headers["X-Activation-Test"], "fixture")
            self.assertIn(str(status), str(caught.exception))
            self.assertNotIn("fixture-sensitive", str(caught.exception))
            session.post.assert_called_once()

    def test_activation_preserves_original_http_error_and_response(self):
        for status in (400, 401, 403, 429, 500, 502):
            response = _activation_response(status)
            with self.assertRaises(HTTPError) as original:
                response.raise_for_status()
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.return_value = response
            with self.subTest(status=status), \
                    patch.object(response, "raise_for_status", side_effect=original.exception), \
                    patch.object(totp_enrollment.pyotp, "TOTP") as totp:
                totp.return_value.now.return_value = "123456"
                with self.assertRaises(HTTPError) as caught:
                    totp_enrollment._activate_totp(session, "fixture-at", "fixture-secret", "fixture-enrollment")
            self.assertIs(caught.exception, original.exception)
            self.assertIs(caught.exception.response, response)
            self.assertEqual(caught.exception.response.headers["X-Activation-Test"], "fixture")
            session.post.assert_called_once()

    def test_inline_activation_accepts_http_200_regardless_of_body(self):
        secret = "JBSWY3DPEHPK3PXP"
        for body in (b"", b"not-json", b"[]", b"{}", b'{"success":true}', b'{"success":false}'):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.return_value = _activation_response(200, body)
            pending = []
            with self.subTest(body=body), \
                    patch.object(totp_enrollment, "_enroll_totp", return_value=(secret, "fixture-enrollment")), \
                    patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
                    patch.object(totp_enrollment.pyotp, "TOTP") as totp, \
                    patch.object(openai_auth, "get_mfa_enabled", return_value=True):
                totp.return_value.now.return_value = "123456"
                result = account_export.setup_2fa_inline(session, "fixture-at", on_pending_secret=pending.append)
            self.assertEqual(result, secret)
            self.assertEqual(pending, [secret])
            session.post.assert_called_once()

    def test_inline_activation_diagnostics_do_not_reject_200_but_propagate_stop(self):
        response = _activation_response(502)
        response.url = "https://chatgpt.com/backend-api/accounts/mfa_info"
        outcomes = (
            False, ConnectionError("fixture network failure"),
            HTTPError("fixture HTTP failure", response=response), StopRequested("fixture-stop"),
        )
        secret = "JBSWY3DPEHPK3PXP"
        for outcome in outcomes:
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.return_value = _activation_response(200)
            pending = []
            with self.subTest(outcome=type(outcome).__name__), \
                    patch.object(totp_enrollment, "_enroll_totp", return_value=(secret, "fixture-enrollment")), \
                    patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
                    patch.object(totp_enrollment.pyotp, "TOTP") as totp, \
                    patch.object(openai_auth, "get_mfa_enabled", return_value=False,
                                 side_effect=outcome if isinstance(outcome, BaseException) else None):
                totp.return_value.now.return_value = "123456"
                if isinstance(outcome, StopRequested):
                    with self.assertRaises(StopRequested) as caught:
                        account_export.setup_2fa_inline(session, "fixture-at", on_pending_secret=pending.append)
                    self.assertIs(caught.exception, outcome)
                else:
                    self.assertEqual(account_export.setup_2fa_inline(
                        session, "fixture-at", on_pending_secret=pending.append,
                    ), secret)
            self.assertEqual(pending, [secret])
            session.post.assert_called_once()

    def test_existing_at_activation_failure_stops_without_replay_or_reauth(self):
        for outcome in (204, 302, 401, 503, Timeout(), ConnectionError()):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            if isinstance(outcome, int):
                session.post.return_value = _activation_response(outcome)
            else:
                session.post.side_effect = outcome
            pending = Mock()
            with self.subTest(outcome=outcome), \
                    patch.object(openai_auth, "get_mfa_enabled", return_value=False) as query, \
                    patch.object(totp_enrollment, "_enroll_totp", return_value=("candidate", "fixture")) as enroll, \
                    patch.object(account_export, "run_auth_flow") as auth, \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm, \
                    patch.object(totp_enrollment, "human_delay"), patch.object(totp_enrollment.pyotp, "TOTP") as totp:
                totp.return_value.now.return_value = "fixture"
                with self.assertRaises(HTTPError if isinstance(outcome, int) else type(outcome)) as caught:
                    account_export.setup_2fa(session, "fixture", access_token="old", try_existing_access_token=True,
                                             on_pending_secret=pending)
                self.assertEqual(caught.exception.twofa_stage, "activate")
                if isinstance(outcome, int):
                    self.assertIs(caught.exception.response, session.post.return_value)
                else:
                    self.assertIs(caught.exception, outcome)
                query.assert_called_once()
                enroll.assert_called_once()
                pending.assert_called_once_with("candidate")
                session.post.assert_called_once()
                auth.assert_not_called()
                warm.assert_not_called()

    def test_callback_user_activation_is_explicit_and_defaults_are_preserved(self):
        from types import SimpleNamespace
        from core.openai.transport.session import BrowserSession

        for target in ("https://chatgpt.com/api/auth/callback/openai",
                       "https://auth.openai.com/authorize/continue"):
            for user_initiated in (False, True):
                with self.subTest(target=target, user_initiated=user_initiated):
                    session = BrowserSession.__new__(BrowserSession)
                    session.browser_profile = {}
                    session.get = Mock(return_value=SimpleNamespace(
                        url="https://chatgpt.com/", status_code=200, headers={},
                    ))
                    account_export.follow_oauth_callback(
                        session, target, referer="https://auth.openai.com/",
                        user_initiated=user_initiated,
                    )
                    headers = session.get.call_args.kwargs["headers"]
                    self.assertEqual(headers["referer"], "https://auth.openai.com/")
                    self.assertEqual(headers["sec-fetch-dest"], "document")
                    self.assertEqual(headers["sec-fetch-mode"], "navigate")
                    self.assertEqual(headers.get("sec-fetch-user"), "?1" if user_initiated else None)
                    self.assertEqual(headers["sec-fetch-site"],
                                     "cross-site" if target.startswith("https://chatgpt.com") else "same-origin")

        account_export.follow_oauth_callback(session, "https://chatgpt.com/api/auth/callback/openai")
        headers = session.get.call_args.kwargs["headers"]
        self.assertEqual(headers["referer"], "https://auth.openai.com/about-you")
        self.assertEqual(headers["sec-fetch-user"], "?1")

    def test_registration_callback_updates_fetch_site_after_auth_redirect(self):
        from types import SimpleNamespace
        from requests.structures import CaseInsensitiveDict
        from core.openai.transport.session import BrowserSession

        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = {}
        auth_url = "https://auth.openai.com/authorize/continue?state=test"
        callback_url = "https://chatgpt.com/api/auth/callback/openai?code=test"
        session.get = Mock(side_effect=[
            SimpleNamespace(status_code=302, headers=CaseInsensitiveDict({"Location": callback_url})),
            SimpleNamespace(status_code=302, headers=CaseInsensitiveDict({"Location": "/"})),
            SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
        ])

        landing = account_export.follow_oauth_callback(
            session, auth_url, referer="https://auth.openai.com/", user_initiated=False,
        )

        self.assertEqual(landing, "https://chatgpt.com/")
        calls = session.get.call_args_list
        self.assertEqual([call.args[0] for call in calls], [auth_url, callback_url, "https://chatgpt.com/"])
        self.assertEqual([call.kwargs["headers"]["sec-fetch-site"] for call in calls],
                         ["same-origin", "cross-site", "cross-site"])
        for call in calls:
            self.assertEqual(call.kwargs["headers"]["referer"], "https://auth.openai.com/")
            self.assertNotIn("sec-fetch-user", call.kwargs["headers"])

    def test_registration_callback_retains_redirect_limit(self):
        from requests.exceptions import TooManyRedirects

        for preserve in (False, True):
            with self.subTest(preserve=preserve):
                session = BrowserSession.__new__(BrowserSession)
                session.browser_profile = {}
                session.get = Mock(return_value=SimpleNamespace(status_code=302, headers={"location": "/loop"}))
                with patch.object(account_export, "fetch_session") as fetch:
                    with self.assertRaises(TooManyRedirects):
                        account_export.complete_auth_session(
                            session, "https://chatgpt.com/loop", referer="https://auth.openai.com/",
                            preserve_fetch_user_on_redirects=preserve,
                        )
                self.assertEqual(session.get.call_count, 31)
                self.assertEqual([call.kwargs["headers"].get("sec-fetch-user")
                                  for call in session.get.call_args_list],
                                 ["?1"] * 31 if preserve else ["?1"] + [None] * 30)
                fetch.assert_not_called()

    def test_existing_user_initiated_callback_manual_hops_clear_fetch_user_and_stream_chatgpt(self):
        from types import SimpleNamespace
        from core.openai.transport.session import BrowserSession

        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = {}
        auth_url = "https://auth.openai.com/authorize/continue?state=existing"
        cb_url = "https://chatgpt.com/api/auth/callback/openai?code=c1"
        session.get = Mock(side_effect=[
            SimpleNamespace(status_code=302, headers={"Location": cb_url}),
            SimpleNamespace(status_code=302, headers={"Location": "/"}),
            SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
        ])

        landing = account_export.follow_oauth_callback(
            session, auth_url, referer="https://auth.openai.com/email-verification", user_initiated=True,
        )

        self.assertEqual(landing, "https://chatgpt.com/")
        calls = session.get.call_args_list
        self.assertEqual([call.args[0] for call in calls], [auth_url, cb_url, "https://chatgpt.com/"])
        self.assertEqual([call.kwargs["allow_redirects"] for call in calls], [False, False, False])
        self.assertEqual([call.kwargs["headers"].get("sec-fetch-user") for call in calls], ["?1", None, None])
        self.assertEqual([call.kwargs["headers"]["sec-fetch-site"] for call in calls],
                         ["same-origin", "cross-site", "cross-site"])
        self.assertNotIn("stream", calls[0].kwargs)
        self.assertTrue(calls[1].kwargs.get("stream"))
        self.assertTrue(calls[2].kwargs.get("stream"))

    def test_callback_stream_excludes_workspace_consent_and_signin_paths(self):
        from types import SimpleNamespace
        from core.openai.transport.session import BrowserSession

        for path in ("/workspace", "/consent", "/sign-in-with-chatgpt/codex/consent"):
            with self.subTest(path=path):
                session = BrowserSession.__new__(BrowserSession)
                session.browser_profile = {}
                url = f"https://chatgpt.com{path}"
                session.get = Mock(return_value=SimpleNamespace(status_code=302, headers={}))
                account_export.follow_oauth_callback(session, url, user_initiated=False)
                self.assertNotIn("stream", session.get.call_args.kwargs)

    def test_callback_workspace_200_selects_workspace_and_completes_redirect(self):
        from types import SimpleNamespace
        from core.openai.transport.session import BrowserSession

        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = {}
        session.device_id = "dev-1"
        session.oai_session_id = "sess-1"
        session.datadog_origin = "rum"
        session.datadog_trace_id = "1"
        session.datadog_parent_id = "2"
        session.document_navigation_id = "doc-1"
        session.session = SimpleNamespace(cookies={})
        session.get = Mock(side_effect=[
            SimpleNamespace(status_code=302, headers={"Location": "/workspace"}),
            SimpleNamespace(
                status_code=200,
                headers={},
                url="https://auth.openai.com/workspace",
                text='<script>{"workspaceId":"ws-from-html"}</script>',
            ),
            SimpleNamespace(status_code=302, headers={"Location": "/"}),
            SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
        ])
        session.post = Mock(return_value=SimpleNamespace(
            status_code=200,
            headers={},
            json=lambda: {"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ws"},
        ))

        landing = account_export.follow_oauth_callback(
            session, "https://auth.openai.com/authorize/continue?state=s",
            referer="https://auth.openai.com/email-verification", user_initiated=True,
        )

        self.assertEqual(landing, "https://chatgpt.com/")
        self.assertEqual([c.args[0] for c in session.get.call_args_list], [
            "https://auth.openai.com/authorize/continue?state=s",
            "https://auth.openai.com/workspace",
            "https://chatgpt.com/api/auth/callback/openai?code=ws",
            "https://chatgpt.com/",
        ])
        self.assertNotIn("stream", session.get.call_args_list[1].kwargs)
        self.assertTrue(session.get.call_args_list[2].kwargs.get("stream"))
        self.assertTrue(session.get.call_args_list[3].kwargs.get("stream"))
        self.assertEqual([c.kwargs["headers"].get("sec-fetch-user") for c in session.get.call_args_list],
                         ["?1", None, None, None])
        self.assertEqual([c.kwargs["headers"]["sec-fetch-site"] for c in session.get.call_args_list],
                         ["same-origin", "same-origin", "cross-site", "cross-site"])
        session.post.assert_called_once()
        self.assertEqual(session.post.call_args.args[0], "https://auth.openai.com/api/accounts/workspace/select")
        self.assertEqual(json.loads(session.post.call_args.kwargs["data"]), {"workspace_id": "ws-from-html"})

        # /workspace 200 页无任何可用 workspace_id 时必须显式失败。
        bad_session = BrowserSession.__new__(BrowserSession)
        bad_session.browser_profile = {}
        bad_session.session = SimpleNamespace(cookies={})
        bad_session.get = Mock(return_value=SimpleNamespace(
            status_code=200, headers={}, url="https://auth.openai.com/workspace", text="<html>empty</html>",
        ))
        with self.assertRaisesRegex(RuntimeError, "workspace_id"):
            account_export.follow_oauth_callback(bad_session, "https://auth.openai.com/workspace", user_initiated=True)

    def test_preserved_callback_stops_mid_redirect_before_session_fetch(self):
        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = {}
        stop = StopRequested("fixture-stop")
        session.get = Mock(side_effect=[
            SimpleNamespace(status_code=307, headers={"Location": "https://chatgpt.com/api/auth/callback/openai"}),
            stop,
        ])
        with patch.object(account_export, "fetch_session") as fetch:
            with self.assertRaises(StopRequested) as caught:
                account_export.complete_auth_session(
                    session, "https://auth.openai.com/authorize/continue", referer="https://auth.openai.com/",
                    preserve_fetch_user_on_redirects=True,
                )
        self.assertIs(caught.exception, stop)
        self.assertEqual([call.kwargs["headers"].get("sec-fetch-user")
                          for call in session.get.call_args_list], ["?1", "?1"])
        fetch.assert_not_called()

    def test_session_retry_does_not_restart_preserved_callback_chain(self):
        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = {}
        callback = "https://chatgpt.com/api/auth/callback/openai?code=once"
        session.get = Mock(side_effect=[
            SimpleNamespace(status_code=308, headers={"Location": "/"}),
            SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
            _Response(502),
            _Response(200, {"accessToken": "retry-token"}),
        ])
        with patch.object(account_export.time, "sleep"), \
                patch.object(account_export, "reset_retryable_circuit"):
            _, token = account_export.complete_auth_session(
                session, callback, referer="https://auth.openai.com/",
                preserve_fetch_user_on_redirects=True, session_attempts=2,
            )
        self.assertEqual(token, "retry-token")
        self.assertEqual([call.args[0] for call in session.get.call_args_list], [
            callback, "https://chatgpt.com/", "https://chatgpt.com/api/auth/session",
            "https://chatgpt.com/api/auth/session",
        ])
        self.assertEqual([call.kwargs["headers"].get("sec-fetch-user")
                          for call in session.get.call_args_list], ["?1", "?1", None, None])
        for call in session.get.call_args_list[2:]:
            self.assertNotIn("content-type", {key.lower() for key in call.kwargs["headers"]})

    def test_fetch_session_missing_access_token_logs_sanitized_response_shape(self):
        session = Mock()
        session.get_nextauth_headers.return_value = {}
        response = Mock(
            status_code=200,
            url="https://chatgpt.com/api/auth/session?secret-query=do-not-log",
            headers={"Content-Type": "application/json"},
        )
        response.json.return_value = {
            "user": {"id": "private-user-id", "email": "private@example.test"},
            "account": {"planType": "free"},
        }
        session.get.return_value = response

        with self.assertLogs(account_export.logger, level="ERROR") as captured:
            with self.assertRaisesRegex(RuntimeError, "未拿到 accessToken"):
                account_export.fetch_session(session)

        output = "\n".join(captured.output)
        self.assertIn("status=200", output)
        self.assertIn("url=chatgpt.com/api/auth/session", output)
        self.assertIn("content_type=application/json", output)
        self.assertIn("payload_keys=account,user", output)
        self.assertIn("user_fields=email,id", output)
        self.assertIn("account_fields=planType", output)
        self.assertIn("expires_present=False", output)
        self.assertNotIn("secret-query", output)
        self.assertNotIn("private-user-id", output)
        self.assertNotIn("private@example.test", output)
    def test_otp_temporary_403_reuses_same_code_session_and_backs_off(self):
        session = _OtpSession([_Response(403), _Response(403), _Response(200, {"continue_url": "https://chatgpt.com/callback"})])
        with patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 2), \
             patch("config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 3), \
             patch.object(account_export.time, "sleep") as sleep, \
             patch("core.openai.auth.openai_auth.send_email_otp") as resend:
            result = account_export._validate_twofa_otp_with_retry(session, "012345")
        self.assertEqual(result, {"continue_url": "https://chatgpt.com/callback"})
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(session.calls[0], session.calls[1])
        self.assertEqual(session.reset_count, 2)
        resend.assert_not_called()

    def test_otp_403_exhaustion_has_diagnostics_without_logging_code(self):
        session = _OtpSession([_Response(403, headers={"CF-Ray": "abc123-NRT"}) for _ in range(2)])
        with patch("config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 2), \
             patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 0), \
             self.assertLogs(account_export.logger, level="INFO") as captured:
            with self.assertRaises(account_export.TwofaOtpRequestError) as caught:
                account_export._validate_twofa_otp_with_retry(session, "012345")
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertIn("abc123-NRT", str(caught.exception))
        self.assertNotIn("012345", str(caught.exception))
        self.assertNotIn("012345", str(captured.output))
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.reset_count, 1)

    def test_otp_business_403_and_interactive_challenge_are_not_retried(self):
        responses = [
            _Response(403, {"error": {"code": "account_deactivated"}}),
            _Response(403, {"error": {"message": "permission denied"}}),
            _Response(403, {"error": "access_denied"}),
            _Response(403, headers={"cf-mitigated": "challenge"}),
            _Response(403, text="<html>cf-chl-platform</html>"),
        ]
        for response in responses:
            with self.subTest(payload=response.payload, headers=response.headers, text=response.text):
                session = _OtpSession([response])
                with patch.object(account_export.time, "sleep") as sleep:
                    with self.assertRaises(account_export.TwofaOtpRequestError):
                        account_export._validate_twofa_otp_with_retry(session, "012345")
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(session.reset_count, 0)
                sleep.assert_not_called()

    def test_otp_rate_limit_respects_retry_after_and_does_not_shorten_long_cooldown(self):
        session = _OtpSession([_Response(429, headers={"Retry-After": "10"}), _Response(200, {"continue_url": "ok"})])
        with patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 1), patch.object(account_export.time, "sleep") as sleep:
            self.assertEqual(account_export._validate_twofa_otp_with_retry(session, "012345"), {"continue_url": "ok"})
        sleep.assert_called_once_with(10)
        for retry_after in ("900", "Wed, 21 Oct 2030 07:28:00 GMT", "9" * 100):
            session = _OtpSession([_Response(429, headers={"Retry-After": retry_after})])
            with patch.object(account_export.time, "sleep") as sleep:
                with self.assertRaises(account_export.TwofaOtpRequestError):
                    account_export._validate_twofa_otp_with_retry(session, "012345")
            sleep.assert_not_called()
            self.assertEqual(session.reset_count, 0)

    def test_otp_unknown_transport_outcome_and_401_are_not_replayed(self):
        for response in (_Response(401), TimeoutError("post timed out")):
            session = _OtpSession([response])
            with self.assertRaises(Exception):
                account_export._validate_twofa_otp_with_retry(session, "012345")
            self.assertEqual(len(session.calls), 1)
            self.assertEqual(session.reset_count, 0)

    def test_setup_uses_bounded_otp_retry_without_resending_mail(self):
        session = _OtpSession([_Response(403), _Response(200, {"continue_url": "https://chatgpt.com/callback"})])
        events = []
        state = {
            "page": {"type": "email_otp_verification"},
            "continue_url": "https://auth.openai.com/email-verification",
            "otp_delivery_required": False,
        }
        with patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
             patch.object(account_export, "_follow_reauth_with_retry"), \
             patch("core.openai.auth.openai_auth.probe_registration_state", return_value=state), \
             patch("core.openai.auth.openai_auth.request_sentinel_token", return_value={"proof": "otp"}), \
             patch("core.openai.auth.openai_auth.build_sentinel_header", return_value=("otp-header", "otp-so")), \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "token"}, "token")), \
             patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session")), \
             patch.object(totp_enrollment, "_activate_totp", side_effect=lambda *args: events.append("activate")) as activate, \
             patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 0):
            self.assertEqual(account_export.setup_2fa(
                session, "a@example.test", otp_code="012345",
                on_pending_secret=lambda secret: events.append(("pending", secret)),
            ), "secret")
        activate.assert_called_once_with(session, "token", "secret", "session")
        self.assertEqual(events, [("pending", "secret"), "activate"])

    def test_inline_setup_persists_before_activation_and_stops_on_persistence_failure(self):
        session = Mock()
        events = []
        with patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
             patch.object(totp_enrollment, "_activate_totp", side_effect=lambda *args: events.append("activate")):
            result = account_export.setup_2fa_inline(
                session, "access-token", on_pending_secret=lambda secret: events.append(("pending", secret)),
            )
        self.assertEqual(result, "secret")
        self.assertEqual(events, [("pending", "secret"), "activate"])

        with patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(totp_enrollment, "_activate_totp") as activate:
            with self.assertRaisesRegex(OSError, "disk full"):
                account_export.setup_2fa_inline(
                    session, "access-token",
                    on_pending_secret=lambda _secret: (_ for _ in ()).throw(OSError("disk full")),
                )
        activate.assert_not_called()

    def test_inline_setup_does_not_log_secret_or_sensitive_verification_error(self):
        secret = "fixture-totp-value"
        response = Response()
        response.status_code = 502
        response.url = "https://chatgpt.com/backend-api/accounts/mfa_info?state=fixture-private"
        error = HTTPError(f"Verification failed at {response.url}", response=response)
        with patch.object(totp_enrollment, "_enroll_totp", return_value=(secret, "session-id")), \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
             patch.object(totp_enrollment, "_activate_totp"), \
             patch.object(openai_auth, "get_mfa_enabled", side_effect=error), \
             self.assertLogs(totp_enrollment.logger, level="INFO") as logs:
            self.assertEqual(account_export.setup_2fa_inline(
                Mock(), "access-token", on_pending_secret=Mock(),
            ), secret)

        output = "\n".join(logs.output)
        self.assertIn("HTTPError status=502", output)
        self.assertIn("chatgpt.com/backend-api/accounts/mfa_info", output)
        self.assertNotIn("fixture-private", output)
        self.assertNotIn(secret, output)

    def test_inline_setup_forwards_high_entropy_only_when_enabled(self):
        session = Mock()
        with patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session-id")) as enroll, \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
             patch.object(totp_enrollment, "_activate_totp") as activate, \
             patch.object(totp_enrollment, "_verify_mfa_after_activation") as verify:
            self.assertEqual(
                account_export.setup_2fa_inline(session, "access-token", include_high_entropy=True),
                "secret",
            )
        enroll.assert_called_once_with(session, "access-token", include_high_entropy=True)
        activate.assert_called_once_with(session, "access-token", "secret", "session-id", include_high_entropy=True)
        verify.assert_called_once_with(session, "access-token", include_high_entropy=True)

    def test_setup_still_fetches_one_fresh_code_after_401(self):
        session = _OtpSession([_Response(401), _Response(200, {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})])
        state = {
            "page": {"type": "email_otp_verification"},
            "continue_url": "https://auth.openai.com/email-verification",
            "otp_delivery_required": False,
        }
        with patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
             patch.object(account_export, "_follow_reauth_with_retry"), \
             patch("core.openai.auth.openai_auth.probe_registration_state", return_value=state), \
             patch("core.openai.auth.openai_auth.request_sentinel_token", return_value={"proof": "otp"}), \
             patch("core.openai.auth.openai_auth.build_sentinel_header", return_value=("otp-header", "otp-so")), \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "token"}, "token")), \
             patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session")), \
             patch.object(totp_enrollment, "_activate_totp"), \
             patch("config.email.USE_EMAIL_SERVICE", True), \
             patch("core.mail.email_provider.wait_for_otp", return_value="654321") as wait:
            self.assertEqual(account_export.setup_2fa(session, "a@example.test", otp_code="012345"), "secret")
        self.assertEqual(len(session.calls), 2)
        wait.assert_called_once()
        self.assertIn('012345', session.calls[0][1]['data'])
        self.assertIn('654321', session.calls[1][1]['data'])
        self.assertEqual(session.reset_count, 0)

    def test_password_landing_does_not_reuse_authorize_continue_sentinel(self):
        session = Mock()
        sentinel = {"_sentinel_flow": "authorize_continue", "_sentinel_device_id": "device"}
        state = {
            "page": {"type": "login_password"},
            "continue_url": "https://auth.openai.com/log-in/password",
            "_sentinel_response": sentinel,
        }
        with patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
             patch.object(account_export, "_follow_reauth_with_retry"), \
             patch("core.openai.auth.openai_auth.probe_registration_state", return_value=state), \
             patch("core.openai.auth.openai_auth.verify_login_password", return_value={
                 "continue_url": "https://chatgpt.com/api/auth/callback/openai",
             }) as verify, \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "new-token"}, "new-token")), \
             patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(totp_enrollment, "_activate_totp"), \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"):
            self.assertEqual(account_export.setup_2fa(
                session, "user@example.test", password="saved-password",
            ), "secret")
        verify.assert_called_once_with(session, "saved-password", header_profile=HeaderProfile.STANDARD)

    def test_password_failure_stops_slow_reauth_before_authentication_or_binding(self):
        for status in (201, 302, 401, 503, "json", "network"):
            with self.subTest(failure=status):
                session = self._workspace_session()
                response = Response()
                response.status_code = 200 if isinstance(status, str) else status
                response.url = "https://auth.openai.com/api/accounts/password/verify"
                response._content = (b"not-json" if status == "json" else json.dumps({
                    "error": {"code": "invalid_password"},
                    "continue_url": "https://auth.openai.com/api/accounts/email-otp/send",
                    "page": {"type": "email_otp_verification"},
                }).encode())
                session.post = Mock(side_effect=ConnectionError("fixture-network") if status == "network" else None,
                                    return_value=response)
                session.get = Mock()
                on_token, on_secret = Mock(), Mock()
                with patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                     patch.object(account_export, "_follow_reauth_with_retry"), \
                     patch.object(openai_auth, "probe_registration_state", return_value={
                         "page": {"type": "login_password"},
                         "passwordless_email_otp_send_pending": True,
                     }), \
                     patch.object(openai_auth, "request_sentinel_token", side_effect=self._sentinel_proof), \
                     patch.object(openai_auth, "request_login_otp") as send, \
                     patch.object(openai_auth, "verify_login_totp") as totp, \
                     patch.object(account_export, "_validate_twofa_otp_with_retry") as otp, \
                     patch.object(account_export, "complete_auth_session") as complete, \
                     patch.object(totp_enrollment, "_enroll_totp") as enroll, \
                     patch.object(totp_enrollment, "_activate_totp") as activate, \
                     patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap"), \
                     patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"):
                    expected = ConnectionError if status == "network" else ValueError if status == "json" else HTTPError
                    with self.assertRaises(expected):
                        account_export.setup_2fa(
                            session, "user@example.test", password="saved-password", access_token="old-token",
                            on_access_token=on_token, on_pending_secret=on_secret,
                        )
                self.assertEqual([call.args[0] for call in session.post.call_args_list], [response.url])
                session.get.assert_not_called()
                for downstream in (send, totp, otp, complete, enroll, activate, on_token, on_secret):
                    downstream.assert_not_called()

    def test_existing_token_enabled_recovers_without_enrollment_or_reauth(self):
        recover = Mock(return_value="saved-secret")
        with patch.object(openai_auth, "get_mfa_enabled", return_value=True), \
                patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm, \
                patch.object(account_export, "enroll_totp") as enroll, \
                patch.object(account_export, "_trigger_reauth_with_retry") as trigger:
            self.assertEqual(account_export.setup_2fa(
                Mock(), "user@example.test", access_token="existing-token",
                try_existing_access_token=True, on_already_enabled=recover,
            ), "saved-secret")
        recover.assert_called_once_with()
        enroll.assert_not_called()
        trigger.assert_not_called()
        warm.assert_not_called()

    def test_enabled_missing_or_failed_recovery_is_not_an_auth_failure(self):
        rejected = HTTPError(response=_activation_response(401))
        for recover in (None, Mock(return_value=" "), Mock(side_effect=rejected)):
            with self.subTest(recover=recover), patch.object(openai_auth, "get_mfa_enabled", return_value=True), \
                    patch.object(account_export, "run_auth_flow") as auth, patch.object(account_export, "enroll_totp") as enroll, \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm:
                error = HTTPError if recover and recover.side_effect else account_export.MissingTotpSecretError
                with self.assertRaises(error) as caught:
                    account_export.setup_2fa(Mock(), "fixture", access_token="old", try_existing_access_token=True,
                                             on_already_enabled=recover)
                self.assertEqual(caught.exception.twofa_stage, "recover_secret")
                warm.assert_not_called()
                auth.assert_not_called()
                enroll.assert_not_called()

    def test_initial_mfa_query_requires_200_and_explicit_boolean(self):
        stop = StopRequested("fixture")
        for outcome in (
            *(_activation_response(status, b'{"mfa_enabled":false}') for status in (201, 302, 403, 429, 500, 503)),
            *(_activation_response(200, data) for data in (b'?', b'{}', b'[]', b'{"mfa_enabled":0}',
                                                           b'{"mfa_enabled":"false"}')),
            RuntimeError("401"), HTTPError("401"), ConnectionError(), ProxyError(), Timeout(), stop,
        ):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.get.side_effect = [outcome]
            with self.subTest(outcome=outcome), patch.object(account_export, "run_auth_flow") as auth, \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm:
                with self.assertRaises((HTTPError, RuntimeError, ConnectionError, Timeout, StopRequested)) as caught:
                    account_export.setup_2fa(session, "fixture", access_token="old", try_existing_access_token=True)
                if isinstance(outcome, Exception):
                    self.assertIs(caught.exception, outcome)
                else:
                    self.assertIs(caught.exception.response, outcome)
                session.get.assert_called_once()
                session.post.assert_not_called()
                warm.assert_not_called()
                auth.assert_not_called()

    def test_initial_401_allows_one_reauth_without_warming_old_token(self):
        for failure in (None, RuntimeError("auth failed"), HTTPError(response=_activation_response(401))):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.get.side_effect = [_activation_response(401), failure or _activation_response(200, b'{"mfa_enabled":true}')]
            saved = []
            with self.subTest(failure=failure), patch.object(account_export, "human_delay"), \
                    patch.object(account_export, "run_auth_flow", return_value=SimpleNamespace(access_token="new")) as auth, \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm:
                if type(failure) is RuntimeError:
                    auth.side_effect = failure
                kwargs = dict(access_token="old", try_existing_access_token=True, on_access_token=saved.append,
                              on_already_enabled=lambda: "recovered")
                if failure:
                    with self.assertRaises(type(failure)) as caught:
                        account_export.setup_2fa(session, "fixture", **kwargs)
                    self.assertIs(caught.exception, failure)
                else:
                    self.assertEqual(account_export.setup_2fa(session, "fixture", **kwargs), "recovered")
                self.assertEqual(saved, [] if type(failure) is RuntimeError else ["new"])
                self.assertEqual(session.get.call_count, 1 + len(saved))
                session.post.assert_not_called()
                warm.assert_not_called()
                auth.assert_called_once()

    def test_enrollment_requires_verified_refusal_covering_every_attempt(self):
        response = _activation_response(401, b'{"error":"recent_auth_required"}')
        for failure in (
            HTTPError("recent_auth_required", response=response), RuntimeError("recent_auth_required"),
            Timeout(), ConnectionError(),
            totp_enrollment.EnrollmentRefusal(response=response, recent_auth_required=False, all_attempts_unwritten=True),
            totp_enrollment.EnrollmentRefusal(response=response, recent_auth_required=True, all_attempts_unwritten=False),
        ):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.side_effect = failure
            with self.subTest(failure=failure), patch.object(openai_auth, "get_mfa_enabled", return_value=False), \
                    patch.object(account_export, "run_auth_flow") as auth, \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm:
                with self.assertRaises(type(failure)) as caught:
                    account_export.setup_2fa(session, "fixture", access_token="old", try_existing_access_token=True)
                self.assertIs(caught.exception, failure)
                self.assertEqual(failure.twofa_stage, "enroll")
                session.post.assert_called_once()
                warm.assert_not_called()
                auth.assert_not_called()

    def test_enroll_unexpected_status_or_incomplete_body_never_activates(self):
        for status, data in ((302, b'{"secret":"candidate","session_id":"fixture"}'), (200, b'?'),
                             (200, b'{"secret":"candidate"}'), (401, b'{"error":"recent_auth_required"}')):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.return_value = _activation_response(status, data)
            with self.subTest(status=status), patch.object(openai_auth, "get_mfa_enabled", return_value=False), \
                    patch.object(account_export, "run_auth_flow") as auth, \
                    patch.object(totp_enrollment, "_activate_totp") as activate:
                with self.assertRaises((HTTPError, RuntimeError, ValueError)) as caught:
                    account_export.setup_2fa(session, "fixture", access_token="old", try_existing_access_token=True)
                self.assertIs(caught.exception.response, session.post.return_value)
                session.post.assert_called_once()
                auth.assert_not_called()
                activate.assert_not_called()

    def test_recent_auth_refusal_after_enrollment_never_reauthenticates(self):
        for stage in ("pending_secret", "activate"):
            refusal = totp_enrollment.EnrollmentRefusal(response=_activation_response(403), recent_auth_required=True,
                                                        all_attempts_unwritten=True)
            pending = Mock(side_effect=refusal if stage == "pending_secret" else None)
            with self.subTest(stage=stage), patch.object(openai_auth, "get_mfa_enabled", return_value=False), \
                    patch.object(totp_enrollment, "_enroll_totp", return_value=("candidate", "fixture")) as enroll, \
                    patch.object(totp_enrollment, "human_delay"), \
                    patch.object(totp_enrollment, "_activate_totp", side_effect=refusal) as activate, \
                    patch.object(account_export, "run_auth_flow") as auth:
                with self.assertRaises(totp_enrollment.EnrollmentRefusal) as caught:
                    account_export.setup_2fa(Mock(), "fixture", access_token="old", try_existing_access_token=True,
                                             on_pending_secret=pending)
                self.assertIs(caught.exception, refusal)
                self.assertEqual(refusal.twofa_stage, stage)
                enroll.assert_called_once()
                self.assertEqual(activate.call_count, int(stage == "activate"))
                auth.assert_not_called()

    def test_verified_enrollment_refusal_and_initial_401_share_one_budget(self):
        # 离线的可信适配器证据，不假定远端 JSON 有任何未写入标志。
        def refusal():
            return totp_enrollment.EnrollmentRefusal(response=_activation_response(403), recent_auth_required=True,
                                                    all_attempts_unwritten=True)

        for first, recover in ((False, False), (False, True), (HTTPError(response=_activation_response(401)), False)):
            session = Mock()
            session.get_chatgpt_headers.return_value = {}
            session.post.side_effect = [refusal(), refusal()]
            with self.subTest(first=first, recover=recover), patch.object(account_export, "human_delay"), \
                    patch.object(openai_auth, "get_mfa_enabled", side_effect=[first, recover]) as query, \
                    patch.object(account_export, "run_auth_flow", return_value=SimpleNamespace(access_token="new")) as auth, \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm:
                kwargs = dict(access_token="old", try_existing_access_token=True, on_already_enabled=lambda: "saved")
                if recover:
                    self.assertEqual(account_export.setup_2fa(session, "fixture", **kwargs), "saved")
                else:
                    with self.assertRaises(totp_enrollment.EnrollmentRefusal):
                        account_export.setup_2fa(session, "fixture", **kwargs)
                self.assertEqual([c.args[1] for c in query.call_args_list], ["old", "new"])
                self.assertEqual(session.post.call_count, int(first is False) + int(not recover))
                auth.assert_called_once()
                warm.assert_not_called()

    def test_existing_token_pending_failure_never_reauthenticates_or_activates(self):
        failure = OSError("fixture persistence failure")
        with patch.object(openai_auth, "get_mfa_enabled", return_value=False), \
                patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "enrollment")), \
                patch.object(totp_enrollment, "_activate_totp") as activate, \
                patch.object(account_export, "_trigger_reauth_with_retry") as trigger:
            with self.assertRaises(OSError) as caught:
                account_export.setup_2fa(
                    Mock(), "user@example.test", access_token="existing-token",
                    try_existing_access_token=True, on_pending_secret=Mock(side_effect=failure),
                )
        self.assertIs(caught.exception, failure)
        self.assertEqual(failure.twofa_stage, "pending_secret")
        activate.assert_not_called()
        trigger.assert_not_called()

    def test_known_reauth_landing_still_requires_strict_probe(self):
        session = Mock()
        failure = RuntimeError("fixture strict probe rejected")
        with patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                patch.object(account_export, "_follow_reauth_with_retry", return_value="https://auth.openai.com/log-in/password"), \
                patch.object(openai_auth, "probe_registration_state", side_effect=failure) as probe, \
                patch.object(openai_auth, "verify_login_password") as password, \
                patch.object(account_export, "enroll_totp") as enroll, \
                patch.object(account_export, "human_delay"):
            with self.assertRaises(RuntimeError) as caught:
                account_export.setup_2fa(session, "user@example.test", password="saved-password")
        self.assertIs(caught.exception, failure)
        probe.assert_called_once_with(session, "user@example.test")
        password.assert_not_called()
        enroll.assert_not_called()

    def test_reauth_helpers_do_not_retry_or_swallow_stop(self):
        stop = StopRequested("fixture timeout stop")
        with patch.object(account_export, "_trigger_reauth", side_effect=stop) as trigger, \
                patch.object(account_export.time, "sleep") as sleep:
            with self.assertRaises(StopRequested) as caught:
                account_export._trigger_reauth_with_retry(_CircuitSession(), "user@example.test")
        self.assertIs(caught.exception, stop)
        trigger.assert_called_once()
        sleep.assert_not_called()
        with patch.object(account_export, "_warm_auth_document_for_reauth"), \
                patch.object(account_export, "_follow_reauth", side_effect=stop) as follow, \
                patch.object(account_export.time, "sleep") as sleep:
            with self.assertRaises(StopRequested) as caught:
                account_export._follow_reauth_with_retry(_CircuitSession(), "auth-url")
        self.assertIs(caught.exception, stop)
        follow.assert_called_once()
        sleep.assert_not_called()
        session = Mock()
        session.get.side_effect = stop
        with self.assertRaises(StopRequested) as caught:
            account_export._warm_auth_document_for_reauth(session)
        self.assertIs(caught.exception, stop)
        session.get.assert_called_once()

    def test_new_token_is_delivered_before_enabled_recovery_and_never_enrolls(self):
        session = Mock()
        events = []
        with patch.object(account_export, "run_auth_flow", return_value=SimpleNamespace(access_token="new-token")), \
                patch.object(openai_auth, "get_mfa_enabled", side_effect=lambda *_args: events.append("mfa") or True), \
                patch.object(account_export, "enroll_totp") as enroll, \
                patch.object(account_export, "human_delay"):
            secret = account_export.setup_2fa(
                session, "user@example.test", skip_if_mfa_enabled=True,
                on_access_token=lambda token: events.append(("token", token)),
                on_already_enabled=lambda: events.append("recover") or "saved-secret",
            )
        self.assertEqual(secret, "saved-secret")
        self.assertEqual(events, [("token", "new-token"), "mfa", "recover"])
        enroll.assert_not_called()

    def test_token_delivery_failure_prevents_mfa_and_enrollment(self):
        failure = OSError("fixture token persistence failure")
        with patch.object(account_export, "run_auth_flow", return_value=SimpleNamespace(access_token="new-token")), \
                patch.object(openai_auth, "get_mfa_enabled") as mfa, \
                patch.object(account_export, "enroll_totp") as enroll:
            with self.assertRaises(OSError) as caught:
                account_export.setup_2fa(
                    Mock(), "user@example.test", skip_if_mfa_enabled=True,
                    on_access_token=Mock(side_effect=failure),
                )
        self.assertIs(caught.exception, failure)
        mfa.assert_not_called()
        enroll.assert_not_called()

    def test_reauth_stop_never_retries_or_starts_binding(self):
        stop = StopRequested("fixture-stop")
        for stage in ("_trigger_reauth_with_retry", "_follow_reauth_with_retry"):
            with self.subTest(stage=stage), \
                    patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                    patch.object(account_export, "_follow_reauth_with_retry"), \
                    patch.object(account_export, stage, side_effect=stop), \
                    patch.object(openai_auth, "probe_registration_state") as probe, \
                    patch.object(account_export, "enroll_totp") as enroll, \
                    patch.object(account_export, "human_delay"):
                with self.assertRaises(StopRequested) as caught:
                    account_export.setup_2fa(Mock(), "user@example.test")
            self.assertIs(caught.exception, stop)
            probe.assert_not_called()
            enroll.assert_not_called()

    def test_independent_setup_uses_existing_access_token_before_reauth(self):
        session = Mock()
        events = []
        with patch("core.openai.auth.openai_auth.get_mfa_enabled", return_value=False), \
             patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap") as warm, \
             patch.object(totp_enrollment, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(totp_enrollment, "_activate_totp", side_effect=lambda *args: events.append("activate")), \
             patch.object(totp_enrollment, "_verify_mfa_after_activation"), \
             patch.object(account_export, "_trigger_reauth_with_retry") as trigger, \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"):
            result = account_export.setup_2fa(
                session,
                "user@example.test",
                access_token="old-token",
                try_existing_access_token=True,
                on_pending_secret=lambda secret: events.append(("pending", secret)),
            )
        self.assertEqual(result, "secret")
        self.assertEqual(events, [("pending", "secret"), "activate"])
        trigger.assert_not_called()
        warm.assert_not_called()

    def test_callback_failure_does_not_fetch_or_use_stale_session_token(self):
        session = Mock()
        session.get.return_value = _Response(403)
        with patch.object(account_export, "fetch_session") as fetch:
            with self.assertRaisesRegex(account_export.AuthSessionError, "OAuth 回调失败") as caught:
                account_export.complete_auth_session(
                    session, "https://chatgpt.com/callback", referer="https://auth.openai.com/",
                    personal_workspace=True,
                )
        self.assertEqual(caught.exception.__cause__.response.status_code, 403)
        fetch.assert_not_called()

    def test_complete_auth_session_rebuilds_cross_site_headers_and_aborts_on_hop_403(self):
        from types import SimpleNamespace
        from core.openai.transport.session import BrowserSession

        def _make_session(responses):
            sess = BrowserSession.__new__(BrowserSession)
            sess.browser_profile = {}
            sess.get = Mock(side_effect=responses)
            return sess

        ok_session = _make_session([
            SimpleNamespace(status_code=302, headers={"Location": "https://chatgpt.com/api/auth/callback/openai?code=r1"}),
            SimpleNamespace(status_code=302, headers={"Location": "/"}),
            SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
        ])
        with patch.object(account_export, "fetch_session", return_value={"accessToken": "fresh-2fa-at"}) as fetch:
            info, token = account_export.complete_auth_session(
                ok_session, "https://auth.openai.com/authorize/continue?state=reauth",
                referer="https://auth.openai.com/email-verification", personal_workspace=True,
            )
        self.assertEqual(token, "fresh-2fa-at")
        self.assertEqual(info["accessToken"], token)
        fetch.assert_called_once_with(ok_session, include_high_entropy=False)
        calls = ok_session.get.call_args_list
        self.assertEqual([c.kwargs["allow_redirects"] for c in calls], [False, False, False])
        self.assertEqual([c.kwargs["headers"].get("sec-fetch-user") for c in calls], ["?1", None, None])
        self.assertEqual([c.kwargs["headers"]["sec-fetch-site"] for c in calls],
                         ["same-origin", "cross-site", "cross-site"])
        self.assertNotIn("stream", calls[0].kwargs)
        self.assertTrue(calls[1].kwargs.get("stream"))
        self.assertTrue(calls[2].kwargs.get("stream"))

        fail_session = _make_session([
            SimpleNamespace(status_code=302, headers={"Location": "https://chatgpt.com/api/auth/callback/openai?code=r2"}),
            _Response(403),
        ])
        with patch.object(account_export, "fetch_session") as fetch:
            with self.assertRaisesRegex(account_export.AuthSessionError, "OAuth 回调失败") as caught:
                account_export.complete_auth_session(
                    fail_session, "https://auth.openai.com/authorize/continue?state=reauth",
                    referer="https://auth.openai.com/email-verification", personal_workspace=True,
                )
        fetch.assert_not_called()
        self.assertEqual(caught.exception.__cause__.response.status_code, 403)

    def test_authorize_403_reuses_cf_cookie_and_retries(self):
        session = _CircuitSession()
        calls = []

        def follow(_session, _auth_url):
            calls.append(1)
            if len(calls) == 1:
                session.blocked_until = 9999999999.0
                session.blocked_reason = "HTTP 403 from authorize"
                raise RuntimeError("HTTP 403 from authorize")
            return "https://auth.openai.com/email-verification"

        with patch.object(account_export, "_follow_reauth", side_effect=follow), patch(
            "config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 3
        ), patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 0), patch.object(
            account_export.time, "sleep"
        ) as sleep:
            result = account_export._follow_reauth_with_retry(
                session, "https://auth.openai.com/api/accounts/authorize?state=test"
            )

        self.assertEqual(result, "https://auth.openai.com/email-verification")
        self.assertEqual(len(calls), 2)
        self.assertEqual(session.reset_count, 1)
        sleep.assert_not_called()

    def test_reauth_403_stops_without_circuit_reset(self):
        session = _CircuitSession()
        calls = []

        def trigger(_session, _email, *, before_signin=None):
            calls.append(1)
            if len(calls) < 3:
                session.blocked_until = 9999999999.0
                session.blocked_reason = "HTTP 403 from csrf"
                raise RuntimeError("HTTP 403 from csrf")
            return "https://auth.example/authorize"

        with patch.object(account_export, "_trigger_reauth", side_effect=trigger), patch(
            "config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 3
        ), patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 0), patch.object(
            account_export.time, "sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                account_export._trigger_reauth_with_retry(
                    session, "user@example.com"
                )

        self.assertEqual(len(calls), 1)
        self.assertEqual(session.reset_count, 0)
        sleep.assert_not_called()

    def test_reauth_business_400_is_not_retried(self):
        session = _CircuitSession()
        with patch.object(
            account_export, "_trigger_reauth", side_effect=RuntimeError("HTTP 400 invalid request")
        ) as trigger, patch("config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 3):
            with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                account_export._trigger_reauth_with_retry(
                    session, "user@example.com"
                )

        trigger.assert_called_once()
        self.assertEqual(session.reset_count, 0)

    def test_optional_bootstrap_403_does_not_block_reauth(self):
        session = _CircuitSession()

        def bootstrap_with_403(*_args, **_kwargs):
            session.blocked_until = 9999999999.0
            session.blocked_reason = (
                "HTTP 403 from https://chatgpt.com/backend-api/accounts/optimized/check"
            )

        def assert_reauth_can_start(_session, _email, *, before_signin=None):
            self.assertIsNone(before_signin)
            self.assertEqual(session.blocked_until, 0.0)
            self.assertEqual(session.blocked_reason, "")
            raise RuntimeError("stop-after-assert")

        with patch(
            "core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap",
            side_effect=bootstrap_with_403,
        ), patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), patch.object(
            account_export, "_trigger_reauth", side_effect=assert_reauth_can_start
        ):
            with self.assertRaisesRegex(RuntimeError, "stop-after-assert"):
                account_export.setup_2fa(
                    session,
                    "user@example.com",
                    access_token="access-token",
                )

        self.assertEqual(session.reset_count, 1)

    def test_bootstrap_exception_also_clears_circuit(self):
        session = _CircuitSession()

        def bootstrap_failure(*_args, **_kwargs):
            session.blocked_until = 9999999999.0
            session.blocked_reason = "HTTP 403 from optional bootstrap"
            raise RuntimeError("bootstrap failed")

        def assert_reauth_can_start(_session, _email, *, before_signin=None):
            self.assertIsNone(before_signin)
            self.assertEqual(session.blocked_until, 0.0)
            raise RuntimeError("stop-after-assert")

        with patch(
            "core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap",
            side_effect=bootstrap_failure,
        ), patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), patch.object(
            account_export, "_trigger_reauth", side_effect=assert_reauth_can_start
        ):
            with self.assertRaisesRegex(RuntimeError, "stop-after-assert"):
                account_export.setup_2fa(
                    session,
                    "user@example.com",
                    access_token="access-token",
                )

        self.assertEqual(session.reset_count, 1)


    def test_setup_twofa_stops_when_strict_probe_returns_http_403(self):
        denied = Response()
        denied.status_code = 403
        denied.headers["cf-mitigated"] = "challenge"
        session = _ReauthSession([_Response(200)], [denied])
        auth_url = "https://auth.openai.com/api/accounts/authorize?state=test"

        with patch.object(account_export, "_trigger_reauth_with_retry", return_value=auth_url), \
                patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
                patch.object(openai_auth, "request_sentinel_token", return_value={"token": "continue"}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel-header", None)):
            with self.assertRaisesRegex(RuntimeError, "authorize_continue .*HTTP 403"):
                account_export.setup_2fa(session, "user@example.test")

        self.assertEqual(
            [request[0] for request in session.posts],
            ["https://auth.openai.com/api/accounts/authorize/continue"],
        )

    def test_reauth_navigation_id_is_reused_by_authorize_password_and_otp_posts(self):
        auth_url = "https://auth.openai.com/api/accounts/authorize?state=test"
        session = _ReauthSession(
            [_Response(200)],
            [
                _Response(200, {
                    "page": {"type": "login_password"},
                    "continue_url": "https://auth.openai.com/log-in/password",
                }),
                _Response(200, {
                    "page": {"type": "email_otp_verification"},
                    "continue_url": "https://auth.openai.com/email-verification",
                }),
                _Response(200, {
                    "continue_url": "https://chatgpt.com/api/auth/callback/openai",
                }),
            ],
        )

        with patch.object(account_export, "_trigger_reauth_with_retry", return_value=auth_url), \
             patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
             patch("core.openai.auth.openai_auth.request_sentinel_token", side_effect=[
                 {"token": "continue"}, {"token": "password"}, {"token": "otp"},
             ]) as sentinel, \
             patch("core.openai.auth.openai_auth.build_sentinel_header", return_value=("sentinel-header", None)), \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "fresh-token"}, "fresh-token")), \
             patch.object(totp_enrollment, "_enroll_totp", return_value=("totp-secret", "session-id")), \
             patch.object(totp_enrollment, "_activate_totp"), \
             patch.object(totp_enrollment, "_verify_mfa_after_activation"):
            result = account_export.setup_2fa(
                session,
                "user@example.test",
                otp_code="123456",
                password="saved-password",
            )

        self.assertEqual(result, "totp-secret")
        self.assertEqual(
            [call.args[1] for call in sentinel.call_args_list],
            ["authorize_continue", "password_verify", "email_otp_validate"],
        )
        self.assertEqual(session.rotation_history, [("document-1", "document-1-next")])
        self.assertEqual(
            [request[1]["x-openai-document-navigation-id"] for request in session.posts],
            ["document-1-next"] * 3,
        )
        self.assertEqual(
            [request[0].rsplit("/", 1)[-1] for request in session.posts],
            ["continue", "verify", "validate"],
        )
        self.assertNotIn("screen_hint", json.loads(session.posts[0][2]))
        self.assertEqual(
            session.posts[0][1]["referer"], "https://auth.openai.com/create-account",
        )

    def test_authorize_http_error_rotates_before_retry_and_probe_uses_success_id(self):
        auth_url = "https://auth.openai.com/api/accounts/authorize?state=test"
        session = _ReauthSession(
            [_Response(403), _Response(200)],
            [_Response(200, {
                "page": {"type": "email_otp_verification"},
                "continue_url": "https://auth.openai.com/email-verification",
            })],
        )

        with patch("config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 2), \
             patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 0), \
             patch.object(account_export.time, "sleep"), \
             patch("core.openai.auth.openai_auth.request_sentinel_token", return_value={"token": "continue"}), \
             patch("core.openai.auth.openai_auth.build_sentinel_header", return_value=("sentinel-header", None)):
            landing_url = account_export._follow_reauth_with_retry(session, auth_url)
            state = openai_auth.probe_registration_state(session, "user@example.test")

        self.assertEqual(landing_url, "https://auth.openai.com/email-verification")
        self.assertEqual(state["step"], "otp")
        self.assertEqual(
            [document_id for url, document_id in session.gets if not url.endswith("/log-in")],
            ["document-1", "document-1-next"],
        )
        self.assertEqual(
            session.rotation_history,
            [
                ("document-1", "document-1-next"),
                ("document-1-next", "document-1-next-next"),
            ],
        )
        self.assertEqual(
            session.posts[0][1]["x-openai-document-navigation-id"],
            "document-1-next-next",
        )

    def test_reauth_transport_error_keeps_id_until_response_retry(self):
        auth_url = "https://auth.openai.com/api/accounts/authorize?state=test"
        session = _ReauthSession([TimeoutError("timed out"), _Response(200)])

        with patch("config.twofa.TWOFA_REAUTH_MAX_ATTEMPTS", 2), \
             patch("config.twofa.TWOFA_REAUTH_RETRY_DELAY", 0), \
             patch.object(account_export.time, "sleep"):
            landing_url = account_export._follow_reauth_with_retry(session, auth_url)

        self.assertEqual(landing_url, "https://auth.openai.com/email-verification")
        self.assertEqual(
            [document_id for url, document_id in session.gets if not url.endswith("/log-in")],
            ["document-1", "document-1"],
        )
        self.assertEqual(session.rotation_history, [("document-1", "document-1-next")])
        self.assertEqual(session.reset_count, 1)
    @staticmethod
    def _workspace_session():
        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = {}
        session.device_id = "fixture-device"
        session.oai_session_id = "fixture-session"
        session.document_navigation_id = "fixture-document"
        session.datadog_origin = "rum"
        session.datadog_trace_id = "1"
        session.datadog_parent_id = "2"
        session.auth_page = "initial-auth-page"
        return session

    @staticmethod
    def _sentinel_proof(session, flow, **_kwargs):
        return {
            "token": "fixture-challenge", "_sentinel_flow": flow,
            "_sentinel_device_id": session.device_id,
            "_sentinel_header": json.dumps({"p": "proof", "c": "fixture-challenge", "id": session.device_id, "flow": flow}),
            "_sentinel_so_header": None,
        }

    def test_reauth_probe_password_and_complete_otp_response_select_personal_workspace(self):
        for route in ("probe", "password", "otp"):
            with self.subTest(route=route):
                session = self._workspace_session()
                workspace = {"page": {"type": "workspace", "payload": {"workspaces": [
                    {"id": "org-first", "kind": "organization"},
                    {"id": "personal-second", "kind": "personal"},
                ]}}}
                if route != "otp":
                    workspace["continue_url"] = "https://auth.openai.com/workspace?auth_page=current-workspace-page"
                entry = workspace if route == "probe" else {
                    "page": {"type": "login_password" if route == "password" else "email_otp_verification"},
                    "continue_url": "https://auth.openai.com/log-in/password" if route == "password"
                    else "https://auth.openai.com/email-verification",
                }
                next_url = "https://chatgpt.com/api/auth/callback/openai?code=fixture"
                replies = [_Response(200, entry)]
                if route != "probe":
                    replies.append(_Response(200, workspace))
                replies.append(_Response(200, {"continue_url": next_url}))
                session.post = Mock(side_effect=replies)
                session.get = Mock(side_effect=[
                    SimpleNamespace(status_code=302, headers={"Location": "/"}),
                    SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"),
                    _Response(200, {"accessToken": "fresh-reauth-at"}),
                ])
                events = []
                with patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                        patch.object(account_export, "_follow_reauth_with_retry"), \
                        patch.object(openai_auth, "request_sentinel_token", side_effect=self._sentinel_proof), \
                        patch.object(totp_enrollment, "_enroll_totp", side_effect=lambda *_args: (
                            events.append("enroll") or ("fixture-secret", "fixture-enrollment")
                        )), \
                        patch.object(totp_enrollment, "_activate_totp"), \
                        patch.object(totp_enrollment, "_verify_mfa_after_activation"), \
                        patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"):
                    secret = account_export.setup_2fa(
                        session, "user@example.test", password="saved-password", otp_code="012345",
                        on_access_token=lambda token: events.append(("at", token)),
                    )

                self.assertEqual(secret, "fixture-secret")
                self.assertEqual(events, [("at", "fresh-reauth-at"), "enroll"])
                paths = [call.args[0].rsplit("/", 1)[-1] for call in session.post.call_args_list]
                self.assertEqual(paths, ["continue"] + ([] if route == "probe" else ["verify" if route == "password" else "validate"]) + ["select"])
                select = session.post.call_args
                self.assertEqual(json.loads(select.kwargs["data"]), {"workspace_id": "personal-second"})
                headers = select.kwargs["headers"]
                self.assertEqual(headers["openai-auth-page"], "initial-auth-page" if route == "otp" else "current-workspace-page")
                self.assertEqual(headers["x-openai-document-navigation-id"], "fixture-document")
                self.assertEqual(headers["priority"], "u=1, i")
                self.assertEqual(json.loads(headers["openai-sentinel-token"])["flow"], "authorize_continue")
                for call in session.post.call_args_list:
                    self.assertFalse({
                        "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
                        "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
                    }.intersection(call.kwargs["headers"]))
                self.assertEqual([call.args[0] for call in session.get.call_args_list],
                                 [next_url, "https://chatgpt.com/", "https://chatgpt.com/api/auth/session"])
                for index, call in enumerate(session.get.call_args_list):
                    headers = {key.lower(): value for key, value in call.kwargs["headers"].items()}
                    self.assertEqual(headers.get("sec-fetch-user"), "?1" if index == 0 else None)
                    self.assertEqual(headers["sec-fetch-site"], "cross-site" if index < 2 else "same-origin")
                    self.assertEqual(headers["priority"], "u=0, i" if index < 2 else "u=1, i")
                    self.assertFalse({
                        "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
                        "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
                    }.intersection(headers))
                    self.assertNotIn("content-type", headers)
                    if index < 2:
                        self.assertFalse(call.kwargs["allow_redirects"])
                        self.assertTrue(call.kwargs["stream"])

    def test_reauth_rejects_profile_totp_unknown_repeat_and_missing_callback(self):
        cases = [
            ({"page": {"type": "about_you"}}, None),
            ({"page": {"type": "mfa_challenge"}}, None),
            ({"page": {"type": "unknown-page"}}, None),
            ({"page": {"type": "external_url"}}, None),
            ({"page": {"type": "login_password"}}, {"page": {"type": "login_password"}}),
        ]
        for state, after_password in cases:
            with self.subTest(state=state), \
                    patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                    patch.object(account_export, "_follow_reauth_with_retry"), \
                    patch.object(openai_auth, "probe_registration_state", return_value=state), \
                    patch.object(openai_auth, "verify_login_password", return_value=after_password), \
                    patch.object(account_export, "complete_auth_session") as complete, \
                    patch.object(totp_enrollment, "_enroll_totp") as enroll, \
                    patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"):
                with self.assertRaises(AuthFlowError):
                    account_export.setup_2fa(Mock(), "user@example.test", password="saved-password")
            complete.assert_not_called()
            enroll.assert_not_called()

    def test_reauth_session_failure_is_single_read_and_never_starts_binding(self):
        for response in (_Response(200, {}), _Response(502)):
            session = self._workspace_session()
            session.get = Mock(side_effect=[
                SimpleNamespace(status_code=200, headers={}, url="https://chatgpt.com/"), response,
            ])
            with self.subTest(status=response.status_code), \
                    patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                    patch.object(account_export, "_follow_reauth_with_retry"), \
                    patch.object(openai_auth, "probe_registration_state", return_value={
                        "continue_url": "https://chatgpt.com/api/auth/callback/openai",
                    }), \
                    patch.object(totp_enrollment, "_enroll_totp") as enroll, \
                    patch.object(totp_enrollment, "human_delay"), patch.object(account_export, "human_delay"), \
                    patch.object(account_export.time, "sleep") as sleep:
                with self.assertRaises(account_export.AuthSessionError):
                    account_export.setup_2fa(session, "user@example.test")
            self.assertEqual([call.args[0] for call in session.get.call_args_list], [
                "https://chatgpt.com/api/auth/callback/openai", "https://chatgpt.com/api/auth/session",
            ])
            enroll.assert_not_called()
            sleep.assert_not_called()

    def test_reauth_propagates_stop_before_callback_and_during_session_or_diagnostics(self):
        stop = StopRequested("fixture-stop")
        with patch.object(account_export, "follow_oauth_callback", side_effect=stop), \
                patch.object(account_export, "fetch_session") as fetch:
            with self.assertRaises(StopRequested) as caught:
                account_export.complete_auth_session(Mock(), "https://chatgpt.com/callback", referer="https://auth.openai.com/")
        self.assertIs(caught.exception, stop)
        fetch.assert_not_called()
        with patch.object(account_export, "follow_oauth_callback"), \
                patch.object(account_export, "fetch_session", side_effect=stop) as fetch:
            with self.assertRaises(StopRequested) as caught:
                account_export.complete_auth_session(Mock(), "https://chatgpt.com/callback", referer="https://auth.openai.com/")
        self.assertIs(caught.exception, stop)
        fetch.assert_called_once()
        with patch.object(openai_auth, "get_mfa_enabled", side_effect=stop):
            with self.assertRaises(StopRequested) as caught:
                totp_enrollment._verify_mfa_after_activation(Mock(), "fixture-at")
        self.assertIs(caught.exception, stop)

class StandaloneTwofaDeviceIdentityTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("TWOFA_REAUTH_MAX_ATTEMPTS", 3), ("TWOFA_REAUTH_RETRY_DELAY", 0)):
            patcher = patch(f"config.twofa.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _session():
        session = BrowserSession.__new__(BrowserSession)
        session.browser_profile = browser_config.build_browser_environment()
        session.device_id = "local-device"
        session.oai_session_id = "fixture-session"
        session.datadog_origin = "rum"
        session.datadog_trace_id = "123"
        session.datadog_parent_id = "456"
        session.document_navigation_id = "fixture-document"
        session.session = SimpleNamespace(cookies=SimpleNamespace(jar=RequestsCookieJar()))
        session.get = Mock(return_value=_Response(200, {"csrfToken": "formal-csrf"}))
        session.post = Mock(return_value=_Response(200, {"url": "https://auth.openai.com/oauth/authorize"}))
        session.reset_circuit_breaker = Mock()
        return session

    @staticmethod
    def _put_cookie(jar, value="server-device", *, domain=".chatgpt.com", path="/", expires=None,
                    host_only=False):
        cookie = create_cookie("oai-did", value, domain=domain, path=path, expires=expires)
        cookie.domain_specified = not host_only
        jar.set_cookie(cookie)

    @staticmethod
    def _cookie_state(jar):
        return [(c.name, c.value, c.domain, c.path, c.expires, c.domain_specified) for c in jar]

    @staticmethod
    def _trigger(session):
        return account_export._trigger_reauth_with_retry(
            session, "fixture@example.test", bind_device_from_csrf=True,
        )

    def test_signin_consumes_current_csrf_and_cookie_identity_without_warmup(self):
        for already_present in (False, True):
            with self.subTest(already_present=already_present):
                session = self._session()
                jar = session.session.cookies.jar
                if already_present:
                    self._put_cookie(jar)

                def csrf(url, **kwargs):
                    self.assertEqual(url, "https://chatgpt.com/api/auth/csrf")
                    if not already_present:
                        self._put_cookie(jar)
                    return _Response(200, {"csrfToken": "current-formal-csrf"})

                session.get.side_effect = csrf
                result = self._trigger(session)
                self.assertEqual(result, "https://auth.openai.com/oauth/authorize")
                session.get.assert_called_once()
                session.post.assert_called_once()
                signin = session.post.call_args
                self.assertEqual(parse_qs(urlparse(signin.args[0]).query)["ext-oai-did"], ["server-device"])
                self.assertEqual(parse_qs(signin.kwargs["data"])["csrfToken"], ["current-formal-csrf"])
                self.assertEqual(self._cookie_state(jar), [
                    ("oai-did", "server-device", ".chatgpt.com", "/", None, True),
                ])

    def test_missing_invalid_or_ambiguous_cookie_stops_before_signin(self):
        cases = (
            ("missing", ()),
            ("blank", ({"value": "  "},)),
            ("expired", ({"expires": 1},)),
            ("auth_domain", ({"domain": "auth.openai.com"},)),
            ("subdomain", ({"domain": "sub.chatgpt.com"},)),
            ("non_root", ({"path": "/api"},)),
            ("duplicate_different", ({}, {"domain": "chatgpt.com", "value": "other-device", "host_only": True})),
            ("duplicate_same", ({}, {"domain": "chatgpt.com", "host_only": True})),
        )
        for name, cookies in cases:
            with self.subTest(cookie=name):
                session = self._session()
                jar = session.session.cookies.jar
                for cookie in cookies:
                    self._put_cookie(jar, **cookie)
                before = self._cookie_state(jar)
                with self.assertRaises(account_export.TwofaDeviceContextError) as caught:
                    self._trigger(session)
                self.assertEqual(caught.exception.reason, "cookie_unavailable")
                self.assertFalse(account_export._is_retryable_reauth_error(caught.exception))
                session.get.assert_called_once()
                session.post.assert_not_called()
                self.assertEqual(session.device_id, "local-device")
                self.assertEqual(self._cookie_state(jar), before)

    def test_failed_csrf_does_not_bind_an_error_response_cookie(self):
        session = self._session()
        self._put_cookie(session.session.cookies.jar, "error-response-device")
        session.get.return_value = _Response(403)
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            self._trigger(session)
        session.get.assert_called_once()
        session.post.assert_not_called()
        self.assertEqual(session.device_id, "local-device")

    def test_csrf_retry_binds_only_the_successful_response_identity(self):
        session = self._session()
        jar = session.session.cookies.jar
        attempts = []

        def csrf(url, **kwargs):
            attempts.append(url)
            self._put_cookie(jar, "failed-device" if len(attempts) == 1 else "server-device")
            return _Response(503) if len(attempts) == 1 else _Response(200, {"csrfToken": "successful-csrf"})

        session.get.side_effect = csrf
        self._trigger(session)
        self.assertEqual(attempts, ["https://chatgpt.com/api/auth/csrf"] * 2)
        session.post.assert_called_once()
        signin = session.post.call_args
        self.assertEqual(parse_qs(urlparse(signin.args[0]).query)["ext-oai-did"], ["server-device"])
        self.assertEqual(parse_qs(signin.kwargs["data"])["csrfToken"], ["successful-csrf"])

    def test_signin_retry_preserves_identity_or_stops_without_rebinding(self):
        for change in ("unchanged", "changed", "missing", "blank", "expired", "duplicate"):
            with self.subTest(change=change):
                session = self._session()
                jar = session.session.cookies.jar
                attempts = []
                expected_cookies = []

                def csrf(url, **kwargs):
                    attempts.append(url)
                    if len(attempts) == 1:
                        self._put_cookie(jar)
                    elif change == "changed":
                        self._put_cookie(jar, "other-device")
                    elif change == "missing":
                        jar.clear()
                    elif change == "blank":
                        self._put_cookie(jar, "  ")
                    elif change == "expired":
                        self._put_cookie(jar, expires=1)
                    elif change == "duplicate":
                        self._put_cookie(jar, domain="chatgpt.com", host_only=True)
                    expected_cookies[:] = self._cookie_state(jar)
                    return _Response(200, {"csrfToken": f"csrf-{len(attempts)}"})

                session.get.side_effect = csrf
                session.post.side_effect = [
                    _Response(503), _Response(200, {"url": "https://auth.openai.com/oauth/authorize"}),
                ]
                if change == "unchanged":
                    self.assertEqual(self._trigger(session), "https://auth.openai.com/oauth/authorize")
                else:
                    with self.assertRaises(account_export.TwofaDeviceContextError) as caught:
                        self._trigger(session)
                    self.assertEqual(caught.exception.reason, "identity_changed")
                    self.assertFalse(account_export._is_retryable_reauth_error(caught.exception))
                self.assertEqual(session.get.call_count, 2)
                self.assertEqual(session.post.call_count, 2 if change == "unchanged" else 1)
                for index, signin in enumerate(session.post.call_args_list, 1):
                    self.assertEqual(parse_qs(urlparse(signin.args[0]).query)["ext-oai-did"], ["server-device"])
                    self.assertEqual(parse_qs(signin.kwargs["data"])["csrfToken"], [f"csrf-{index}"])
                self.assertEqual(session.device_id, "server-device")
                self.assertEqual(self._cookie_state(jar), expected_cookies)

    def test_stop_after_response_or_binding_never_sends_signin(self):
        for moment in ("after_csrf", "after_binding"):
            with self.subTest(moment=moment):
                session = self._session()
                stopped = False
                stop = StopRequested("fixture-stop")
                get_device_id = session.get_server_device_id

                def csrf(url, **kwargs):
                    nonlocal stopped
                    self._put_cookie(session.session.cookies.jar)
                    stopped = moment == "after_csrf"
                    return _Response(200, {"csrfToken": "formal-csrf"})

                def resolve_device():
                    nonlocal stopped
                    device_id = get_device_id()
                    stopped = True
                    return device_id

                def check_stop():
                    if stopped:
                        raise stop

                session.get.side_effect = csrf
                session.get_server_device_id = resolve_device
                with patch.object(account_export, "check_stop_requested", side_effect=check_stop), \
                        self.assertRaises(StopRequested) as caught:
                    self._trigger(session)
                self.assertIs(caught.exception, stop)
                session.get.assert_called_once()
                session.post.assert_not_called()
                self.assertEqual(session.device_id, "local-device" if moment == "after_csrf" else "server-device")

    def test_existing_access_token_fast_paths_do_not_require_a_device_cookie(self):
        secret = "JBSWY3DPEHPK3PXP"
        for enabled in (False, True):
            with self.subTest(mfa_enabled=enabled):
                session = self._session()
                session.get.side_effect = [
                    _Response(200, {"mfa_enabled": enabled}), _Response(200, {"mfa_enabled": True}),
                ]
                session.post.side_effect = [
                    _Response(200, {"secret": secret, "session_id": "fixture-enrollment"}), _Response(200),
                ]
                with patch.object(totp_enrollment, "human_delay"):
                    result = account_export.setup_2fa(
                        session, "fixture@example.test", access_token="existing-at",
                        try_existing_access_token=True, skip_if_mfa_enabled=True,
                        on_already_enabled=lambda: secret, bind_device_from_csrf=True,
                    )
                self.assertEqual(result, secret)
                self.assertEqual(session.get.call_count, 1 if enabled else 2)
                self.assertTrue(all(call.args[0].endswith("/accounts/mfa_info")
                                    for call in session.get.call_args_list))
                self.assertEqual([urlparse(call.args[0]).path for call in session.post.call_args_list], [] if enabled else [
                    "/backend-api/accounts/mfa/enroll", "/backend-api/accounts/mfa/user/activate_enrollment",
                ])
                self.assertEqual(session.device_id, "local-device")
                self.assertEqual(self._cookie_state(session.session.cookies.jar), [])


if __name__ == "__main__":
    unittest.main()
