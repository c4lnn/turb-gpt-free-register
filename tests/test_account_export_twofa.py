# -*- coding: utf-8 -*-
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from requests import Response
from requests.exceptions import ConnectionError, HTTPError

import core.openai.account.account_export as account_export
import core.openai.auth.openai_auth as openai_auth
from core.openai.transport.session import HeaderProfile
from core.infra.job_context import StopRequested
from core.openai.auth.existing_login import LoginFlowError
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
            with self.subTest(status=status), patch.object(account_export.pyotp, "TOTP") as totp:
                totp.return_value.now.return_value = "123456"
                with self.assertRaises(HTTPError) as caught:
                    account_export._activate_totp(session, "fixture-at", "fixture-secret", "fixture-enrollment")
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
                    patch.object(account_export.pyotp, "TOTP") as totp:
                totp.return_value.now.return_value = "123456"
                with self.assertRaises(HTTPError) as caught:
                    account_export._activate_totp(session, "fixture-at", "fixture-secret", "fixture-enrollment")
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
                    patch.object(account_export, "_enroll_totp", return_value=(secret, "fixture-enrollment")), \
                    patch.object(account_export, "human_delay"), \
                    patch.object(account_export.pyotp, "TOTP") as totp, \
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
                    patch.object(account_export, "_enroll_totp", return_value=(secret, "fixture-enrollment")), \
                    patch.object(account_export, "human_delay"), \
                    patch.object(account_export.pyotp, "TOTP") as totp, \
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

    def test_existing_at_activation_failure_reauthenticates_and_preserves_new_credentials(self):
        for status in (200, 302):
            response = _activation_response(status)
            session = _CircuitSession()
            session.get_chatgpt_headers = Mock(side_effect=lambda **_kwargs: {})
            session.post = Mock(side_effect=[_activation_response(204), response])
            pending, tokens = [], []
            with self.subTest(reauth_activation_status=status), \
                    patch.object(openai_auth, "get_mfa_enabled", return_value=False), \
                    patch.object(account_export, "_enroll_totp", side_effect=[
                        ("old-secret", "old-enrollment"), ("new-secret", "new-enrollment"),
                    ]), \
                    patch.object(account_export, "_trigger_reauth_with_retry", return_value="auth-url"), \
                    patch.object(account_export, "_follow_reauth_with_retry"), \
                    patch.object(openai_auth, "probe_registration_state", return_value={}), \
                    patch("core.openai.auth.existing_login.continue_existing_login",
                          return_value=SimpleNamespace(access_token="fresh-at")), \
                    patch("core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap"), \
                    patch.object(account_export, "human_delay"), \
                    patch.object(account_export.pyotp, "TOTP") as totp:
                totp.return_value.now.return_value = "123456"
                if status == 200:
                    self.assertEqual(account_export.setup_2fa(
                        session, "user@example.test", access_token="old-at", try_existing_access_token=True,
                        on_pending_secret=pending.append, on_access_token=tokens.append,
                    ), "new-secret")
                else:
                    with self.assertRaises(HTTPError) as caught:
                        account_export.setup_2fa(
                            session, "user@example.test", access_token="old-at", try_existing_access_token=True,
                            on_pending_secret=pending.append, on_access_token=tokens.append,
                        )
                    self.assertIs(caught.exception.response, response)
            self.assertEqual(tokens, ["fresh-at"])
            self.assertEqual(pending, ["old-secret", "new-secret"])
            self.assertEqual(session.post.call_count, 2)
            self.assertEqual(session.post.call_args_list[0].kwargs["headers"]["authorization"], "Bearer old-at")
            self.assertEqual(session.post.call_args_list[1].kwargs["headers"]["authorization"], "Bearer fresh-at")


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
             patch.object(account_export, "human_delay"), \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "token"}, "token")), \
             patch.object(account_export, "_enroll_totp", return_value=("secret", "session")), \
             patch.object(account_export, "_activate_totp", side_effect=lambda *args: events.append("activate")) as activate, \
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
        with patch.object(account_export, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(account_export, "human_delay"), \
             patch.object(account_export, "_activate_totp", side_effect=lambda *args: events.append("activate")):
            result = account_export.setup_2fa_inline(
                session, "access-token", on_pending_secret=lambda secret: events.append(("pending", secret)),
            )
        self.assertEqual(result, "secret")
        self.assertEqual(events, [("pending", "secret"), "activate"])

        with patch.object(account_export, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(account_export, "_activate_totp") as activate:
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
        with patch.object(account_export, "_enroll_totp", return_value=(secret, "session-id")), \
             patch.object(account_export, "human_delay"), \
             patch.object(account_export, "_activate_totp"), \
             patch.object(openai_auth, "get_mfa_enabled", side_effect=error), \
             self.assertLogs(account_export.logger, level="INFO") as logs:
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
        with patch.object(account_export, "_enroll_totp", return_value=("secret", "session-id")) as enroll, \
             patch.object(account_export, "human_delay"), \
             patch.object(account_export, "_activate_totp") as activate, \
             patch.object(account_export, "_verify_mfa_after_activation") as verify:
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
             patch.object(account_export, "human_delay"), \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "token"}, "token")), \
             patch.object(account_export, "_enroll_totp", return_value=("secret", "session")), \
             patch.object(account_export, "_activate_totp"), \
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
             patch.object(account_export, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(account_export, "_activate_totp"), \
             patch.object(account_export, "human_delay"):
            self.assertEqual(account_export.setup_2fa(
                session, "user@example.test", password="saved-password",
            ), "secret")
        verify.assert_called_once_with(session, "saved-password", header_profile=HeaderProfile.STANDARD)

    def test_independent_setup_uses_existing_access_token_before_reauth(self):
        session = Mock()
        events = []
        with patch("core.openai.auth.openai_auth.get_mfa_enabled", return_value=False), \
             patch.object(account_export, "_enroll_totp", return_value=("secret", "session-id")), \
             patch.object(account_export, "_activate_totp", side_effect=lambda *args: events.append("activate")), \
             patch.object(account_export, "_verify_mfa_after_activation"), \
             patch.object(account_export, "_trigger_reauth_with_retry") as trigger, \
             patch.object(account_export, "human_delay"):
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

        def trigger(_session, _email):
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

        def assert_reauth_can_start(_session, _email):
            self.assertEqual(session.blocked_until, 0.0)
            self.assertEqual(session.blocked_reason, "")
            raise RuntimeError("stop-after-assert")

        with patch(
            "core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap",
            side_effect=bootstrap_with_403,
        ), patch.object(account_export, "human_delay"), patch.object(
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

        def assert_reauth_can_start(_session, _email):
            self.assertEqual(session.blocked_until, 0.0)
            raise RuntimeError("stop-after-assert")

        with patch(
            "core.openai.auth.chatgpt_bootstrap.authenticated_bootstrap",
            side_effect=bootstrap_failure,
        ), patch.object(account_export, "human_delay"), patch.object(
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
                patch.object(account_export, "human_delay"), \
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
             patch.object(account_export, "human_delay"), \
             patch("core.openai.auth.openai_auth.request_sentinel_token", side_effect=[
                 {"token": "continue"}, {"token": "password"}, {"token": "otp"},
             ]) as sentinel, \
             patch("core.openai.auth.openai_auth.build_sentinel_header", return_value=("sentinel-header", None)), \
             patch.object(account_export, "complete_auth_session", return_value=({"accessToken": "fresh-token"}, "fresh-token")), \
             patch.object(account_export, "_enroll_totp", return_value=("totp-secret", "session-id")), \
             patch.object(account_export, "_activate_totp"), \
             patch.object(account_export, "_verify_mfa_after_activation"):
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
            state = openai_auth.probe_registration_state(session, "user@example.test", strict=True)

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
                        patch.object(account_export, "_enroll_totp", side_effect=lambda *_args: (
                            events.append("enroll") or ("fixture-secret", "fixture-enrollment")
                        )), \
                        patch.object(account_export, "_activate_totp"), \
                        patch.object(account_export, "_verify_mfa_after_activation"), \
                        patch.object(account_export, "human_delay"):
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
                    patch.object(account_export, "_enroll_totp") as enroll, \
                    patch.object(account_export, "human_delay"):
                with self.assertRaises(LoginFlowError):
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
                    patch.object(account_export, "_enroll_totp") as enroll, \
                    patch.object(account_export, "human_delay"), \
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
                account_export._verify_mfa_after_activation(Mock(), "fixture-at")
        self.assertIs(caught.exception, stop)

if __name__ == "__main__":
    unittest.main()
