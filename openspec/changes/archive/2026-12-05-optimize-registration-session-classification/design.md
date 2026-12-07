## Context

结合 [`captures/register-password(全新号).json`](../../../captures/register-password(全新号).json)、[`captures/register-password-2fa(auth侧设过密码).json`](../../../captures/register-password-2fa(auth侧设过密码).json) 与 [`captures/login-password-2fa.json`](../../../captures/login-password-2fa.json) 三份 Chrome 158 原生 HTTP/2 抓包对照（背景见 [proposal.md](proposal.md)，行为契约见 [openai-registration-session-classification spec](specs/openai-registration-session-classification/spec.md)），当前协议注册存在四个可确定的落差：
1. `/oauth/authorize` 302 统一落到 `/email-verification?auth_page=...`，现行 `registration_flow.py` 直接沿用 `get_registration_state()` 按 URL 子串盲判 `new_password` 并调 `user/register`，未调用新版前端的 `GET /api/accounts/client_auth_session_dump` 读服务端 `email_verification_mode`、`login_methods` 与 `passwordless_email_otp_send_pending`；
2. Auth 侧所有相关请求均缺失 `openai-auth-page` 请求头；
3. 落地 `/log-in` 或 `passwordless_login` 时若本地已有 `registration_password` 不会优先尝试 `password/verify`，且尚未兼容 Auth 侧已设密码但未建档的 `post_signup` 续建；同时无密码 OTP 分支缺失 `POST /api/accounts/passwordless/send-otp`；
4. 新号分支在设密前额外发出一次 `GET /create-account/password` 导航请求，既多打一次 HTTP GET，又额外轮换一次 `document_navigation_id`。

此外，经核对 `openspec/specs/`，`openai-oauth-callback-session` 规定 callback 后仅发一次 `/api/auth/session`（不加 dump），`registration-failure-outcome` 规定异常与失败类别映射规则，现有单元测试中 `tests/test_openai_auth_registration_flow.py` 直接测试 `get_registration_state()` 与 `navigate_create_account_password()`、`tests/test_registration_pipeline.py` 测试 `_finalize_registration_session` 与 `existing_profile_unexpected`。本设计需要精准协调这些边界。

## Goals / Non-Goals

**Goals:**
- 在不破坏 `get_registration_state()` 纯同步分类单测与 `navigate_create_account_password()` 导出函数的前提下，在 `registration_flow.py` 编排层接入 `GET /api/accounts/client_auth_session_dump` 实现三态精确分流（`passwordless_signup` 白板新号、`passwordless_login` 老号/半成品 `post_signup` 续建）。
- 在 `BrowserSession` + `openai_auth.py` 实现无泄漏、向后兼容的 `openai-auth-page` 状态跟踪、跳转/响应同步及请求头附加，并新增 `get_auth_session_dump_headers()` 精确对齐抓包中 `client_auth_session_dump` 的头部集合（无 `Content-Type`、`Origin`、`x-access-flow-invocation-id`、`x-openai-document-navigation-id`）。
- 在 `existing` 分支支持基于 `login_methods` / 本地密码的 `password/verify` 优先逻辑、`PasswordRejectedError` 安全回退 OTP、`POST /api/accounts/passwordless/send-otp` 按需发码以及受控的 `post_signup` → `about_you` → `create_account` 续建。
- 移除 `registration_flow.py` 中冗余的 `navigate_create_account_password()` HTTP 请求。

**Non-Goals:**
- 不改造 `account_liveness.py`、`twofa_service.py`、`codex_oauth.py`、`setup_2fa()` 慢路径以及 callback 后的 `/api/auth/session` / 快路径 2FA 链。
- 不补发 `/api/auth/providers`、`/awe/api/v2/rum`、`ab.chatgpt.com` 或在非 `/email-verification` 落地后无条件重放 `client_auth_session_dump`。
- 不在此变更中更改 `get_auth_headers()` 对 W3C trace / Datadog 的生成机制（除明确无 `invocation-id`/`navigation-id` 的 `get_auth_session_dump_headers()` 与 `send_passwordless_otp` 外）。

## Decisions

### 1. 保持 `get_registration_state()` 纯同步语义，在 `registration_flow.py` 接入 `fetch_client_auth_session_dump()`
- **选择**: `get_registration_state(session, landing_url, intent="signup", page_state=None)` 保持现有纯同步解析契约不变；在 `core/openai/auth/openai_auth.py` 新增：
  - `fetch_client_auth_session_dump(session, *, include_high_entropy=False) -> dict`
  - `classify_email_verification_session_dump(dump_data: dict, fallback_url: str = "") -> dict`
  在 `core/openai/register/registration_flow.py` 中，当 `get_registration_state()` 返回 `classification_source == "landing_url"` 且落点包含 `/email-verification` 时，调用一次 `fetch_client_auth_session_dump(session, include_high_entropy=True)` 并交由 `classify_email_verification_session_dump()` 判定最终 `kind` / `step` / `login_methods` / `passwordless_email_otp_send_pending`。
- **原因**: `tests/test_openai_auth_registration_flow.py:561-602` 与 `tests/test_registration_pipeline.py:253-319` 大量直接对 `get_registration_state()` 做纯同步/Mock 断言。将网络探测收口到 `registration_flow.py`（仅命中真实的 `classification_source == "landing_url"` 且落地为 `/email-verification` 时发包），既让真实运行完整走通 dump 判定，又避免无谓破坏纯函数单测。
- **失败边界**: `fetch_client_auth_session_dump()` 遇网络异常直接抛出（按 `registration-failure-outcome` 归 `network` 可整轮重试），遇 HTTP 非 200 调 `_raise_for_account_unusable_response()` + `resp.raise_for_status()`，遇 JSON 解析失败或缺少有效 `email_verification_mode` 抛出 `_RegistrationFailure(..., "classification_probe", "account_state_unknown")`，绝不静默降级为 `new_password` 去盲试 `user/register`。
- **替代方案**: 直接在 `get_registration_state()` 内部发 HTTP GET，或失败时回退猜测 `new_password`。前者破坏纯函数接口与既有单测，后者违背白板精确识别初衷并可能引发 `409` / 废号风险，均放弃。

### 2. `get_auth_session_dump_headers()` 与 `openai-auth-page` 状态管理的向后兼容设计
- **选择**:
  - 在 `BrowserSession.__init__`（`session.py`）新增 `self.auth_page: str = ""`，并提供 `reset_auth_document_navigation_context()`（重置 `auth_page = ""` 并轮换 `document_navigation_id`），同时新增 `get_auth_session_dump_headers(self, referer="https://auth.openai.com/", *, include_high_entropy=False, auth_page=None) -> dict`，构造精确对齐三份 Chrome 158 抓包的头：`Accept: */*`、无 `Content-Type`、无 `Origin`、无 `x-access-flow-invocation-id`、无 `x-openai-document-navigation-id`、`Priority: u=1, i`、6 项高熵 CH、可选 `openai-auth-page`（以及复用会话 `get_trace_context_headers` + `get_datadog_headers` 仅当需要或保持轻量化——注意三份抓包前 2 次首次 dump 均不带 RUM/inv/nav，因此 `get_auth_session_dump_headers()` 不调用 `_attach_auth_rum_headers()`）。
  - 在 `BrowserSession.get_auth_headers(..., auth_page: str | None = None)` 增加可选关键字参数 `auth_page: str | None = None`；仅当 `auth_page` 非空时才设置 `headers["openai-auth-page"] = auth_page`。
  - 在 `openai_auth.py` 维护 `_extract_auth_page(url_or_data)` 与 `_sync_auth_page(session, ...)`：仅当重定向跳 URL 或 JSON `continue_url` 查询参数含非空 `auth_page=` 时更新 `session.auth_page`（若下一步 `continue_url` 不含该参数，例如 `user/register` 返回 `/api/accounts/email-otp/send`，则保留前值直到 `email-otp/send` 302 落到 `/email-verification?auth_page=<ap#2>` 更新）；内部构造 Auth JSON 头时通过 `**({"auth_page": ap} if ap else {})` 仅在非空时传给 `session.get_auth_headers(...)`（或作为兜底若 `session` 未实现 `auth_page` 参数时不影响精简桩）。
- **原因**: 这样 `account_liveness.py`、`twofa_service.py`、`codex_oauth.py`、`setup_2fa()` 与所有既有的精简测试替身在未设置 `session.auth_page` 时请求头 100% 不变；一旦在注册流经过 `/email-verification?auth_page=...` 落地，`ap#1 → ap#2 → ap#3` 全段自动精确更新并透传。
- **替代方案**: 在 `get_auth_headers()` 里无条件读取 `self.auth_page` 且要求所有测试桩接收 `auth_page` 参数。会导致旧测试替身报 `unexpected keyword argument`，放弃。

### 3. `existing` 分支能力判断、`POST /api/accounts/passwordless/send-otp` 与 `post_signup` 续建边界
- **选择**:
  - 在 `openai_auth.py` 新增 `send_passwordless_otp(session, *, header_profile=HeaderProfile.STANDARD, include_high_entropy=False) -> dict`：先按 `flow="authorize_continue"`（`consume_so=False`）取得 Sentinel 主 token，再构造 `Accept: */*`、无 `Content-Type`（`content_type=None`）、`Origin: https://auth.openai.com`、`Referer: https://auth.openai.com/`、6 项高熵 CH、`Priority: u=1, i`、`x-access-flow-invocation-id`、`x-openai-document-navigation-id`、`openai-auth-page`（来自 `session.auth_page`），发空 body `POST https://auth.openai.com/api/accounts/passwordless/send-otp`，并同步响应中的 `continue_url`/`auth_page`、`page` 与 `oai-client-auth-session`。
  - 在 `registration_flow.py` 中处理 `kind == "existing"` 分支：
    1. 确定是否具备密码登录资格：查看 `state.get("login_methods")`（若来自 `client_auth_session_dump`）以及本地 `credentials.get("registration_password")`。若本地有密码，且（`login_methods` 显式含 `"password"`，或未提供 `login_methods` —— 例如直接 `/log-in*` 或传统 `authorize/continue` 落点）→ **优先设入密码验证路径**，直接调用 `verify_login_password(session, password, header_profile=HeaderProfile.STANDARD, include_high_entropy=True)`（即使原始 `step` 是 `"otp"` 如 `/log-in` 或 `passwordless_login`），**不先发送 `passwordless/send-otp` / `send_email_otp`**。
    2. 若 `verify_login_password()` 抛 `PasswordRejectedError`，则回退 OTP 路径；若明确因 `login_methods` 不含 `"password"` 或本地无密码跳过密码校验，也进入 OTP 路径。
    3. OTP 发码策略：进入 `step == "otp"` 前若尚未发码（`otp_delivery_required` 为真或 `passwordless_email_otp_send_pending` 为真）：
       - 当 `state.get("passwordless_email_otp_send_pending")` 为真（即来自新版 `client_auth_session_dump` 的 `passwordless_login`）→ 调用 `send_passwordless_otp(session, include_high_entropy=True)`；
       - 否则（例如 `/log-in` 落点或传统 fallback）保持既有 `send_email_otp()` / `request_login_otp()`；
       - 验码失败重试仍复用既有 `request_login_otp(..., resend=True, include_high_entropy=True)`。
    4. **`post_signup` 半成品防冲突守卫**：跟踪局部布尔标记 `post_signup_onboarding = False`；仅当 `verify_login_password()` 或其后续 `email-otp/validate` 响应的 `email_verification_mode` 显式为 `"post_signup"` / `"onboarding"`（且本地数据库尚未有完成态 `access_token` 或明确处于未建档态）时才将 `post_signup_onboarding` 设为 `True`。进入 `step == "profile"` 时：只有 `kind != "existing" or post_signup_onboarding` 才允许执行 `create_account()`；否则继续抛出 `existing_profile_unexpected`。
- **原因**: 既完美覆盖三份 Chrome 158 抓包中的每一种分支（全新白板号、`passwordless_login` 半成品 `post_signup` 续建、`passwordless_login` 老号直接强密码+TOTP、无密码老号 `passwordless/send-otp`），又 100% 守住“完整已有账号不得误触发 `create_account` 覆盖资料”的安全红线（如 `test_existing_profile_transition_is_rejected_without_modification`）。

### 4. 移除 `registration_flow.py` 中新号设密前的 `navigate_create_account_password()` 调用
- **选择**: 移除 `registration_flow.py:511` 在 `if kind in ("new_password", "new_passwordless"):` 下调用的 `navigate_create_account_password(session, registration_landing_url, include_high_entropy=True)`（保留 `import` 清理与否视是否有他用，但在 `openai_auth.py` 完整保留 `navigate_create_account_password()` 供独立测试与兼容调用方使用）。同时因为 `user/register` 本身已固定传 `referer="https://auth.openai.com/"`，且在 `register-password(全新号).json` 中浏览器切密码视图后直接复用了 `/email-verification` 落地时的 `document_navigation_id` 与 `ap#1`，移除该 GET 后协议链与最新抓包完全对齐。
- **风险应对**: 若少数场景（例如未来服务端在特定 `/create-account` 分支需要）再出现差异，函数仍在 `openai_auth.py` 保留，可按需要条件性恢复。

## Risks / Trade-offs

- **[Risk] 新增 `client_auth_session_dump` 失败会阻塞 `/email-verification` 落点** → 按决策 1 遵循 `registration-failure-outcome` 分类：网络抖动/超时/CF 403 归 `network` 可在账号创建前整轮自动重试；非预期 HTTP 错误或无效状态不瞎猜直接中止，避免误把已有号送进 `user/register`。
- **[Risk] 既有测试中 `get_registration_state` 贴 `/email-verification` 桩的兼容性** → `tests/test_registration_pipeline.py` 中 `_pipeline` 默认构造 `continue_url="https://auth.openai.com/create-account/password"`（且不带 `"classification_source": "landing_url"`），部分测试补丁 `get_registration_state` 返回 `email-verification` 亦无 `"classification_source": "landing_url"`；因此以 `state.get("classification_source") == "landing_url" and "/email-verification" in ...` 作为触发 `fetch_client_auth_session_dump` 的精确条件，确保既有模拟桩不会意外多发网络请求，同时为真实 `follow_authorize -> get_registration_state` 路径补充完整端到端单测。
- **[Risk] 未在真实生产站点跑 live smoke** → 本变更是基于三份完整 Chrome 158 抓包的静态协议与源码对照，交付后需通过全量单元测试验证本地契约；真实线上风控效果仍需实测确认。
