# Spec Delta

## ADDED Requirements

### Requirement: passwordless 发码省略诊断 trace 并保留认证关联头

系统发起 `POST /api/accounts/passwordless/send-otp` 时 MUST NOT 携带 `traceparent`、`tracestate` 或任意 `x-datadog-*` 请求头。请求 SHALL 保留每次请求独立的 `x-access-flow-invocation-id`、当前文档的 `x-openai-document-navigation-id` 和非空的 `openai-auth-page`。此例外 MUST NOT 改变其他端点的 trace 规则、发码条件或响应状态传递。

#### Scenario: 待发码路径不带 trace 且保留原有业务头
- **WHEN** 注册已有账号分支满足 passwordless 待发码条件并发送 `POST /api/accounts/passwordless/send-otp`
- **THEN** 请求不带 `traceparent`、`tracestate` 和任何 `x-datadog-*` 字段，继续省略 `Content-Type`
- **AND** 保留 `Accept: */*`、`Origin: https://auth.openai.com`、`Referer: https://auth.openai.com/`、`Priority: u=1, i`、六项高熵 Client Hints、当前文档导航 ID 和本次 invocation ID
- **AND** 非空的 `openai-auth-page` 被附加，Sentinel 主凭据仍使用 `authorize_continue` flow 且不发送 SO 头

#### Scenario: 验密被拒后的 passwordless 发码采用同一头规则
- **WHEN** 验密被拒且既有回退规则选择 `passwordless/send-otp`，而不是跟随 `email-otp/send`
- **THEN** 发码同样省略 Datadog / W3C trace，保留认证关联 ID 和既有凭据
- **AND** 不改变拒绝响应继续地址与入口待发码标记的优先级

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

## MODIFIED Requirements

### Requirement: 既有模块隔离与已归档规范不变量保持不变

查活和 Codex OAuth SHALL 继续使用各自的认证编排。已有账号登录的共有步骤 SHALL 按 `openai-registration-existing-high-entropy` 保持各入口的业务请求头约定及选区端点的低熵例外；passwordless 发码 SHALL 遵守本规范的 trace 排除规则。Sentinel `/req` MUST NOT 携带高熵 Client Hints。应用层 SHALL 按 `openai-oauth-callback-session` 处理各入口的回调导航头与 session 读取，不因共享头构造改变认证状态机或重试预算。

#### Scenario: callback 后的 session 阶段保持原状
- **WHEN** 注册或 2FA 慢路径完成认证并进入回调及 session 读取
- **THEN** 回调及 `/api/auth/session` MUST NOT 携带 `openai-auth-page`，且回调之后 MUST NOT 追加 `client_auth_session_dump`
