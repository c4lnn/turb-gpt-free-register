# Spec Delta

## ADDED Requirements

### Requirement: 已有账号登录从当前授权状态继续

注册的 `existing` 分支与 2FA 慢路径重认证 SHALL 在各自的授权与状态探测完成后，沿用当前会话及完整认证状态继续登录。两者 MUST NOT 为进入共享登录步骤重新发起握手。验证步骤 SHALL 保留响应中的下一步类型、候选信息及继续地址，依服务端状态推进。对未知、冲突或重复状态 SHALL 显式结束本次登录。停止信号 SHALL 交给调用方处理。

注册的 `existing` 分支 SHALL 保留原有密码优先、邮箱 OTP 和已有 TOTP 验证规则。仅注册入口可按原有 `post_signup` / `onboarding` 与本地无 AT 条件继续建档。2FA 慢路径 SHALL 保留独立重认证握手、已保存密码和邮箱 OTP 验证规则，且 MUST 拒绝建档和已有 TOTP challenge。

#### Scenario: 注册已有账号直接使用本轮分类结果继续

- **WHEN** 注册授权完成并判定账号为 `existing`
- **THEN** 使用当前会话和分类结果推进认证，无需重复握手
- **AND** 本地候选密码仅在验密通过后才可随账号保存为正式密码

#### Scenario: 2FA 保留重认证入口和完整验证状态

- **WHEN** 2FA 慢路径使用 `reauth=password`、`max_age=0` 完成授权，且验密或邮箱 OTP 验证返回下一步状态
- **THEN** 系统从该响应的完整状态继续处理请求，明确的选区状态按 `openai-oauth-callback-session` 处理

#### Scenario: 2FA 重认证不支持建档或已有 TOTP challenge

- **WHEN** 2FA 慢路径遇到 `profile` 或已有 TOTP challenge
- **THEN** 系统在当前重认证中明确失败，MUST NOT 创建账号资料、发起回调或开始绑定

## MODIFIED Requirements

### Requirement: 既有模块隔离与已归档规范不变量保持不变

查活和 Codex OAuth SHALL 继续使用各自的认证编排。已有账号登录的共有步骤 SHALL 按 `openai-registration-existing-high-entropy` 保持各入口的业务请求头约定。Sentinel `/req` MUST NOT 携带高熵 Client Hints。应用层 SHALL 按 `openai-oauth-callback-session` 处理回调与 session 读取。

#### Scenario: callback 后的 session 阶段保持原状

- **WHEN** 注册或 2FA 慢路径完成认证并进入回调及 session 读取
- **THEN** 回调及 `/api/auth/session` MUST NOT 携带 `openai-auth-page`，且回调之后 MUST NOT 追加 `client_auth_session_dump`
