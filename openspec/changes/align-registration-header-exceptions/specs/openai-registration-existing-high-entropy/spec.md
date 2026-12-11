# Spec Delta

## MODIFIED Requirements

### Requirement: Existing-branch business requests in registration flow carry full high-entropy Client Hints

All registration business requests from `existing` account routing through session acquisition and same-session fast-path 2FA SHALL carry the six Chromium high-entropy Client Hints (`Sec-CH-UA-Arch`, `Sec-CH-UA-Bitness`, `Sec-CH-UA-Full-Version`, `Sec-CH-UA-Full-Version-List`, `Sec-CH-UA-Model`, `Sec-CH-UA-Platform-Version`), except `POST /api/accounts/workspace/select`, which MUST omit all six. The high-entropy rule continues to cover password verification, email OTP delivery, fallback, verification and resend, login TOTP verification, OAuth callback redirect hops, session reading, and fast-path 2FA requests.

Business fetch requests, including workspace selection and `GET /api/auth/session`, SHALL preserve `HeaderProfile.STANDARD` priority (`Priority: u=1, i`). The OAuth callback and its redirect hops SHALL preserve document navigation priority (`Priority: u=0, i`), the appropriate Referer, and `Sec-Fetch-User: ?1` on the first hop only for the `existing` entry point.

#### Scenario: Existing account completes password and TOTP login followed by callback, session, and fast-path 2FA
- **WHEN** the registration `existing` branch completes password and TOTP verification and proceeds through the OAuth callback, session acquisition, and same-session fast-path 2FA
- **THEN** all these business requests carry the six high-entropy Client Hints for the same session profile and the appropriate fetch or navigation priority
- **AND** the first OAuth callback hop carries `Sec-Fetch-User: ?1` and subsequent hops omit it

#### Scenario: Existing account completes OTP delivery, fallback, validation, and resend
- **WHEN** the registration `existing` branch performs email OTP delivery, passwordless OTP fallback, validation, or resend
- **THEN** each business request carries all six high-entropy Client Hints for the same session profile

### Requirement: Isolation of shared auth helpers and non-registration consumers

Shared login steps SHALL use the calling entry point's header policy, subject to the endpoint-specific workspace selection exception. Shared auth and MFA helpers with a configurable high-entropy option SHALL default `include_high_entropy` to `False` and MUST omit the keyword when calling `session.get_auth_headers(...)` with high entropy disabled. Slow-path 2FA SHALL keep its header profiles and omit high-entropy Client Hints. Account liveness and standalone 2FA SHALL retain their header defaults outside the workspace selection exception.

#### Scenario: Default and shared callers retain backward-compatible header and stub behavior
- **WHEN** a caller uses a shared helper with high entropy disabled and its own header profile
- **THEN** the helper preserves that profile and calls the session header builder without the `include_high_entropy` keyword

#### Scenario: Slow-path 2FA and account maintenance services remain unchanged
- **WHEN** slow-path 2FA or account maintenance runs
- **THEN** its business requests outside workspace selection use that entry point's existing header profiles and high-entropy defaults
- **AND** workspace selection follows the endpoint-specific low-entropy rule

#### Scenario: The two entry points reach the same workspace transition
- **WHEN** a registration `existing` login and a slow-path 2FA reauthentication each select a personal workspace and finish the callback and session stages
- **THEN** both workspace selection requests omit all six high-entropy Client Hints
- **AND** subsequent registration callback and session requests carry the six high-entropy Client Hints, while slow-path 2FA callback and session requests omit them
- **AND** any Sentinel `/req` requests in either flow omit high-entropy Client Hints

## ADDED Requirements

### Requirement: Workspace selection uses low-entropy Client Hints without changing the session profile

Every `POST /api/accounts/workspace/select` request MUST omit the six high-entropy Client Hints, including direct selection, callback selection and account-creation fallback. The request SHALL retain the current session's applicable low-entropy hints, UA, language, cookies and authentication context. Selection MUST NOT change the session profile or the header policy of subsequent requests.

#### Scenario: Structured personal selection retains the current authentication context
- **WHEN** an existing-account login selects the unique personal workspace supplied by an authentication response
- **THEN** its selection request includes the current Chromium profile's `Sec-CH-UA`, `Sec-CH-UA-Mobile` and `Sec-CH-UA-Platform`, but none of the six high-entropy fields
- **AND** the request retains its Origin, Referer, fetch metadata, priority, nonempty `openai-auth-page`, document navigation ID, request-scoped invocation ID and required Sentinel credentials

#### Scenario: Callback and account-creation fallback use the same exception
- **WHEN** a callback reaches a workspace page, or account creation requires workspace selection to obtain a continuation URL
- **THEN** the selection POST omits all six high-entropy fields regardless of whether surrounding navigation uses high entropy
- **AND** personal-candidate validation and generic workspace-ID extraction retain their respective existing rules

#### Scenario: Selection does not disable high entropy for later registration requests
- **WHEN** registration selects a workspace and continues to the OAuth callback and session reading in the same session
- **THEN** the selection POST has no high-entropy fields, while subsequent callback and session requests carry all six from the unchanged profile

#### Scenario: Low-entropy selection does not require unused high-entropy fields
- **WHEN** workspace selection uses a session whose profile lacks high-entropy values
- **THEN** selection does not synthesize those values or fail solely because they are absent, and only sends low-entropy hints supported by that profile
- **AND** later requests that explicitly require high entropy retain their existing completeness validation
