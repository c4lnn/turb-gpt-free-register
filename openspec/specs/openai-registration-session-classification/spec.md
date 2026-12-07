# openai-registration-session-classification Specification

## Purpose

定义基于 `GET /api/accounts/client_auth_session_dump` 的 `/email-verification` 落点注册入口分类契约、逐跳 `openai-auth-page` 状态同步与请求头透传、已有账号密码优先路由（含 `post_signup` 续建与 `POST /api/accounts/passwordless/send-otp` 按需发码），以及移除新号设密阶段冗余 `GET /create-account/password` 导航请求的规范。

## Requirements

### Requirement: 注册入口基于明确落点快速路径与 client_auth_session_dump 分类 /email-verification
在 `/oauth/authorize` 完成跳转后，注册编排 SHALL 保留明确落地 URL 的快速分类路径（`/create-account*` 与 `/about-you` 归为 `new_password`；`/log-in*` 归为 `existing`），同时保持纯同步 URL/state 分类器 `get_registration_state()` 无副作用（不发起网络 I/O）。当 `/oauth/authorize` 在注册编排中实际落到 `/email-verification`（`classification_source == "landing_url"`）时，系统 SHALL 调用 `GET https://auth.openai.com/api/accounts/client_auth_session_dump`（请求头 MUST 包含 `Accept: */*`、`Priority: u=1, i`、当前画像全部六项高熵 Client Hints 以及非空时的 `openai-auth-page`；MUST NOT 携带 `Content-Type`、`Origin`、`x-access-flow-invocation-id` 与 `x-openai-document-navigation-id`），并依据响应 `client_auth_session` 判定最终分类：
- 当 `email_verification_mode == "passwordless_signup"`（且 `login_methods` 中不包含 `password` 登录方式）时，系统 SHALL 判定为白板新号（`kind="new_password"`、`step="password"`、`classification_source="client_auth_session_dump"`）。
- 当 `email_verification_mode == "passwordless_login"` 时，系统 SHALL 判定为已有 Auth 账号（`kind="existing"`、`classification_source="client_auth_session_dump"`），并保留服务端返回的 `login_methods` 与 `passwordless_email_otp_send_pending` 状态。
- 当 `client_auth_session_dump` 返回非 200 状态码、JSON 解析失败或缺少有效 `email_verification_mode` 时，系统 MUST 显式失败并按 `registration-failure-outcome` 规范中止或整轮重试，MUST NOT 静默降级为 `new_password` 或提交 `POST /api/accounts/user/register`；传输层错误 SHALL 继续归类为 `network` 并在账号创建前保持可整轮重试。
- 本地邮箱池 `"used"` 冲突校验（`persisted_email == "used" and kind != "existing"`）SHALL 继续拒绝非 `existing` 的分类结果。

#### Scenario: 纯白板邮箱落地 /email-verification 且 dump 返回 passwordless_signup
- **WHEN** `/oauth/authorize` 落地 `/email-verification?auth_page=<ap1>`，且 `GET /api/accounts/client_auth_session_dump` 返回 `email_verification_mode="passwordless_signup"`、`signup_mode="email_signup"`、`passwordless_signup_from_default_redirect=True` 且无 `login_methods`
- **THEN** 账号分类结果 SHALL 为 `new_password`（`classification_source="client_auth_session_dump"`）
- **AND** 注册流程 SHALL 依次推进至 `POST /api/accounts/user/register`（携带 `ap#1`、Sentinel `username_password_create`、无 SO）→ `GET /api/accounts/email-otp/send` → `POST /api/accounts/email-otp/validate` → `POST /api/accounts/create_account` → callback/session

#### Scenario: Auth 侧已设密或已有账号落地 /email-verification 且 dump 返回 passwordless_login
- **WHEN** `/oauth/authorize` 落地 `/email-verification?auth_page=<ap1>`，且 `GET /api/accounts/client_auth_session_dump` 返回 `email_verification_mode="passwordless_login"` 与 `login_methods=[{"type": "passwordless_otp"}, {"type": "password"}]`
- **THEN** 账号分类结果 SHALL 为 `existing`，且 MUST NOT 调用 `POST /api/accounts/user/register`

#### Scenario: client_auth_session_dump 请求或解析失败时显式中止而不盲目设密
- **WHEN** `GET /api/accounts/client_auth_session_dump` 发生传输层异常、返回 HTTP 403/5xx、返回非法 JSON 或缺少 `email_verification_mode`
- **THEN** 注册流程 SHALL 按 `registration-failure-outcome` 规则中止或重试，且 MUST NOT 回退为 `new_password` 或调用 `POST /api/accounts/user/register`

#### Scenario: 直接调用纯同步分类器 get_registration_state 时保持无 I/O 契约
- **WHEN** 调用方直接调用 `get_registration_state(session, landing_url, intent="signup")`（未走编排层 dump 探测）
- **THEN** 该函数 MUST NOT 发起任何 HTTP 请求，并继续返回既有的同步落地 URL 分类结果

### Requirement: 已有账号密码优先路由、passwordless/send-otp 按需发码与 post_signup 续建
当账号通过 `client_auth_session_dump`（`passwordless_login`）或 `/log-in*` 落点进入 `existing` 分支时：
- 若本地有可用于验密的密码，且服务端 `login_methods` 包含 `{"type": "password"}`（或来自 `/log-in*` 落点且未因 `login_methods` 明确排除密码），系统 SHALL 优先直接调用 `POST /api/accounts/password/verify`，且 MUST NOT 预先发送 `POST /api/accounts/passwordless/send-otp`。优先使用已确认的 `registration_password`，缺失时可使用同邮箱保存的候选密码。
- 若 `POST /api/accounts/password/verify` 抛出 `PasswordRejectedError`，系统 SHALL 根据拒绝响应的 `continue_url` 与入口的待发码状态按下列顺序选择 OTP 路径：
  1. 拒绝响应明确指向有效的 `/api/accounts/email-otp/send` 继续地址时，即使入口标记待发码，也 SHALL 先跟随该地址发码。
  2. 拒绝响应的 `continue_url` 路径并非 `/api/accounts/email-otp/send`，且入口标记 `passwordless_email_otp_send_pending=True` 时，SHALL 调用 `POST /api/accounts/passwordless/send-otp`。
  3. 其余情况 SHALL 按 `request_login_otp` 的规则处理拒绝响应。已知密码或 OTP 步骤可重发当前 challenge 的验证码，其他不受支持的步骤报错。
- 系统 SHALL 在进入 `existing` 分支时、验密成功后及 OTP 验证成功后检查 `email_verification_mode`。若其为 `post_signup` 或 `onboarding`，且本地尚未保存非空 `access_token`，系统 SHALL 记录续建标记。在需要发码时先发码并完成 OTP 验证，随后进入 `step == "profile"`（`about_you`）时允许执行 `POST /api/accounts/create_account` 并完成 callback/session。
- `existing` 分支进入 `step == "profile"` 时，若未记录续建标记，系统 MUST 拦截并抛出 `existing_profile_unexpected`。本地已保存非空 `access_token` 的账号不满足续建条件。
- 当 `login_methods` 明确排除密码或本地没有可用于验密的密码时，系统 SHALL 跳过 `verify_login_password()` 直接进入 OTP 流程：当 `passwordless_email_otp_send_pending=True` 时调用 `POST /api/accounts/passwordless/send-otp`（`Accept: */*`、无 `Content-Type`、`Origin: https://auth.openai.com`、`Referer: https://auth.openai.com/`、`Priority: u=1, i`、六项高熵 Client Hints、`openai-auth-page`、`x-access-flow-invocation-id`、`x-openai-document-navigation-id`、Sentinel `flow="authorize_continue"` 且无 SO）；否则沿用既有 `send_email_otp` / `request_login_otp` 回退。

#### Scenario: 具备 password 能力且本地有密码的老号直接走 password/verify
- **WHEN** `client_auth_session_dump` 返回 `email_verification_mode="passwordless_login"`、`login_methods=[{"type": "passwordless_otp"}, {"type": "password"}]`，且本地凭据包含非空 `registration_password`
- **THEN** 流程 SHALL 调用 `verify_login_password()`（传入 `header_profile=HeaderProfile.STANDARD`、`include_high_entropy=True` 及当前 `openai-auth-page`）
- **AND** 除非发生密码被拒回退或进入 `post_signup` OTP 发码，否则 MUST NOT 提前调用 `POST /api/accounts/passwordless/send-otp`

#### Scenario: Auth 侧已设密码的半成品账号完成 post_signup OTP 与建档续建
- **WHEN** 本地尚无该账号的 `access_token`，`existing` 分支调用 `verify_login_password()` 返回 `page.type="email_otp_verification"` 且 `email_verification_mode="post_signup"`，随后 `validate_email_otp()` 返回 `page.type="about_you"`
- **THEN** 流程到达 `step == "profile"` 时 SHALL 允许调用 `POST /api/accounts/create_account` 并进入 `_finalize_registration_session`

#### Scenario: 已有账号在入口或 OTP 响应中识别续建标记
- **WHEN** 本地尚无该账号的 `access_token`，且入口状态或成功的 OTP 验证响应表明 `email_verification_mode` 为 `post_signup` 或 `onboarding`
- **THEN** 系统记录续建标记，进入 `step == "profile"` 时允许继续建档

#### Scenario: 完整已有账号遇到意外建档页仍阻断并报 existing_profile_unexpected
- **WHEN** 本地已有非空 `access_token` 的 `existing` 账号在 `verify_login_password()` 或 `validate_email_otp()` 后返回 `page.type="about_you"`
- **THEN** 注册流程 SHALL 抛出 `_RegistrationFailure(..., "profile", "existing_profile_unexpected")`，且 MUST NOT 调用 `create_account`

#### Scenario: 无可用密码或验密被拒后按待发码标记发码
- **WHEN** 来自 `client_auth_session_dump` 的 `existing` 账号存在 `passwordless_email_otp_send_pending=True`，且满足以下任一条件：`login_methods` 排除密码、本地无可用于验密的密码，或验密抛出 `PasswordRejectedError` 且拒绝响应的 `continue_url` 未指定 `/api/accounts/email-otp/send` 路径
- **THEN** 系统 SHALL 先调用 `POST /api/accounts/passwordless/send-otp`（使用 Sentinel `flow="authorize_continue"` 无 SO、无 `Content-Type`、`Accept: */*`、`Origin: https://auth.openai.com`、六项高熵 CH 与 `openai-auth-page`）再等待并验证邮箱验证码

#### Scenario: 验密拒绝响应的发码地址优先于入口待发码标记
- **WHEN** `existing` 分支的入口标记 `passwordless_email_otp_send_pending=True`，且 `PasswordRejectedError` 的响应给出有效的 `/api/accounts/email-otp/send` 继续地址
- **THEN** 系统 SHALL 跟随该地址发码，再等待并验证邮箱验证码
- **AND** 此次发码 MUST NOT 调用 `POST /api/accounts/passwordless/send-otp`

### Requirement: auth_page 会话级提取同步与 openai-auth-page 跨请求传播
传输会话 SHALL 维护初始化为空字符串并在 Auth 文档导航上下文重置时清空的 `auth_page` 状态。Auth 导航与 JSON 辅助方法 SHALL 从重定向跳/落地 URL（`oauth/authorize`、`email-otp/send`、登录 OTP 发码跳转）及 Auth JSON 响应的 `continue_url` 查询参数（`authorize/continue`、`passwordless/send-otp`、`user/register`、`password/verify`、`email-otp/validate`、`mfa/verify`、`create_account`）中提取非空 `auth_page` 并同步到会话；当某步返回的 `continue_url` 不包含 `auth_page` 参数时，MUST NOT 清空或覆盖当前仍有效的 `session.auth_page`。每当 `session.auth_page` 非空时，`openai-auth-page` SHALL 自动附加到 `client_auth_session_dump` 与注册/登录链 Auth JSON 请求（`passwordless/send-otp`、`user/register`、`password/verify`、`email-otp/validate`、`email-otp/resend`、`create_account`、`mfa/issue_challenge`、`mfa/verify`、`authorize/continue`、`workspace/select`），MUST NOT 发送至 Sentinel `/req`、NextAuth `/api/auth/*` 或 `chatgpt.com/backend-api/*` 端点，且 MUST NOT 明文写入日志。

#### Scenario: 全新注册路径按 ap#1 -> ap#2 -> ap#3 轮转并透传 openai-auth-page
- **WHEN** `follow_authorize` 落地 `/email-verification?auth_page=ap1`、`navigate_email_otp_send` 落地 `/email-verification?auth_page=ap2`，且 `validate_email_otp` 返回 `continue_url="/about-you?auth_page=ap3"`
- **THEN** `client_auth_session_dump` 与 `user/register` SHALL 携带 `openai-auth-page: ap1`
- **AND** `email-otp/validate` SHALL 携带 `openai-auth-page: ap2`
- **AND** `create_account` SHALL 携带 `openai-auth-page: ap3`
- **AND** Sentinel `/req`、`email-otp/send` 导航、`callback`、`/api/auth/session` 与 `mfa*` 请求均 MUST NOT 携带 `openai-auth-page`

#### Scenario: auth_page 为空时对独立调用方与精简测试桩保持向后兼容
- **WHEN** `session.auth_page` 为空（包括独立运行的 `account_liveness`、`twofa_service`、`codex_oauth`、慢路径 `setup_2fa()` 与精简 session 桩）
- **THEN** 请求头中 MUST NOT 新增 `openai-auth-page`，且 MUST NOT 向不支持 `auth_page` 关键字参数的精简 `get_auth_headers` 桩传入意外关键字参数

### Requirement: 移除新号注册编排中的冗余 GET /create-account/password 请求
在 `registration_flow.py` 执行新号注册分支（`new_password` 或 `new_passwordless`）时，完成 `/oauth/authorize` 入口分类后，流程 MUST NOT 在调用 `register_user()` 之前额外发起 HTTP `GET /create-account/password` 导航请求或触发多余的 `document_navigation_id` 轮换，而是直接保持当前导航上下文并携带 `Referer: https://auth.openai.com/` 与 `ap#1` 调用 `register_user()`。`openai_auth.py` 中独立导出的 `navigate_create_account_password()` 辅助函数 SHALL 继续保留以维持向后兼容。

#### Scenario: 白板新号设密直接提交 user/register 而不发 GET /create-account/password
- **WHEN** `run_registration` 在 `/email-verification` 分类后执行 `new_password` 分支
- **THEN** 注册编排过程中 MUST NOT 发出 `GET /create-account/password` 请求
- **AND** `POST /api/accounts/user/register` SHALL 继续复用 `/oauth/authorize` 落地时建立的 `x-openai-document-navigation-id` 与 `Referer: https://auth.openai.com/`

### Requirement: 新号设密成功后才继续 OTP 与建档

纯协议注册的 `new_password` 和 `new_passwordless` 分支 MUST 确认 `POST /api/accounts/user/register` 设密成功，并持久化本次密码后，才推进后续认证。设密成功仅能由该请求的 HTTP 200 JSON 对象响应确认，正文不得声明业务失败。设密被拒或结果未确认时，系统 MUST 结束当前轮次，不得以失败响应或设密前的验证状态继续发码、重发、验证 OTP 或建档。是否允许开始下一轮，以及最终的失败类别和邮箱结算，SHALL 按 `registration-failure-outcome` 执行。

系统 SHALL 在首次提交设密前按邮箱保存候选密码。后续同邮箱的注册轮次和任务 MUST 复用已保存的候选密码。候选密码 MUST 与已确认密码区分。如果后续任务进入 `existing` 分支、支持密码登录且没有已确认密码，流程 SHALL 使用该候选密码验密，仅在验密成功并保存账号时将其保存为正式密码。

#### Scenario: 明确拒绝设密后结束两类新号注册

- **WHEN** `new_password` 或 `new_passwordless` 的设密请求被服务端明确拒绝，即使响应包含 OTP 步骤或发码地址
- **THEN** 任务在设密阶段失败，密码状态记录为 `rejected`，保留候选密码供同邮箱后续任务使用，不继续 OTP 或建档
- **AND** 该明确拒绝沿用 `unknown` 类失败结算，符合结算条件的池中邮箱标为 `failed`，网络类回池次数保持原值

#### Scenario: 非成功响应不能确认设密

- **WHEN** 设密返回 HTTP 201 或重定向，即使正文含有后续认证地址，或 HTTP 200 正文无法解析为 JSON 对象、声明业务失败
- **THEN** 任务在设密阶段失败，密码状态保持 `submission_unknown`，保留候选密码，不继续 OTP 或建档

#### Scenario: 设密请求发出后结果未知

- **WHEN** 新号提交设密请求后因连接中断或超时未收到可确认的响应
- **THEN** 任务失败，密码状态保持 `submission_unknown`，保留候选密码，不推进 OTP 或建档，且不整轮重试
- **AND** 任务按既有 `network` 规则结算符合条件的邮箱

#### Scenario: 连接建立失败且确认设密请求未发出

- **WHEN** 新号设密调用因连接建立失败结束，传输层确认所有尝试均未发送请求，且任务仍有整轮预算
- **THEN** 系统按 `registration-failure-outcome` 开始新一轮，使用已保存的候选密码重新执行注册流程
- **AND** 新一轮仍须取得有效设密响应并保存密码，才能推进 OTP 或建档

#### Scenario: 确认设密后先保存密码再继续

- **WHEN** 新号收到有效设密成功响应
- **THEN** 系统先保存密码，再按响应指示推进后续认证
- **AND** 密码保存失败时不继续后续认证，密码保存成功后发生的 OTP 或建档失败不移除已保存的密码

### Requirement: 既有模块隔离与已归档规范不变量保持不变
本变更 MUST NOT 改动 `account_liveness.py`、`twofa_service.py`、`codex_oauth.py`、慢路径 `setup_2fa()`、Sentinel `/req` 零高熵策略、业务请求 6 项高熵 Client Hints 与 `Priority` 策略，以及 `openai-oauth-callback-session` 规范（回调成功后按该规范读取 `/api/auth/session`，取得非空 `accessToken` 后停止，且不得在回调后追加 `client_auth_session_dump`）。

#### Scenario: callback 后的 session 阶段保持原状
- **WHEN** `_finalize_registration_session` 完成 OAuth callback 并请求 `/api/auth/session`
- **THEN** 回调及 `/api/auth/session` 阶段 MUST NOT 追加 `client_auth_session_dump` 或携带 `openai-auth-page` 请求头
