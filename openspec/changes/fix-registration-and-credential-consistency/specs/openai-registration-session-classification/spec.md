# Spec Delta

## ADDED Requirements

### Requirement: dump 分类数据仅从 HTTP 200 响应读取

注册入口的 `client_auth_session_dump` 探测 MUST 在消费分类 JSON 和同步 `auth_page` 之前确认 HTTP 状态为 200。遇到其他状态 MUST 结束本次探测，不得使用该响应作为分类数据。HTTP 4xx 与 5xx MUST 保留既有账号不可用判断和后续错误分类所需的结构化响应信息。

#### Scenario: 非 200 的 2xx 或 3xx 即使有合法分类数据也拒绝

- **WHEN** dump 返回 HTTP 201 或 302，且响应正文包含可用的分类字段及新的 `auth_page`
- **THEN** 系统在读取 JSON 前中止分类，保留原有 `auth_page`，并按 `classification_probe` 阶段的 `account_state_unknown` 失败处理

#### Scenario: HTTP 4xx 和 5xx 保留原有结构化失败分类

- **WHEN** dump 返回 HTTP 4xx 或 5xx
- **THEN** 系统沿用结构化账号不可用识别，其他 HTTP 错误保留响应状态及响应头供既有分类器判定
- **AND** 未识别为账号不可用时，带 `cf-mitigated: challenge` 的 HTTP 错误仍归为 `network`，包括带此标记的 403。无该标记的 403 或 5xx 归为 `unknown`
