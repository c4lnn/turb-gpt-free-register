# openai-registration-existing-high-entropy Specification

## Purpose

规范注册流程 `existing` 分支业务请求的高熵 Client Hints、会话画像连续性与共享消费者隔离。

## Requirements

### Requirement: Existing-branch business requests in registration flow carry full high-entropy Client Hints
In `core/openai/register/registration_flow.py`, every business request executed in the `existing` account branch after account routing—including `send_email_otp`, `verify_login_password`, `request_login_otp` (both `email-otp/send` continuation and `PasswordRejectedError` OTP fallback), `_validate_registration_otp` (`email-otp/validate` and `resend`), `verify_login_totp` (`mfa/issue_challenge` and `mfa/verify`), `_finalize_registration_session` (OAuth callback redirect hops and `/api/auth/session`), and fast-path 2FA (`get_mfa_enabled` and `setup_2fa_inline`)—SHALL attach all six Chromium high-entropy Client Hints (`Sec-CH-UA-Arch`, `Sec-CH-UA-Bitness`, `Sec-CH-UA-Full-Version`, `Sec-CH-UA-Full-Version-List`, `Sec-CH-UA-Model`, `Sec-CH-UA-Platform-Version`).

Business fetch requests, including `GET /api/auth/session`, SHALL preserve `HeaderProfile.STANDARD` priority (`Priority: u=1, i`). The OAuth callback and its redirect hops SHALL preserve document navigation priority (`Priority: u=0, i`) and `existing` callback semantics (`callback_referer` and `callback_user_initiated=True`).

#### Scenario: Existing account completes password and TOTP login followed by callback, session, and fast-path 2FA
- **WHEN** `_run_registration_round` routes an account to `kind == "existing"` and executes `verify_login_password`, `verify_login_totp`, `_finalize_registration_session`, and `_setup_registration_totp`
- **THEN** `verify_login_password` and `verify_login_totp` SHALL be invoked with `header_profile=HeaderProfile.STANDARD` and `include_high_entropy=True`
- **AND** `_finalize_registration_session` SHALL be invoked with `include_high_entropy=True` while preserving `callback_referer` and `callback_user_initiated=True`
- **AND** fast-path 2FA SHALL set `fast_2fa_high_entropy = True` and forward `include_high_entropy=True` to `get_mfa_enabled` and `setup_2fa_inline`

#### Scenario: Existing account completes OTP delivery, fallback, validation, and resend
- **WHEN** `_run_registration_round` in the `existing` branch calls `send_email_otp`, `request_login_otp`, or `_validate_registration_otp`
- **THEN** each call SHALL pass `include_high_entropy=True` so `passwordless/send-otp`, `email-otp/send`, `email-otp/validate`, and `resend` business headers include all six high-entropy Client Hints
- **AND** if fast-path 2FA subsequently runs after OTP verification, `fast_2fa_high_entropy` SHALL be `True`

### Requirement: Orthogonality between high-entropy Client Hints and Sentinel or HeaderProfile behavior
In `core/openai/auth/openai_auth.py`, `verify_login_password`, `_mfa_issue_challenge`, `_mfa_verify`, and `verify_login_totp` SHALL accept an orthogonal keyword parameter `include_high_entropy: bool = False`. Passing `include_high_entropy=True` SHALL attach high-entropy Client Hints only to the auth business request headers and SHALL NOT alter `HeaderProfile.STANDARD` priority/fetch metadata or cause `request_sentinel_token` / `get_sentinel_headers` (`POST /backend-api/sentinel/req`) to emit high-entropy Client Hints.

#### Scenario: Sentinel token requests stay low-entropy during high-entropy password and TOTP verification
- **WHEN** `verify_login_password(..., header_profile=HeaderProfile.STANDARD, include_high_entropy=True)` or `verify_login_totp(..., header_profile=HeaderProfile.STANDARD, include_high_entropy=True)` executes
- **THEN** `request_sentinel_token` SHALL continue to receive `header_profile=HeaderProfile.STANDARD` without `include_high_entropy`, so `Sentinel /req` requests omit all six high-entropy Client Hints
- **AND** the business `POST /api/accounts/password/verify`, `POST /api/accounts/mfa/issue_challenge`, and `POST /api/accounts/mfa/verify` requests SHALL receive both `Priority: u=1, i` (from `HeaderProfile.STANDARD`) and all six high-entropy Client Hints

### Requirement: Isolation of shared auth helpers and non-registration consumers
`verify_login_password`, `_mfa_issue_challenge`, `_mfa_verify`, `verify_login_totp`, `send_email_otp`, `request_login_otp`, `get_mfa_enabled`, and `setup_2fa_inline` SHALL keep `include_high_entropy: bool = False` as their default. Callers outside `registration_flow.py` (`core/openai/account/account_liveness.py`, `core/openai/account/twofa_service.py`) and slow-path `setup_2fa()` SHALL retain their existing header profiles and defaults. When `include_high_entropy` is `False`, auth helpers SHALL NOT forward an `include_high_entropy` keyword argument to `session.get_auth_headers(...)`.

#### Scenario: Default and shared callers retain backward-compatible header and stub behavior
- **WHEN** `verify_login_password`, `_mfa_issue_challenge`, `_mfa_verify`, or `verify_login_totp` is called without `include_high_entropy` (or with `include_high_entropy=False`) using either `HeaderProfile.PASSWORD_TOTP_LOGIN` or a minimal session double implementing `get_auth_headers(self, referer="")`
- **THEN** the helper SHALL preserve existing `HeaderProfile` behavior and SHALL NOT pass an unexpected `include_high_entropy` keyword argument to `session.get_auth_headers(...)`

#### Scenario: Slow-path 2FA and account maintenance services remain unchanged
- **WHEN** `core/openai/account/account_liveness.py`, `core/openai/account/twofa_service.py`, or slow-path `setup_2fa()` runs
- **THEN** their header selection and high-entropy flags SHALL remain unchanged by the `registration_flow.py` `existing`-branch alignment

### Requirement: Strict validation of high-entropy Client Hints inputs
Whenever `include_high_entropy=True` is requested on an `existing`-branch auth, session, or fast-path 2FA request, `BrowserSession` SHALL enforce Chromium high-entropy fingerprint completeness and raise `ValueError` on non-Chromium profiles or missing high-entropy fields instead of silently omitting headers.

#### Scenario: Incomplete or non-Chromium fingerprint triggers ValueError
- **WHEN** an `existing`-branch request with `include_high_entropy=True` runs on a `BrowserSession` lacking Chromium identity or any required high-entropy field (`arch`, `bitness`, `full_version_list`, `ua_model`, `platform_version`)
- **THEN** `BrowserSession` SHALL raise `ValueError`
