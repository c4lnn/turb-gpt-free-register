# Spec Delta

## MODIFIED Requirements

### Requirement: 既有模块隔离与已归档规范不变量保持不变

注册、2FA 重认证与查活 SHALL 按 `openai-auth-orchestration` 共享认证推进，但 MUST 保持各入口独立的握手与分类规则、授权范围、错误处理和重试预算。Codex OAuth SHALL 保持独立。共享步骤 SHALL 保持各入口既有的 `Priority`、六项高熵 Client Hints 策略、选区端点低熵例外和 passwordless 发码的 trace 排除规则。Sentinel `/req` MUST NOT 携带高熵 Client Hints。应用层 SHALL 按 `openai-oauth-callback-session` 处理各入口回调导航与会话读取，取得非空 `accessToken` 后停止该次读取。

#### Scenario: callback 后的 session 阶段保持原状
- **WHEN** 注册或 2FA 慢路径完成认证并进入回调及 `/api/auth/session` 读取
- **THEN** 回调及会话读取阶段 MUST NOT 携带 `openai-auth-page`，回调后 MUST NOT 追加 `client_auth_session_dump`

#### Scenario: 注册入口分类不继承重认证探测
- **WHEN** 注册授权落到明确路径、邮箱验证页或无法识别的最终路径
- **THEN** 分别沿用明确路径分类、邮箱验证页的会话摘要分类或未知落点结束本轮的行为，均不发起注册入口的 `POST /api/accounts/authorize/continue` 兜底探测
- **AND** 不受影响的合法回调导航仍可使用 `GET /authorize/continue`

#### Scenario: 2FA 严格探测仅作用于原有重认证入口
- **WHEN** 主动设置或注册回退已进入 2FA 重认证，即使导航落到已知的邮箱验证页面
- **THEN** 保留原有严格状态探测及其失败终止行为；不得因注册能分类该页面而跳过探测或在失败后改用注册分类

#### Scenario: 查活共享认证但不继承注册或绑定规则
- **WHEN** 查活通过自己的重认证或完整登录入口继续认证
- **THEN** 保留该入口原有请求约定、支持的验证方式、回调与会话读取预算，不新增注册分类请求或 2FA 设置专用探测
- **AND** 不授予注册资料写入权或新增因子权限，不改变 Codex OAuth 的调用行为
