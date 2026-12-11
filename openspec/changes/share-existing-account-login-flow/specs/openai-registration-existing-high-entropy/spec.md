# Spec Delta

## MODIFIED Requirements

### Requirement: Existing-branch business requests in registration flow carry full high-entropy Client Hints

All registration business requests from `existing` account routing through session acquisition and same-session fast-path 2FA SHALL carry the six Chromium high-entropy Client Hints (`Sec-CH-UA-Arch`, `Sec-CH-UA-Bitness`, `Sec-CH-UA-Full-Version`, `Sec-CH-UA-Full-Version-List`, `Sec-CH-UA-Model`, `Sec-CH-UA-Platform-Version`). This includes password verification, email OTP delivery, fallback, verification and resend, login TOTP verification, workspace selection, OAuth callback redirect hops, session reading, and fast-path 2FA requests.

Business fetch requests, including workspace selection and `GET /api/auth/session`, SHALL preserve `HeaderProfile.STANDARD` priority (`Priority: u=1, i`). The OAuth callback and its redirect hops SHALL preserve document navigation priority (`Priority: u=0, i`), the appropriate Referer, and user activation on the first hop only.

#### Scenario: Existing account completes password and TOTP login followed by callback, session, and fast-path 2FA
- **WHEN** the registration `existing` branch completes password and TOTP verification and proceeds through the OAuth callback, session acquisition, and same-session fast-path 2FA
- **THEN** all these business requests carry the six high-entropy Client Hints for the same session profile and the appropriate fetch or navigation priority
- **AND** the first OAuth callback hop carries user activation and subsequent hops omit it

#### Scenario: Existing account completes OTP delivery, fallback, validation, and resend
- **WHEN** the registration `existing` branch performs email OTP delivery, passwordless OTP fallback, validation, or resend
- **THEN** each business request carries all six high-entropy Client Hints for the same session profile

### Requirement: Isolation of shared auth helpers and non-registration consumers

Shared login steps SHALL use the calling entry point's header policy. Shared auth and MFA helpers SHALL default `include_high_entropy` to `False` and MUST omit the keyword when calling `session.get_auth_headers(...)` with high entropy disabled. Slow-path 2FA SHALL keep its header profiles and omit high-entropy Client Hints. Account liveness and standalone 2FA SHALL retain their header defaults.

#### Scenario: Default and shared callers retain backward-compatible header and stub behavior
- **WHEN** a caller uses a shared helper with high entropy disabled and its own header profile
- **THEN** the helper preserves that profile and calls the session header builder without the `include_high_entropy` keyword

#### Scenario: Slow-path 2FA and account maintenance services remain unchanged
- **WHEN** slow-path 2FA or account maintenance runs
- **THEN** its business requests use that entry point's existing header profiles and high-entropy defaults

#### Scenario: The two entry points reach the same workspace transition
- **WHEN** a registration `existing` login and a slow-path 2FA reauthentication each select a personal workspace and finish the callback and session stages
- **THEN** the registration business requests carry the six high-entropy Client Hints and the slow-path 2FA business requests omit them
- **AND** any Sentinel `/req` requests in either flow omit high-entropy Client Hints
