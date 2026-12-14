# Spec Delta

## ADDED Requirements

### Requirement: 登录验密仅接受 HTTP 200

系统向 `POST /api/accounts/password/verify` 提交登录密码时，MUST 仅接受 HTTP 200，并按既有 JSON 解析和认证状态规则继续。任何非 200 响应 MUST 使本次验密失败，即使正文包含可用的后续地址或认证步骤。HTTP 失败 SHALL 保留响应状态、响应头及既有账号不可用分类所需的结构化信息；系统 MUST NOT 仅凭验密失败就断言密码错误。此契约 SHALL 同时适用于注册已有账号登录、2FA 慢路径重认证和查活中的共享验密。

#### Scenario: HTTP 200 继续服务端要求的认证步骤
- **WHEN** 验密返回 HTTP 200，JSON 能按现有规则解析为支持的邮箱 OTP、TOTP、续建、选区或回调状态
- **THEN** 当前登录按该状态继续，而不是因本次失败策略取消合法的后续步骤
- **AND** 不新增响应 JSON 的 `success` 字段判定规则

#### Scenario: 非 200 的成功类或重定向响应不能确认验密
- **WHEN** 验密返回 HTTP 201、204 或任意 3xx，即使正文包含下一步状态或响应携带 `Location`
- **THEN** 本次验密失败，不跟随该端点的重定向，也不推进正文中的下一步
- **AND** 向调用入口交付的失败保留该响应的信息

#### Scenario: HTTP 错误统一停止验密而不依赖密码错误枚举
- **WHEN** 验密返回 HTTP 400、401、403、409、422、429、5xx 或其他非 200 状态
- **THEN** 本次验密失败，不以是否命中某个密码错误码或正文关键词决定是否继续认证
- **AND** 已明确标识的账号不可用响应仍按账号不可用处理，其余 HTTP 失败保留响应供现有分类使用

#### Scenario: HTTP 200 正文无法解析时失败
- **WHEN** 验密返回 HTTP 200，但正文无法按既有 JSON 解析规则读取
- **THEN** 本次认证以解析失败结束，不把响应当作验密成功，也不改走邮箱 OTP

#### Scenario: 共享消费者保留外层失败边界
- **WHEN** 2FA 慢路径重认证或查活调用共享验密，且本次验密失败
- **THEN** 该次认证不继续 OTP、TOTP、选区、回调或新的 MFA 绑定
- **AND** 调用入口沿用各自的失败收口；已取得登录态后的 2FA 失败不因此改变现有凭据保留与部分成功规则

### Requirement: 已有账号密码优先认证与受限续建

账号经 `client_auth_session_dump` 或 `/log-in*` 进入 `existing` 后，系统 SHALL 按入口密码能力优先使用正式密码，其次使用同邮箱候选密码验密；无可用密码或入口排除密码时 SHALL 按待发码状态直接进入 OTP。验密失败 MUST 结束任务，不转 OTP、不整轮重试、不确认或覆盖凭据。

入口、成功验密和成功 OTP 响应的 `email_verification_mode` 为 `post_signup` / `onboarding` 且本地无非空 `access_token` 时 SHALL 记录续建标记；仅有标记才允许 `profile` 建档，否则 MUST 以 `existing_profile_unexpected` 失败。合法后续步骤 SHALL 保留认证上下文和请求头契约。

#### Scenario: 具备 password 能力且本地有密码的老号直接走 password/verify
- **WHEN** `client_auth_session_dump` 返回 `email_verification_mode="passwordless_login"` 且 `login_methods` 包含 password，或明确落到 `/log-in*` 且未由 `login_methods` 排除密码，同时本地有正式密码或同邮箱候选密码
- **THEN** 流程优先验密，并使用当前注册入口的请求头策略和认证上下文
- **AND** 验密前不调用 `POST /api/accounts/passwordless/send-otp`；只有验密成功且后续状态要求邮箱 OTP 时才推进发码或验证

#### Scenario: Auth 侧已设密码的半成品账号完成 post_signup OTP 与建档续建
- **WHEN** 本地尚无该账号的 `access_token`，`existing` 分支验密返回 HTTP 200、`page.type="email_otp_verification"` 且 `email_verification_mode="post_signup"`，随后邮箱 OTP 验证返回 `page.type="about_you"`
- **THEN** 流程到达 `step == "profile"` 时 SHALL 允许 `POST /api/accounts/create_account` 并进入 callback/session

#### Scenario: 已有账号在入口或 OTP 响应中识别续建标记
- **WHEN** 本地尚无该账号的 `access_token`，且入口状态或成功的 OTP 验证响应表明 `email_verification_mode` 为 `post_signup` 或 `onboarding`
- **THEN** 系统记录续建标记，进入 `step == "profile"` 时允许继续建档

#### Scenario: 完整已有账号遇到意外建档页仍阻断并报 existing_profile_unexpected
- **WHEN** 本地已有非空 `access_token` 的 `existing` 账号在成功验密或成功验证邮箱 OTP 后返回 `page.type="about_you"`
- **THEN** 注册流程以 `existing_profile_unexpected` 失败，且 MUST NOT 创建资料

#### Scenario: 无可用密码或入口不支持密码时按待发码标记发码
- **WHEN** 来自 `client_auth_session_dump` 的 `existing` 账号存在 `passwordless_email_otp_send_pending=True`，且 `login_methods` 排除密码或本地无可用于验密的密码
- **THEN** 系统 SHALL 先调用 `POST /api/accounts/passwordless/send-otp`，再等待并验证邮箱验证码
- **AND** 发码保留既有凭据、关联头、高熵 Client Hints 和诊断 trace 排除规则；无待发码标记时沿用直接 OTP 发码及重发规则

#### Scenario: 验密失败时不消费发码地址或待发码标记
- **WHEN** `existing` 分支验密返回非 200，且入口标记待发码或失败响应提供 `/api/accounts/email-otp/send` 等继续地址
- **THEN** 注册任务以失败结束，不发起 passwordless 发码、邮箱 OTP send、resend 或 validate，也不继续建档、选区或回调
- **AND** 不重新提交验密，不重新握手，不开始新一轮注册

#### Scenario: 验密失败不覆盖正式密码或确认候选密码
- **WHEN** 使用正式密码或同邮箱候选密码的完整账号登录或半成品续建在验密阶段失败
- **THEN** 系统保留原正式密码和候选密码，不把本次密码标记为已验证，也不以旧登录态或已保存账号记录替代本次认证成功

### Requirement: 合法 passwordless 发码省略诊断 trace 并保留认证关联头

系统发起 `POST /api/accounts/passwordless/send-otp` 时 MUST NOT 携带 `traceparent`、`tracestate` 或任意 `x-datadog-*` 请求头。请求 SHALL 保留每次请求独立的 `x-access-flow-invocation-id`、当前文档的 `x-openai-document-navigation-id` 和非空的 `openai-auth-page`。此例外 MUST NOT 改变其他端点的 trace 规则、发码条件或响应状态传递。

#### Scenario: 待发码路径不带 trace 且保留原有业务头
- **WHEN** 注册已有账号分支满足直接 passwordless 待发码条件并发送 `POST /api/accounts/passwordless/send-otp`
- **THEN** 请求不带 `traceparent`、`tracestate` 和任何 `x-datadog-*` 字段，继续省略 `Content-Type`
- **AND** 保留 `Accept: */*`、`Origin: https://auth.openai.com`、`Referer: https://auth.openai.com/`、`Priority: u=1, i`、六项高熵 Client Hints、当前文档导航 ID 和本次 invocation ID
- **AND** 非空的 `openai-auth-page` 被附加，Sentinel 主凭据仍使用 `authorize_continue` flow 且不发送 SO 头

#### Scenario: 无密码的直接 OTP 路径采用同一头规则
- **WHEN** 本地没有可用密码或服务端入口不支持密码，并按待发码状态进入 `passwordless/send-otp`
- **THEN** 发码省略 Datadog / W3C trace，保留认证关联 ID 和既有凭据
- **AND** 此合法直接 OTP 路径不用于承接失败的验密请求

#### Scenario: 多次发码保持请求 ID 独立且文档上下文不变
- **WHEN** 在同一 Auth 文档上下文中先后构造两次 passwordless 发码请求
- **THEN** 两个请求使用不同的 invocation ID 和相同的文档导航 ID，且均不携带诊断 trace
- **AND** 服务端响应提供新的非空 `auth_page` 时，后续请求使用该值；响应未提供时保留当前值

#### Scenario: 空 auth_page 不产生空请求头
- **WHEN** passwordless 发码时当前会话没有有效 `auth_page`
- **THEN** 请求不携带 `openai-auth-page`，仍保留 invocation ID 和文档导航 ID，并继续省略诊断 trace

#### Scenario: 发码 trace 例外不污染相邻 Auth 请求
- **WHEN** 同一会话在 passwordless 发码前后调用仍要求诊断 trace 的验密、邮箱 OTP 验证或 MFA 接口
- **THEN** 这些端点继续发送各自的 Datadog / W3C trace 和关联 ID，只有 passwordless 发码省略诊断 trace
- **AND** 发码不修改会话画像、文档导航 ID 或其他端点的高熵开关

## REMOVED Requirements

### Requirement: 已有账号密码优先路由、passwordless/send-otp 按需发码与 post_signup 续建

**Reason**: 旧要求包含验密拒绝后按待发码标记发码，以及优先消费拒绝响应发码地址的场景；这些失败恢复路径已取消。

**Migration**: 使用「已有账号密码优先认证与受限续建」；保留密码优先、无密码直接 OTP、成功验密后的 OTP 和受限续建，失败统一结束认证并保留凭据。

### Requirement: passwordless 发码省略诊断 trace 并保留认证关联头

**Reason**: 旧要求包含验密被拒后仍发 passwordless OTP 的场景，与验密失败停止认证的策略冲突。

**Migration**: 使用「合法 passwordless 发码省略诊断 trace 并保留认证关联头」；直接 OTP 和成功验密后的合法发码继续遵守原 trace 排除及认证关联头契约，失败验密不再产生发码请求。
