# Spec Delta

## REMOVED Requirements

### Requirement: Existing-branch business requests in registration flow carry full high-entropy Client Hints

**Reason**: 旧要求的 OTP fallback 场景包含验密失败后继续发码，与失败即停止认证的策略冲突。

**Migration**: 由「Existing login business requests preserve high-entropy headers with the workspace exception」替代；正常密码、TOTP、直接 OTP、成功验密后的 OTP、回调、session 和快路径 2FA 的头规则保持，验密失败不再产生回退请求。

## ADDED Requirements

### Requirement: Existing login business requests preserve high-entropy headers with the workspace exception

Registration `existing` business requests SHALL carry all six Chromium high-entropy Client Hints through session acquisition and fast-path 2FA, except `POST /api/accounts/workspace/select`, which MUST omit them. Fetch requests SHALL use `Priority: u=1, i`; OAuth callback hops SHALL use `Priority: u=0, i`, the appropriate Referer, and `Sec-Fetch-User: ?1` on the first hop only. Failed password verification MUST NOT trigger OTP fallback.

#### Scenario: Existing account completes password and TOTP login followed by callback, session, and fast-path 2FA
- **WHEN** the registration `existing` branch completes password and TOTP verification and proceeds through the OAuth callback, session acquisition, and same-session fast-path 2FA
- **THEN** all these business requests carry `Sec-CH-UA-Arch`, `Sec-CH-UA-Bitness`, `Sec-CH-UA-Full-Version`, `Sec-CH-UA-Full-Version-List`, `Sec-CH-UA-Model`, and `Sec-CH-UA-Platform-Version` for the same session profile and the appropriate fetch or navigation priority
- **AND** the first OAuth callback hop carries `Sec-Fetch-User: ?1` and subsequent hops omit it

#### Scenario: Existing account completes supported OTP delivery, validation, and resend
- **WHEN** the registration `existing` branch performs direct email OTP login without password verification, or performs OTP delivery, validation, or resend after successful password verification
- **THEN** each business request carries all six high-entropy Client Hints for the same session profile
- **AND** passwordless delivery retains its trace exclusion and authentication correlation headers

#### Scenario: Failed password verification does not create additional business requests
- **WHEN** password verification fails in the registration `existing` branch
- **THEN** no OTP delivery, resend, validation, workspace selection, callback, session reading, or fast-path 2FA request is issued to recover that failed authentication
- **AND** failure does not change the session fingerprint or the header policy of other consumers
