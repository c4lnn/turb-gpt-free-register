# Proposal

## Why

`_activate_totp()` 对非 200 响应仅调用 `raise_for_status()`，因此 201、204 及函数实际收到的 3xx 等不抛 HTTP 异常的响应仍会返回成功；现行 2FA 文档却将其描述为非 200 进入失败处理。需要把共享激活函数收紧为仅接受 HTTP 200，并明确这不等于校验响应 JSON 的 `success` 或保证远端 MFA 已启用。

## What Changes

- `POST https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment` 返回给共享激活函数的响应必须为 HTTP 200，其他状态一律抛异常，不得返回成功；4xx / 5xx 保留原 HTTP 异常及响应，其他非 200 状态显式抛出携带响应的 HTTP 异常。
- 注册同会话快路径、独立 2FA 的现有 AT 尝试、重认证后的绑定统一使用该判定。失败交由各自现有编排处理，不在激活函数新增重试、重认证或状态查询。
- 保持 HTTP 200 的现有接受规则：不解析响应 JSON 来决定激活是否通过，不要求 `success: true`；正文为空、不可解析、缺少该字段或字段为 `false` 均不新增失败条件。这是本地接受约定，不是远端业务成功的证明。
- 保持激活后的 `mfa_info` 复核仅作诊断：普通查询异常或报告未启用均不推翻已接受的 HTTP 200，停止信号继续上抛。保留 pending secret 的早落盘、现有恢复以及账号已保存但要求的 2FA 未完成时的部分成功规则。
- 同步两份现行 2FA 流程与 OSS 对照文档，区分本地判定、抓包中的成功样本和服务端契约。增加状态码边界及调用方失败处理的定向回归。

## Capabilities

### New Capabilities

- `openai-totp-enrollment`：规范 OpenAI 远端 TOTP 绑定的激活响应接受条件、向调用方交接失败以及激活后诊断复核的边界，适用于注册与独立 2FA 的共享实现。

### Modified Capabilities

无。`account-totp-management` 约束本地手工密钥管理，`openai-registration-2fa-headers` 约束 HTTP 请求头；本变更新增远端绑定的响应判定契约，不改变这两项能力或 `registration-failure-outcome` 的任务结算规则。

## Impact

- 实现维护点：`core/openai/account/account_export.py` 的 `_activate_totp()`；其调用方 `setup_2fa_inline()`、`setup_2fa()` 及 `core/openai/register/registration_flow.py` 的 `_setup_registration_totp()` 保留既有失败编排。
- 回归范围：`tests/test_account_export_twofa.py`、`tests/test_registration_pipeline.py`、`tests/test_request_header_consumers.py`，覆盖非 200 不得成功、HTTP 200 不受正文格式影响、pending secret 与回退及诊断边界。
- 文档：`doc/registration-2fa-flow-summary.md`、`doc/registration-2fa-oss-comparison.md`；核对根 `README.md` 的 2FA 说明，无该判定描述则不修改。
- 不新增配置、依赖、数据库迁移或正常成功路径请求；请求头、请求体、传输层重试与自动重定向策略不变。新的非 200 拒绝可能使这些异常响应进入既有调用方回退，这是本次有意的行为变化。
- 本轮只生成规划产物，不修改实现、测试或现行项目文档，不同步主规范、不归档，也不执行真实账号操作。
