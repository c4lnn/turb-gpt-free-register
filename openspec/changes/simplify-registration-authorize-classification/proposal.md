# Proposal

## Why

注册入口无法识别 `authorize` 的最终落点时，还会发起一次 `POST /api/accounts/authorize/continue` 探测。探测结果无法解析或页面类型未知时仍可能被当作新号或已有账号继续，而失败信息不能直接说明哪一轮落到了哪个未识别的页面。

## What Changes

- **BREAKING**：取消注册入口的兜底探测及其专用前置请求。保留明确落点的快速分类与 `/email-verification` 的 `client_auth_session_dump` 分类，不再猜测账号类型。注册只产生 `new_password` 和 `existing` 两种有效分类，移除仅由注册探测产生的 `new_passwordless` 分支。
- 正常完成导航但落点无法识别时，结束本轮，不提交凭据或继续认证。以 `authorize_landing_unknown` 标识该原因，使用同一任务已有的整轮预算；不将其归为网络故障，不给其他 `unknown` 失败增加重试资格。
- 每个未识别落点都记录 `WARNING`，说明轮次、最终 HTTP 状态、脱敏后的主机与路径、未匹配原因及下一步处理。若最后一轮仍未识别，任务错误也保留该轮的脱敏落点。
- 轮间保持邮箱占用。因未知落点耗尽预算时按 `unknown` 结算一次，符合失败结算条件的池中邮箱标为 `failed`，不累计网络回池次数。停止、后续轮成功或遇到其他失败时，按实际结果处理。
- 取消范围仅限注册入口分类，不改变 2FA 慢路径严格探测、已有账号登录、合法的 OAuth 回调导航或其他认证请求。HTTP 错误、显式拒绝、挑战响应、dump 失败及分类冲突不获得本次新增的重试资格。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `openai-registration-session-classification`：限定注册分类来源，废止入口探测及其独有分支，保留邮箱验证页分类和新号设密要求。
- `registration-failure-outcome`：替换注册探测专有失败场景，定义未知落点的安全诊断、整轮资格与最终结算。
- `openai-oauth-callback-session`：从已实施的注册回调适用范围移除退役分支，保留合法的 `/authorize/continue` 回调导航及各入口的现有策略。
- `openai-registration-2fa-headers`：将新号快路径的适用范围收敛到 `new_password`，不改变请求头行为和消费者隔离。

## Impact

- 涉及 `core/openai/auth/openai_auth.py`、`core/openai/register/registration_flow.py` 的分类、日志和轮次控制，以及注册服务的任务错误、邮箱结算和直接调用方的验证。复用现有诊断工具与重试配置，不增加数据库字段、依赖或配置项。
- 更新注册、认证及失败分类的离线测试，保留 2FA 重认证和回调覆盖。同步 `doc/` 下的注册密码、失败结算、2FA 和 OSS 对照说明；历史任务记录和其他变更的原始产物不改写。
