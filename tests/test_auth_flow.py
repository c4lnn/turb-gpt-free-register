"""单次认证的权限、状态交接及失败边界；不访问网络或真实存储。"""
import unittest
from unittest.mock import Mock, patch

from core.infra.job_context import StopRequested
from core.openai.auth import auth_flow
from core.openai.auth.auth_flow import (
    AuthActions, AuthContext, AuthEntry, AuthFlowError, AuthPurpose, run_auth_flow,
)


CALLBACK = {"continue_url": "https://chatgpt.com/api/auth/callback/openai"}
PASSWORD = {"page": {"type": "login_password"}, "continue_url": "/log-in/password"}
OTP = {"page": {"type": "email_otp_verification"}, "continue_url": "/email-verification"}
PROFILE = {"page": {"type": "about_you"}, "continue_url": "/about-you"}


class AuthFlowTests(unittest.TestCase):
    def context(self, state=None, *, purpose=AuthPurpose.REGISTRATION, entry=AuthEntry.REGISTRATION):
        return AuthContext(Mock(), "private-email@example.test", purpose, entry, state=state,
                           password="private-password", callback_referer="https://example.test/?code=private-code")

    def test_structured_state_handoff_keeps_candidates_and_open_session(self):
        state = {"page": {"type": "workspace", "payload": {"workspaces": [
            {"id": "fixture-personal", "kind": "personal"},
        ]}}, "evidence": {"verified": "fixture"}}
        ctx = self.context(state)
        def workspace(current):
            self.assertIs(current.state, state)
            self.assertEqual(current.state["evidence"], {"verified": "fixture"})
            return CALLBACK
        finalize = Mock(return_value={"accessToken": "fresh-token"})
        result = run_auth_flow(ctx, AuthActions(workspace=workspace, finalize=finalize))
        self.assertEqual(result.access_token, "fresh-token")
        self.assertIs(result.session_info, finalize.return_value)
        ctx.session.close.assert_not_called()
        self.assertFalse(hasattr(result, "session"))
        self.assertEqual(ctx.processed_steps, {"workspace", "callback"})

    def test_new_attempts_do_not_share_steps_and_context_cannot_restart(self):
        contexts = [self.context(PASSWORD), self.context(PASSWORD)]
        for ctx in contexts:
            result = run_auth_flow(ctx, AuthActions(password=Mock(return_value=CALLBACK),
                                                  finalize=Mock(return_value={"accessToken": "fresh"})))
            self.assertEqual(result.verified_steps, frozenset({"password"}))
        self.assertIsNot(contexts[0].processed_steps, contexts[1].processed_steps)
        self.assertIsNot(contexts[0].verified_steps, contexts[1].verified_steps)
        with self.assertRaises(AuthFlowError):
            run_auth_flow(contexts[0], AuthActions(finalize=Mock()))

    def test_initialization_and_supplied_state_are_mutually_exclusive(self):
        initialize = Mock(return_value=CALLBACK)
        finalize = Mock(return_value={"accessToken": "fresh"})
        for state, initializer in ((CALLBACK, initialize), (None, None)):
            with self.subTest(state_supplied=state is not None), self.assertRaises(AuthFlowError):
                run_auth_flow(self.context(state), AuthActions(initialize=initializer, finalize=finalize))
        initialize.assert_not_called()
        finalize.assert_not_called()
        ctx = self.context()
        result = run_auth_flow(ctx, AuthActions(initialize=initialize, finalize=finalize))
        initialize.assert_called_once_with(ctx)
        self.assertEqual(result.access_token, "fresh")

    def test_unknown_conflict_and_unsupported_steps_never_start_business_writes(self):
        for state in ({}, {"page": {"type": "login_password"}, "continue_url": "/about-you"},
                      {"page": {"type": "login_password"}, "continue_url": "https://outside.test/log-in/password"},
                      PROFILE, {"page": {"type": "mfa_challenge"}, "continue_url": "/mfa-challenge/fixture"}):
            with self.subTest(state=state):
                write = Mock()
                ctx = self.context(state, purpose=AuthPurpose.TWOFA_REAUTH, entry=AuthEntry.TWOFA_REAUTH)
                with self.assertRaises(AuthFlowError):
                    run_auth_flow(ctx, AuthActions(password=write, otp=write, totp=write,
                                                  profile=write, set_password=write, finalize=write))
                write.assert_not_called()
        ctx = self.context(PROFILE, purpose=AuthPurpose.LIVENESS, entry=AuthEntry.LIVENESS_LOGIN)
        write = Mock()
        with self.assertRaises(AuthFlowError):
            run_auth_flow(ctx, AuthActions(profile=write, finalize=write))
        write.assert_not_called()

    def test_purpose_cannot_borrow_registration_permissions(self):
        initialize = Mock(return_value=PROFILE)
        ctx = self.context(purpose=AuthPurpose.LIVENESS, entry=AuthEntry.REGISTRATION)
        with self.assertRaises(AuthFlowError):
            run_auth_flow(ctx, AuthActions(initialize=initialize, profile=Mock()))
        initialize.assert_not_called()

    def test_repeated_profile_password_and_otp_stop_before_second_write(self):
        signup = {"kind": "new_password", "step": "password", "continue_url": "/create-account/password"}
        for state, operation in ((PROFILE, "profile"), (PASSWORD, "password"), (OTP, "otp"), (signup, "set_password")):
            with self.subTest(operation=operation):
                write = Mock(return_value=state)
                finalize = Mock()
                ctx = self.context(state)
                with self.assertRaises(AuthFlowError):
                    run_auth_flow(ctx, AuthActions(**{operation: write}, finalize=finalize))
                write.assert_called_once()
                finalize.assert_not_called()

    def test_step_local_retry_does_not_restart_initialization_or_other_steps(self):
        request = Mock(side_effect=[ConnectionError("fixture"), CALLBACK])
        def verify(_ctx):
            try:
                return request()
            except ConnectionError:
                return request()
        initialize = Mock(return_value=PASSWORD)
        finalize = Mock(return_value={"accessToken": "fresh"})
        run_auth_flow(self.context(), AuthActions(initialize=initialize, password=verify, finalize=finalize))
        self.assertEqual(request.call_count, 2)
        initialize.assert_called_once()
        finalize.assert_called_once()

    def test_original_exception_stage_chain_and_stop_are_not_reclassified(self):
        failure = RuntimeError("fixture failure")
        failure.stage = "password_verify"
        failure.category = "fixture_category"
        failure.__cause__ = ValueError("fixture cause")
        for error in (failure, StopRequested("fixture stop")):
            with self.subTest(kind=type(error).__name__):
                ctx = self.context(PASSWORD)
                finalize = Mock()
                with self.assertRaises(type(error)) as caught:
                    run_auth_flow(ctx, AuthActions(password=Mock(side_effect=error), finalize=finalize))
                self.assertIs(caught.exception, error)
                self.assertEqual(ctx.stage, "password")
                self.assertEqual(ctx.verified_steps, set())
                finalize.assert_not_called()
        self.assertEqual(failure.stage, "password_verify")
        self.assertEqual(failure.category, "fixture_category")
        self.assertIsInstance(failure.__cause__, ValueError)

    def test_cancel_before_entry_or_between_steps_starts_no_next_write(self):
        for checks in ([StopRequested("entry stop")], [None, None, StopRequested("next step stop")]):
            with self.subTest(checks=len(checks)):
                password = Mock(return_value=PROFILE)
                profile = Mock()
                with patch.object(auth_flow, "check_stop_requested", side_effect=checks), self.assertRaises(StopRequested):
                    run_auth_flow(self.context(PASSWORD), AuthActions(password=password, profile=profile))
                self.assertEqual(password.call_count, int(len(checks) > 1))
                profile.assert_not_called()

    def test_callback_failure_empty_token_and_missing_url_never_deliver_result(self):
        error = RuntimeError("callback fixture failure")
        ctx = self.context(CALLBACK)
        with self.assertRaises(RuntimeError) as caught:
            run_auth_flow(ctx, AuthActions(finalize=Mock(side_effect=error)))
        self.assertIs(caught.exception, error)
        self.assertEqual(ctx.stage, "callback")
        for info in (None, {}, {"accessToken": ""}, {"accessToken": "  "}):
            with self.subTest(info=info), self.assertRaises(AuthFlowError) as caught:
                run_auth_flow(self.context(CALLBACK), AuthActions(finalize=Mock(return_value=info)))
            self.assertEqual(caught.exception.stage, "session")
        finalize = Mock(return_value={"accessToken": "old-token"})
        with self.assertRaises(AuthFlowError):
            run_auth_flow(self.context({"page": {"type": "external_url"}}), AuthActions(finalize=finalize))
        finalize.assert_not_called()

    def test_diagnostic_reprs_do_not_expose_identity_state_or_tokens(self):
        ctx = self.context({**CALLBACK, "token": "private-token"})
        result = run_auth_flow(ctx, AuthActions(finalize=lambda _: {"accessToken": "private-token"}))
        for rendered in (repr(ctx), repr(result), repr(AuthActions(finalize=lambda _: None))):
            for secret in ("private-email", "private-password", "private-code", "private-token"):
                self.assertNotIn(secret, rendered)


if __name__ == "__main__":
    unittest.main()
