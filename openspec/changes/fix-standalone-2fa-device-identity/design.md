# Design

## Context

动机见 [proposal.md](proposal.md)。实现约束来自以下现状：

- `twofa_service.py:230` 以账号级 `fingerprint_seed` 创建普通 `BrowserSession`；`session.py:149–159` 由此派生初始设备 ID。该 seed 同时影响其他会话字段，不能为修复设备身份而整体删除或重建画像。
- `account_export.py:567–603` 的重认证先请求正式 CSRF，再用 `session.device_id` 构造 signin 的 `ext-oai-did`。`openai_auth.py:500–556` 同样以它构造 Sentinel 输入及 challenge 请求体。
- `session.py:453–465` 与 `sentinel-runner.js:1228–1245` 对已有设备 Cookie 保留原值；SDK 从 `En.getCookies()["oai-did"]` 读取返回 ID。现有失败诊断已证明输入时设备身份分叉，但没有证明本次是哪一个响应首次下发或覆盖 Cookie。
- `BrowserSession.get_server_device_id()` 已提供真实 Jar 的 ChatGPT 根路径、非空、未过期及唯一候选判定。不能改用可能补入本地值的 Cookie 导出字符串作为权威来源。
- `_trigger_reauth_with_retry()` 同时被其他业务复用；它的步骤重试与底层传输重试不是第二次完整认证。注册回退另有服务端设备 warmup，不应迁移到主动任务的 AT 快路径。

辅助设备字段证据来自 `captures/login-password-2fa.json`：只核对 signin 至密码验证区间，不作完整流程或请求顺序对照。`source.id=8947` 的 signin Cookie、`8952` 的 authorize Cookie 与 query `device_id`、`9465` 的密码验证 Cookie 和 `openai-sentinel-token.id` 相同，后者 flow 为 `password_verify`。该关系支持统一身份，不证明浏览器 ID 生成算法或本次失败 Cookie 的来路；未在此核对正式 CSRF token 的消费关系，也未比较后续 2FA。

## Goals / Non-Goals

**Goals:**

- 将身份选择放在正式 CSRF 响应已进入 Jar、首次 signin 尚未构造的位置，避免使用响应前的过时快照。
- 仅主动 2FA 显式启用新策略；绑定值的生命周期等于一次重认证握手的步骤重试作用域。
- 用真实 Cookie Jar 的离线场景验证协议字段和凭据交付，不把 Mock 的赋值调用当作修复证据。

**Non-Goals:**

- 不调整普通会话构造默认值，不把全部后台任务改成注册的 `server_device_id` 模式。
- 不更换设备 seed、代理、地区画像、非设备 ID、Cookie 存储或 SDK 算法，不复制注册国家门禁。
- 不为 Cookie 缺失新增 warmup、额外 CSRF、完整认证循环或传输重试预算；不通过删除 Auth document 预热来回避身份冲突。

## Decisions

### 1. 在既有正式 CSRF 后绑定，而不是增加设备预热

复用 `_trigger_reauth()` 中当前正式 CSRF 请求及成功条件。响应被传输层写入当前 Jar、CSRF token 可供当前 signin 消费后，先检查停止信号，再读取 `get_server_device_id()`。

首次有效值覆盖本轮普通会话的本地派生 `session.device_id`，然后才构造 signin query、请求头和请求体。其他 seed 派生字段保持不变。绑定不写 Cookie、不持久化账号设备字段，也不要求该 Cookie 必须在本次响应重新下发。

这个位置同时满足字段来源和顺序要求；提前在任务创建时绑定拿不到后续响应的设备身份，额外 warmup 则增加往返且引入另一份 CSRF token。正式 CSRF 失败时仍先适用原握手错误规则，即使错误响应带 Cookie 也不能直接 signin。

### 2. 用显式入口策略隔离共享调用方

在 `setup_2fa()` 和 `_trigger_reauth_with_retry()` 增加默认关闭的关键字策略 `bind_device_from_csrf`。仅 `twofa_service._run_twofa()` 显式传入 `True`；实际准备仍位于 `setup_2fa()` 已决定进入重认证之后，不在现有 AT 初查或绑定之前执行。

`_trigger_reauth()` 接收私有的可选 `before_signin` 准备回调，在正式 CSRF 成功后、signin 字段构造前调用。准备逻辑由启用策略的重试作用域提供；不启用时不改变现有调用行为。该回调只解决请求间的确定时点，不成为全局会话钩子或第二套认证框架。

注册及注册回退保留既有初始化；查活沿原重认证策略；Codex 不获得本次策略。新增参数实施前需检查 `setup_2fa()` 和两个握手函数的全部引用，迁移相关调用与断言，不添加别名或包装兼容层。

### 3. 一次绑定值跨步骤重试复用

绑定值保存在一次 `_trigger_reauth_with_retry()` 调用的局部闭包中，不新增数据库字段或全局状态：

1. 绑定值尚未确定：成功的正式 CSRF 后读取唯一有效 Cookie，缺失则终止；有效则绑定并记住该值。
2. 绑定值已经确定：后续握手尝试的正式 CSRF 成功后重新读取，必须仍为同一值；缺失、失效、歧义或不同值均终止。
3. 检查停止信号后才发送 signin。绑定前的 CSRF 失败不固定设备值；已经进入 signin 后不能因步骤重试选用新身份。

不改变现有临时 HTTP 或传输错误的步骤预算。上述校验发生在业务层每次 signin 之前，不改写底层自动重发的请求，也不承诺 POST exactly-once。

后续严格探测、密码和邮箱验证继续读取已绑定的会话身份。若 Auth 可见 Cookie 后来发生变化，保留当前 SDK 一致性检查及布尔诊断，在使用不匹配 token 提交认证前失败；不能采用返回 ID 重新绑定、覆盖 Cookie 或重解来继续流程。

### 4. 设备错误与 HTTP、SDK 错误分别诊断

在 `account_export.py` 增加专用 `TwofaDeviceContextError`，仅携带固定原因枚举：首次绑定不可用为 `cookie_unavailable`，已绑定后的后续握手不能维持身份为 `identity_changed`。它不包含响应正文、Cookie 或设备 ID。

`_is_retryable_reauth_error()` 显式将该类型判定为不可重试，不依赖异常文案中的关键词。`twofa_service._failure_result()` 映射为：

| 字段 | 值 |
| --- | --- |
| `error_stage` | `reauth` |
| `failure_category` | `device_context` |
| `error_code` | `reauth_device_context` |
| `device_context_reason` | 上述两个固定值之一 |
| `retryable` | `False` |

新字段通过原任务结果和安全错误文本保存，不扩展数据库 schema，不宣称任意结果字段均有独立持久化列。无失败 HTTP 响应时不填 `http_status`，不沿已处理的初查 401 归因，不制造 SDK 分类。后续真实 `SentinelSDKError` 仍按原类型、阶段、分类和布尔字段交付。

保留 `twofa_stage("reauth")`、新 AT 先写回再复查、任务占用以及 `finally` 唯一释放的职责。停止检查不包装为设备异常；设备准备失败尚未取得新 AT，不触发 token 或密钥写回，也不清除旧凭据。

### 5. 验证协议结果而不是内部调用次数

新增和迁移测试限定在离线受控传输、真实 Cookie Jar 与隔离存储中；仅模拟 HTTP 响应和 SDK 外部边界，不发真实登录或绑定。覆盖：

| 场景 | 可观察判据 |
| --- | --- |
| 本地初始 ID 与 CSRF 后 Cookie 不同 | signin query、后续 Sentinel 请求体、SDK 初始化和正常投影的 Cookie ID 使用同一值；signin 消费当前 CSRF token |
| Cookie 已存在且本次未重下发 | 正常使用唯一有效值，无额外 warmup 或 CSRF |
| Cookie 缺失、空白、过期、错误域、非根路径或重复候选 | signin 未发出，输出安全设备错误，不以本地值兜底 |
| 绑定前 CSRF 暂时失败后成功 | 只在成功响应后首次绑定，保持原步骤预算 |
| signin 临时失败后 Cookie 保持或变化 | 保持时沿用同一身份；变化、缺失或歧义时不再发送 signin |
| 后续 Auth Cookie 与绑定值冲突 | 原 SDK 校验仍拒绝，不提交不匹配 token，不改 Cookie、不重解或重认证 |
| 在响应后取消 | 无后续 signin 或绑定，停止独立传播且资源释放一次 |
| AT 快路径、登记准入、新 AT 写回及共享调用方 | 原业务结果和请求头策略保持，设备策略不扩散至其他入口 |
| 日志与错误摘要 | 固定枚举和布尔字段保留，原始凭据与动态设备值不出现 |

定向回归使用 `test_account_export_twofa`、`test_account_totp_manual`、`test_request_header_consumers`、`test_openai_auth_registration_flow`、`test_sentinel_runner_alignment` 的相关测试，以及注册回退、查活共享握手的现有测试。所有 Python 执行使用项目 `.venv`，在最后一次实施修改后运行；不以全套测试或真实远端任务替代这些场景。

## Risks / Trade-offs

- [正式 CSRF 成功但未提供可用设备 Cookie] → 明确提前失败；接受这一兼容性收紧，不隐藏增加 warmup 或使用本地 ID。
- [后续 Auth 响应仍可能改变设备 Cookie] → 本计划不声称服务端永不轮换；保留 SDK 校验、固定本轮身份及来源布尔诊断，冲突时停止而不是跨身份继续认证。
- [共享握手函数的新增参数可能影响其他入口] → 策略默认关闭且仅主动队列启用，覆盖注册回退、查活和请求头消费者的回归。
- [底层超时重试可能重放 POST] → 维持 `transport-handshake-retry` 契约；身份准备不增加业务重放，也不改变底层行为。
- [离线用例不能证明真实服务端接受] → 以字段来源、身份连续及安全停止为离线验收边界；不把旧日志或既有浏览器样本当作修复后的实发成功。

## Migration Plan

- 无依赖、配置和存储迁移。前序实现保持现状；规范同步顺序为 `require-http-200-for-totp-activation`、`limit-standalone-2fa-reauth`、本变更。本轮不同步或归档这些变更。
- 实施通过定向离线回归后，重启对应服务加载代码；测试环境保持 `5100`，生产环境保持 `5000`。部署不自动重新执行既有失败任务，不自动发起真实 2FA 设置。
- 回滚时恢复本次代码及对应当前行为文档并重启，不恢复旧 Cookie、不清空凭据，不撤销已持久化的新 AT 或已确认的 TOTP 状态。
