# Proposal

## Why

主动设置 2FA 的新会话使用本地派生的设备 ID，而重认证得到的 Cookie 可包含另一个 `oai-did`；SDK 从 Cookie 取 ID，Python 按 `session.device_id` 校验，导致 `token_context_mismatch`。需要在正式 signin 前绑定同一会话的真实设备身份，而不是在 SDK 失败后修改校验或切换身份。

## What Changes

- 保留现有 AT 优先分支及完整重认证准入条件；只有已获准进入主动 2FA 重认证时，才启用本次设备绑定策略。
- 利用现有正式 `GET /api/auth/csrf` 请求完成后的 Cookie Jar，在构造 signin query 和请求头前读取唯一有效的 ChatGPT `oai-did`，绑定到 `session.device_id`；signin 继续消费该次响应的 `csrfToken`。不增加设备 warmup、代理探测或旧 AT 预热。
- 本轮首次绑定后固定设备身份；既有步骤重试仍须沿用该身份。后续 Cookie 冲突或 SDK 上下文不一致时停止，不在认证中途重新绑定、覆盖 Cookie 或改用返回 token 的 ID。
- **BREAKING**：主动 2FA 重认证缺少唯一有效的服务端设备 Cookie，或步骤重试时身份变化，将提前失败，不再以本地设备 ID 继续 signin，也不通过额外认证循环恢复。
- 设备上下文失败提供固定、脱敏、不可自动重试的分类；保留原有 SDK 布尔诊断、新 AT 写回时点、任务占用及资源释放规则。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `openai-totp-enrollment`：新增主动 2FA 重认证的设备身份绑定、连续性及失败契约。该能力已由未归档的 `require-http-200-for-totp-activation` 和 `limit-standalone-2fa-reauth` 定义；同步主规范时先处理这两个前序增量，再应用本增量，不另建近义能力。

## Impact

- 主要实施范围为 `core/openai/account/account_export.py` 的重认证握手与步骤重试，以及 `twofa_service.py` 的显式策略选择和安全错误映射；复用 `BrowserSession.get_server_device_id()` 的 Cookie 有效性规则，不改变普通会话构造默认值。
- 覆盖握手、真实 Cookie Jar、Sentinel 入参、后台任务与共享调用方的定向离线测试；同步根 `README.md`、`doc/registration/07-two-factor-auth.md`、`doc/registration-2fa-flow-summary.md` 和 `doc/registration-2fa-oss-comparison.md` 中相关入口说明。
- 不改变注册及注册回退、查活、Codex、MFA 请求头策略、SDK 求解与校验机制、全局传输重试或 Cookie 持久化。不新增依赖、配置项、数据库字段、公开接口或 UI。
