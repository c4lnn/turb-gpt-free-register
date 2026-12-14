# -*- coding: utf-8 -*-
import base64
import json
import uuid
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse
from requests import HTTPError, Response
from requests.cookies import RequestsCookieJar, create_cookie

from config import browser as browser_config
import core.openai.account.account_export as account_export
import core.openai.auth.openai_auth as openai_auth
import core.openai.auth.sentinel_runner as sentinel_runner
import core.openai.codex.codex_oauth as codex_oauth
from core.openai.transport.session import BrowserSession, HeaderProfile


class _Response:
    def __init__(self, *, status_code=200, url="", payload=None, text=""):
        self.status_code = status_code
        self.url = url
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _ObservedResponse(_Response):
    def __init__(self, session, observed_ids, **kwargs):
        super().__init__(**kwargs)
        self._session = session
        self._observed_ids = observed_ids

    def raise_for_status(self):
        self._observed_ids.append(self._session.document_navigation_id)
        super().raise_for_status()


class _ProtocolSession(BrowserSession):
    def __init__(self):
        self.device_id = "device-id"
        self.document_navigation_id = "document-1"
        self.browser_profile = {
            "user_agent": "Test UA", "navigator_language": "ja-JP",
            "chrome_full_version": "152.0.0.0", "send_client_hints": True,
            "sec_ch_ua_full_version_list": '"Chromium";v="152.0.0.0"',
            "sec_ch_ua_platform_version": '"15.0.0"', "sec_ch_ua_arch": '"x86"',
            "sec_ch_ua_bitness": '"64"', "sec_ch_ua_model": '""',
        }
        self.posts = []
        self.gets = []
        self.get_navigation_ids = []

    def get_auth_headers(
        self, referer="", *, include_high_entropy=False, accept="application/json",
        header_profile=HeaderProfile.STANDARD, include_trace=True,
    ):
        headers = {
            "accept": accept,
            "content-type": "application/json",
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
            "origin": "https://auth.openai.com",
            "referer": referer,
            "x-access-flow-invocation-id": str(uuid.uuid4()),
            "x-openai-document-navigation-id": self.document_navigation_id,
        }
        if include_high_entropy or header_profile is HeaderProfile.PASSWORD_TOTP_LOGIN:
            headers.update(self._high_entropy_headers())
        return headers


    def _high_entropy_headers(self):
        return {
            "sec-ch-ua-full-version": f'"{self.browser_profile["chrome_full_version"]}"',
            "sec-ch-ua-full-version-list": self.browser_profile["sec_ch_ua_full_version_list"],
            "sec-ch-ua-platform-version": self.browser_profile["sec_ch_ua_platform_version"],
            "sec-ch-ua-arch": self.browser_profile["sec_ch_ua_arch"],
            "sec-ch-ua-bitness": self.browser_profile["sec_ch_ua_bitness"],
            "sec-ch-ua-model": self.browser_profile["sec_ch_ua_model"],
        }

    def get_chatgpt_headers(
        self, referer="", *, include_high_entropy=False, content_type="application/json", origin=None,
    ):
        headers = {"referer": referer}
        if content_type is not None:
            headers["content-type"] = content_type
        if origin is not None:
            headers["origin"] = origin
        if include_high_entropy:
            headers.update(self._high_entropy_headers())
        return headers

    def navigator_language(self):
        return "en-US"

    def get_sentinel_headers(self, *, header_profile=HeaderProfile.STANDARD):
        return {"content-type": "text/plain;charset=UTF-8"}

    def auth_cookie_header(self):
        return "oai-did=device-id"

    def rotate_document_navigation_id(self):
        old = self.document_navigation_id
        self.document_navigation_id = old + "-next"
        return self.document_navigation_id

    def post(self, url, *, headers, data=None, allow_redirects=False):
        self.posts.append((url, headers, data, allow_redirects))
        if url.endswith("/authorize/continue"):
            return _Response(payload={"page": {"type": "login_password"}})
        if url.endswith("/sentinel/req"):
            return _Response(payload={"token": "challenge", "persona": "p"})
        return _Response(payload={"continue_url": "/api/accounts/email-otp/send"})

    def get(self, url, *, headers, allow_redirects=True):
        self.gets.append((url, headers, allow_redirects))
        self.get_navigation_ids.append(self.document_navigation_id)
        return _Response(url="https://auth.openai.com/email-verification")

class OpenAIRegistrationFlowTests(unittest.TestCase):

    def test_registration_steps_opt_in_consume_real_header_scenes(self):
        class Session(_ProtocolSession):
            get_auth_headers = BrowserSession.get_auth_headers
            get_sentinel_headers = BrowserSession.get_sentinel_headers

            def __init__(self):
                super().__init__()
                synthetic = self.browser_profile
                self.browser_profile = browser_config.build_browser_environment()
                self.browser_profile.update(synthetic)
                self.browser_profile["chrome_full_version"] = "152.3.4.5"
                self.datadog_origin = "rum"

            def get(self, url, *, headers, allow_redirects=True):
                self.gets.append((url, headers, allow_redirects))
                response = _Response(url=url)
                if url.endswith("/oauth/authorize"):
                    response.status_code = 302
                    response.headers = {"location": "/create-account/password"}
                return response

        for enabled in (False, True):
            with self.subTest(include_high_entropy=enabled):
                session = Session()
                expected = session._high_entropy_headers()
                expected["sec-ch-ua-full-version"] = "152.3.4.5"
                options = {"include_high_entropy": True} if enabled else {}
                openai_auth.follow_authorize(
                    session, "https://auth.openai.com/oauth/authorize", **options,
                )
                self.assertEqual(len(session.gets), 2)
                self.assertEqual(session.gets[1][0], "https://auth.openai.com/create-account/password")
                openai_auth.navigate_create_account_password(session, **options)
                openai_auth.send_email_otp(session, **options)
                otp_state = {"page": {"type": "email_otp_verification"}}
                openai_auth.request_login_otp(session, otp_state, resend=True, **options)
                openai_auth.request_login_otp(session, otp_state, **options)
                openai_auth.request_login_otp(session, {
                    "continue_url": "/api/accounts/email-otp/send",
                }, **options)
                with patch.object(openai_auth, "SentinelSDK") as sdk:
                    sdk.return_value.__enter__.return_value.requirements.return_value = "proof"
                    sdk.return_value.__enter__.return_value.solve.return_value = ("sentinel-token", None)
                    with patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel-token", None)):
                        openai_auth.probe_registration_state(session, "register@example.test")
                self.assertEqual(sum(url.endswith("/sentinel/req") for url, *_ in session.posts), 1)
                business = [headers for _url, headers, _redirects in session.gets]
                for url, headers, data, redirects in session.posts:
                    if url.endswith("/sentinel/req"):
                        self.assertTrue(expected.keys().isdisjoint(headers))
                        self.assertNotIn("x-access-flow-invocation-id", headers)
                    elif url.endswith("/authorize/continue"):
                        self.assertTrue(expected.keys().isdisjoint(headers))
                        self.assertEqual(json.loads(data), {"username": {"kind": "email", "value": "register@example.test"}})
                        self.assertEqual(headers["openai-sentinel-token"], "sentinel-token")
                    else:
                        business.append(headers)
                        if url.endswith("/resend"):
                            self.assertIsNone(data)
                            self.assertFalse(redirects)
                for headers in business:
                    if enabled:
                        self.assertEqual({key: headers[key] for key in expected}, expected)
                    else:
                        self.assertTrue(expected.keys().isdisjoint(headers))
                for _url, headers, _redirects in session.gets:
                    self.assertEqual(headers["sec-fetch-mode"], "navigate")
                    self.assertEqual(headers["sec-fetch-user"], "?1")


    def test_navigate_create_account_password_switches_from_passwordless_page(self):
        class Session(_ProtocolSession):
            def get(self, url, *, headers, allow_redirects):
                self.gets.append((url, headers, allow_redirects))
                return _Response(url="https://auth.openai.com/create-account/password")

        session = Session()
        final_url = openai_auth.navigate_create_account_password(
            session, "https://auth.openai.com/email-verification"
        )

        url, headers, redirects = session.gets[-1]
        self.assertEqual(url, "https://auth.openai.com/create-account/password")
        self.assertEqual(headers["referer"], "https://auth.openai.com/email-verification")
        self.assertEqual(headers["sec-fetch-site"], "same-origin")
        self.assertEqual(headers["sec-fetch-user"], "?1")
        self.assertTrue(redirects)
        self.assertEqual(final_url, "https://auth.openai.com/create-account/password")
        self.assertEqual(session.document_navigation_id, "document-1-next")

    def test_email_otp_send_accepts_relative_url_and_rotates_document_id(self):
        session = _ProtocolSession()

        final_url = openai_auth.navigate_email_otp_send(
            session, "/api/accounts/email-otp/send"
        )

        url, headers, redirects = session.gets[-1]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/email-otp/send")
        self.assertEqual(headers["referer"], "https://auth.openai.com/")
        self.assertEqual(headers["sec-fetch-site"], "same-origin")
        self.assertEqual(headers["sec-fetch-user"], "?1")
        self.assertNotIn("x-openai-document-navigation-id", headers)
        self.assertTrue(redirects)
        self.assertEqual(final_url, "https://auth.openai.com/email-verification")
        self.assertEqual(session.get_navigation_ids, ["document-1-next"])
        self.assertEqual(session.document_navigation_id, "document-1-next")

    def test_email_otp_send_retry_rotates_before_each_navigation(self):
        class FailOnceSession(_ProtocolSession):
            def get(self, url, *, headers, allow_redirects=True):
                self.gets.append((url, headers, allow_redirects))
                self.get_navigation_ids.append(self.document_navigation_id)
                if len(self.gets) == 1:
                    return _Response(status_code=503, url="https://auth.openai.com/email-verification")
                return _Response(url="https://auth.openai.com/email-verification")

        session = FailOnceSession()
        with self.assertRaises(RuntimeError):
            openai_auth.navigate_email_otp_send(session)
        openai_auth.navigate_email_otp_send(session)

        self.assertEqual(
            session.get_navigation_ids,
            ["document-1-next", "document-1-next-next"],
        )
        self.assertTrue(all(
            "x-openai-document-navigation-id" not in headers
            for _url, headers, _redirects in session.gets
        ))


    def test_register_and_otp_navigation_default_omit_high_entropy_headers(self):
        session = _ProtocolSession()

        openai_auth.register_user(
            session, "user@example.test", "password-placeholder", "sentinel-placeholder",
        )
        openai_auth.navigate_email_otp_send(session)

        high_entropy = {
            "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version", "sec-ch-ua-arch",
            "sec-ch-ua-bitness", "sec-ch-ua-model",
        }
        self.assertTrue(high_entropy.isdisjoint(session.posts[0][1]))
        self.assertTrue(high_entropy.isdisjoint(session.gets[0][1]))

    def test_auth_high_entropy_headers_are_opt_in_per_request(self):
        positive = _ProtocolSession()
        negative = _ProtocolSession()
        expected = {
            "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version", "sec-ch-ua-arch",
            "sec-ch-ua-bitness", "sec-ch-ua-model",
        }

        openai_auth.navigate_email_otp_send(positive, include_high_entropy=True)
        openai_auth.navigate_email_otp_send(negative)
        positive_nav = positive.gets[0][1]
        negative_nav = negative.gets[0][1]
        self.assertTrue(expected.issubset(positive_nav))
        self.assertTrue(expected.isdisjoint(negative_nav))

        openai_auth.validate_email_otp(positive, "123456", include_high_entropy=True)
        openai_auth.validate_email_otp(negative, "123456")
        positive_validate = positive.posts[-1][1]
        negative_validate = negative.posts[-1][1]
        self.assertTrue(expected.issubset(positive_validate))
        self.assertTrue(expected.isdisjoint(negative_validate))

    def test_validate_and_create_account_default_omit_high_entropy_headers(self):
        session = _ProtocolSession()
        openai_auth.navigate_email_otp_send(session)
        navigation_id = session.document_navigation_id

        openai_auth.validate_email_otp(session, "123456")
        validate_headers = session.posts[-1][1]
        openai_auth.create_account(session, "Test User", "1990-01-01", "sentinel")
        create_headers = session.posts[-1][1]

        self.assertEqual(validate_headers["x-openai-document-navigation-id"], navigation_id)
        self.assertEqual(validate_headers["referer"], "https://auth.openai.com/email-verification")
        self.assertEqual(create_headers["x-openai-document-navigation-id"], navigation_id)
        self.assertNotIn("sec-ch-ua-full-version", validate_headers)
        self.assertNotIn("sec-ch-ua-full-version", create_headers)

    def test_registration_auth_json_posts_use_root_referer_and_preserve_payloads(self):
        session = _ProtocolSession()
        openai_auth.register_user(
            session, "user@example.test", "password-placeholder", "sentinel-placeholder",
        )
        openai_auth.validate_email_otp(
            session, "123456", "sentinel-placeholder", referer="https://auth.openai.com/",
        )
        openai_auth.create_account(
            session, "Test User", "1990-01-01", "sentinel-placeholder",
        )

        expected = [
            ("https://auth.openai.com/api/accounts/user/register", {
                "password": "password-placeholder", "username": "user@example.test",
            }),
            ("https://auth.openai.com/api/accounts/email-otp/validate", {"code": "123456"}),
            ("https://auth.openai.com/api/accounts/create_account", {
                "name": "Test User", "birthdate": "1990-01-01",
            }),
        ]
        self.assertEqual([post[0] for post in session.posts], [item[0] for item in expected])
        for (url, headers, body, _redirects), (expected_url, expected_body) in zip(session.posts, expected):
            with self.subTest(endpoint=expected_url.rsplit("/", 1)[-1]):
                self.assertEqual(url, expected_url)
                self.assertEqual(headers["referer"], "https://auth.openai.com/")
                self.assertEqual(headers["origin"], "https://auth.openai.com")
                self.assertEqual(headers["content-type"], "application/json")
                self.assertEqual(headers["x-openai-document-navigation-id"], "document-1")
                self.assertEqual(json.loads(body), expected_body)


    def test_send_email_otp_rotates_before_navigation(self):
        session = _ProtocolSession()

        openai_auth.send_email_otp(session)

        url, headers, _redirects = session.gets[-1]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/email-otp/send")
        self.assertEqual(session.get_navigation_ids, ["document-1-next"])
        self.assertNotIn("x-openai-document-navigation-id", headers)





    def test_challenge_network_failure_closes_sdk_without_exposing_credentials(self):
        class SDK:
            closed = False

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.closed = True

            def requirements(self):
                return "request-proof"

            def solve(self, _challenge):
                raise AssertionError("a failed HTTP challenge must not be solved")

        class Session(_ProtocolSession):
            def post(self, _url, *, headers, data):
                raise ConnectionError("proxy credential must-not-leak")

        sdk = SDK()
        with patch.object(openai_auth, "SentinelSDK", return_value=sdk), patch.object(
            openai_auth, "_proxy_retry_config", return_value=(1, 0)
        ):
            with self.assertRaises(openai_auth.SentinelRequestError) as raised:
                openai_auth.request_sentinel_token(Session(), "username_password_create")
        self.assertTrue(sdk.closed)
        self.assertEqual(raised.exception.category, "sentinel_network_failed")
        self.assertNotIn("must-not-leak", str(raised.exception))

    def _solved_response(self, session, flow, *, so_required=False, include_so=False):
        result = {
            "token": "current-challenge",
            "so": {"required": so_required},
            "_sentinel_flow": flow,
            "_sentinel_device_id": session.device_id,
            "_sentinel_header": json.dumps({
                "p": "proof", "c": "current-challenge",
                "id": session.device_id, "flow": flow,
            }),
            "_sentinel_so_header": None,
        }
        if include_so:
            result["_sentinel_so_header"] = json.dumps({
                "so": "observer-proof", "c": "current-challenge",
                "id": session.device_id, "flow": flow,
            })
        return result

    def test_password_and_mfa_reject_mismatched_credentials_before_sending(self):
        for flow in ("password_verify", "verify_mfa"):
            for field in ("flow", "id", "c", "p"):
                with self.subTest(flow=flow, field=field):
                    session = _ProtocolSession()
                    proof = self._solved_response(session, flow)
                    token = json.loads(proof["_sentinel_header"])
                    token[field] = "" if field == "p" else "mismatched"
                    proof["_sentinel_header"] = json.dumps(token)
                    with patch.object(openai_auth, "request_sentinel_token", return_value=proof):
                        with self.assertRaises(openai_auth.SentinelRequestError):
                            if flow == "password_verify":
                                openai_auth.verify_login_password(session, "synthetic-password")
                            else:
                                openai_auth._mfa_verify(session, "synthetic-factor", "000000")
                    self.assertEqual(session.posts, [])

    def test_result_from_another_flow_cannot_be_consumed(self):
        session = _ProtocolSession()
        result = self._solved_response(session, "username_password_create")
        with self.assertRaises(openai_auth.SentinelRequestError):
            openai_auth.build_sentinel_header(session, result, "oauth_create_account")

    def test_result_from_another_device_cannot_be_consumed(self):
        session = _ProtocolSession()
        result = self._solved_response(session, "username_password_create")
        session.device_id = "other-device"
        with self.assertRaises(openai_auth.SentinelRequestError):
            openai_auth.build_sentinel_header(session, result, "username_password_create")

    def test_proof_from_another_challenge_cannot_be_consumed(self):
        session = _ProtocolSession()
        result = self._solved_response(session, "username_password_create")
        result["token"] = "next-challenge"
        with self.assertRaises(openai_auth.SentinelRequestError):
            openai_auth.build_sentinel_header(session, result, "username_password_create")

    def test_empty_so_is_only_accepted_when_current_challenge_does_not_require_it(self):
        session = _ProtocolSession()
        result = self._solved_response(session, "username_password_create")
        _header, so = openai_auth.build_sentinel_header(session, result, "username_password_create")
        self.assertIsNone(so)
        result["so"]["required"] = True
        with self.assertRaises(openai_auth.SentinelRequestError):
            openai_auth.build_sentinel_header(session, result, "username_password_create")

    def test_browser_session_keeps_document_id_until_explicit_navigation(self):
        session = object.__new__(BrowserSession)
        session.document_navigation_id = "document-a"
        session.datadog_trace_id = "1"
        session.datadog_parent_id = "2"
        session.datadog_origin = "rum"

        first = session._attach_auth_rum_headers({})
        second = session._attach_auth_rum_headers({})
        self.assertEqual(first["x-openai-document-navigation-id"], "document-a")
        self.assertEqual(second["x-openai-document-navigation-id"], "document-a")
        self.assertNotEqual(first["x-access-flow-invocation-id"], second["x-access-flow-invocation-id"])
        self.assertNotEqual(first["x-datadog-trace-id"], second["x-datadog-trace-id"])
        self.assertNotEqual(first["x-datadog-parent-id"], second["x-datadog-parent-id"])

        rotated = session.rotate_document_navigation_id()
        third = session._attach_auth_rum_headers({})
        self.assertNotEqual(rotated, "document-a")
        self.assertEqual(third["x-openai-document-navigation-id"], rotated)

    # ── 协议分流 / 已有账号登录 ─────────────────────────────────────────

    def _state_session(self, landing_url, page=None):
        session = _ProtocolSession()
        session.registration_authorize_state = {
            "landing_url": landing_url,
            "page": page or {},
        }
        return session

    def test_get_auth_continue_url_top_level_and_page_fallback(self):
        self.assertEqual(
            openai_auth.get_auth_continue_url({"continue_url": "https://chatgpt.com/cb"}),
            "https://chatgpt.com/cb",
        )
        self.assertEqual(
            openai_auth.get_auth_continue_url({"page": {"external_url": "https://auth.openai.com/next"}}),
            "https://auth.openai.com/next",
        )
        self.assertEqual(openai_auth.get_auth_continue_url({}), "")
        self.assertEqual(openai_auth.get_auth_continue_url(None), "")

    def test_get_auth_step_variants(self):
        self.assertEqual(openai_auth.get_auth_step({"page": {"type": "mfa_challenge"}}), "totp")
        self.assertEqual(openai_auth.get_auth_step({"page": {"type": "email_otp_verification"}}), "otp")
        self.assertEqual(openai_auth.get_auth_step({"page": {"type": "login_password"}}), "password")
        self.assertEqual(openai_auth.get_auth_step({"page": {"type": "about_you"}}), "profile")
        self.assertEqual(openai_auth.get_auth_step({"page": {"type": "external_url"}}), "callback")
        self.assertEqual(
            openai_auth.get_auth_step({"continue_url": "https://auth.openai.com/email-verification"}),
            "otp",
        )
        self.assertEqual(
            openai_auth.get_auth_step({"continue_url": "https://auth.openai.com/authorize/continue?code=x"}),
            "callback",
        )
        self.assertEqual(openai_auth.get_auth_step({}), "unknown")

    def test_get_auth_step_conflict_is_unknown(self):
        self.assertEqual(
            openai_auth.get_auth_step({
                "page": {"type": "mfa_challenge"},
                "continue_url": "https://auth.openai.com/email-verification",
            }),
            "unknown",
        )

    def test_get_auth_step_evil_host_is_unknown(self):
        # 已知 page.type 也不能让非允许域 continue_url 过关。
        self.assertEqual(
            openai_auth.get_auth_step({
                "page": {"type": "external_url"},
                "continue_url": "https://evil.example/cb?code=x",
            }),
            "unknown",
        )

    def test_get_auth_step_workspace_and_conflict_rules(self):
        self.assertEqual(
            openai_auth.get_auth_step({"continue_url": "https://auth.openai.com/workspace"}),
            "workspace",
        )
        self.assertEqual(
            openai_auth.get_auth_step({"continue_url": "/workspace?workspace_id=ws_1"}),
            "workspace",
        )
        self.assertEqual(
            openai_auth.get_auth_step({
                "page": {"type": "external_url"},
                "continue_url": "https://auth.openai.com/workspace",
            }),
            "unknown",
        )
        self.assertEqual(
            openai_auth.get_auth_step({
                "page": {"type": "mfa_challenge"},
                "continue_url": "https://auth.openai.com/workspace",
            }),
            "unknown",
        )
        self.assertEqual(
            openai_auth.get_auth_step({
                "page": {"type": "external_url"},
                "continue_url": "https://evil.example/workspace",
            }),
            "unknown",
        )

    def test_workspace_requires_explicit_and_consistent_evidence(self):
        for url in ("", "/workspace", "https://auth.openai.com/workspace/?auth_page=ap"):
            with self.subTest(url=url):
                self.assertEqual(openai_auth.get_auth_step({
                    "page": {"type": "workspace"}, "continue_url": url,
                }), "workspace")
        for url in (
            "javascript:alert(1)", "http://auth.openai.com/workspace",
            "https://evil.example/workspace", "https://chatgpt.com/workspace",
            "https://auth.openai.com/workspace-extra", "/workspace/nested",
            "/authorize/continue", "/email-verification", "/about-you",
            "/log-in/password", "/unknown", "https://user@auth.openai.com/workspace",
            "https://auth.openai.com:444/workspace",
        ):
            with self.subTest(url=url):
                self.assertEqual(openai_auth.get_auth_step({
                    "page": {"type": "workspace"}, "continue_url": url,
                }), "unknown")
        for url in ("/workspace-extra", "/workspace/nested", "/not-workspace"):
            with self.subTest(url=url):
                self.assertEqual(openai_auth.get_auth_step({"continue_url": url}), "unknown")

    def test_strict_probe_preserves_complete_workspace_response_and_rejects_conflicts(self):
        for url in ("", "/workspace?auth_page=workspace-ap"):
            session = _ProtocolSession()
            response = {
                "page": {"type": "workspace", "payload": {"workspaces": [
                    {"kind": "organization", "id": "org"},
                    {"kind": "personal", "id": "personal"},
                ]}},
                "continue_url": url, "flow_context": {"current": True},
            }
            with self.subTest(url=url), patch.object(
                openai_auth, "request_sentinel_token",
                return_value=self._solved_response(session, "authorize_continue"),
            ), patch.object(session, "post", return_value=_Response(payload=response)):
                state = openai_auth.probe_registration_state(session, "user@example.test")
            self.assertEqual(state["step"], "workspace")
            self.assertEqual(state["kind"], "existing")
            self.assertEqual(state["page"], response["page"])
            self.assertEqual(state["flow_context"], response["flow_context"])
            self.assertEqual(state["continue_url"], url)
            if url:
                self.assertEqual(session.auth_page, "workspace-ap")
        for response in (
            {"page": {"type": "workspace"}, "continue_url": "/log-in/password"},
            {"page": {"type": "workspace"}, "continue_url": "/authorize/continue"},
            {"page": {"type": "workspace"}, "continue_url": "https://evil.example/workspace"},
            {"page": {"type": "login_password"}, "continue_url": "/workspace"},
            {"page": {"type": "unknown"}},
        ):
            session = _ProtocolSession()
            with self.subTest(response=response), patch.object(
                openai_auth, "request_sentinel_token",
                return_value=self._solved_response(session, "authorize_continue"),
            ), patch.object(session, "post", return_value=_Response(payload=response)):
                with self.assertRaisesRegex(RuntimeError, "未知登录落点"):
                    openai_auth.probe_registration_state(session, "user@example.test")
        session = _ProtocolSession()
        response = {"continue_url": "/workspace", "page": {"payload": {
            "workspaces": [{"kind": "personal", "id": "personal"}],
        }}}
        with patch.object(openai_auth, "request_sentinel_token", return_value=self._solved_response(
            session, "authorize_continue",
        )), patch.object(session, "post", return_value=_Response(payload=response)):
            state = openai_auth.probe_registration_state(session, "user@example.test")
        self.assertEqual(state["step"], "workspace")
        self.assertEqual(state["page"], response["page"])

    def test_registration_state_new_password(self):
        session = self._state_session("https://auth.openai.com/create-account/password")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"])
        self.assertEqual(state["kind"], "new_password")
        self.assertEqual(state["step"], "password")

    def test_registration_state_existing_password(self):
        session = self._state_session("https://auth.openai.com/log-in/password")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"])
        self.assertEqual(state["kind"], "existing")
        self.assertEqual(state["step"], "password")

    def test_registration_state_log_in_generic_is_existing_otp(self):
        session = self._state_session("https://auth.openai.com/log-in")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"])
        self.assertEqual(state["kind"], "existing")
        self.assertEqual(state["step"], "otp")

    def test_registration_state_email_verification_signup_is_new_password(self):
        session = self._state_session("https://auth.openai.com/email-verification")
        state = openai_auth.get_registration_state(
            session, session.registration_authorize_state["landing_url"], intent="signup",
        )
        self.assertEqual(state["kind"], "new_password")
        self.assertEqual(state["step"], "password")

    def test_registration_state_email_verification_default_signup_is_new_password(self):
        session = self._state_session("https://auth.openai.com/email-verification")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"])
        self.assertEqual(state["kind"], "new_password")
        self.assertEqual(state["step"], "password")


    def test_registration_state_email_verification_login_is_existing_otp(self):
        session = self._state_session("https://auth.openai.com/email-verification")
        state = openai_auth.get_registration_state(
            session, session.registration_authorize_state["landing_url"], intent="login",
        )
        self.assertEqual(state["kind"], "existing")
        self.assertEqual(state["step"], "otp")
        self.assertTrue(state["otp_delivery_required"])

    def test_reauth_probe_omits_so_when_required(self):
        class ProbeSession(_ProtocolSession):
            def post(self, url, *, headers, data=None, allow_redirects=False):
                super().post(url, headers=headers, data=data, allow_redirects=allow_redirects)
                return _Response(payload={
                    "page": {"type": "login_password"},
                    "continue_url": "https://auth.openai.com/log-in/password",
                })

        for so_case in ("missing", "valid", "invalid"):
            with self.subTest(so_case=so_case):
                session = ProbeSession()
                proof = self._solved_response(
                    session, "authorize_continue", so_required=True,
                    include_so=so_case == "valid",
                )
                if so_case == "invalid":
                    proof["_sentinel_so_header"] = "invalid-so"
                with patch.object(openai_auth, "request_sentinel_token", return_value=proof):
                    state = openai_auth.probe_registration_state(session, "user@example.test")
                self.assertEqual(state["step"], "password")
                self.assertEqual(len(session.posts), 1)
                url, headers, body, _ = session.posts[0]
                self.assertEqual(url, "https://auth.openai.com/api/accounts/authorize/continue")
                expected_body = {
                    "username": {"kind": "email", "value": "user@example.test"},
                }
                self.assertEqual(json.loads(body), expected_body)
                self.assertEqual(headers["referer"], "https://auth.openai.com/create-account")
                self.assertEqual(json.loads(headers["openai-sentinel-token"]),
                                 json.loads(proof["_sentinel_header"]))
                self.assertNotIn("openai-sentinel-so-token", headers)

    def test_probe_rejects_invalid_main_credentials_before_request(self):
        for defect in ("missing", "flow", "device", "challenge", "proof"):
            with self.subTest(defect=defect):
                session = _ProtocolSession()
                proof = self._solved_response(session, "authorize_continue", so_required=True)
                token = json.loads(proof["_sentinel_header"])
                if defect == "missing":
                    proof["_sentinel_header"] = None
                else:
                    field = {"flow": "flow", "device": "id", "challenge": "c", "proof": "p"}[defect]
                    token[field] = "" if defect == "proof" else "different"
                    proof["_sentinel_header"] = json.dumps(token)
                with patch.object(openai_auth, "request_sentinel_token", return_value=proof):
                    with self.assertRaises(openai_auth.SentinelRequestError):
                        openai_auth.probe_registration_state(session, "user@example.test")
                self.assertEqual(session.posts, [])

    def test_codex_otp_keeps_required_so_validation_for_shared_flow(self):
        for so_case in ("missing", "mismatched", "valid"):
            with self.subTest(so_case=so_case):
                session = _ProtocolSession()
                proof = self._solved_response(
                    session, "authorize_continue", so_required=True,
                    include_so=so_case != "missing",
                )
                if so_case == "mismatched":
                    so = json.loads(proof["_sentinel_so_header"])
                    so["c"] = "previous-challenge"
                    proof["_sentinel_so_header"] = json.dumps(so)
                with patch.object(codex_oauth, "request_sentinel_token", return_value=proof):
                    if so_case == "valid":
                        codex_oauth._submit_email_otp(session, "123456")
                    else:
                        with self.assertRaises(openai_auth.SentinelRequestError):
                            codex_oauth._submit_email_otp(session, "123456")
                if so_case == "valid":
                    self.assertEqual(len(session.posts), 1)
                    url, headers, _, _ = session.posts[0]
                    self.assertEqual(url, "https://auth.openai.com/api/accounts/email-otp/validate")
                    self.assertEqual(headers["openai-sentinel-so-token"], proof["_sentinel_so_header"])
                else:
                    self.assertEqual(session.posts, [])

    def test_probe_registration_state_missing_otp_mode_is_existing(self):
        session = _ProtocolSession()
        response = _Response(payload={"page": {"type": "email_otp_verification", "payload": {}}, "continue_url": "/email-verification"})
        with patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel", None)), \
                patch.object(session, "post", return_value=response):
            state = openai_auth.probe_registration_state(session, "user@example.com")
        self.assertEqual(state["kind"], "existing")
        self.assertEqual(state["step"], "otp")
        self.assertTrue(state["otp_delivery_required"])

    def test_reauth_probe_rejects_invalid_or_unknown_state(self):
        for payload, reason in ((["invalid"], "响应结构无效"),
                                ({"page": {"type": "unrecognized_page"}}, "未知登录落点")):
            session = _ProtocolSession()
            with self.subTest(payload=payload), patch.object(
                openai_auth, "request_sentinel_token", return_value=self._solved_response(session, "authorize_continue"),
            ), patch.object(session, "post", return_value=_Response(payload=payload)):
                with self.assertRaisesRegex(RuntimeError, reason):
                    openai_auth.probe_registration_state(session, "user@example.test")

    def test_probe_registration_state_create_password_continue_url_is_new(self):
        session = _ProtocolSession()
        response = _Response(payload={"page": {}, "continue_url": "/create-account/password"})
        with patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel", None)), \
                patch.object(session, "post", return_value=response):
            state = openai_auth.probe_registration_state(session, "user@example.com")
        self.assertEqual(state["kind"], "new_password")
        self.assertEqual(state["step"], "password")
        self.assertFalse(state["otp_delivery_required"])

    def test_reauth_probe_rejects_malformed_json(self):
        class MalformedResponse(_Response):
            def json(self):
                raise ValueError("invalid json")

        session = _ProtocolSession()
        with patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel", None)), \
                patch.object(session, "post", return_value=MalformedResponse()):
            with self.assertRaisesRegex(RuntimeError, "响应无法解析"):
                openai_auth.probe_registration_state(session, "user@example.com")

    def test_probe_registration_state_passwordless_login_reuses_challenge(self):
        session = _ProtocolSession()
        response = _Response(payload={
            "page": {"type": "email_otp_verification", "payload": {
                "email_verification_mode": "passwordless_login",
            }},
            "continue_url": "/email-verification",
        })
        with patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel", None)), \
                patch.object(session, "post", return_value=response):
            state = openai_auth.probe_registration_state(session, "user@example.com")
        self.assertEqual(state["kind"], "existing")
        self.assertFalse(state["otp_delivery_required"])

    def test_reauth_probe_rejects_non_success_before_parsing(self):
        for status in (302, 403, 502):
            session = _ProtocolSession()
            response = _Response(status_code=status)
            with self.subTest(status=status), patch.object(
                openai_auth, "request_sentinel_token", return_value=self._solved_response(session, "authorize_continue"),
            ), patch.object(session, "post", return_value=response), patch.object(response, "json") as parse:
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                    openai_auth.probe_registration_state(session, "user@example.test")
                parse.assert_not_called()

    def test_registration_state_create_account_generic_is_new_password(self):
        session = self._state_session("https://auth.openai.com/create-account")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"], intent="signup")
        self.assertEqual(state["kind"], "new_password")

    def test_registration_state_about_you_is_new_password(self):
        session = self._state_session("https://auth.openai.com/about-you")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"], intent="signup")
        self.assertEqual(state["kind"], "new_password")

    def test_registration_state_evil_host_path_follows_oss_substring_rule(self):
        session = self._state_session("https://evil.example/create-account/password")
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"], intent="signup")
        self.assertEqual(state["kind"], "new_password")
        self.assertEqual(state["step"], "password")

    def test_registration_state_known_landing_wins_over_passive_page_conflict(self):
        session = self._state_session(
            "https://auth.openai.com/create-account/password",
            page={"type": "login_password"},
        )
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"], intent="signup")
        self.assertEqual(state["kind"], "new_password")
        self.assertEqual(state["step"], "password")

    def test_next_page_in_query_or_fragment_is_not_a_landing(self):
        url = "https://auth.openai.com/unknown?next=/log-in/password#/create-account"
        state = openai_auth.get_registration_state(self._state_session(url), url)
        self.assertEqual(state["kind"], "unknown")
        self.assertEqual(state["classification_source"], "unclassified_landing")

    def test_registration_state_ignores_passive_page_for_unknown_landing(self):
        session = self._state_session(
            "https://auth.openai.com/unclassified",
            page={"type": "email_otp_verification", "payload": {"email_verification_mode": "passwordless_signup"}},
        )
        state = openai_auth.get_registration_state(session, session.registration_authorize_state["landing_url"], intent="signup")
        self.assertEqual(state["kind"], "unknown")
        self.assertEqual(state["classification_source"], "unclassified_landing")

    def test_verify_login_password_success(self):
        session = _ProtocolSession()
        with patch.object(openai_auth, "request_sentinel_token", return_value={}) as sentinel, \
             patch.object(openai_auth, "build_sentinel_header", return_value=("hdr", None)) as build:
            result = openai_auth.verify_login_password(session, "pw")
        url, headers, data, redirects = session.posts[-1]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/password/verify")
        self.assertEqual(json.loads(data), {"password": "pw"})
        self.assertFalse(redirects)
        self.assertEqual(headers["openai-sentinel-token"], "hdr")
        self.assertEqual(headers["referer"], "https://auth.openai.com/")
        self.assertEqual(headers["accept"], "application/json")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["origin"], "https://auth.openai.com")
        self.assertEqual(result["continue_url"], "/api/accounts/email-otp/send")

    def test_verify_login_password_non_200_preserves_response_without_consuming_next_step(self):
        statuses = (201, 204, 301, 302, 303, 307, 308, 400, 401, 403, 409, 422, 429, 500, 502, 503, 599)
        for status in statuses:
            for challenge in (False, True):
                with self.subTest(status=status, challenge=challenge):
                    response = Response()
                    response.status_code = status
                    response.url = "https://auth.openai.com/api/accounts/password/verify"
                    response.headers.update({"Location": "/email-verification", "Content-Type": "application/json"})
                    if challenge:
                        response.headers["cf-mitigated"] = "challenge"
                    response._content = json.dumps({
                        "error": {"code": "incorrect_password"},
                        "page": {"type": "email_otp_verification"},
                        "continue_url": "/api/accounts/email-otp/send?auth_page=failed-page",
                    }).encode()
                    session = _ProtocolSession()
                    session.auth_page = "entry-page"
                    with patch.object(session, "post", return_value=response) as post, \
                            patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                            patch.object(openai_auth, "build_sentinel_header", return_value=("hdr", None)), \
                            self.assertRaises(HTTPError) as caught:
                        openai_auth.verify_login_password(session, "pw")
                    self.assertIs(caught.exception.response, response)
                    self.assertEqual(caught.exception.response.status_code, status)
                    self.assertEqual(caught.exception.response.headers.get("cf-mitigated"),
                                     "challenge" if challenge else None)
                    self.assertEqual(session.auth_page, "entry-page")
                    post.assert_called_once()
                    self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_verify_login_password_invalid_200_json_fails_without_state_update(self):
        response = Response()
        response.status_code = 200
        response._content = b"not-json"
        session = _ProtocolSession()
        session.auth_page = "entry-page"
        with patch.object(session, "post", return_value=response), \
                patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("hdr", None)), \
                self.assertRaises(ValueError):
            openai_auth.verify_login_password(session, "pw")
        self.assertEqual(session.auth_page, "entry-page")

    def test_verify_login_password_200_uses_auth_state_not_success_flag(self):
        response = Response()
        response.status_code = 200
        response._content = json.dumps({
            "success": False, "page": {"type": "email_otp_verification"},
            "continue_url": "/email-verification?auth_page=next-page",
        }).encode()
        session = _ProtocolSession()
        with patch.object(session, "post", return_value=response), \
                patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                patch.object(openai_auth, "build_sentinel_header", return_value=("hdr", None)):
            result = openai_auth.verify_login_password(session, "pw")
        self.assertEqual(openai_auth.get_auth_step(result), "otp")
        self.assertEqual(session.auth_page, "next-page")

    def test_verify_login_password_preserves_dead_account_codes(self):
        class Session(_ProtocolSession):
            def post(self, url, *, headers, data=None, allow_redirects=False):
                return _Response(
                    status_code=403,
                    payload={"error": {"code": self.error_code}},
                )

        for code in ("account_deactivated", "account_deleted", "account_banned"):
            with self.subTest(code=code):
                session = Session()
                session.error_code = code
                with patch.object(openai_auth, "request_sentinel_token", return_value={}), \
                     patch.object(openai_auth, "build_sentinel_header", return_value=("hdr", None)):
                    with self.assertRaises(openai_auth.AccountUnusableError) as ctx:
                        openai_auth.verify_login_password(session, "pw")
                self.assertEqual(ctx.exception.error_code, code)

    def test_register_user_registration_disallowed_raises(self):
        class Session(_ProtocolSession):
            def post(self, url, *, headers, data=None, allow_redirects=False):
                return _Response(
                    status_code=409,
                    payload={"error": {"code": "registration_disallowed"}},
                    text='{"error":{"code":"registration_disallowed"}}',
                )

        session = Session()
        with self.assertRaisesRegex(openai_auth.PasswordRegistrationRejectedError, "registration_disallowed"):
            openai_auth.register_user(session, "a@b.c", "pw", "hdr", None)

    def test_register_user_invalid_state_is_not_registration_rejection(self):
        class Session(_ProtocolSession):
            def post(self, url, *, headers, data=None, allow_redirects=False):
                return _Response(
                    status_code=409,
                    payload={"error": {"code": "invalid_state"}},
                    text='{"error":{"code":"invalid_state"}}',
                )

        session = Session()
        with self.assertRaises(RuntimeError) as ctx:
            openai_auth.register_user(session, "a@b.c", "pw", "hdr", None)
        self.assertNotIsInstance(ctx.exception, openai_auth.PasswordRegistrationRejectedError)

    def test_register_user_requires_direct_successful_json_object(self):
        payload = {"continue_url": "/api/accounts/email-otp/send?auth_page=test-next"}
        invalid_json = _Response()
        invalid_json.json = Mock(side_effect=ValueError("invalid JSON"))
        cases = (
            (_Response(status_code=201, payload=payload), "HTTP 201"),
            (_Response(status_code=302, payload=payload), "HTTP 302"),
            (invalid_json, "响应无法解析"),
            (_Response(payload=[payload]), "响应结构无效"),
            (_Response(payload={**payload, "success": False}), "业务失败"),
            (_Response(payload={**payload, "error": {"code": "invalid_state"}}), "业务失败"),
        )
        for response, error in cases:
            with self.subTest(error=error):
                session = _ProtocolSession()
                session.auth_page = "original"
                with patch.object(session, "post", return_value=response) as post:
                    with self.assertRaisesRegex(RuntimeError, error):
                        openai_auth.register_user(session, "user@example.test", "pw", "hdr")
                self.assertIs(post.call_args.kwargs["allow_redirects"], False)
                self.assertEqual(session.auth_page, "original")

        session = _ProtocolSession()
        with patch.object(session, "post", return_value=_Response(payload=payload)):
            result = openai_auth.register_user(session, "user@example.test", "pw", "hdr")
        self.assertEqual(openai_auth.get_auth_step(result), "otp")
        self.assertEqual(session.auth_page, "test-next")

    def test_request_login_otp_resend_posts_resend(self):
        session = _ProtocolSession()
        result = openai_auth.request_login_otp(
            session, {"page": {"type": "email_otp_verification"}}, resend=True
        )
        url, _headers, _data, _redirects = session.posts[-1]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/email-otp/resend")
        self.assertEqual(result["continue_url"], "https://auth.openai.com/email-verification")
        self.assertEqual(session.get_navigation_ids, [])
        self.assertEqual(session.document_navigation_id, "document-1")

    def test_request_login_otp_follows_send_path(self):
        session = _ProtocolSession()
        result = openai_auth.request_login_otp(
            session,
            {"continue_url": "https://auth.openai.com/api/accounts/email-otp/send"},
            resend=False,
        )
        url, headers, _redirects = session.gets[-1]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/email-otp/send")
        self.assertEqual(session.get_navigation_ids, ["document-1-next"])
        self.assertNotIn("x-openai-document-navigation-id", headers)
        self.assertEqual(result["continue_url"], "https://auth.openai.com/email-verification")

    def test_request_login_otp_follows_relative_send_path(self):
        session = _ProtocolSession()
        result = openai_auth.request_login_otp(
            session,
            {"continue_url": "/api/accounts/email-otp/send"},
            resend=False,
        )
        url, headers, _redirects = session.gets[-1]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/email-otp/send")
        self.assertEqual(session.get_navigation_ids, ["document-1-next"])
        self.assertNotIn("x-openai-document-navigation-id", headers)
        self.assertEqual(result["continue_url"], "https://auth.openai.com/email-verification")
    def test_request_login_otp_unknown_step_fails_without_request(self):
        session = _ProtocolSession()
        with self.assertRaises(RuntimeError) as ctx:
            openai_auth.request_login_otp(session, {"page": {"type": "about_you"}}, resend=False)
        self.assertNotIn("https://", str(ctx.exception))
        self.assertEqual(session.posts, [])
        self.assertEqual(session.gets, [])

    def test_request_login_otp_evil_send_path_not_followed(self):
        session = _ProtocolSession()
        with self.assertRaises(RuntimeError):
            openai_auth.request_login_otp(
                session,
                {"continue_url": "https://evil.example/api/accounts/email-otp/send"},
                resend=False,
            )
        self.assertEqual(session.posts, [])
        self.assertEqual(session.gets, [])

    def test_verify_login_totp_missing_factor_id(self):
        session = _ProtocolSession()
        with self.assertRaisesRegex(RuntimeError, "factor_id"):
            openai_auth.verify_login_totp(session, {"page": {"type": "mfa_challenge"}}, "secret")

    def test_verify_login_totp_missing_secret(self):
        session = _ProtocolSession()
        with self.assertRaisesRegex(RuntimeError, "totp_secret"):
            openai_auth.verify_login_totp(
                session,
                {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}},
                "",
            )

    def test_verify_login_totp_success(self):
        session = _ProtocolSession()
        proof = self._solved_response(session, "verify_mfa", include_so=True)
        with patch.object(openai_auth, "request_sentinel_token", return_value=proof) as sentinel, \
             patch.object(openai_auth, "_totp_code", return_value="123456"):
            openai_auth.verify_login_totp(
                session,
                {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}},
                "JBSWY3DPEHPK3PXP",
            )
        self.assertEqual(
            [post[0] for post in session.posts],
            [
                "https://auth.openai.com/api/accounts/mfa/issue_challenge",
                "https://auth.openai.com/api/accounts/mfa/verify",
            ],
        )
        issue_headers, issue_data = session.posts[0][1:3]
        verify_headers, verify_data = session.posts[1][1:3]
        self.assertEqual(json.loads(issue_data), {
            "id": "f1", "type": "totp", "force_fresh_challenge": False,
        })
        self.assertEqual(json.loads(verify_data), {"id": "f1", "type": "totp", "code": "123456"})
        self.assertNotIn("openai-sentinel-token", issue_headers)
        self.assertNotIn("openai-sentinel-so-token", issue_headers)
        self.assertEqual(issue_headers["accept"], "*/*")
        self.assertEqual(verify_headers["accept"], "application/json")
        self.assertEqual(verify_headers["openai-sentinel-token"], proof["_sentinel_header"])
        self.assertNotIn("openai-sentinel-so-token", verify_headers)
        self.assertEqual(issue_headers["referer"], "https://auth.openai.com/")
        self.assertEqual(verify_headers["referer"], "https://auth.openai.com/")
        self.assertEqual(issue_headers["x-openai-document-navigation-id"], "document-1")
        self.assertEqual(verify_headers["x-openai-document-navigation-id"], "document-1")
        self.assertNotEqual(
            issue_headers["x-access-flow-invocation-id"],
            verify_headers["x-access-flow-invocation-id"],
        )


    def test_password_to_totp_trace_is_ordered_and_secret_free(self):
        events = []
        factor_ids = []

        class TraceSession(_ProtocolSession):
            def post(self, url, *, headers, data=None, allow_redirects=False):
                body = json.loads(data or "{}")
                endpoint = url.split("/api/accounts/", 1)[-1]
                events.append({
                    "kind": "request",
                    "endpoint": endpoint,
                    "body_keys": sorted(body),
                    "accept": headers.get("accept"),
                    "content_type": headers.get("content-type"),
                    "origin": headers.get("origin"),
                    "referer": headers.get("referer"),
                    "fetch": [headers.get(key) for key in (
                        "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest",
                    )],
                    "has_sentinel": "openai-sentinel-token" in headers,
                    "has_sentinel_so": "openai-sentinel-so-token" in headers,
                    "invocation_id": headers.get("x-access-flow-invocation-id"),
                    "navigation_id": headers.get("x-openai-document-navigation-id"),
                })
                if endpoint == "password/verify":
                    return _Response(payload={
                        "page": {"type": "mfa_challenge", "payload": {"factor_id": "factor-placeholder"}},
                        "continue_url": "/mfa-challenge/factor-placeholder",
                    })
                if endpoint == "mfa/issue_challenge":
                    factor_ids.append(body["id"])
                    return _Response(payload={})
                if endpoint == "mfa/verify":
                    factor_ids.append(body["id"])
                    return _Response(payload={
                        "continue_url": "https://chatgpt.com/api/auth/callback/openai",
                    })
                raise AssertionError(f"unexpected Auth endpoint: {endpoint}")

        session = TraceSession()

        def request_sentinel(current_session, flow, **_kwargs):
            events.append({"kind": "sentinel", "flow": flow})
            return self._solved_response(current_session, flow, include_so=True)

        with patch.object(openai_auth, "request_sentinel_token", side_effect=request_sentinel), \
             patch.object(openai_auth, "_totp_code", return_value="totp-code-marker"):
            state = openai_auth.verify_login_password(session, "password-marker")
            result = openai_auth.verify_login_totp(session, state, "totp-secret-marker")

        self.assertEqual(
            [(event["kind"], event.get("flow") or event.get("endpoint")) for event in events],
            [
                ("sentinel", "password_verify"),
                ("request", "password/verify"),
                ("request", "mfa/issue_challenge"),
                ("sentinel", "verify_mfa"),
                ("request", "mfa/verify"),
            ],
        )
        requests = [event for event in events if event["kind"] == "request"]
        self.assertEqual(
            [event["body_keys"] for event in requests],
            [["password"], ["force_fresh_challenge", "id", "type"], ["code", "id", "type"]],
        )
        self.assertEqual(factor_ids, ["factor-placeholder", "factor-placeholder"])
        self.assertEqual([event["accept"] for event in requests], [
            "application/json", "*/*", "application/json",
        ])
        self.assertTrue(all(event["content_type"] == "application/json" for event in requests))
        self.assertTrue(all(event["origin"] == "https://auth.openai.com" for event in requests))
        self.assertTrue(all(event["referer"] == "https://auth.openai.com/" for event in requests))
        self.assertTrue(all(event["fetch"] == ["same-origin", "cors", "empty"] for event in requests))
        self.assertEqual([event["has_sentinel"] for event in requests], [True, False, True])
        self.assertEqual([event["has_sentinel_so"] for event in requests], [False, False, False])
        self.assertEqual({event["navigation_id"] for event in requests}, {"document-1"})
        invocation_ids = [event["invocation_id"] for event in requests]
        self.assertEqual(len(set(invocation_ids)), 3)
        trace = json.dumps(events, sort_keys=True)
        for secret in (
            "password-marker", "totp-secret-marker", "totp-code-marker",
            "proof", "observer-proof", "current-challenge", "cookie-marker",
        ):
            self.assertNotIn(secret, trace)
        self.assertEqual(result["continue_url"], "https://chatgpt.com/api/auth/callback/openai")

    def test_mfa_verify_sends_so_only_when_current_challenge_requires_it(self):
        session = _ProtocolSession()
        proof = self._solved_response(
            session, "verify_mfa", so_required=True, include_so=True,
        )
        with patch.object(openai_auth, "request_sentinel_token", return_value=proof):
            openai_auth._mfa_verify(session, "factor-placeholder", "totp-placeholder")
        headers = session.posts[-1][1]
        main_token = json.loads(headers["openai-sentinel-token"])
        so_token = json.loads(headers["openai-sentinel-so-token"])
        self.assertEqual(main_token["flow"], "verify_mfa")
        self.assertEqual(main_token["c"], "current-challenge")
        self.assertEqual(so_token["flow"], "verify_mfa")
        self.assertEqual(so_token["c"], "current-challenge")

    def test_mfa_sentinel_failure_stops_without_old_token_fallback(self):
        session = _ProtocolSession()
        flows = []
        error = openai_auth.SentinelRequestError("challenge unavailable", "sentinel_network_failed")

        def fail_sentinel(_session, flow, **_kwargs):
            flows.append(flow)
            raise error

        with patch.object(openai_auth, "request_sentinel_token", side_effect=fail_sentinel), \
             patch.object(openai_auth, "_totp_code", return_value="123456"):
            with self.assertRaises(openai_auth.SentinelRequestError) as raised:
                openai_auth.verify_login_totp(
                    session,
                    {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}},
                    "totp-secret-placeholder",
                )
        self.assertIs(raised.exception, error)
        self.assertEqual(flows, ["verify_mfa"])
        self.assertEqual(
            [post[0] for post in session.posts],
            ["https://auth.openai.com/api/accounts/mfa/issue_challenge"],
        )

    def test_mfa_dead_account_errors_are_classified_at_issue_and_verify(self):
        class Session(_ProtocolSession):
            def __init__(self, responses):
                super().__init__()
                self.responses = iter(responses)

            def post(self, url, *, headers, data=None, allow_redirects=False):
                self.posts.append((url, headers, data, allow_redirects))
                return next(self.responses)

        session = Session([_Response(
            status_code=403, payload={"error": {"code": "account_deleted"}},
        )])
        with patch.object(openai_auth, "request_sentinel_token") as sentinel, \
             patch.object(openai_auth, "_totp_code") as totp:
            with self.assertRaises(openai_auth.AccountUnusableError) as issue_error:
                openai_auth.verify_login_totp(
                    session,
                    {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}},
                    "secret",
                )
        self.assertEqual(issue_error.exception.error_code, "account_deleted")
        sentinel.assert_not_called()
        totp.assert_not_called()
        self.assertEqual(len(session.posts), 1)

        session = Session([
            _Response(payload={}),
            _Response(status_code=403, payload={"error": {"code": "account_banned"}}),
        ])
        proof = self._solved_response(session, "verify_mfa")
        with patch.object(openai_auth, "request_sentinel_token", return_value=proof), \
             patch.object(openai_auth, "_totp_code", return_value="123456"):
            with self.assertRaises(openai_auth.AccountUnusableError) as verify_error:
                openai_auth.verify_login_totp(
                    session,
                    {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}},
                    "secret",
                )
        self.assertEqual(verify_error.exception.error_code, "account_banned")
        self.assertEqual(len(session.posts), 2)
        self.assertTrue(session.posts[-1][1].get("openai-sentinel-token"))

    def test_mfa_unknown_http_and_network_errors_are_not_dead_account(self):
        class Session(_ProtocolSession):
            def __init__(self, response):
                super().__init__()
                self.response = response

            def post(self, url, *, headers, data=None, allow_redirects=False):
                self.posts.append((url, headers, data, allow_redirects))
                if url.endswith("/mfa/issue_challenge"):
                    return _Response(payload={})
                if isinstance(self.response, BaseException):
                    raise self.response
                return self.response

        for response, expected in (
            (_Response(status_code=400, payload={"error": {"code": "invalid_totp"}}), RuntimeError),
            (ConnectionError("connection reset"), ConnectionError),
        ):
            with self.subTest(error=type(response).__name__):
                session = Session(response)
                proof = self._solved_response(session, "verify_mfa")
                with patch.object(openai_auth, "request_sentinel_token", return_value=proof), \
                     patch.object(openai_auth, "_totp_code", return_value="123456"):
                    with self.assertRaises(expected) as raised:
                        openai_auth.verify_login_totp(
                            session,
                            {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}},
                            "secret",
                        )
                self.assertNotIsInstance(raised.exception, openai_auth.AccountUnusableError)
    def test_get_mfa_enabled_accepts_only_booleans(self):
        class Session(_ProtocolSession):
            def __init__(self, payload):
                super().__init__()
                self._payload = payload

            def get(self, url, *, headers, allow_redirects=True):
                return _Response(payload=self._payload)

        self.assertTrue(openai_auth.get_mfa_enabled(Session({"mfa_enabled": True}), "tok"))
        self.assertFalse(openai_auth.get_mfa_enabled(Session({"mfa_enabled": False}), "tok"))
        with self.assertRaises(RuntimeError):
            openai_auth.get_mfa_enabled(Session({"mfa_enabled": "false"}), "tok")
        with self.assertRaises(RuntimeError):
            openai_auth.get_mfa_enabled(Session({}), "tok")

    def test_get_mfa_enabled_uses_each_session_locale_profile(self):
        class Session(BrowserSession):
            def __init__(self, profile):
                self.browser_profile = profile
                self.device_id = "device-placeholder"
                self.client_build_number = "build-placeholder"
                self.client_version = "version-placeholder"
                self.oai_session_id = "session-placeholder"
                self.datadog_origin = "rum"
                self.datadog_trace_id = "1"
                self.datadog_parent_id = "2"
                self.response = _Response(payload={"mfa_enabled": True})
                self.request_headers = None

            def get(self, url, *, headers, allow_redirects=True):
                self.request_headers = dict(headers)
                return self.response

        with patch.object(browser_config, "AUTO_BROWSER_LOCALE_FROM_IP", True):
            profiles = [
                browser_config.build_browser_environment(
                    {"country": "BR", "timezone": "America/Sao_Paulo"}, base_profile={},
                ),
                browser_config.build_browser_environment(
                    {"country": "VN", "timezone": "Asia/Ho_Chi_Minh"}, base_profile={},
                ),
            ]
        with patch.object(browser_config, "AUTO_BROWSER_LOCALE_FROM_IP", False), \
             patch.object(browser_config, "BROWSER_LOCALE_PROFILE", "jp"):
            profiles.append(browser_config.build_browser_environment({}, base_profile={}))

        sessions = [Session(profile) for profile in profiles]
        for session, profile in zip(sessions, profiles):
            with self.subTest(locale=profile["navigator_language"]):
                self.assertTrue(openai_auth.get_mfa_enabled(session, "access-token-placeholder"))
                self.assertEqual(
                    session.request_headers["oai-language"], profile["navigator_language"],
                )
                self.assertEqual(
                    session.request_headers["accept-language"], profile["accept_language"],
                )
                self.assertEqual(profile["navigator_languages"][0], profile["navigator_language"])
                self.assertTrue(profile["accept_language"].startswith(profile["navigator_language"]))
                self.assertTrue(profile["timezone_iana"])

        self.assertEqual(
            [session.request_headers["oai-language"] for session in sessions],
            [profile["navigator_language"] for profile in profiles],
        )
        self.assertEqual(
            len({session.request_headers["oai-language"] for session in sessions}),
            len(sessions),
        )

    def test_get_mfa_enabled_omits_content_type_and_origin_and_supports_high_entropy(self):
        class RealHeaderSession(BrowserSession):
            def __init__(self):
                self.browser_profile = {
                    "user_agent": "Test UA",
                    "accept_language": "en-US,en;q=0.9",
                    "navigator_language": "en-US",
                    "send_client_hints": True,
                    "sec_ch_ua": '"Chromium";v="152"',
                    "sec_ch_ua_mobile": "?0",
                    "sec_ch_ua_platform": '"macOS"',
                    "chrome_full_version": "152.0.0.0",
                    "sec_ch_ua_full_version_list": '"Chromium";v="152.0.0.0"',
                    "sec_ch_ua_platform_version": '"15.0.0"',
                    "sec_ch_ua_arch": '"arm"',
                    "sec_ch_ua_bitness": '"64"',
                    "sec_ch_ua_model": '""',
                }
                self.device_id = "device-placeholder"
                self.client_build_number = "build-placeholder"
                self.client_version = "version-placeholder"
                self.oai_session_id = "session-placeholder"
                self.datadog_origin = "rum"
                self.datadog_trace_id = "1"
                self.datadog_parent_id = "2"
                self.captured = []

            def get(self, url, *, headers, allow_redirects=True):
                self.captured.append((url, dict(headers)))
                return _Response(payload={"mfa_enabled": False})

        session = RealHeaderSession()
        self.assertFalse(openai_auth.get_mfa_enabled(session, "tok-default"))
        self.assertTrue(
            not openai_auth.get_mfa_enabled(session, "tok-fast", include_high_entropy=True)
        )
        high_entropy_keys = {
            "sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version", "sec-ch-ua-arch",
            "sec-ch-ua-bitness", "sec-ch-ua-model",
        }
        default_headers = {k.lower(): v for k, v in session.captured[0][1].items()}
        fast_headers = {k.lower(): v for k, v in session.captured[1][1].items()}
        for headers in (default_headers, fast_headers):
            self.assertNotIn("content-type", headers)
            self.assertNotIn("origin", headers)
            self.assertEqual(headers["referer"], "https://chatgpt.com/")
        self.assertEqual(default_headers["authorization"], "Bearer tok-default")
        self.assertEqual(fast_headers["authorization"], "Bearer tok-fast")
        self.assertTrue(high_entropy_keys.isdisjoint(default_headers))
        self.assertTrue(high_entropy_keys.issubset(fast_headers))

        class LeakyHeaderStub(_ProtocolSession):
            def get_chatgpt_headers(self, referer="", **_kwargs):
                return {"referer": referer, "Content-Type": "application/json", "content-type": "application/json"}

            def get(self, url, *, headers, allow_redirects=True):
                self.gets.append((url, dict(headers), allow_redirects))
                return _Response(payload={"mfa_enabled": True})

        leaky = LeakyHeaderStub()
        self.assertTrue(openai_auth.get_mfa_enabled(leaky, "tok-leaky"))
        sent = {k.lower() for k in leaky.gets[0][1]}
        self.assertNotIn("content-type", sent)
        self.assertNotIn("origin", sent)

    def test_registration_follow_authorize_rebuilds_each_redirect_hop(self):
        class Session(_ProtocolSession):
            def get_auth_navigate_headers(self, referer="", user_initiated=True, **_kwargs):
                headers = {"referer": referer}
                if user_initiated:
                    headers["sec-fetch-user"] = "?1"
                return headers

            def get(self, url, *, headers, allow_redirects=True):
                self.gets.append((url, dict(headers), allow_redirects))
                self.get_navigation_ids.append(self.document_navigation_id)
                if len(self.gets) == 1:
                    response = _Response(status_code=302, url=url)
                    response.headers = {"location": "/email-verification"}
                    return response
                return _Response(url="https://auth.openai.com/email-verification")

        session = Session()
        final_url = openai_auth.follow_authorize(
            session,
            "https://auth.openai.com/oauth/authorize?state=test",
            user_initiated=False,
        )

        self.assertEqual(final_url, "https://auth.openai.com/email-verification")
        self.assertEqual(len(session.gets), 2)
        first_url, first_headers, first_redirects = session.gets[0]
        second_url, second_headers, second_redirects = session.gets[1]
        self.assertEqual(first_url, "https://auth.openai.com/oauth/authorize?state=test")
        self.assertEqual(second_url, "https://auth.openai.com/email-verification")
        self.assertFalse(first_redirects)
        self.assertFalse(second_redirects)
        self.assertEqual(first_headers, second_headers)
        self.assertEqual(first_headers["referer"], "https://chatgpt.com/")
        self.assertNotIn("sec-fetch-user", first_headers)
        self.assertFalse(any(name.startswith("sec-ch-ua-") for name in first_headers))

    def test_follow_authorize_default_keeps_user_initiated_header(self):
        class Session(_ProtocolSession):
            def get_auth_navigate_headers(self, referer="", user_initiated=True, **_kwargs):
                headers = {"referer": referer}
                if user_initiated:
                    headers["sec-fetch-user"] = "?1"
                return headers

        session = Session()
        openai_auth.follow_authorize(
            session, "https://auth.openai.com/oauth/authorize?state=test",
        )

        self.assertEqual(len(session.gets), 1)
        self.assertFalse(session.gets[0][2])
        self.assertEqual(session.gets[0][1]["sec-fetch-user"], "?1")

    def _probe_registration_navigation_id(self, session):
        with patch.object(
            openai_auth, "request_sentinel_token", return_value={"token": "challenge"}
        ), patch.object(
            openai_auth, "build_sentinel_header", return_value=("sentinel-header", None)
        ):
            openai_auth.probe_registration_state(session, "user@example.com")
        return session.posts[-1][1]["x-openai-document-navigation-id"]

    def test_follow_authorize_rotates_before_status_check_and_probe_uses_new_id(self):
        class Session(_ProtocolSession):
            def __init__(self):
                super().__init__()
                self.status_ids = []

            def get(self, url, *, headers, allow_redirects=True):
                self.get_navigation_ids.append(self.document_navigation_id)
                return _ObservedResponse(
                    self, self.status_ids,
                    url="https://auth.openai.com/create-account/password",
                )

        session = Session()
        final_url = openai_auth.follow_authorize(
            session, "https://auth.openai.com/api/accounts/authorize?x=1"
        )

        probe_navigation_id = self._probe_registration_navigation_id(session)

        self.assertEqual(final_url, "https://auth.openai.com/create-account/password")
        self.assertEqual(session.registration_authorize_state["landing_url"], final_url)
        self.assertEqual(session.registration_authorize_state["page"], {})
        self.assertEqual(session.get_navigation_ids, ["document-1"])
        self.assertEqual(session.status_ids, ["document-1-next"])
        self.assertEqual(probe_navigation_id, "document-1-next")

    def test_follow_authorize_403_raises_after_rotating_without_retry(self):
        # authorize 收到 403 直接放弃：只导航一次、不清熔断、不重试，异常原样抛出。
        # 轮换发生在收到响应之后、状态检查之前（design D4），所以 403 也会轮换一次。
        class Session(_ProtocolSession):
            def __init__(self):
                super().__init__()
                self.status_ids = []
                self.reset_circuit_breaker = Mock()

            def get(self, url, *, headers, allow_redirects=True):
                self.get_navigation_ids.append(self.document_navigation_id)
                return _ObservedResponse(
                    self, self.status_ids, status_code=403,
                    url="https://auth.openai.com/create-account/password",
                )

        session = Session()
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            openai_auth.follow_authorize(
                session, "https://auth.openai.com/api/accounts/authorize?x=1"
            )

        # get_navigation_ids 的长度就是导航次数。
        self.assertEqual(session.get_navigation_ids, ["document-1"])
        self.assertEqual(session.status_ids, ["document-1-next"])
        self.assertEqual(self._probe_registration_navigation_id(session), "document-1-next")
        session.reset_circuit_breaker.assert_not_called()

    def test_follow_authorize_transport_error_raises_without_retry_or_rotation(self):
        # 没有收到响应：不轮换 navigation ID，只请求一次，异常原样抛出。
        class Session(_ProtocolSession):
            def __init__(self):
                super().__init__()
                self.status_ids = []
                self.reset_circuit_breaker = Mock()

            def get(self, url, *, headers, allow_redirects=True):
                self.get_navigation_ids.append(self.document_navigation_id)
                raise ConnectionError("connection reset")

        session = Session()
        with self.assertRaisesRegex(ConnectionError, "connection reset"):
            openai_auth.follow_authorize(
                session, "https://auth.openai.com/api/accounts/authorize?x=1"
            )

        self.assertEqual(session.get_navigation_ids, ["document-1"])
        self.assertEqual(session.status_ids, [])
        self.assertEqual(self._probe_registration_navigation_id(session), "document-1")
        session.reset_circuit_breaker.assert_not_called()
        self.assertFalse(hasattr(session, "registration_authorize_state"))

    def test_standalone_device_binding_reaches_sentinel_and_preserves_mismatch_rejection(self):
        class Session(_ProtocolSession):
            auth_cookie_header = BrowserSession.auth_cookie_header

            def __init__(self):
                super().__init__()
                self.browser_profile = browser_config.build_browser_environment()
                self.oai_session_id = "fixture-session"
                self.datadog_origin = "rum"
                self.datadog_trace_id = "123"
                self.datadog_parent_id = "456"
                self.session = SimpleNamespace(cookies=SimpleNamespace(jar=RequestsCookieJar()))

        for conflict in (False, True):
            with self.subTest(later_auth_cookie_conflict=conflict):
                session = Session()
                jar = session.session.cookies.jar
                jar.set("oai-did", "cookie-device", domain=".chatgpt.com", path="/")
                jar.set("oai-did", "cookie-device", domain="auth.openai.com", path="/")
                session.get = Mock(return_value=_Response(payload={"csrfToken": "formal-csrf"}))
                session.post = Mock(return_value=_Response(payload={"url": "https://auth.openai.com/oauth/authorize"}))
                account_export._trigger_reauth_with_retry(
                    session, "fixture@example.test", bind_device_from_csrf=True,
                )
                signin = session.post.call_args
                self.assertEqual(parse_qs(urlparse(signin.args[0]).query)["ext-oai-did"], ["cookie-device"])
                self.assertEqual(parse_qs(signin.kwargs["data"])["csrfToken"], ["formal-csrf"])
                session.get.assert_called_once()
                session.post.assert_called_once()
                del session.get
                del session.post
                if conflict:
                    jar.set("oai-did", "rotated-auth-device", domain="auth.openai.com", path="/")
                before = [(c.name, c.value, c.domain, c.path) for c in jar]
                cookie_device = "rotated-auth-device" if conflict else "cookie-device"
                lines = [
                    json.dumps({"type": "requirements_result", "flow": "password_verify", "p": "proof"}) + "\n",
                    json.dumps({
                        "type": "solve_result", "flow": "password_verify",
                        "token": {"p": "proof", "c": "challenge", "id": cookie_device, "flow": "password_verify"},
                        "diagnostics": {
                            "cookie_device_id_present": True, "cookie_device_id_matches_input": not conflict,
                            "projected_cookie_device_id_present": True, "token_id_matches_projected_cookie": True,
                        },
                    }) + "\n",
                ]
                proc = Mock(stdin=Mock(closed=False), stdout=iter(lines), stderr=iter(()))
                proc.poll.return_value = None
                proc.wait.return_value = 0
                with patch.object(sentinel_runner.subprocess, "Popen", return_value=proc) as spawn, \
                        patch.object(sentinel_runner, "_ensure_runner_environment"), \
                        patch.object(openai_auth, "SentinelSDK", wraps=sentinel_runner.SentinelSDK) as sdk:
                    if conflict:
                        with self.assertRaises(sentinel_runner.SentinelSDKError) as caught:
                            openai_auth.verify_login_password(session, "fixture-password")
                        self.assertEqual((caught.exception.category, caught.exception.stage),
                                         ("token_context_mismatch", "solve"))
                        self.assertIs(caught.exception.diagnostics["id_match"], False)
                        self.assertIs(caught.exception.diagnostics["token_id_matches_projected_cookie"], True)
                    else:
                        openai_auth.verify_login_password(session, "fixture-password")
                sdk.assert_called_once()
                self.assertEqual(sdk.call_args.kwargs["device_id"], "cookie-device")
                cookie_input = dict(part.strip().split("=", 1) for part in sdk.call_args.kwargs["cookie"].split(";")
                                    if "=" in part)
                self.assertEqual(cookie_input["oai-did"], cookie_device)
                sentinel_posts = [post for post in session.posts if post[0].endswith("/sentinel/req")]
                business_posts = [post for post in session.posts if not post[0].endswith("/sentinel/req")]
                self.assertEqual(len(sentinel_posts), 1)
                body = json.loads(sentinel_posts[0][2])
                self.assertEqual((body["id"], body["flow"]), ("cookie-device", "password_verify"))
                self.assertEqual(len(business_posts), 0 if conflict else 1)
                if not conflict:
                    token = json.loads(business_posts[0][1]["openai-sentinel-token"])
                    self.assertEqual((token["id"], token["flow"]), ("cookie-device", "password_verify"))
                self.assertEqual(session.device_id, "cookie-device")
                self.assertEqual([(c.name, c.value, c.domain, c.path) for c in jar], before)
                spawn.assert_called_once()
                proc.terminate.assert_called_once()

    def test_verify_login_password_and_totp_include_high_entropy_orthogonally(self):
        class Session(_ProtocolSession):
            get_auth_headers = BrowserSession.get_auth_headers
            get_sentinel_headers = BrowserSession.get_sentinel_headers

            def __init__(self):
                super().__init__()
                synthetic = self.browser_profile
                self.browser_profile = browser_config.build_browser_environment()
                self.browser_profile.update(synthetic)
                self.browser_profile["chrome_full_version"] = "158.0.8127.37"
                self.datadog_origin = "rum"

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

        high_entropy_keys = {
            "sec-ch-ua-full-version",
            "sec-ch-ua-full-version-list",
            "sec-ch-ua-platform-version",
            "sec-ch-ua-arch",
            "sec-ch-ua-bitness",
            "sec-ch-ua-model",
        }
        mfa_state = {"page": {"type": "mfa_challenge", "payload": {"factor_id": "f1"}}}

        for include_he in (False, True):
            with self.subTest(include_high_entropy=include_he):
                session = Session()
                with patch.object(openai_auth, "SentinelSDK", side_effect=fake_sdk), \
                     patch.object(openai_auth, "_totp_code", return_value="123456"):
                    openai_auth.verify_login_password(
                        session, "pw",
                        header_profile=HeaderProfile.STANDARD,
                        include_high_entropy=include_he,
                    )
                    openai_auth.verify_login_totp(
                        session, mfa_state, "JBSWY3DPEHPK3PXP",
                        header_profile=HeaderProfile.STANDARD,
                        include_high_entropy=include_he,
                    )

                sentinel_posts = [p for p in session.posts if p[0].endswith("/sentinel/req")]
                business_posts = [p for p in session.posts if not p[0].endswith("/sentinel/req")]
                self.assertEqual(len(sentinel_posts), 2)
                self.assertEqual(
                    [p[0].split("/api/accounts/", 1)[-1] for p in business_posts],
                    ["password/verify", "mfa/issue_challenge", "mfa/verify"],
                )
                for _url, raw_headers, _data, _redirects in sentinel_posts:
                    headers = {k.lower(): v for k, v in raw_headers.items()}
                    self.assertEqual(headers.get("priority"), "u=1, i")
                    self.assertTrue(high_entropy_keys.isdisjoint(headers))
                for _url, raw_headers, _data, _redirects in business_posts:
                    headers = {k.lower(): v for k, v in raw_headers.items()}
                    self.assertEqual(headers.get("priority"), "u=1, i")
                    if include_he:
                        self.assertTrue(high_entropy_keys.issubset(headers))
                    else:
                        self.assertTrue(high_entropy_keys.isdisjoint(headers))

        for bad_profile_patch in (
            {"send_client_hints": False},
            {"sec_ch_ua_platform_version": "   "},
        ):
            with self.subTest(bad_profile=bad_profile_patch):
                bad_session = Session()
                bad_session.browser_profile.update(bad_profile_patch)
                with patch.object(openai_auth, "SentinelSDK", side_effect=fake_sdk), \
                     patch.object(openai_auth, "_totp_code", return_value="123456"):
                    with self.assertRaises(ValueError):
                        openai_auth.verify_login_password(bad_session, "pw", include_high_entropy=True)
                    with self.assertRaises(ValueError):
                        openai_auth.verify_login_totp(
                            bad_session, mfa_state, "JBSWY3DPEHPK3PXP", include_high_entropy=True,
                        )
                self.assertFalse(
                    any(not p[0].endswith("/sentinel/req") for p in bad_session.posts),
                )

        class MinimalStubSession(_ProtocolSession):
            def get_auth_headers(self, referer="", accept="application/json", header_profile=HeaderProfile.STANDARD):
                return {"referer": referer, "accept": accept}

        minimal = MinimalStubSession()
        with patch.object(
            openai_auth,
            "request_sentinel_token",
            side_effect=lambda cur_sess, cur_flow, **_kw: self._solved_response(cur_sess, cur_flow),
        ), patch.object(openai_auth, "_totp_code", return_value="123456"):
            openai_auth.verify_login_password(minimal, "pw")
            openai_auth.verify_login_totp(minimal, mfa_state, "JBSWY3DPEHPK3PXP")
        self.assertEqual(len(minimal.posts), 3)


def _encode_jwt_part(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class WorkspaceHelperTests(unittest.TestCase):
    def test_select_personal_workspace_candidates(self):
        valid = {"kind": "personal", "id": "personal-id"}
        for candidates in (
            [valid], [{"kind": "organization", "id": "org"}, valid],
            [valid, {"kind": "personal", "id": " personal-id "}],
            [None, {"kind": "personal", "id": ""}, {"kind": "personal", "id": 123}, valid],
        ):
            with self.subTest(candidates=candidates):
                self.assertEqual(openai_auth.select_personal_workspace_id(candidates), "personal-id")
        for candidates in (
            None, {}, "personal-id", [], [None], [{"id": "untyped"}],
            [{"kind": "organization", "id": "org"}],
            [{"kind": "personal", "id": wid} for wid in (None, "", " ", 1, False, {}, [])],
            [valid, {"kind": "personal", "id": "another-personal"}],
        ):
            with self.subTest(candidates=candidates), self.assertRaises(ValueError):
                openai_auth.select_personal_workspace_id(candidates)

    def test_extract_personal_cookie_candidates_across_segments_and_containers(self):
        personal = {"kind": "personal", "id": "personal-id"}
        for segment_index in (0, 1):
            parts = [_encode_jwt_part({"workspace_id": "untyped"})] * 2
            parts[segment_index] = _encode_jwt_part({"workspaces": [
                {"kind": "organization", "id": "org"}, personal,
            ]})
            session = SimpleNamespace(cookies={"oai-client-auth-session": ".".join(parts) + ".sig"})
            with self.subTest(segment_index=segment_index):
                self.assertEqual(openai_auth.extract_personal_workspace_id(session), "personal-id")
        jar = RequestsCookieJar()
        for domain in ("auth.openai.com", ".auth.openai.com"):
            jar.set_cookie(create_cookie("oai-client-auth-session", _encode_jwt_part({
                "workspaces": [personal],
            }), domain=domain))
        session = SimpleNamespace(session=SimpleNamespace(cookies=SimpleNamespace(jar=jar)), cookies={})
        self.assertEqual(openai_auth.extract_personal_workspace_id(session), "personal-id")
        session.cookies["oai-client-auth-session"] = _encode_jwt_part({
            "workspaces": [{"kind": "personal", "id": "another-personal"}],
        })
        with self.assertRaises(ValueError):
            openai_auth.extract_personal_workspace_id(session)
        for payload in (
            {}, {"workspace_id": "untyped"}, {"workspaces": [{"id": "untyped"}]},
            {"workspaces": [{"kind": "organization", "id": "org"}]},
            {"workspaces": [{"kind": "personal", "id": " "}]},
        ):
            session = SimpleNamespace(cookies={"oai-client-auth-session": _encode_jwt_part(payload)})
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                openai_auth.extract_personal_workspace_id(session)
        for cookies in ({}, {"oai-client-auth-session": "not-json.invalid.sig"}):
            with self.subTest(cookies=cookies), self.assertRaises(ValueError):
                openai_auth.extract_personal_workspace_id(SimpleNamespace(cookies=cookies))

    def test_personal_workspace_uses_fresh_flow_credentials_and_business_headers_only(self):
        class SDK:
            def __init__(self, **kwargs):
                self.flow = kwargs["flow"]
                self.device_id = kwargs["device_id"]

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def requirements(self):
                return "requirements-proof"

            def solve(self, challenge):
                return json.dumps({"flow": self.flow, "id": self.device_id,
                                   "c": challenge["token"], "p": "proof"}), "invalid-unused-so"

        class Session(_ProtocolSession):
            get_auth_headers = BrowserSession.get_auth_headers

            def __init__(self):
                super().__init__()
                self.datadog_origin = "rum"

        for complete_profile in (False, True):
            session = Session()
            high_entropy_keys = set(session._high_entropy_headers())
            if not complete_profile:
                session.browser_profile = {
                    key: value for key, value in session.browser_profile.items()
                    if key in ("user_agent", "navigator_language", "send_client_hints")
                }
            original_profile = dict(session.browser_profile)
            session.auth_page = "workspace-current-ap"
            session.get_sentinel_headers = Mock(wraps=session.get_sentinel_headers)

            def post(url, *, headers, data=None, allow_redirects=False):
                session.posts.append((url, headers, data, allow_redirects))
                if url.endswith("/sentinel/req"):
                    return _Response(payload={"token": f"fresh-{len(session.posts)}", "so": {"required": True}})
                return _Response(payload={"continue_url": "/authorize/continue"})

            session.post = post
            with self.subTest(complete_profile=complete_profile), patch.object(openai_auth, "SentinelSDK", SDK):
                for _ in range(2):
                    self.assertEqual(openai_auth.select_workspace_continue_url(
                        session, "personal-id", require_personal=True,
                        referer="https://auth.openai.com/workspace",
                    ), "https://auth.openai.com/authorize/continue")
            challenges = [entry for entry in session.posts if entry[0].endswith("/sentinel/req")]
            selections = [entry for entry in session.posts if entry[0].endswith("/workspace/select")]
            self.assertEqual(session.get_sentinel_headers.call_args_list, [
                unittest.mock.call(header_profile=HeaderProfile.STANDARD),
                unittest.mock.call(header_profile=HeaderProfile.STANDARD),
            ])
            for _, headers, body, redirects in challenges:
                self.assertNotIn("sec-ch-ua-full-version", headers)
                self.assertEqual(json.loads(body)["flow"], "authorize_continue")
                self.assertFalse(redirects)
            for index, (_, headers, body, redirects) in enumerate(selections):
                self.assertEqual(json.loads(body), {"workspace_id": "personal-id"})
                self.assertEqual(headers["openai-auth-page"], "workspace-current-ap")
                self.assertEqual(headers["x-openai-document-navigation-id"], "document-1")
                self.assertEqual(headers["referer"], "https://auth.openai.com/workspace")
                self.assertTrue(high_entropy_keys.isdisjoint({key.lower() for key in headers}))
                for name in ("sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform"):
                    self.assertEqual(headers[name], session._get_browser_profile_headers()[name])
                self.assertEqual(headers["origin"], "https://auth.openai.com")
                self.assertEqual(headers["priority"], "u=1, i")
                token = json.loads(headers["openai-sentinel-token"])
                self.assertEqual(token["flow"], "authorize_continue")
                self.assertEqual(token["c"], f"fresh-{index * 2 + 1}")
                self.assertNotIn("openai-sentinel-so-token", headers)
                self.assertFalse(redirects)
            self.assertNotEqual(selections[0][1]["x-access-flow-invocation-id"],
                                selections[1][1]["x-access-flow-invocation-id"])
            self.assertEqual(session.browser_profile, original_profile)
            if complete_profile:
                self.assertTrue(high_entropy_keys.issubset(session.get_auth_headers(include_high_entropy=True)))
            else:
                with self.assertRaises(ValueError):
                    session.get_auth_headers(include_high_entropy=True)

    def test_personal_workspace_rejects_foreign_credentials_before_select(self):
        for defect in ("flow", "device", "challenge", "proof"):
            session = _ProtocolSession()
            proof = OpenAIRegistrationFlowTests()._solved_response(session, "authorize_continue")
            header = json.loads(proof["_sentinel_header"])
            field = {"flow": "flow", "device": "id", "challenge": "c", "proof": "p"}[defect]
            header[field] = "" if defect == "proof" else "foreign"
            proof["_sentinel_header"] = json.dumps(header)
            with self.subTest(defect=defect), patch.object(
                openai_auth, "request_sentinel_token", return_value=proof,
            ), self.assertRaises(openai_auth.SentinelRequestError):
                openai_auth.select_workspace_continue_url(session, "personal-id", require_personal=True)
            self.assertEqual(session.posts, [])

    def test_personal_workspace_validates_next_hop_and_missing_values(self):
        valid = (
            "/authorize/continue?code=next", "/api/accounts/authorize/continue",
            "https://chatgpt.com/api/auth/callback/openai?code=next&state=current",
            "https://chatgpt.com/",
        )
        invalid = (
            "javascript:alert(1)", "https://evil.example/callback", "//evil.example/callback",
            "http://chatgpt.com/api/auth/callback/openai", "/workspace", "/workspace?retry=1",
            "/log-in/password", "/email-verification", "/about-you", "/authorize/continue-extra",
            "https://chatgpt.com/workspace", "https://chatgpt.com/about-you",
            "https://user@chatgpt.com/", "https://chatgpt.com:444/", "/unknown",
        )
        for use_location in (False, True):
            for next_url in (*valid, *invalid, ""):
                session = _ProtocolSession()
                session.auth_page = "unchanged"
                response = SimpleNamespace(
                    status_code=302 if use_location else 200,
                    headers={"Location": next_url} if use_location else {},
                    json=lambda: {} if use_location else {"continue_url": next_url},
                )
                proof = OpenAIRegistrationFlowTests()._solved_response(session, "authorize_continue")
                with self.subTest(location=use_location, next_url=next_url), patch.object(
                    openai_auth, "request_sentinel_token", return_value=proof,
                ), patch.object(session, "post", return_value=response):
                    if next_url in valid:
                        expected = next_url if next_url.startswith("https:") else "https://auth.openai.com" + next_url
                        self.assertEqual(openai_auth.select_workspace_continue_url(
                            session, "personal-id", require_personal=True,
                        ), expected)
                    else:
                        with self.assertRaises(RuntimeError):
                            openai_auth.select_workspace_continue_url(session, "personal-id", require_personal=True)
                        self.assertEqual(session.auth_page, "unchanged")
        session = _ProtocolSession()
        with self.assertRaises(ValueError):
            openai_auth.select_workspace_continue_url(session, " ", require_personal=True)
        self.assertEqual(session.posts, [])

    def test_extract_workspace_id_priority_cookie_then_query_then_html(self):
        jar = RequestsCookieJar()
        jar.set_cookie(create_cookie(
            "oai-client-auth-session",
            f"{_encode_jwt_part({'workspace_id': 'ws-cookie-direct'})}.{_encode_jwt_part({'workspaces': [{'id': 'ws-seg1'}]})}.sig",
            domain="auth.openai.com",
        ))
        cookie_session = SimpleNamespace(session=SimpleNamespace(cookies=SimpleNamespace(jar=jar)))
        self.assertEqual(
            openai_auth.extract_workspace_id(
                cookie_session,
                url="https://auth.openai.com/workspace?workspace_id=ws-query",
                html_text='{"workspaceId":"ws-html"}',
            ),
            "ws-cookie-direct",
        )

        # 第一段无 workspace 时，解码第二段（workspaces[0].id）。
        seg2_cookie = f"{_encode_jwt_part({'user': 'u'})}.{_encode_jwt_part({'workspaces': [{'id': 'ws-seg2'}]})}.sig"
        seg2_session = SimpleNamespace(session=SimpleNamespace(cookies={"oai-client-auth-session": seg2_cookie}))
        self.assertEqual(openai_auth.extract_workspace_id(seg2_session), "ws-seg2")

        # 复用同一 Cookie 解析的 Codex _get_workspace_id 仍能读取第一段 workspaces[0].id。
        codex_cookie = f"{_encode_jwt_part({'workspaces': [{'id': 'ws-codex'}]})}.sig.sig"
        codex_jar = RequestsCookieJar()
        codex_jar.set_cookie(create_cookie("oai-client-auth-session", codex_cookie, domain="auth.openai.com"))
        codex_session = SimpleNamespace(session=SimpleNamespace(cookies=SimpleNamespace(jar=codex_jar)))
        self.assertEqual(codex_oauth._get_workspace_id(codex_session), "ws-codex")

        # 无 Cookie 时回退 query（workspace_id 优先于 id），且 query 优先于 HTML。
        empty_session = SimpleNamespace(session=SimpleNamespace(cookies={}))
        self.assertEqual(
            openai_auth.extract_workspace_id(
                empty_session,
                url="https://auth.openai.com/workspace?id=ws-id&workspace_id=ws-wid",
                html_text='{"workspace_id":"ws-html"}',
            ),
            "ws-wid",
        )
        self.assertEqual(
            openai_auth.extract_workspace_id(
                empty_session,
                url="https://auth.openai.com/workspace?id=ws-only-id",
                html_text='{"workspace_id":"ws-html"}',
            ),
            "ws-only-id",
        )

        # 无 Cookie/Query 时回退 HTML 正则（含转义 JSON 与 workspaces 数组）。
        self.assertEqual(
            openai_auth.extract_workspace_id(empty_session, html_text='<script>{"workspaceId":"ws-html-camel"}</script>'),
            "ws-html-camel",
        )
        self.assertEqual(
            openai_auth.extract_workspace_id(
                empty_session,
                html_text=r'self.__next_f.push([1,"{\"workspaces\":[{\"name\":\"Personal\",\"id\":\"ws-html-list\"}]}"])',
            ),
            "ws-html-list",
        )
        self.assertEqual(openai_auth.extract_workspace_id(empty_session, html_text="<html>no workspace</html>"), "")

    def test_select_workspace_continue_url_headers_and_resolution(self):
        class Session(_ProtocolSession):
            get_auth_headers = BrowserSession.get_auth_headers

            def __init__(self, responses):
                super().__init__()
                self.datadog_origin = "rum"
                self._responses = iter(responses)

            def post(self, url, *, headers, data=None, allow_redirects=True):
                self.posts.append((url, headers, data, allow_redirects))
                return next(self._responses)

        # Location 优先并相对 auth.openai.com 补全；选区固定低熵。
        session = Session([
            SimpleNamespace(
                status_code=302,
                headers={"Location": "/authorize/continue?code=next"},
                json=lambda: {"continue_url": "https://chatgpt.com/ignored"},
            ),
        ])
        next_url = openai_auth.select_workspace_continue_url(
            session, "ws-123", referer="https://auth.openai.com/workspace",
        )
        self.assertEqual(next_url, "https://auth.openai.com/authorize/continue?code=next")
        url, headers, body, allow_redirects = session.posts[0]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/workspace/select")
        self.assertEqual(json.loads(body), {"workspace_id": "ws-123"})
        self.assertFalse(allow_redirects)
        self.assertEqual(headers["referer"], "https://auth.openai.com/workspace")
        self.assertEqual(headers["origin"], "https://auth.openai.com")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["sec-fetch-site"], "same-origin")
        self.assertEqual(headers["priority"], "u=1, i")
        self.assertTrue(session._high_entropy_headers().keys().isdisjoint(headers))

        # 2) 无 Location 时依次读取 JSON redirect/continue/url/next/location 并补全相对路径。
        session = Session([
            SimpleNamespace(status_code=200, headers={}, json=lambda: {"redirect_url": "/authorize/continue?from=json"}),
            SimpleNamespace(status_code=403, headers={}, json=lambda: {}, raise_for_status=lambda: (_ for _ in ()).throw(RuntimeError("HTTP 403"))),
        ])
        self.assertEqual(
            openai_auth.select_workspace_continue_url(session, "ws-456"),
            "https://auth.openai.com/authorize/continue?from=json",
        )
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            openai_auth.select_workspace_continue_url(session, "ws-456")


class ClientAuthSessionDumpAndAuthPageTests(unittest.TestCase):
    def _real_stub_session(self):
        session = BrowserSession.__new__(BrowserSession)
        session.device_id = "device-dump"
        session.document_navigation_id = "doc-init"
        session.auth_page = ""
        session.datadog_origin = "rum"
        session.datadog_trace_id = "11"
        session.datadog_parent_id = "22"
        session.oai_session_id = "oai-session"
        session.browser_profile = {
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
        }
        session.gets = []
        session.posts = []
        return session

    def test_fetch_client_auth_session_dump_headers_and_error_paths(self):
        session = self._real_stub_session()
        session.auth_page = "synthetic-ap-1"
        expected_dump = {
            "client_auth_session": {
                "email_verification_mode": "passwordless_signup",
                "signup_mode": "email_signup",
                "passwordless_signup_from_default_redirect": True,
            },
            "session_id": "sess-1",
        }
        session.get = lambda url, *, headers, allow_redirects=True: (
            session.gets.append((url, dict(headers), allow_redirects))
            or _Response(status_code=200, url=url, payload=expected_dump)
        )

        result = openai_auth.fetch_client_auth_session_dump(session, include_high_entropy=True)
        self.assertEqual(result, expected_dump)
        self.assertEqual(len(session.gets), 1)
        url, headers, allow_redirects = session.gets[0]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/client_auth_session_dump")
        self.assertFalse(allow_redirects)
        low = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(low["accept"], "*/*")
        self.assertEqual(low["referer"], "https://auth.openai.com/")
        self.assertEqual(low["priority"], "u=1, i")
        self.assertEqual(low["openai-auth-page"], "synthetic-ap-1")
        self.assertIn("sec-ch-ua-full-version", low)
        for absent in (
            "content-type", "origin", "x-access-flow-invocation-id",
            "x-openai-document-navigation-id", "traceparent", "tracestate", "x-datadog-trace-id",
        ):
            self.assertNotIn(absent, low)

        session.get = lambda url, *, headers, allow_redirects=True: _Response(
            status_code=403, url=url, payload={"error": {"code": "account_deactivated"}},
        )
        with self.assertRaises(openai_auth.AccountUnusableError):
            openai_auth.fetch_client_auth_session_dump(session)

        bad_json_resp = SimpleNamespace(
            status_code=200, url="https://auth.openai.com/api/accounts/client_auth_session_dump",
            headers={}, text="<html>blocked</html>",
            json=lambda: (_ for _ in ()).throw(ValueError("not json")),
            raise_for_status=lambda: None,
        )
        session.get = lambda url, *, headers, allow_redirects=True: bad_json_resp
        with self.assertRaisesRegex(RuntimeError, "无法解析"):
            openai_auth.fetch_client_auth_session_dump(session)

    def test_dump_rejects_success_like_status_before_reading_classification_json(self):
        session = self._real_stub_session()
        session.auth_page = "initial"
        for status in (201, 302):
            with self.subTest(status=status):
                response = _Response(status_code=status, payload={
                    "client_auth_session": {"email_verification_mode": "passwordless_signup"},
                    "continue_url": "/email-verification?auth_page=ignored",
                })
                session.get = lambda *_args, **_kwargs: response
                with patch.object(response, "json", wraps=response.json) as read_json:
                    with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                        openai_auth.fetch_client_auth_session_dump(session)
                    read_json.assert_not_called()
                self.assertEqual(session.auth_page, "initial")


    def test_classify_email_verification_session_dump_branches(self):
        blank = openai_auth.classify_email_verification_session_dump({
            "client_auth_session": {
                "email_verification_mode": "passwordless_signup",
                "signup_mode": "email_signup",
                "passwordless_signup_from_default_redirect": True,
            },
        }, fallback_url="https://auth.openai.com/email-verification?auth_page=ap1")
        self.assertEqual(blank["kind"], "new_password")
        self.assertEqual(blank["step"], "password")
        self.assertEqual(blank["classification_source"], "client_auth_session_dump")
        self.assertFalse(blank["otp_delivery_required"])
        self.assertEqual(blank["login_method_types"], [])

        existing_pw = openai_auth.classify_email_verification_session_dump({
            "client_auth_session": {
                "email_verification_mode": "passwordless_login",
                "passwordless_email_otp_send_pending": True,
                "login_methods": [{"type": "passwordless_otp"}, {"type": "password"}],
            },
        }, fallback_url="https://auth.openai.com/email-verification?auth_page=ap1")
        self.assertEqual(existing_pw["kind"], "existing")
        self.assertEqual(existing_pw["step"], "otp")
        self.assertEqual(existing_pw["classification_source"], "client_auth_session_dump")
        self.assertTrue(existing_pw["otp_delivery_required"])
        self.assertTrue(existing_pw["passwordless_email_otp_send_pending"])
        self.assertEqual(existing_pw["login_method_types"], ["passwordless_otp", "password"])

        existing_otp_only = openai_auth.classify_email_verification_session_dump({
            "client_auth_session": {
                "email_verification_mode": "passwordless_login",
                "passwordless_email_otp_send_pending": False,
                "login_methods": [{"type": "passwordless_otp"}],
            },
        })
        self.assertEqual(existing_otp_only["kind"], "existing")
        self.assertFalse(existing_otp_only["otp_delivery_required"])
        self.assertEqual(existing_otp_only["login_method_types"], ["passwordless_otp"])

        for bad_dump in (
            {},
            {"client_auth_session": {}},
            {"client_auth_session": {"email_verification_mode": "unknown_mode"}},
            {"client_auth_session": {
                "email_verification_mode": "passwordless_signup",
                "login_methods": [{"type": "password"}],
            }},
        ):
            with self.subTest(bad_dump=bad_dump):
                with self.assertRaises(RuntimeError):
                    openai_auth.classify_email_verification_session_dump(bad_dump)

        session = self._real_stub_session()
        sync_state = openai_auth.get_registration_state(session, "https://auth.openai.com/email-verification")
        self.assertEqual(sync_state["kind"], "new_password")
        self.assertEqual(session.gets, [])
        self.assertTrue(callable(openai_auth.navigate_create_account_password))

    def test_send_passwordless_otp_contract_and_auth_page_sync(self):
        session = self._real_stub_session()
        session.auth_page = "ap1"
        session.post = lambda url, *, headers, data=None, allow_redirects=False: (
            session.posts.append((url, dict(headers), data, allow_redirects))
            or _Response(payload={
                "continue_url": "https://auth.openai.com/email-verification?auth_page=ap2",
                "page": {"type": "email_otp_verification"},
            })
        )
        seen_sentinel_calls = []

        def fake_sentinel(cur_sess, flow, *, header_profile=HeaderProfile.STANDARD):
            seen_sentinel_calls.append(("req", flow))
            return {"token": "tok-continue", "so": {"required": True}}

        def fake_build(cur_sess, resp, flow, *, consume_so=True):
            seen_sentinel_calls.append(("build", flow, consume_so))
            return "sentinel-main", "sentinel-so"

        with patch.object(openai_auth, "request_sentinel_token", side_effect=fake_sentinel), \
             patch.object(openai_auth, "build_sentinel_header", side_effect=fake_build):
            result = openai_auth.send_passwordless_otp(session, include_high_entropy=True)

        self.assertEqual(seen_sentinel_calls, [
            ("req", "authorize_continue"),
            ("build", "authorize_continue", False),
        ])
        self.assertEqual(len(session.posts), 1)
        url, headers, _data, allow_redirects = session.posts[0]
        self.assertEqual(url, "https://auth.openai.com/api/accounts/passwordless/send-otp")
        self.assertFalse(allow_redirects)
        low = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(low["accept"], "*/*")
        self.assertEqual(low["origin"], "https://auth.openai.com")
        self.assertEqual(low["referer"], "https://auth.openai.com/")
        self.assertEqual(low["priority"], "u=1, i")
        self.assertEqual(low["openai-sentinel-token"], "sentinel-main")
        self.assertNotIn("openai-sentinel-so-token", low)
        self.assertNotIn("content-type", low)
        self.assertNotIn("traceparent", low)
        self.assertNotIn("tracestate", low)
        self.assertFalse(any(name.startswith("x-datadog-") for name in low))
        self.assertEqual(low["openai-auth-page"], "ap1")
        self.assertIn("sec-ch-ua-full-version", low)
        self.assertIn("x-access-flow-invocation-id", low)
        self.assertEqual(low["x-openai-document-navigation-id"], "doc-init")
        self.assertEqual(session.auth_page, "ap2")
        self.assertEqual(result["page"]["type"], "email_otp_verification")

    def test_passwordless_trace_exception_preserves_neighbor_requests_and_context(self):
        high_entropy_keys = {
            "sec-ch-ua-arch", "sec-ch-ua-bitness", "sec-ch-ua-full-version",
            "sec-ch-ua-full-version-list", "sec-ch-ua-model", "sec-ch-ua-platform-version",
        }
        for initial_auth_page in ("", "ap-current"):
            with self.subTest(auth_page=initial_auth_page):
                session = self._real_stub_session()
                session.auth_page = initial_auth_page
                original_profile = dict(session.browser_profile)
                sends = 0

                def post(url, *, headers, data=None, allow_redirects=False):
                    nonlocal sends
                    session.posts.append((url, dict(headers), data, allow_redirects))
                    if url.endswith("/passwordless/send-otp"):
                        sends += 1
                        return _Response(payload={
                            "continue_url": "/email-verification?auth_page=ap-updated",
                        } if sends == 1 else {})
                    self.assertTrue(url.endswith("/password/verify"))
                    return _Response(payload={"continue_url": "/email-verification"})

                session.post = post
                with patch.object(openai_auth, "request_sentinel_token", side_effect=lambda s, flow, **kw: self._sentinel(flow)), \
                        patch.object(openai_auth, "build_sentinel_header", return_value=("sentinel-main", None)):
                    openai_auth.verify_login_password(session, "fixture-password", include_high_entropy=True)
                    trace_state = (session.datadog_trace_id, session.datadog_parent_id)
                    for _ in range(2):
                        openai_auth.send_passwordless_otp(session, include_high_entropy=True)
                    self.assertEqual((session.datadog_trace_id, session.datadog_parent_id), trace_state)
                    self.assertEqual(session.auth_page, "ap-updated")
                    openai_auth.verify_login_password(session, "fixture-password", include_high_entropy=True)

                self.assertEqual([url.rsplit("/api/accounts/", 1)[-1] for url, *_ in session.posts], [
                    "password/verify", "passwordless/send-otp", "passwordless/send-otp", "password/verify",
                ])
                all_headers = [{name.lower(): value for name, value in headers.items()}
                               for _, headers, _, _ in session.posts]
                self.assertEqual(len({headers["x-access-flow-invocation-id"] for headers in all_headers}), 4)
                for index, headers in enumerate(all_headers):
                    self.assertEqual(headers["x-openai-document-navigation-id"], "doc-init")
                    self.assertEqual(headers.get("openai-auth-page"),
                                     (initial_auth_page or None) if index < 2 else "ap-updated")
                    self.assertTrue(high_entropy_keys.issubset(headers))
                    if index in (1, 2):
                        self.assertNotIn("traceparent", headers)
                        self.assertNotIn("tracestate", headers)
                        self.assertFalse(any(name.startswith("x-datadog-") for name in headers))
                        self.assertNotIn("content-type", headers)
                        self.assertEqual(headers["openai-sentinel-token"], "sentinel-main")
                    else:
                        self.assertIn("traceparent", headers)
                        self.assertIn("tracestate", headers)
                        self.assertIn("x-datadog-trace-id", headers)
                        self.assertIn("x-datadog-parent-id", headers)
                self.assertEqual(session.browser_profile, original_profile)

    def test_auth_page_propagates_across_registration_hops_and_never_logs_plaintext(self):
        session = self._real_stub_session()
        session.auth_page = "stale-previous-ap"
        hop1_url = "https://auth.openai.com/oauth/authorize?state=test"
        hop2_url = "https://auth.openai.com/email-verification?auth_page=secret-ap-1"
        otp_send_final = "https://auth.openai.com/email-verification?auth_page=secret-ap-2"

        def get_handler(url, *, headers, allow_redirects=True):
            session.gets.append((url, dict(headers), allow_redirects))
            if url == hop1_url:
                resp = _Response(status_code=302, url=url)
                resp.headers = {"location": hop2_url}
                return resp
            if url == hop2_url:
                return _Response(status_code=200, url=hop2_url, text="<html></html>")
            if url.endswith("/api/accounts/email-otp/send"):
                return _Response(status_code=200, url=otp_send_final, text="<html></html>")
            if url.endswith("/api/accounts/client_auth_session_dump"):
                return _Response(status_code=200, url=url, payload={
                    "client_auth_session": {"email_verification_mode": "passwordless_signup"},
                })
            raise AssertionError(f"unexpected GET: {url}")

        def post_handler(url, *, headers, data=None, allow_redirects=False):
            session.posts.append((url, dict(headers), data, allow_redirects))
            if url.endswith("/user/register"):
                return _Response(payload={"continue_url": "/api/accounts/email-otp/send", "page": {"type": "email_otp_send"}})
            if url.endswith("/email-otp/validate"):
                return _Response(payload={
                    "continue_url": "https://auth.openai.com/about-you?auth_page=secret-ap-3",
                    "page": {"type": "about_you"},
                })
            if url.endswith("/create_account"):
                return _Response(payload={"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        session.get = get_handler
        session.post = post_handler

        with self.assertLogs("core.openai.auth.openai_auth", level="INFO") as captured_logs:
            landing = openai_auth.follow_authorize(session, hop1_url, user_initiated=False)
            self.assertEqual(landing, hop2_url)
            self.assertEqual(session.auth_page, "secret-ap-1")

            openai_auth.fetch_client_auth_session_dump(session, include_high_entropy=True)
            openai_auth.register_user(session, "user@example.com", "pw", "sent-reg", include_high_entropy=True)
            # continue_url="/api/accounts/email-otp/send" 无 auth_page 时，不清空当前 secret-ap-1。
            self.assertEqual(session.auth_page, "secret-ap-1")

            openai_auth.navigate_email_otp_send(session, "/api/accounts/email-otp/send", include_high_entropy=True)
            self.assertEqual(session.auth_page, "secret-ap-2")

            openai_auth.validate_email_otp(session, "123456", "sent-otp", include_high_entropy=True)
            self.assertEqual(session.auth_page, "secret-ap-3")

            openai_auth.create_account(session, "Test User", "1995-01-01", "sent-create", include_high_entropy=True)
            self.assertEqual(session.auth_page, "secret-ap-3")

        log_text = "\n".join(captured_logs.output)
        for secret_ap in ("stale-previous-ap", "secret-ap-1", "secret-ap-2", "secret-ap-3"):
            self.assertNotIn(secret_ap, log_text)

        self.assertNotIn("openai-auth-page", {k.lower(): v for k, v in session.gets[0][1].items()})
        self.assertNotIn("openai-auth-page", {k.lower(): v for k, v in session.gets[1][1].items()})
        self.assertEqual(session.gets[2][1]["openai-auth-page"], "secret-ap-1")
        self.assertNotIn("openai-auth-page", {k.lower(): v for k, v in session.gets[3][1].items()})
        self.assertEqual([item[1]["openai-auth-page"] for item in session.posts], [
            "secret-ap-1", "secret-ap-2", "secret-ap-3",
        ])

    def test_auth_page_propagates_through_password_verify_and_auth_mfa(self):
        session = self._real_stub_session()
        session.auth_page = "login-ap-2"

        def post_handler(url, *, headers, data=None, allow_redirects=False):
            session.posts.append((url, dict(headers), data, allow_redirects))
            if url.endswith("/password/verify"):
                return _Response(payload={
                    "page": {"type": "mfa_challenge", "payload": {"factor_id": "fac-1"}},
                    "continue_url": "https://auth.openai.com/mfa-challenge/fac-1?auth_page=login-ap-3",
                })
            if url.endswith("/mfa/issue_challenge"):
                return _Response(payload={})
            if url.endswith("/mfa/verify"):
                return _Response(payload={"continue_url": "https://chatgpt.com/api/auth/callback/openai"})
            raise AssertionError(f"unexpected POST: {url}")

        session.post = post_handler
        with patch.object(openai_auth, "request_sentinel_token", side_effect=lambda cur_s, flow, **_kw: self._sentinel(flow)), \
             patch.object(openai_auth, "build_sentinel_header", return_value=("sent-hdr", None)), \
             patch.object(openai_auth, "_totp_code", return_value="123456"):
            mfa_state = openai_auth.verify_login_password(session, "pw", include_high_entropy=True)
            self.assertEqual(session.auth_page, "login-ap-3")
            openai_auth.verify_login_totp(session, mfa_state, "JBSWY3DPEHPK3PXP", include_high_entropy=True)

        self.assertEqual([item[0].split("/api/accounts/", 1)[-1] for item in session.posts], [
            "password/verify", "mfa/issue_challenge", "mfa/verify",
        ])
        self.assertEqual([item[1]["openai-auth-page"] for item in session.posts], [
            "login-ap-2", "login-ap-3", "login-ap-3",
        ])

    def test_auth_page_propagates_across_otp_resend_probe_and_workspace_select(self):
        session = self._real_stub_session()
        session.auth_page = "ap-start"

        def post_handler(url, *, headers, data=None, allow_redirects=False):
            session.posts.append((url, dict(headers), data, allow_redirects))
            if url.endswith("/authorize/continue"):
                return _Response(payload={
                    "page": {"type": "email_otp_verification", "payload": {"email_verification_mode": "passwordless_login"}},
                    "continue_url": "https://auth.openai.com/email-verification?auth_page=ap-probe",
                })
            if url.endswith("/email-otp/resend"):
                return _Response(payload={})
            if url.endswith("/workspace/select"):
                return _Response(payload={"continue_url": "/authorize/continue?auth_page=ap-ws"})
            raise AssertionError(f"unexpected POST: {url}")

        def get_handler(url, *, headers, allow_redirects=True):
            session.gets.append((url, dict(headers), allow_redirects))
            return _Response(url="https://auth.openai.com/email-verification?auth_page=ap-send")

        session.post = post_handler
        session.get = get_handler

        with patch.object(openai_auth, "request_sentinel_token", side_effect=lambda s, flow, **_kw: self._sentinel(flow)), \
             patch.object(openai_auth, "build_sentinel_header", return_value=("sent-hdr", None)):
            openai_auth.probe_registration_state(session, "user@example.com")
            self.assertEqual(session.auth_page, "ap-probe")

            openai_auth.send_email_otp(session, include_high_entropy=True)
            self.assertEqual(session.auth_page, "ap-send")

            openai_auth._login_otp_follow_send(
                session, "https://auth.openai.com/api/accounts/email-otp/send?auth_page=ap-follow",
                include_high_entropy=True,
            )
            self.assertEqual(session.auth_page, "ap-send")

            openai_auth._login_otp_resend(session, include_high_entropy=True)
            next_ws = openai_auth.select_workspace_continue_url(session, "ws-1")
            self.assertIn("auth_page=ap-ws", next_ws)
            self.assertEqual(session.auth_page, "ap-ws")

        self.assertEqual([item[1]["openai-auth-page"] for item in session.posts], [
            "ap-start", "ap-send", "ap-send",
        ])

    @staticmethod
    def _sentinel(flow):
        return {"token": f"tok-{flow}", "so": {"required": False}}


if __name__ == "__main__":
    unittest.main()
