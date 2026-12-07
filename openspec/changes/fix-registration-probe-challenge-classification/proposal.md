# Proposal

## Why

注册入口的 `authorize/continue` 兜底探测已在 `HTTPError` 中保留原始响应，但任务层仍把挑战 403 和普通 HTTP 错误统一记录为 `classification_probe_failed`。为挑战响应提供独立错误码，便于从任务记录和日志识别失败原因。

## What Changes

- 兜底探测收到带 `cf-mitigated: challenge` 的 HTTP 403 时，在 `classification_probe` 阶段记录 `classification_probe_challenge` 和脱敏诊断。任务当轮以 `unknown` 结束，按该类别结算邮箱。
- 普通 HTTP 403 和 502 继续在 `classification_probe` 阶段以 `unknown` 和 `classification_probe_failed` 结束任务。
- 覆盖挑战 403、普通 403、普通 502 的编排结果，以及 2FA 慢路径遇到探测 HTTP 错误时的终止行为。

## Capabilities

### New Capabilities

### Modified Capabilities

- `registration-failure-outcome` — 定义兜底探测的挑战识别、任务终态、错误码和邮箱结算。

## Impact

涉及 `core/openai/auth/openai_auth.py` 的共享探测函数、`core/openai/register/registration_flow.py` 的入口异常处理，以及 `core/openai/account/account_export.py` 中的 2FA 慢路径调用方。同步 `doc/registration-failure-outcome.md` 和 `doc/registration-password-flow-summary.md` 的兜底探测说明。
