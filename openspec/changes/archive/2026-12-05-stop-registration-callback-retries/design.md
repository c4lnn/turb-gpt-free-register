## Context

`_finalize_registration_session()` 通过同一个重试 helper 分别执行 OAuth 回调和 session 读取。回调阶段对普通失败耗尽尝试后抛出 `RuntimeError` 并保留 `__cause__`。注册失败分类器读取最外层异常，据此决定任务失败类别和邮箱处理。`WreqSession` 将原生 `ConnectionResetError` 映射为 `requests.ConnectionError` 并保留异常链。

## Goals / Non-Goals

**Goals**

- 将回调导航的调用次数限制在注册编排层，同时保留共享 helper 的逐跳重定向、工作区选择和状态检查。
- 保持回调失败的分类边界和错误原因可追踪，并明确区分回调失败与 session 读取重试耗尽。

**Non-Goals**

- 查活和独立 2FA 重认证的回调策略、各协议消费者的传输层重试策略，以及其他文档的合并。

## Decisions

1. 在注册收尾直接执行一次 `follow_oauth_callback()`，继续传递现有导航参数和 `raise_for_status=True`。回调失败时停止收尾，不做退避、熔断重置或余下的 session 读取。继续使用通用重试 helper 会从原始 `continue_url` 重放整条链，而应用层无法根据连接中断判断授权码是否已被消费。
2. 在注册回调边界用阶段错误包装普通异常并保留 `__cause__`，错误消息标明回调失败，避免使用「重试耗尽」。空 `continue_url` 的校验与 `StopRequested`、`TooManyRedirects`、`ValueError` 的直接传播沿用现有行为。若直接抛出底层 `requests.ConnectionError`，最外层异常会被分类为 `network`，可能改变新号邮箱去向。
3. 回调成功后继续执行一次现有 `post_auth` 等待，再进入 session 读取的独立重试。沿用最多 5 次尝试及原退避、熔断重置规则。首次取得非空 `accessToken` 即返回结果，session 失败只影响读取阶段。

## Risks / Trade-offs

- 回调单次应用层失败后即结束，即使失败发生在授权码消费前。这个取舍让回调结果不确定时的行为保持一致。
- 一次应用层导航仍可产生多跳请求。单跳传输层继续对符合条件的异常重试，例如 `TimeoutError`。文档须把应用层不重放整条链的边界写清楚。

## Migration Plan

部署与回滚随应用版本一起进行，无数据或配置迁移。
