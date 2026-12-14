# -*- coding: utf-8 -*-
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from core.openai.auth import openai_auth, sentinel_runner
from core.openai.register.registration_geo import build_registration_locale, timezone_offset_for


class StopNow(Exception):
    pass


class _FakeStdin:
    def __init__(self):
        self.writes = []
        self.closed = False

    def write(self, text):
        self.writes.append(text)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class _LineIter:
    def __init__(self, lines):
        self._it = iter(lines)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)


class _FakeProc:
    def __init__(self, stdout_lines=(), stderr_lines=()):
        self.stdin = _FakeStdin()
        self.stdout = _LineIter(stdout_lines)
        self.stderr = _LineIter(stderr_lines)
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.waited = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.waited.append(timeout)
        return self.returncode


def _line(obj):
    return json.dumps(obj, ensure_ascii=False) + "\n"


def _requirements_result(flow="username_password_create", p="gAAAAACreq"):
    return _line({"type": "requirements_result", "flow": flow, "p": p})


def _solve_result(flow="username_password_create", token=None, so=None, diagnostics=None):
    token = token if token is not None else {
        "p": "gAAAAACtok", "c": "challenge", "id": "device", "flow": flow,
    }
    return _line({"type": "solve_result", "flow": flow, "token": token, "so": so, "diagnostics": diagnostics})


class SentinelSDKContractTests(unittest.TestCase):
    def _make_sdk(self, **kwargs):
        kwargs.setdefault("flow", "username_password_create")
        kwargs.setdefault("device_id", "device")
        return sentinel_runner.SentinelSDK(**kwargs)




    def test_verify_mfa_uses_auth_page_without_frontend_build(self):
        sdk = sentinel_runner.SentinelSDK(
            flow="verify_mfa", device_id="device",
            browser_profile={"build_id": "chatgpt-build"},
        )
        message = sdk._build_requirements_message()
        self.assertEqual(message["flow"], "verify_mfa")
        self.assertEqual(message["page_url"], "https://auth.openai.com/")
        self.assertEqual(message["build_id"], "")

    def test_unknown_auth_flow_is_rejected_before_sdk_spawn(self):
        with self.assertRaisesRegex(ValueError, "不支持的 Auth Sentinel flow"):
            sentinel_runner.SentinelSDK(flow="unknown-flow", device_id="device")
    def test_proof_presence_follows_the_current_challenge_requirement(self):
        for required in (False, True):
            with self.subTest(pow_required=required):
                proc = _FakeProc(stdout_lines=[_requirements_result(), _solve_result(token={
                    "p": None, "c": "challenge", "id": "device",
                    "flow": "username_password_create",
                })])
                with patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), patch.object(
                    sentinel_runner, "_ensure_runner_environment"
                ), self._make_sdk() as sdk:
                    sdk.requirements()
                    challenge = {"token": "challenge", "proofofwork": {"required": required}}
                    if required:
                        with self.assertRaises(sentinel_runner.SentinelSDKError):
                            sdk.solve(challenge)
                    else:
                        token, _ = sdk.solve(challenge)
                        self.assertEqual(json.loads(token)["c"], challenge["token"])

    def test_empty_main_token_is_rejected_even_without_a_pow_requirement(self):
        proc = _FakeProc(stdout_lines=[_requirements_result(), _solve_result(token={})])
        with patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), patch.object(
            sentinel_runner, "_ensure_runner_environment"
        ), self._make_sdk() as sdk:
            sdk.requirements()
            with self.assertRaises(sentinel_runner.SentinelSDKError):
                sdk.solve({"token": "challenge", "proofofwork": {"required": False}})

    def test_context_diagnostics_distinguish_missing_type_and_value_mismatch(self):
        missing = object()
        for field in ("c", "id", "flow"):
            for value in (missing, None, 123, "fixture-private-value"):
                token = {"p": "proof", "c": "challenge", "id": "device", "flow": "username_password_create"}
                if value is missing:
                    del token[field]
                else:
                    token[field] = value
                proc = _FakeProc(stdout_lines=[_requirements_result(), _solve_result(token=token)])
                with self.subTest(field=field, kind="missing" if value is missing else type(value).__name__), \
                        patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), \
                        patch.object(sentinel_runner, "_ensure_runner_environment"), self._make_sdk() as sdk:
                    sdk.requirements()
                    with self.assertRaises(sentinel_runner.SentinelSDKError) as caught:
                        sdk.solve({"token": "challenge"})
                error = caught.exception
                self.assertEqual((error.category, error.stage), ("token_context_mismatch", "solve"))
                for name in ("c", "id", "flow"):
                    self.assertEqual(error.diagnostics[f"{name}_present"], name != field or value is not missing)
                    self.assertEqual(error.diagnostics[f"{name}_type_match"], name != field or isinstance(value, str))
                    self.assertEqual(error.diagnostics[f"{name}_match"], name != field)
                self.assertNotIn("fixture-private-value", str(error) + json.dumps(error.diagnostics))
                self.assertTrue(all(type(value) is bool for value in error.diagnostics.values()))
                self.assertTrue(proc.terminated or proc.killed)

    def test_request_input_snapshots_detect_changes_without_rewriting_or_exposing_them(self):
        requirements = sentinel_runner.SentinelSDK.requirements
        build_body = openai_auth.build_sentinel_request_body
        for changed in (None, "device_id", "flow", "cookie", "profile"):
            session = Mock(device_id="device", browser_profile={"window_feature_flags": {"requestIdleCallback": 0}})
            session.auth_cookie_header.return_value = "fixture-private-cookie"
            session.get_sentinel_headers.return_value = {}
            session.post.return_value.json.return_value = {"token": "challenge"}
            proc = _FakeProc(stdout_lines=[_requirements_result(), _solve_result(token={
                "p": "proof", "c": "fixture-private-mismatch", "id": "device", "flow": "username_password_create",
            })])

            def collect(sdk):
                proof = requirements(sdk)
                if changed == "device_id":
                    session.device_id = "fixture-private-device"
                elif changed == "cookie":
                    session.auth_cookie_header.return_value = "fixture-private-new-cookie"
                elif changed == "profile":
                    session.browser_profile["window_feature_flags"]["requestIdleCallback"] = 1
                return proof

            def request_body(proof, device, flow):
                return build_body(proof, device, "authorize_continue" if changed == "flow" else flow)

            with self.subTest(changed=changed), patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), \
                    patch.object(sentinel_runner, "_ensure_runner_environment"), \
                    patch.object(sentinel_runner.SentinelSDK, "requirements", collect), \
                    patch.object(openai_auth, "build_sentinel_request_body", side_effect=request_body), \
                    self.assertLogs(openai_auth.logger, level="INFO") as logged:
                with self.assertRaises(sentinel_runner.SentinelSDKError) as caught:
                    openai_auth.request_sentinel_token(session, "username_password_create")
            diagnostics = caught.exception.diagnostics
            self.assertEqual(diagnostics["c_match"], False)
            self.assertEqual(diagnostics["id_match"], True)
            self.assertEqual(diagnostics["flow_match"], True)
            for name in ("device_id", "flow", "cookie", "profile"):
                self.assertIs(diagnostics[f"input_{name}_changed"], name == changed)
            session.post.assert_called_once()
            sent = json.loads(session.post.call_args.kwargs["data"])
            self.assertEqual(sent["id"], "fixture-private-device" if changed == "device_id" else "device")
            self.assertEqual(sent["flow"], "authorize_continue" if changed == "flow" else "username_password_create")
            self.assertNotIn("fixture-private", str(logged.output) + json.dumps(diagnostics))
            self.assertEqual(caught.exception.category, "token_context_mismatch")
            self.assertTrue(proc.terminated or proc.killed)

    def test_cookie_identity_comparisons_do_not_override_token_validation(self):
        flags = {
            "cookie_device_id_present": True, "cookie_device_id_matches_input": False,
            "projected_cookie_device_id_present": True, "token_id_matches_projected_cookie": True,
        }
        for host_diagnostics in ({**flags, "id_match": True, "raw_cookie": "fixture-private"},
                                 {**flags, "cookie_device_id_matches_input": "fixture-private"}, None, []):
            proc = _FakeProc(stdout_lines=[_requirements_result(), _solve_result(token={
                "p": "proof", "c": "challenge", "id": "cookie-device", "flow": "username_password_create",
            }, diagnostics=host_diagnostics)])
            with self.subTest(diagnostics_type=type(host_diagnostics).__name__), \
                    patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), \
                    patch.object(sentinel_runner, "_ensure_runner_environment"), self._make_sdk() as sdk:
                sdk.requirements()
                with self.assertRaises(sentinel_runner.SentinelSDKError) as caught:
                    sdk.solve({"token": "challenge"})
            error = caught.exception
            self.assertEqual(error.category, "token_context_mismatch")
            self.assertIs(error.diagnostics["id_match"], False)
            self.assertIs(error.diagnostics["c_match"], True)
            self.assertIs(error.diagnostics["flow_match"], True)
            for key, value in flags.items():
                if isinstance(host_diagnostics, dict) and type(host_diagnostics.get(key)) is bool:
                    self.assertIs(error.diagnostics[key], value)
                else:
                    self.assertNotIn(key, error.diagnostics)
            self.assertNotIn("fixture-private", str(error) + json.dumps(error.diagnostics))

    def test_solve_before_requirements_fails(self):
        sdk = self._make_sdk()
        with self.assertRaises(sentinel_runner.SentinelSDKError) as raised:
            sdk.solve({"token": "challenge"})
        self.assertEqual(raised.exception.category, "no_requirements")

    def test_requirements_called_twice_fails(self):
        proc = _FakeProc(stdout_lines=[_requirements_result()])
        sdk = self._make_sdk()
        with patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), \
                patch.object(sentinel_runner, "_ensure_runner_environment"):
            sdk.requirements()
            with self.assertRaises(sentinel_runner.SentinelSDKError) as raised:
                sdk.requirements()
        self.assertEqual(raised.exception.category, "reuse")

    def test_stop_requested_propagates_and_closes_process(self):
        proc = _FakeProc(stdout_lines=[])

        def stop():
            raise StopNow()

        sdk = self._make_sdk(check_stop_requested=stop)
        with patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), \
                patch.object(sentinel_runner, "_ensure_runner_environment"):
            with self.assertRaises(StopNow):
                with sdk:
                    sdk.requirements()
        self.assertTrue(proc.terminated or proc.killed)

    def test_close_is_idempotent(self):
        proc = _FakeProc(stdout_lines=[_requirements_result()])
        sdk = self._make_sdk()
        with patch.object(sentinel_runner.subprocess, "Popen", return_value=proc), \
                patch.object(sentinel_runner, "_ensure_runner_environment"):
            sdk.requirements()
            sdk.close()
            sdk.close()
        self.assertTrue(proc.terminated or proc.killed)


@unittest.skipUnless(shutil.which("node"), "Node.js runtime unavailable")
class SentinelCookieIdentityTests(unittest.TestCase):
    def test_device_identity_comparisons_use_the_actual_cookie_projection(self):
        # Cookie 缺失、正常、既有身份冲突、返回另一个身份、重复值和空值。
        cases = [
            ("", "explicit", False, False, True),
            ("oai-did=explicit", "explicit", True, True, True),
            ("oai-did=cookie-device", "cookie-device", True, False, True),
            ("oai-did=cookie-device", "explicit", True, False, False),
            ("oai-did=cookie-device", "another-device", True, False, False),
            ("oai-did=cookie-device; oai-did=explicit", "cookie-device", True, False, True),
            ("oai-did=", "explicit", True, False, False),
            ("oai-did=explicit", None, True, True, False),
            ("other-oai-did=cookie-device", "explicit", False, False, True),
        ]
        script = """
const fs = require('node:fs');
const runner = require('./core/openai/auth/sentinel/sentinel-runner.js');
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = cases.map(([cookie, id]) => {
  const message = {cookie, device_id: 'explicit'};
  const {context, clearTimers} = runner.createBrowserContext(runner.buildOptions(message, 'password_verify'));
  try {
    return runner.cookieIdentityDiagnostics(cookie, context.document.cookie, message.device_id, {id});
  } finally {
    clearTimers();
  }
});
process.stdout.write(JSON.stringify(results));
"""
        completed = subprocess.run([shutil.which("node"), "-e", script], input=json.dumps(cases),
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8",
            timeout=15, check=True)
        results = json.loads(completed.stdout)
        for case, result in zip(cases, results, strict=True):
            with self.subTest(cookie_present=case[2], matches_explicit=case[3], matches_returned=case[4]):
                self.assertEqual(result, {
                    "cookie_device_id_present": case[2], "cookie_device_id_matches_input": case[3],
                    "projected_cookie_device_id_present": True, "token_id_matches_projected_cookie": case[4],
                })
        for raw_value in ("explicit", "cookie-device", "another-device"):
            self.assertNotIn(raw_value, completed.stdout)


@unittest.skipUnless(shutil.which("node"), "Node.js runtime unavailable")
class SentinelDateTimezoneTests(unittest.TestCase):
    def test_vm_dates_use_each_dates_timezone_offset_and_long_name(self):
        script = """
const fs = require('node:fs');
const vm = require('node:vm');
const runner = require('./core/openai/auth/sentinel/sentinel-runner.js');
const message = JSON.parse(fs.readFileSync(0, 'utf8'));
const {context, clearTimers} = runner.createBrowserContext(runner.buildOptions(message, message.flow));
const result = vm.runInContext(`['2026-01-15T12:00:00Z', '2026-07-15T12:00:00Z'].map(value => {
  const date = new Date(value);
  const parts = new Intl.DateTimeFormat('en-US', {timeZoneName: 'long'}).formatToParts(date);
  return {offset: date.getTimezoneOffset(), text: date.toString(),
    name: parts.find(part => part.type === 'timeZoneName').value};
})`, context);
clearTimers();
process.stdout.write(JSON.stringify(result));
"""
        dates = (datetime(2026, 1, 15, 12, tzinfo=timezone.utc),
                 datetime(2026, 7, 15, 12, tzinfo=timezone.utc))
        for country, zone in (("AU", "Australia/Sydney"), ("CA", "America/Toronto"),
                              ("DE", "Europe/Berlin")):
            with self.subTest(country=country):
                sdk = sentinel_runner.SentinelSDK(flow="username_password_create", device_id="test-device",
                    browser_profile=build_registration_locale(country, zone))
                sdk._timezone_iana = zone
                result = subprocess.run([shutil.which("node"), "-e", script],
                    input=json.dumps(sdk._build_requirements_message()),
                    cwd=Path(__file__).resolve().parents[1], env={**os.environ, "TZ": zone},
                    capture_output=True, text=True, encoding="utf-8", timeout=15, check=True)
                for actual, date in zip(json.loads(result.stdout), dates):
                    self.assertEqual(actual["offset"], -timezone_offset_for(zone, date))
                    self.assertTrue(actual["text"].endswith("(" + actual["name"] + ")"))


if __name__ == "__main__":
    unittest.main()
