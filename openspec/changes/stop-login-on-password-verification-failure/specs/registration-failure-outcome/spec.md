# Spec Delta

## MODIFIED Requirements

### Requirement: 注册失败时按结构化信号判定失败类别

注册任务失败时，系统 SHALL 判定失败类别并记录到任务记录。失败类别取值为 `network`、`account`、`unknown` 之一。判定 SHALL 只依据异常类型与异常对象携带的结构化字段，MUST NOT 对错误消息文本做关键词匹配。

#### Scenario: 传输层异常归为网络类
- **WHEN** 注册因 `requests.ConnectionError`、`requests.Timeout` 或 `requests.ProxyError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: 预检出口观测的传输层异常归为网络类
- **WHEN** 注册预检对 `cloudflare.com/cdn-cgi/trace` 的请求因 `requests.ConnectionError`、`requests.Timeout` 或 `requests.ProxyError` 失败
- **THEN** 失败类别为 `network`，不是 `unknown`
- **AND** 该失败在账号创建之前发生，可以触发整轮重试

#### Scenario: 注册入口兜底探测的传输异常归为网络类
- **WHEN** 提交设密请求前，注册入口的 `POST /api/accounts/authorize/continue` 兜底探测因 `requests.ConnectionError`、`requests.Timeout` 或 `requests.ProxyError` 失败
- **THEN** 失败类别为 `network`，错误阶段为 `classification_probe`
- **AND** 有剩余整轮预算时，系统保持邮箱占用并用新会话重试

#### Scenario: 注册入口兜底探测收到挑战 403 时结束任务
- **WHEN** 设密请求提交前，注册入口的 `POST /api/accounts/authorize/continue` 兜底探测返回 HTTP 403，且响应带 `cf-mitigated: challenge`
- **THEN** 系统以 `unknown` 结束当前任务，即使仍有整轮重试预算。错误阶段为 `classification_probe`，错误码为 `classification_probe_challenge`，任务错误和日志记录脱敏的挑战诊断
- **AND** 本轮请求止于兜底探测。任务仍占用未建档的池中邮箱时，该条目标记为 `failed`，回池次数保持原值

#### Scenario: 注册入口兜底探测返回普通 HTTP 403 时结束任务
- **WHEN** 注册入口的 `POST /api/accounts/authorize/continue` 兜底探测返回不带 `cf-mitigated: challenge` 的 HTTP 403
- **THEN** 失败类别为 `unknown`，错误阶段为 `classification_probe`，错误码为 `classification_probe_failed`，任务在当前轮结束

#### Scenario: 注册入口兜底探测返回普通 HTTP 502 时结束任务
- **WHEN** 注册入口的 `POST /api/accounts/authorize/continue` 兜底探测返回普通 HTTP 502 响应
- **THEN** 失败类别为 `unknown`，错误阶段为 `classification_probe`，错误码为 `classification_probe_failed`，任务在当前轮结束

#### Scenario: 预检出口观测的 HTTP 非 200 仍归为未知类
- **WHEN** 预检的出口观测请求返回非 200 状态码（407 除外），或其响应无法解析
- **THEN** 失败类别为 `unknown`

#### Scenario: Sentinel 请求的网络失败归为网络类
- **WHEN** 注册因 category 为 `sentinel_network_failed` 的 `SentinelRequestError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: Sentinel 服务返回错误或响应无效归为网络类
- **WHEN** 注册因 category 为 `sentinel_service_failed` 或 `sentinel_challenge_failed` 的 `SentinelRequestError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: Sentinel 求解失败归为网络类
- **WHEN** 注册因 category 为 `protocol_error`、`flow_mismatch`、`invalid_challenge`、`no_requirements`、`empty_main_token` 或 `token_context_mismatch` 的 `SentinelSDKError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: 代理连接失败归为网络类
- **WHEN** 注册因 category 为 `proxy` 的 `RegistrationGeoError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: 账号已废归为账号类
- **WHEN** 注册因 `AccountUnusableError` 失败
- **THEN** 失败类别为 `account`

#### Scenario: 409 和 5xx 归为未知类
- **WHEN** 注册因 `requests.HTTPError` 失败，状态码为 409（含 `already exists`）或 5xx，且响应头未标识 Cloudflare 挑战
- **THEN** 失败类别为 `unknown`

#### Scenario: 带 CF 挑战标记的通用 HTTP 错误归为网络类
- **WHEN** 兜底探测之外的注册请求因 `requests.HTTPError` 失败，且响应头 `cf-mitigated` 的值为 `challenge`，与状态码无关
- **THEN** 失败类别为 `network`

#### Scenario: 非 CF 的 403 归为未知类
- **WHEN** 注册因 `requests.HTTPError` 失败，状态码为 403，响应没有 `cf-mitigated: challenge` 头
- **THEN** 失败类别为 `unknown`

#### Scenario: 地域门禁失败归为未知类
- **WHEN** 注册因 category 为 `geo_mismatch`、`geo_incomplete`、`geo_service` 或 `geo_parse` 的 `RegistrationGeoError` 失败
- **THEN** 失败类别为 `unknown`

#### Scenario: 本地环境缺失归为未知类
- **WHEN** 注册因 category 为 `sdk_missing`、`node_missing`、`requirements_missing`、`sdk_exec_failed`、`closed` 或 `timeout` 的 `SentinelSDKError` 失败
- **THEN** 失败类别为 `unknown`

#### Scenario: 其余结构化失败归为未知类
- **WHEN** 注册因 `_RegistrationFailure` 或其他未命中更具体结构化分类的认证步骤失败
- **THEN** 失败类别为 `unknown`

#### Scenario: 验密普通非 200 响应归为未知类
- **WHEN** 已有账号验密因非 200 响应失败，该响应既未明确标识账号不可用，也不带 `cf-mitigated: challenge`
- **THEN** 失败类别为 `unknown`，即使错误正文含密码错误码、密码错误文案或下一步认证地址
- **AND** 任务保留脱敏的 HTTP 诊断，不把该失败统称为密码错误

#### Scenario: 验密挑战响应保留网络分类
- **WHEN** 已有账号验密因带 `cf-mitigated: challenge` 的 HTTP 响应失败，且未命中账号不可用分类
- **THEN** 失败类别为 `network`，原响应头仍可用于分类
- **AND** 当前任务失败，不因该网络分类切换 OTP 或启动新一轮

#### Scenario: 注册任务提交线程池失败归为未知类
- **WHEN** 首次注册或人工重试的注册任务提交线程池失败
- **THEN** 任务状态为 `failed`，失败类别为 `unknown`

#### Scenario: 失败类别写入任务记录
- **WHEN** 注册任务以失败结束
- **THEN** 任务记录的失败类别字段为本次判定结果
- **AND** 后续读取该任务记录的代码可以直接取得失败类别，不需要解析错误消息

## ADDED Requirements

### Requirement: 已有账号验密失败不扩大重试且保留原凭据

已有账号登录及已设密半成品续建的验密调用 SHALL 仅沿用现有传输层的异常集合与有界重试预算，MUST NOT 新增 HTTP 状态码重试。验密最终失败后，注册任务 MUST 结束为 `failed`，即使仍有整轮预算或失败类别为 `network`，也 MUST NOT 重新握手、重跑登录或开启新一轮。系统 SHALL 保留正式密码、候选密码、既有账号数据、邮箱池状态和回池次数；人工处理继续使用现有入口，不新增自动恢复流程。

#### Scenario: 连接建立失败或超时耗尽传输预算后结束任务
- **WHEN** `existing` 分支验密因连接建立失败、TLS、代理连接失败或超时耗尽当前配置的传输重试预算，且整轮预算仍有剩余
- **THEN** 任务以 `network` 失败结束，不重新建立认证会话，不转 OTP，不开始新一轮
- **AND** 原正式密码、候选密码、邮箱池状态与回池次数保持不变

#### Scenario: 非重试集合中的连接中断直接失败
- **WHEN** `existing` 验密发生不属于现有传输重试集合的连接重置或请求发送后错误
- **THEN** 按现有异常映射结束任务，不为本变更新增同请求重试或整轮重试

#### Scenario: 网络异常重试后收到非 200 不继续重试
- **WHEN** 同一次验密在瞬时网络异常后按传输预算重试，并收到 HTTP 401、403、429 或 5xx 等非 200 响应
- **THEN** 验密立即以该 HTTP 响应失败，不消耗剩余传输预算再次重放该请求
- **AND** 注册任务按该响应的结构化分类结束，不转 OTP，也不启动新一轮

#### Scenario: 传输重试成功后正常继续登录
- **WHEN** 验密遇到允许重试的瞬时网络异常，且在既有预算内取得可解析的 HTTP 200 认证响应
- **THEN** 按该成功响应继续，不把此前瞬时失败提交为任务终态或改变邮箱池状态
