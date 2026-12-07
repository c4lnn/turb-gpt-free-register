# Proposal

## Why

纯协议注册的新号都先尝试设密，但 `new_passwordless` 在明确被拒时仍可能转入 OTP 并建档，导致成功的注册任务没有本次设置的密码。统一设密成功这一前置条件，让两类新号在设密失败时以相同方式结束。

## What Changes

- **BREAKING**：`new_password` 和 `new_passwordless` 都必须确认设密成功并保存密码，才继续邮箱 OTP 或建档。移除 `new_passwordless` 在设密被拒后根据错误响应继续 OTP 的分支。
- 首次提交设密前按邮箱保存候选密码。同邮箱的后续任务复用该值。明确拒绝、非成功响应或结果未知时结束当前任务，保留设密状态、候选密码、错误类型及现有邮箱结算规则。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `openai-registration-session-classification`：为两类新号增加统一的设密成功门槛。

## Impact

- 纯协议注册的设密响应校验、凭据持久化和 OTP 路由。
- 注册流程回归测试与 `doc/` 中的新号注册说明。
