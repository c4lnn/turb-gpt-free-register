## Why

基于最新三份 Chrome 158 原生 HTTP/2 抓包对照——纯白板新号 [`captures/register-password(全新号).json`](../../../captures/register-password(全新号).json)、Auth 侧已设密码未建完资料的 [`captures/register-password-2fa(auth侧设过密码).json`](../../../captures/register-password-2fa(auth侧设过密码).json) 以及完整已有账号 [`captures/login-password-2fa.json`](../../../captures/login-password-2fa.json)——OpenAI 当前在 `/oauth/authorize` 302 后均直接落到 `/email-verification?auth_page=...`，前端随后立即调用 `GET /api/accounts/client_auth_session_dump` 读取服务端权威状态（`email_verification_mode`、`login_methods`、`passwordless_email_otp_send_pending`）并在后续所有 Auth 请求携带逐跳更新的 `openai-auth-page` 请求头；同时，浏览器在纯白板新号路径并不发起 HTTP `GET /create-account/password`。而当前 `core/openai/register/registration_flow.py` 仅凭落地 URL 子串在 `/email-verification` 盲判 `new_password`、未接入 `client_auth_session_dump` / `passwordless/send-otp`、缺失 `openai-auth-page`、且多发一次不必要的 `GET /create-account/password`，导致白板号、半成品续建与已有账号强密码/OTP 登录在入口分流和请求形态上与抓包存在偏差。

## What Changes

- **以 `GET /api/accounts/client_auth_session_dump` 精确分流 `/email-verification` 落点，保留明确落点快速路由**：
  - `/oauth/authorize` 302 落到 `/create-account*` 或 `/about-you` 时仍直接归为白板新号 `new_password`；落到 `/log-in*` 时直接归为 `existing`。
  - 当在 `registration_flow.py` 中落到 `/email-verification`（`classification_source == "landing_url"`）时，调用新增的 `GET /api/accounts/client_auth_session_dump` 原语（带 `openai-auth-page`、6 项高熵 Client Hints、`Priority: u=1, i`、`Accept: */*`，不带 `Content-Type`/`Origin`/`x-access-flow-invocation-id`/`x-openai-document-navigation-id`）读取服务端 `client_auth_session`：
    - `email_verification_mode == "passwordless_signup"`（通常伴随 `signup_mode="email_signup"`、`passwordless_signup_from_default_redirect=True`、无 `login_methods`）→ 确定为纯白板新号（`new_password`），继续走 `POST /api/accounts/user/register`（无 SO）→ `GET /api/accounts/email-otp/send`（`Sec-Fetch-User: ?1`）→ `POST /api/accounts/email-otp/validate`（按需带 SO）→ `POST /api/accounts/create_account`（按需带 SO）→ callback/session。
    - `email_verification_mode == "passwordless_login"` → 确定为非白板号（`existing`）：记录 `login_methods`、`passwordless_email_otp_send_pending` 等能力状态；若 `login_methods` 包含 `{"type": "password"}` 且本地库存在 `registration_password`，优先走 `verify_login_password()`（跳过前置 `passwordless/send-otp`，若被 `PasswordRejectedError` 拒后再回退 OTP）；若无 `password` 能力或无本地密码，则进入已有账号 OTP 登录（当 `passwordless_email_otp_send_pending=True` 时支持通过新增的 `POST /api/accounts/passwordless/send-otp` 发码，否则沿用既有 `send_email_otp` / `request_login_otp`）。
  - 针对落到 `/log-in` 且 `otp_delivery_required=True` 的 `existing` 场景，同样支持在本地存有 `registration_password` 时优先尝试 `verify_login_password()`，明确拒密后再转 OTP 发码与验证。
  - 支持 Auth 侧已设密码但尚未 `create_account` 的 `post_signup` 续建路径（如 `register-password-2fa(auth侧设过密码).json`）：仅当 `verify_login_password()` 显式返回 `email_verification_mode` 为 `"post_signup"` / `"onboarding"` 且允许建档时，完成 OTP 后允许推进 `about_you` → `create_account`；完整已有账号遇到意外 `profile` 仍保持 `existing_profile_unexpected` 中止边界。
- **全链路同步与透传 `openai-auth-page` 请求头**：
  - 在 `BrowserSession` 上维护随文档上下文重置的 `auth_page` 状态，并由重定向落点（`Location` / 最终 URL 的 `auth_page` query）及 Auth JSON 响应（`continue_url` query 等）自动提取更新。
  - 当会话存在非空 `auth_page` 时，在 `client_auth_session_dump` 与注册/登录链 Auth 接口（`passwordless/send-otp`、`user/register`、`password/verify`、`email-otp/validate`、`email-otp/resend`、`create_account`、`mfa/issue_challenge`、`mfa/verify`、`authorize/continue`、`workspace/select`）自动携带 `openai-auth-page` 请求头；未触发该上下文的共享消费者与最小测试替身保持完全兼容不变。
- **移除 `registration_flow.py` 中多余的 `GET /create-account/password` HTTP 请求**：
  - 新号 `new_password` / `new_passwordless` 在注册主流程中不再无条件发起 `navigate_create_account_password()` 文档 GET 与额外 `document_navigation_id` 轮换，直接由当前页面提交 `POST /api/accounts/user/register`（`openai_auth.navigate_create_account_password()` 原语保留供独立调用方/单测使用）。
- **保持既有边界与隔离**：
  - 不改变 `get_registration_state()` 作为纯同步 URL/state 分类器的既有调用契约，不改变 `openai-oauth-callback-session` 规定的一次 `/api/auth/session`（不向回调后阶段追加 `client_auth_session_dump`），不修改 `account_liveness.py`、`twofa_service.py`、`codex_oauth.py`、慢路径 `setup_2fa()`、Sentinel `/req` 零高熵与 6 项高熵 CH/`Priority` 策略。

## Capabilities

### New Capabilities
- `openai-registration-session-classification`: 规范注册入口基于 `GET /api/accounts/client_auth_session_dump` 对 `/email-verification` 落点进行白板新号 / 半成品续建 / 已有账号分类、`openai-auth-page` 逐跳提取与头传递、已有账号密码优先与 `POST /api/accounts/passwordless/send-otp` 按需发码，以及移除新号设密前的冗余 `GET /create-account/password` 请求。

### Modified Capabilities
<!-- 经核对 openspec/specs/ 下现有归档规约（account-password-management、account-totp-management、openai-auth-handshake-error-handling、openai-oauth-callback-session、registration-failure-outcome、transport-handshake-retry），本变更不修改其中任何现有 requirement；callback 后不追加 dump、失败分类继续遵循 registration-failure-outcome 规范。 -->

## Impact

- `core/openai/transport/session.py`：`BrowserSession` 增加 `auth_page` 状态、`reset_auth_document_navigation_context()`、`get_auth_session_dump_headers()` 以及可选 `auth_page` 传递能力（默认行为向后兼容）。
- `core/openai/auth/openai_auth.py`：新增 `auth_page` 提取/同步、请求头附加、以及 `fetch_client_auth_session_dump()`、`classify_email_verification_session_dump()`、`send_passwordless_otp()` 原语；在重定向/Auth 步骤同步更新 `auth_page` 并传递 `openai-auth-page`。
- `core/openai/register/registration_flow.py`：在 `/email-verification` 落地后接入 `client_auth_session_dump` 精准分类；为 `existing` 场景接入密码优先（基于 `login_methods` / 本地凭据）与 `post_signup` 续建、`passwordless/send-otp` 按需发码；移除 `navigate_create_account_password()` 调用；保留 `existing_profile_unexpected` 防误改与失败分类边界。
- `tests/`：扩展与更新 [tests/test_session_navigation_headers.py](file:///D:/code/turb-gpt-free-register/tests/test_session_navigation_headers.py)、[tests/test_openai_auth_registration_flow.py](file:///D:/code/turb-gpt-free-register/tests/test_openai_auth_registration_flow.py)、[tests/test_registration_pipeline.py](file:///D:/code/turb-gpt-free-register/tests/test_registration_pipeline.py) 与 [tests/test_registration_failure.py](file:///D:/code/turb-gpt-free-register/tests/test_registration_failure.py)，验证纯白板新号、半成品 `post_signup` 续建、老号强密码+2FA、老号无密码 OTP 与 `openai-auth-page`/dump 头隔离边界。
- `doc/`：实施阶段同步更新相关流程对照文档说明（在 `tasks.md` 纳入规划）。
