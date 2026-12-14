# Design

## Context

动机和范围见 `proposal.md`。

- `openai_auth.py:1581–1620` 的 `verify_login_password()` 当前仅在 HTTP 状态不小于 400 时进入失败处理；明确密码拒绝被转换为携带错误响应的 `PasswordRejectedError`，其他 2xx / 3xx 仍可能进入 JSON 解析。
- `existing_login.py:93–127` 的注册入口捕获该异常，按待发码标记和拒绝响应的继续地址选择 OTP；同一文件的重认证入口和 `account_liveness.py:480` 直接调用共享验密方法。
- `registration_flow.py:763–768` 的整轮重试排除 `existing`。`WreqSession` 仅按既有 wreq 异常类型重试，不按 HTTP 状态重试。相关配置位于 `config/openai_protocol.py`。
- 主规范仍要求密码拒绝后的 OTP 回退。已完成的 `share-existing-account-login-flow` 和 `align-registration-header-exceptions` 已引入共享循环、workspace 低熵例外及 passwordless trace 规则，但相关增量尚未全部归档。本变更须保留这些已实现的契约。

## Goals / Non-Goals

**Goals:**

- 在共享验密请求边界决定 HTTP 是否成功，让调用方收到可分类的失败，而不是错误响应中的下一步状态。
- 注册完整账号和已设密半成品使用同一个失败出口，保留凭据及现有邮箱结算规则。
- 让测试区分传输重试、HTTP 失败和应用层认证推进，证明失败不会被其他消费者转成 OTP 或本轮成功。

**Non-Goals:**

- 不修改新号 `user/register` 的设密门槛或 `PasswordRegistrationRejectedError`。
- 不调整传输重试的异常集合、次数、间隔、请求重放策略或注册整轮资格。
- 不新增人工处理状态、UI、自动恢复入口、错误码枚举或凭据迁移。
- 不修改请求头画像、Sentinel 凭据、个人工作区规则、回调 / session 预算、无密码直接 OTP 和成功验密后的合法认证步骤。
- 不把 2FA 绑定失败改为丢弃已获得登录态；外层凭据保留及部分成功规则不变。

## Decisions

### 1. 共享验密只接受 HTTP 200，并保留结构化失败

`verify_login_password()` 继续设置 `allow_redirects=False`。任何非 200 都进入失败路径：保留现有账号不可用识别；4xx / 5xx 沿用响应自身的 HTTP 异常；`raise_for_status()` 不抛错的其他 2xx / 3xx 显式构造携带原响应的 `requests.HTTPError`。状态码和挑战响应头由此仍可供现有分类器读取。

HTTP 200 继续沿用当前 JSON 解析、`auth_page` 同步和后续状态识别，不新增 JSON `success` 校验或认证状态降级。非法 JSON 和不支持的后续状态仍失败。

删除无剩余消费者的 `PasswordRejectedError`、`_PASSWORD_REJECTION_CODES` 和 `_is_explicit_password_rejection()`，同步移除导入及旧断言，不保留兼容别名。账号不可用识别、设密拒绝识别及其他仍有调用方的响应辅助方法不属于该删除范围。

### 2. 注册登录不再捕获验密错误并投递 OTP

在 `continue_existing_login()` 的注册入口直接调用验密，只有调用正常返回后才更新验密成功状态、`password_effective` 和续建观察点。移除依据失败正文或待发码标记恢复认证的分支。

`pending_passwordless`、`_deliver_otp()` 和 `request_login_otp()` 仍用于无可用密码、入口不支持密码，以及成功验密后服务端明确要求的 OTP 路径。错误响应中的继续地址不交给这些方法。

失败不清空或覆盖已保存的正式密码、候选密码和旧登录态，也不把候选密码提升为正式密码。旧账号记录或旧 AT 的存在不替代本轮认证成功。

### 3. 两层重试维持各自边界

传输重试继续由 `WreqSession` 负责，当前默认首次请求加 2 次重试，配置可覆盖；只适用于既有 `ConnectionError`、`TlsError`、`ProxyConnectionError` 和 `TimeoutError`。连接重置等不属于该集合的错误不新增重试。

收到 HTTP 响应即返回验密边界；即使此前发生过网络重试、仍有剩余传输预算，也不因为响应非 200 再提交验密。网络重试耗尽或其他传输异常继续保留原异常映射和异常链。

注册 `existing` 的整轮资格仍为否，包括带挑战头的 HTTP 错误被分类为 `network` 的情形。不改全局整轮判断，不把未知 HTTP 错误转换成网络错误。

### 4. 消费者保留自己的外层收口

| 消费者 | 验密失败后的结果 |
| --- | --- |
| 注册主认证中的 `existing` | 返回失败结果，由任务层记为 `failed`；不转 OTP、不整轮重试，邮箱状态和回池计数沿用既有保护规则 |
| 注册 2FA 回退或独立 2FA 慢路径 | 结束本次重认证，不开始新的绑定；原有 AT / 凭据保留、失败或部分成功结算不变 |
| 查活 | 结束本次登录校验，按查活原有结果分类收口，不因为验密失败改走邮箱 OTP |

`registration_failure.py` 不新增消息文本判断。明确账号不可用保持 `account`，携带挑战头的普通 HTTP 异常保持 `network`，其他 HTTP 失败保持 `unknown`；移除关于已删除专用密码拒绝异常的过时说明和测试。

### 5. 替换旧场景并保留请求头契约

`test_registration_pipeline.py` 中原本断言验密拒绝后 OTP 成功的用例改为断言本轮失败、没有后续请求、没有整轮重试且凭据不变。失败响应含 send 地址、入口待发码标记以及二者同时存在的情况都须覆盖。

passwordless trace 和高熵 Client Hints 的成功路径断言改用无可用密码或服务端不支持密码的直接 OTP 路由；保留请求级字段、关联 ID 和同文档状态传递的验证，不删除合法 OTP 的头部覆盖。失败路径不再承担成功发码的测试职责。

相关流程文档须把“验密失败切换 OTP”改为“验密失败停止认证”，并区分网络传输重试和整轮重试。密码错误与一般验密失败不混用，日志不输出原始错误正文、凭据或动态认证标识。

### 6. 增量规范依赖

三条包含验密失败回退场景的旧要求使用 `REMOVED Requirements` 明确废止，并以 `ADDED Requirements` 声明替代契约：

- 密码优先路由要求由「已有账号密码优先认证与受限续建」替代。
- passwordless trace 要求由「合法 passwordless 发码省略诊断 trace 并保留认证关联头」替代。
- existing 业务高熵要求由「Existing login business requests preserve high-entropy headers with the workspace exception」替代。

各项 `Migration` 明确保留合法成功路径及其头部契约；其他已有要求不删除，能力目录不改名。

本变更的 delta 使用已完成的共享登录和请求头例外契约为基线。其中旧 passwordless trace 要求由 `align-registration-header-exceptions` 新增，归档同步本变更前必须先同步该前置增量。共享登录及高熵覆盖先应用 `share-existing-account-login-flow`，再保留请求头例外变更的选区低熵规则；失败分类先保留 `fix-registration-probe-challenge-classification` 的探测例外，再应用本变更对旧密码拒绝场景的替换。

不修改这些已完成变更的原始 artifacts。本变更的 delta 在相关前置增量之后同步，避免恢复已取消的验密回退场景；本次 propose 和后续代码实施都不自动归档或同步主规范。

## Risks / Trade-offs

- 验密失败后不能靠邮箱 OTP 自动救回本轮登录 → 保留密码、候选密码和脱敏失败信息，由人工核对凭据或服务端故障后重新操作。
- 普通 429 / 5xx 不自动重跑登录，短暂服务故障也可能使任务结束 → 保留 HTTP 状态和响应头，不把这些错误误报成密码不正确，也不扩大重试导致重复验密。
- 其他 2xx / 3xx 不再被当作可继续的验密响应 → 使用完整状态码矩阵及携带继续地址的响应覆盖，证明成功边界只有 HTTP 200。
- 共享验密变化会影响查活和 2FA 重认证 → 运行直接消费者的定向回归，保留各入口原有失败结算和已获得登录态。

## Migration Plan

无数据库、配置或依赖迁移。实施时一次性更新共享方法、调用方和相关断言，删除专用拒绝分类，不提供旧行为开关。部署前运行定向验证；若需回退，应连同调用方、断言和文档整体回退，不能只恢复异常类或单条 OTP 分支。
