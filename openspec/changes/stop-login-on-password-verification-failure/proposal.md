# Proposal

## Why

已有账号验密失败后仍可能依据错误响应切换邮箱 OTP，使完整账号登录与已设密半成品续建的失败处理依赖未经真实错误响应验证的密码错误识别规则。将验密统一为仅接受 HTTP 200、失败即停止本次认证，便于人工核对凭据和服务端错误，同时保留已有传输重试。

## What Changes

- **BREAKING**：`POST /api/accounts/password/verify` 仅接受 HTTP 200；任何非 200 均以失败结束当前认证，不依据错误码、正文关键词、错误响应的继续地址或入口待发码标记切换 OTP。
- 注册的 `existing` 分支在验密失败后结束任务，不自动重跑整轮；完整账号与已设密半成品执行同一规则。已保存的正式密码和候选密码保持不变，候选密码不因失败被提升为正式密码。
- 指定瞬时网络异常继续使用现有 session 层有界重试，耗尽后失败；不新增 HTTP 状态码重试，不扩大整轮重试资格。
- 保留 HTTP 响应及既有账号不可用、Cloudflare 挑战和传输异常的结构化分类，不把所有验密失败都称为密码错误。
- 保留无可用密码或服务端不支持密码时直接走 OTP、验密成功后继续 OTP / TOTP / 续建 / 选区的路径。2FA 重认证和查活继续沿用各自的外层失败处理；已取得登录态后的 2FA 部分成功规则不变。
- 同步相关规范和流程文档，移除密码拒绝后回退 OTP 的过时场景及专用识别机制。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `openai-registration-session-classification`：定义登录验密的 HTTP 200 成功边界，取消验密失败后的 OTP 回退，保留合法 OTP 和注册续建路径。
- `openai-registration-existing-high-entropy`：移除已取消的验密失败回退路径描述，保持其余业务头策略及 workspace 低熵例外。
- `registration-failure-outcome`：清理密码拒绝专用异常的分类契约，保留基于 HTTP 响应、账号状态和传输异常的分类及现有重试、邮箱结算边界。

## Impact

- `core/openai/auth/openai_auth.py` 的共享验密方法及专用密码拒绝识别；`core/openai/auth/existing_login.py` 的注册登录推进。
- 直接消费者包括注册 `existing` 分支、2FA 慢路径和查活；不修改新号设密端点、请求头画像、个人工作区选择或回调预算。
- 受影响的验密、注册编排、凭据持久化、失败分类、2FA、查活和请求头测试；传输重试使用现有定向用例验证，不改变其实现或配置。
- 文档范围包括根 `README.md` 与 `doc/` 中的密码注册、注册 / 2FA 对照、2FA 流程和失败处理说明；仅同步与本次行为相关的内容。
- 本变更接续已完成的共享登录及请求头例外变更，相关增量的同步顺序和被替代场景见 `design.md`。
