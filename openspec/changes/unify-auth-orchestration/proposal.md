# Proposal

## Why

注册、主动设置 2FA、注册后绑定失败的重认证和查活需要处理相同的认证状态，却分别维护推进和收尾逻辑。已设密但未建档的账号与完整账号可能从相同状态开始，过早选择整条流程会让入口分类、建档权限和登录成功混为一谈。

## What Changes

- 注册、2FA 重认证、查活共用一次认证的编排与结果交付契约。保留每个入口自己的握手、初始状态来源、可用验证方式、回调规则和重试预算。已有授权状态直接交接，不为复用而重做认证。
- 只有注册业务可授权白板号设密、建档或已有身份续建。依本轮证据决定是否允许补资料，不从初始落点、已有密码或验密成功推断账号已完整。
- 认证结果交付给仍持有会话的业务方。已有因子验证属于认证；新 TOTP 绑定独立于认证，注册同会话绑定、注册回退与主动设置共用绑定服务。账号保存、任务结算、查活结果及套餐查询仍由各业务负责。
- 更新查活必须独立编排的限制，保留其业务权限隔离以及 Codex OAuth 的独立性。本次不增删认证请求，不调整 2FA 严格探测（含 `authorize_continue`）、注册落点分类、绑定成功条件或失败回退策略。

## Capabilities

### New Capabilities

- `openai-auth-orchestration`: 约束一次认证的目的、步骤授权、认证结果与会话交付，以及各业务消费结果时的副作用边界。

### Modified Capabilities

- `openai-registration-session-classification`: 将模块隔离要求改为按业务目的隔离权限与协议行为，允许查活共享认证编排，保留注册分类、请求和回调约束。

## Impact

- 涉及 `core/openai/auth/` 的共享登录及会话处理、`register/registration_flow.py` 和 `account/` 下的 `account_export.py`、`twofa_service.py`、`account_liveness.py`、`live_check_service.py`。迁移相应离线测试和流程文档。
- 与未归档的 `share-existing-account-login-flow`、`align-registration-header-exceptions` 存在同名隔离条款，合并次序见设计。保留当前工作区的验密失败即停止、注册未知落点结束本轮和激活判定。
- 不变更外部 API、任务状态、账号存储结构、配置项、依赖或部署方式。不把本次重构视为对某次 SDK 异常的修复。
