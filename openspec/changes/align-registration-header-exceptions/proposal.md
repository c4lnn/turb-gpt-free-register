# Proposal

## Why

现有 NetLog 对照记录显示，选区请求的高熵 Client Hints、passwordless 发码的诊断 trace 和新号回调的 `Sec-Fetch-User` 仍与本地构造不同。将这三处明确为按端点或入口选择的请求头规则，使本地请求匹配已确认的捕获字段，同时保留各入口的认证与会话处理边界。

## What Changes

- 将 `POST /api/accounts/workspace/select` 列为高熵 Client Hints 例外：明确选区、回调内选区和建档兜底选区均不带六项高熵头，继续使用当前会话的低熵头和画像。其他业务请求的高熵策略不变。
- `POST /api/accounts/passwordless/send-otp` 不构造 Datadog / W3C trace 头，保留 invocation ID、文档导航 ID、非空的 `openai-auth-page` 以及已有的发码、凭据和其他请求头规则。
- `new_password` 与 `new_passwordless` 的 OAuth 回调导航及同一次 HTTP 重定向链发送 `Sec-Fetch-User: ?1`，不要求本地点击检测或人工交互。该规则不延伸到 session fetch，也不改变 `existing`（含获准续建）、查活和 2FA 慢路径的导航策略。
- 同步与这三项冲突的项目级约束、规范和流程文档，并覆盖端点例外、相邻请求隔离及重定向边界。验收区分本地构造、捕获事实和线上接受情况。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `openai-registration-existing-high-entropy`：为选区端点定义低熵例外，保持其余注册业务与共享消费者的高熵边界。
- `openai-registration-session-classification`：明确 passwordless 发码的 trace 排除和关联 ID 保留规则，调整对共享请求头规则的引用。
- `openai-oauth-callback-session`：定义新号回调的 `Sec-Fetch-User` 传播边界，并统一个人选区对低熵例外的引用。

## Impact

涉及 `core/openai/transport/session.py` 的 Auth 头构造、`core/openai/auth/openai_auth.py` 的选区与发码 helper、`core/openai/auth/existing_login.py` 的选区调用，以及 `core/openai/register/registration_flow.py`、`core/openai/account/account_export.py` 的回调策略传递。测试范围为这些 helper 与注册、2FA、查活调用方的相关用例；同步 `doc/registration-password-flow-summary.md`、`doc/registration-2fa-flow-summary.md`、`doc/registration-2fa-oss-comparison.md` 及项目级请求头约束。

本变更基于已完成实施、尚未归档的 `share-existing-account-login-flow`。规范同步时须先合入该变更，再合入本变更对同名 requirement 的调整，保留共享登录和个人工作区选择语义。本次仅创建规划产物，不改代码、主规范或其他活动变更，不新增依赖。
