# Proposal

## Why

真实 Chrome 158 原生线级抓包 [`captures/login-password-2fa.json`](../../../captures/login-password-2fa.json)（从 `chatgpt.com/auth/login_with?screen_hint=login_or_signup` 登录已有账号至 ChatGPT 首页初始化，201 条 HTTP/2 发送记录中除 Sentinel、遥测与 Cloudflare challenge-platform 外全部携带六项高熵 Client Hints）以及既有 `captures/saz/login-password-totp-403.saz` / `captures/saz/2fa.saz` 均证实：浏览器在命中已有账号（`existing`）后并不会中途撤销高熵 Client Hints。而当前 `core/openai/register/registration_flow.py` 在分类前的正式 `CSRF`、`signin`、`authorize` 与 `authorize_continue` 探测阶段均已发送高熵 Client Hints，一旦分类落入 `kind == "existing"`，随后的邮箱 OTP、密码验证、TOTP 验证、OAuth 回调、`/api/auth/session` 以及注册同会话快路径 2FA 却全部切回 `False`（低熵），造成同一会话中途指纹断层。本次变更先将 `registration_flow.py` 中 `existing` 分支整段业务请求的高熵 Client Hints 与前序步骤及新号分支拉齐。

## What Changes

- **为登录密码与 TOTP 验证原语增加默认关闭的高熵开关**：在 `core/openai/auth/openai_auth.py` 为 `verify_login_password()`、`verify_login_totp()`、`_mfa_issue_challenge()` 与 `_mfa_verify()` 增加可选关键字参数 `include_high_entropy: bool = False`；仅在显式开启时向 `session.get_auth_headers(...)` 透传 `include_high_entropy=True`，`request_sentinel_token()` 继续通过 `get_sentinel_headers()` 保持不发高熵 Client Hints，且保持 `HeaderProfile.STANDARD`（保留 `Priority: u=1, i`，与 `captures/login-password-2fa.json` 中 HTTP/2 报文一致）。
- **将 `registration_flow.py` 中 `existing` 分支全段业务请求拉齐为高熵 Client Hints**：
  - `send_email_otp(..., include_high_entropy=True)`
  - `verify_login_password(..., header_profile=HeaderProfile.STANDARD, include_high_entropy=True)`
  - `request_login_otp(..., include_high_entropy=True)`（覆盖密码拒绝回退、缺少密码回退以及 `email-otp/send` 投递分支）
  - `_validate_registration_otp(..., include_high_entropy=True)`（同步作用于 `validate_email_otp` 与失败重试时的 `request_login_otp(..., resend=True)`）
  - `verify_login_totp(..., header_profile=HeaderProfile.STANDARD, include_high_entropy=True)`
  - `_finalize_registration_session(..., include_high_entropy=True)`（严格保留 `existing` 的 `callback_referer` 与 `callback_user_initiated=True` 语义不变）
  - 注册快路径 2FA：`get_mfa_enabled(..., include_high_entropy=True)` 与 `_setup_registration_totp(..., include_high_entropy=True)` → `setup_2fa_inline(..., include_high_entropy=True)`（其内部慢路径回退 `setup_2fa()` 新建会话边界维持不变）。
- **隔离共享消费者与非高熵/非目标边界**：
  - `core/openai/account/account_liveness.py`、`core/openai/account/twofa_service.py`、`setup_2fa()` 慢路径以及 Sentinel `/req`（`get_sentinel_headers()`）保持各自既有策略不变。
  - 不在本变更中引入 `openai-auth-page`、改变 `HeaderProfile.STANDARD` 的 `Priority` 行为、修改 `follow_oauth_callback()` 的 `Sec-Fetch-User` 逐跳规则或改造 `setup_2fa()` 慢路径重认证。
- **同步文档与关联变更口径**：同步更新 `doc/registration-2fa-flow-summary.md` 与尚未归档的 `openspec/changes/align-registration-2fa-fast-path-headers/` 规范表述（若先归档前者，则在实施任务中一并更新主规约或保持描述一致），消除关于 `existing` 分支快路径 2FA 是否传高熵的口径冲突。

## Capabilities

### New Capabilities

- `openai-registration-existing-high-entropy`: 规范注册入口命中 `existing` 分支后，从登录发码、密码/OTP/TOTP 校验到 OAuth 回调、`/api/auth/session` 及同会话快路径 2FA 全段延续六项高熵 Client Hints（Sentinel `/req` 与共享消费者除外）的请求头契约。

### Modified Capabilities
<!-- 当前 openspec/specs/ 中尚无该分支的独立规约；同仓未归档的 align-registration-2fa-fast-path-headers 将在 tasks.md 中同步口径或按归档顺序更新 -->

## Impact

- `core/openai/auth/openai_auth.py`：`verify_login_password()`、`_mfa_issue_challenge()`、`_mfa_verify()` 与 `verify_login_totp()` 增加默认关闭的 `include_high_entropy: bool = False`。
- `core/openai/register/registration_flow.py`：`run_registration()` / `_run_registration_round()` 中 `existing` 分支全段及后续 `_validate_registration_otp()`、`_finalize_registration_session()`、快路径 2FA 统一显式传 `include_high_entropy=True`。
- `doc/registration-2fa-flow-summary.md`（及待归档的 `openspec/changes/align-registration-2fa-fast-path-headers/` 口径对齐）：同步说明注册入口 `existing` 分支快路径 2FA 已统一延续高熵 Client Hints，而 `setup_2fa()` 独立补绑/慢路径仍维持 `False`。
- `tests/`：更新 `tests/test_registration_pipeline.py` 中对应 `existing` 断言并补充全段（`send_email_otp`、`verify_login_password`、`request_login_otp`、`validate_email_otp`、`verify_login_totp`、回调/session、快路径 2FA）验证，在 `tests/test_openai_auth_registration_flow.py` 验证 `verify_login_password` / `verify_login_totp` 的高熵透传与 Sentinel `/req` 零高熵隔离，并回归验证 `tests/test_account_liveness.py`。
