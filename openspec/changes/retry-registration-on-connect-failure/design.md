# Design

## Context

[Proposal](proposal.md) 定义设密调用可触发整轮重试的条件。`WreqSession.request()` 在同一会话内尝试请求，再把最终的 wreq 异常映射为 `requests` 异常，原生建立连接错误、发送后重置和响应解码错误都可能表现为 `requests.ConnectionError`。`register_user()` 关闭重定向，并在编排层的 `submission_unknown` 状态下调用。

## Goals / Non-Goals

- 将一次请求的发出状态从传输层传到注册编排，保留现有异常类型和异常链。
- 复用现有的整轮预算、停止信号和邮箱结算入口。每一轮都通过现有会话构造入口确定路由。

## Decisions

### 传输层为整个调用记录未发送证据

在 `WreqSession.request()` 现有循环内聚合发出状态。只有 `wreq.ConnectionError`、`wreq.TlsError` 或 `wreq.ProxyConnectionError` 且明确发生在发送当前请求前，才计为有证据的未发送尝试。响应已开始、响应读取失败、请求发送后中断和无法区分阶段的超时都令本次调用失去该证据，后续尝试无法恢复它。

耗尽并映射异常时，在现有 `requests` 异常上附带 `request_not_sent` 结构化信号，只在所有尝试都有未发送证据时设为真。沿用同会话的次数、退避、异常映射和 `__cause__`。以整次调用为依据可覆盖先超时再握手失败的序列。

### 在设密调用边界归一密码状态

设密调用前按邮箱保存候选密码并设置 `submission_unknown`。`register_user()` 返回成功后确认设密并持久化正式密码。设密调用抛出带 `request_not_sent` 证据的传输异常时，将该轮恢复为 `not_attempted` 并原样向上抛出。明确拒绝沿用 `rejected`，其他异常进入现有失败分流。外层据失败类别、账号类型、密码状态和已确认密码的落库状态决定是否重试。下一轮复用已保存的候选密码。

### 复用现有代理选择入口

`run_registration()` 将原来的 `proxy` 参数传入每一轮。`BrowserSession(proxy=None)` 每轮调用 `pick_proxy()`，后者通过 `random.choice(PROXY_POOL)` 抽取候选。显式传入的代理或空字符串分别指定固定出口或直连。重试日志使用“开启新一轮”描述操作，具体出口以新会话使用的路由为准。

## Risks / Trade-offs

- 通用连接错误可能出现在发送前或发送后。只有适配器提供整个调用均未发出的证据时，编排才允许重试。
- 超时类型不区分连接阶段与响应阶段。记录过超时的设密调用保留 `submission_unknown`，即使最后一次抛出明确的连接建立错误。
- wreq 对失败阶段的分类是可信证据的前提。使用现有本地传输故障夹具区分连接建立、代理连接和请求发出后中断，并覆盖一次调用内的混合失败序列。

## Migration Plan

继续使用现有配置，候选密码单独保存在中间凭据中。归档时先同步 `fix-registration-and-credential-consistency` 和 `require-password-success-for-signup`，再应用本变更的两个完整 `MODIFIED` 需求块。
