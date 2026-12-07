## Context

在 `captures/login-password-2fa.json`（Chrome `158.0.8127.37`，`HTTP2_SESSION_SEND_HEADERS` 全量捕获）分析之前，基于历史 `login-password-totp-403.saz` 与当时尚未重抓的判断，`core/openai/register/registration_flow.py` 在多处对 `kind == "existing"` 分支关闭了高熵 Client Hints：
- `send_email_otp`、`verify_login_password`、`request_login_otp` 未传 `include_high_entropy=True`；
- `_validate_registration_otp`、`verify_login_totp` 未开启高熵；
- `_finalize_registration_session` 传 `include_high_entropy=(kind != "existing")`；
- 快路径 2FA 显式使用 `fast_2fa_high_entropy = kind != "existing"`。

而 `captures/login-password-2fa.json` 实测证明：从注册/登录入口进入已有账号分支（`login_with?screen_hint=login_or_signup` -> `providers` -> `csrf` -> `signin/openai` -> `authorize` -> `passwordless/send-otp` -> `password/verify` -> `mfa/issue_challenge` -> `mfa/verify` -> `callback` -> `chatgpt.com/` -> `/backend-api/*`），Chrome 在**全部业务请求**（含已有账号登录密码/OTP/TOTP/回调/session）上均同时携带全部 6 项高熵 Client Hints 与 HTTP/2 `priority: u=1, i`；仅 `sentinel.openai.com`（`frame.html`、`sdk.js`、8 次 `/req`）与遥测请求不携带高熵 Client Hints。

同时，`openspec/changes/align-registration-2fa-fast-path-headers/` 尚处于未归档状态，其规格与 `doc/registration-2fa-flow-summary.md` 中仍记录“注册内 `existing` 分支快路径 2FA 保持 `include_high_entropy=False`”。本变更将 `registration_flow.py` 中 `existing` 分支的全段业务请求与快路径 2FA 拉齐高熵 Client Hints，并同步修正相关文档与未归档规格中的冲突表述。

## Goals / Non-Goals

**Goals:**
- 使 `core/openai/register/registration_flow.py` 中 `kind == "existing"` 分支的全部认证、OTP、密码、TOTP、OAuth 回调、`/api/auth/session` 及快路径 2FA（`get_mfa_enabled`、`setup_2fa_inline`）请求显式开启 `include_high_entropy=True`。
- 在 `core/openai/auth/openai_auth.py` 中为 `verify_login_password`、`_mfa_issue_challenge`、`_mfa_verify`、`verify_login_totp` 增加与 `header_profile` 正交的可选参数 `include_high_entropy: bool = False`。
- 保持 Sentinel `/req`、共享登录/MFA 消费者（`account_liveness.py`、`twofa_service.py`）与慢路径 `setup_2fa()` 行为不变，并保持与最小 session 测试替身的向后兼容。
- 同步更新单元测试、`doc/registration-2fa-flow-summary.md` 以及未归档的 `align-registration-2fa-fast-path-headers` 描述。

**Non-Goals:**
- 不修改 `HeaderProfile.PASSWORD_TOTP_LOGIN` 或 `core/openai/account/account_liveness.py` 中的重登录策略。
- 不改变 `HeaderProfile.STANDARD` 下的 `Priority: u=1, i` 与 `Sec-Fetch-User` 生成规则，也不为 Sentinel `/req` 开启高熵 Client Hints。
- 不修改 `existing` 分支的 OAuth callback 参数语义（保留 `callback_referer` 与 `callback_user_initiated=True`）。
- 不在本变更中审计或改造正式 CSRF 之前的独立入口预热链路。

## Decisions

### 1. 采用正交参数 `include_high_entropy: bool = False`，而非切换 `HeaderProfile.PASSWORD_TOTP_LOGIN`
- **选择**: `verify_login_password`、`_mfa_issue_challenge`、`_mfa_verify`、`verify_login_totp` 保留 `header_profile: HeaderProfile = HeaderProfile.STANDARD`，新增独立关键字参数 `include_high_entropy: bool = False`；`registration_flow.py` 继续传 `header_profile=HeaderProfile.STANDARD, include_high_entropy=True`。
- **原因**: `BrowserSession.get_auth_headers()` 已支持 `self._attach_high_entropy_client_hints(headers, include_high_entropy or target_login)`（`session.py:829`），高熵与 `HeaderProfile` 原本就可独立组合；而 `HeaderProfile.PASSWORD_TOTP_LOGIN` 会去掉 `Priority` 和 `Sec-Fetch-User`（源自 HTTP/1.1 Fiddler 捕获）。`captures/login-password-2fa.json` 显示 HTTP/2 下 `password/verify`、`mfa/issue_challenge`、`mfa/verify` 同时携带 `priority: u=1, i` 与 6 项高熵 Client Hints。若改传 `PASSWORD_TOTP_LOGIN`，反而会丢失 `Priority`。
- **替代方案**: 在 `registration_flow.py` 中切换为 `HeaderProfile.PASSWORD_TOTP_LOGIN`。因会错误丢弃 `Priority` 并在 `account_liveness` 与 `registration_flow` 间制造语义耦合而放弃。

### 2. 仅在 `include_high_entropy=True` 时向 `session.get_auth_headers()` 转发该关键字参数
- **选择**: 在 `verify_login_password`、`_mfa_issue_challenge`、`_mfa_verify` 内部构造 `headers = session.get_auth_headers(..., **({"include_high_entropy": True} if include_high_entropy else {}))`（与 `setup_2fa_inline` 保持一致模式）。
- **原因**: `tests/test_account_liveness.py` 中的 `ReauthSession` 等测试替身只定义了 `def get_auth_headers(self, referer="")`，未接收 `include_high_entropy` 参数。选择性传参可在默认 `include_high_entropy=False` 时保持 100% 向后兼容，同时在 `include_high_entropy=True` 时明确触发真实 `BrowserSession` 的 6 项高熵附加及非 Chromium 校验。

### 3. `registration_flow.py` 中 `existing` 全段与快路径 2FA 统一开启高熵，并保持 Sentinel 隔离
- **选择**:
  - `send_email_otp(..., include_high_entropy=True)`
  - `verify_login_password(..., header_profile=HeaderProfile.STANDARD, include_high_entropy=True)`
  - `request_login_otp(..., include_high_entropy=True)`（覆盖 `PasswordRejectedError` 回退、无密码分支以及 `email-otp/send` 续跑）
  - `_validate_registration_otp(..., include_high_entropy=True)`（同步覆写 `existing` 下的 `validate_email_otp` 与 `resend`）
  - `verify_login_totp(..., header_profile=HeaderProfile.STANDARD, include_high_entropy=True)`
  - `_finalize_registration_session(..., include_high_entropy=True)`（保留 `callback_referer` 与 `callback_user_initiated=(kind == "existing")`）
  - `fast_2fa_high_entropy = True`（移除 `kind != "existing"` 条件）
- **原因**: 真实 Chrome 抓包表明从登录入口开始直到 `chatgpt.com/` 会话建立均为同一套带高熵上下文的导航与业务请求链；而 Sentinel `/req` 通过 `request_sentinel_token(session, flow, header_profile=header_profile)` 调用 `session.get_sentinel_headers(...)`，不接收 `include_high_entropy`，自然维持低熵。

### 4. 与未归档 sibling change `align-registration-2fa-fast-path-headers` 的协调方式
- **选择**: 因为 `align-registration-2fa-fast-path-headers` 尚未归档（`openspec/specs/openai-registration-2fa-headers/spec.md` 不存在），本变更使用新能力文件 `specs/openai-registration-existing-high-entropy/spec.md` 独立定义新需求；同时在 `tasks.md` 中安排显式任务，同步更新 `doc/registration-2fa-flow-summary.md` 以及调整未归档 `align-registration-2fa-fast-path-headers` 中关于“`existing` 分支快路径 2FA 不携带高熵”的过时表述，避免后续连续归档时出现规格矛盾。

## Risks / Trade-offs

- **既有单测精确参数断言失效** -> `tests/test_registration_pipeline.py`（如 `:606`、`:701`、`:730`、`:760`、`:1204`）中存在 `assert_called_once_with(...)` 与 `("existing", "otp", False)` 参数化断言。实装本变更时必须同步更新这些测试期望；本 `tasks.md` 已明确列出。
- **非 Chromium 指纹配置立即报错** -> 当 `existing` 分支使用非 Chromium UA 或缺少高熵字段时，会在首个携带 `include_high_entropy=True` 的业务请求上抛出 `ValueError`。这是符合项目指纹校验契约的 fail-fast 行为。
- **仅基于抓包与代码对照，未覆写真实网络运行验证** -> 实施后通过完整 pytest 回归与请求头构造测试覆盖协议契约；实际线上风控表现仍受代理/IP/账号环境等多因素影响。
