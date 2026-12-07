## Why

注册收尾遇到回调错误时会从原始 `continue_url` 重走整条回调链。连接在请求发出后中断时，服务端可能已经消费一次性 OAuth 授权码，重放会再次提交已消费的授权码并掩盖原始失败。

## What Changes

- 注册收尾只执行一次应用层 OAuth 回调导航。回调失败立即结束本次收尾，保留现有失败分类和原始异常链。
- 回调成功后独立读取 `GET /api/auth/session`，沿用现有有界重试预算，首次取得有效 `accessToken` 即结束。
- 同步注册主链、OSS 对照和失败处理文档，明确应用层阶段与单跳传输层重试的边界。

## Capabilities

### New Capabilities

### Modified Capabilities

- `openai-oauth-callback-session`: 注册回调不在应用层重放。回调成功后执行有界 session 读取，失败时保持注册收尾的错误处理契约。

## Impact

- `core/openai/register/registration_flow.py` 的注册收尾与 `tests/test_registration_pipeline.py` 的行为断言。
- `doc/registration-password-flow-summary.md`、`doc/registration-2fa-oss-comparison.md`、`doc/registration-failure-outcome.md` 中的回调和 session 重试说明。
