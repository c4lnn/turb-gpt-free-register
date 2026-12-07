# Proposal

## Why

注册诊断可能记录敏感查询参数。任务停止、手动凭据写入和入口分类缺少足够的状态校验，可能导致邮箱结算错误、覆盖新凭据或让非 200 响应推动注册。

## What Changes

- 脱敏注册与共享传输诊断中的 URL，只保留主机和路径，同时保留必要的状态和异常类型。
- 用户主动停止时，尚未建档的注册邮箱回到 `available` 并保留网络类失败计数。覆盖设密未提交、提交结果未知和已确认成功三种状态。停止与失败竞争时只结算一次。
- 手动补录和覆盖凭据由后端原子校验。后台 TOTP 任务从入队到完成期间与手动写入互斥。**BREAKING**：直接调用单账号密码或 TOTP 写入接口时，必须提供首次补录或带凭据版本的覆盖前置条件。
- `client_auth_session_dump` 只接受 HTTP 200。4xx 和 5xx 保留结构化错误及既有分类依据。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `transport-handshake-retry`：传输诊断发送前移除 URL 查询参数和片段。
- `registration-failure-outcome`：明确主动停止回池的资格、计数和结算顺序。
- `account-password-management`：防止陈旧补录或确认覆盖当前密码。
- `account-totp-management`：防止陈旧写入并确保活动队列互斥。
- `openai-registration-session-classification`：明确可用分类响应的 HTTP 状态边界及错误传播。

## Impact

- `core/infra/wreq_session.py`、`core/openai/transport/session.py` 与注册错误诊断。
- WebUI 注册任务、CLI 注册异常收口、邮箱池状态和计数。
- WebUI 账号管理页、手动密码和 TOTP API、凭据存储、后台 TOTP 队列。
- 注册入口分类、相关测试及 `doc/` 中的停止结算与传输诊断说明。
