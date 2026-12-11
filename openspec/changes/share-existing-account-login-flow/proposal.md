# Proposal

## Why

注册的 `existing` 分支与 2FA 慢路径各自推进授权后的登录，分别维护状态转换和回调收尾。封装成同一个登录函数后，两条入口可复用这些步骤，并按各自的规则处理验证和 session 读取。

这次也补齐个人工作区选择。现有回调只能从 `/workspace` 页面等来源提取单个 ID，无法确认工作区类型。2FA 慢路径在部分步骤提前要求 `continue_url`，邮箱 OTP 验证也只保留地址，无法处理仅提供选区状态和候选列表的响应。选区依据见 `design.md`。

## What Changes

- 将注册 `existing` 分支和 2FA 慢路径的授权后处理收敛到同一个登录函数。各入口负责会话初始化和握手，共享函数负责认证、个人工作区选择、OAuth 回调及 session 读取。
- 两个入口在服务端明确要求选区时，提交唯一可确认的个人工作区 ID。无法确认唯一目标、选区失败或认证终步既缺可用下一跳又缺明确选区状态时，显式结束登录。
- 初始化注册触发 2FA 慢路径所用的新会话的设备上下文，按各入口的 OTP 策略、session 读取预算和凭据写回时机处理。

## Capabilities

### New Capabilities

### Modified Capabilities

- `openai-registration-session-classification` 明确授权后登录的交接契约及注册专属的续建条件。
- `openai-oauth-callback-session` 统一两个入口的个人工作区规则，明确重认证回调、session 读取和新 AT 交付条件。
- `openai-registration-existing-high-entropy`：按调用入口界定共享登录步骤的请求头契约。

## Impact

涉及 `core/openai/auth/` 的已有账号登录编排、`registration_flow.py` 的注册和 2FA 回退入口，以及 `account_export.py` 的慢路径与回调选区。实施时同步相关流程测试及 `doc/` 下的注册和 2FA 说明。
