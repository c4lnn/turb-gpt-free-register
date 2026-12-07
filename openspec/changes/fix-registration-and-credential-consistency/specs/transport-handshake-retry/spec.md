# Spec Delta

## ADDED Requirements

### Requirement: HTTP 诊断使用脱敏地址与异常摘要

注册及其共享 HTTP 传输诊断中的 URL MUST 只显示主机与路径，相对地址只显示路径。Cookie 变化日志 MUST 仅显示 Cookie 键名。重试、熔断和异常诊断 MUST 保留适用的异常类型、HTTP 状态或重试次数，并在日志、异常链渲染及用户可见任务错误中省略敏感 URL 成分与凭据值。程序可继续读取原始响应及异常链。

#### Scenario: Cookie 变化与熔断诊断省略 URL 查询、片段及用户信息

- **WHEN** 一个带动态 query 和片段的地址触发 Cookie 变化观察或熔断诊断
- **THEN** 地址只显示主机与路径，Cookie 观察只显示键名，熔断日志保留 HTTP 状态
- **AND** 日志省略 query、片段、URL 用户信息及 Cookie 值

#### Scenario: 重试耗尽的异常链含敏感 URL

- **WHEN** 传输瞬断重试或最终失败，且底层异常文本或其异常链包含带 `auth_page`、OAuth `state` 或凭据的 URL
- **THEN** 重试和最终失败诊断仅展示安全地址与结构化错误信息，日志及任务错误均不包含敏感值
- **AND** 程序仍可按异常类型及原始响应和异常链处理错误
