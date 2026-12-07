## MODIFIED Requirements

### Requirement: 注册收尾回调与 Session 拉取独立重试且 GET 不带 Content-Type

注册收尾 SHALL 将「跟随 OAuth 回调」和「读取 `GET /api/auth/session`」作为两个阶段。应用层 SHALL 只启动一次回调导航并逐跳跟随。回调返回错误状态或抛出异常时，应用层 MUST 结束本次收尾，MUST NOT 重放原始 `continue_url` 或进入 session 读取阶段。回调普通失败 SHALL 沿用现有注册收尾失败分类并保留原始异常链。单跳请求适用既有传输层重试规则。

回调成功后，`GET /api/auth/session` SHALL 在同一会话内独立执行有界重试，现有上限为 5 次尝试。首次取得非空 `accessToken` 后 SHALL 结束读取阶段，MUST NOT 重放回调、追加 `client_auth_session_dump` 或再读取 session。该 GET 请求 MUST 省略 `Content-Type`，共享 NextAuth 头构造的默认 `Content-Type` 行为保持原有契约。

#### Scenario: 注册回调遇连接重置或 HTTP 错误时结束收尾

- **WHEN** 注册收尾的回调导航因连接重置、HTTP 403 或临时 HTTP 502 失败
- **THEN** 应用层仅执行这一次回调导航，不从原始 `continue_url` 重放回调，也不读取 `GET /api/auth/session`
- **AND** 回调失败按现有注册收尾规则归类为 `unknown`，保留原始错误的异常链

#### Scenario: 回调成功但 session 临时失败时只重试 session

- **WHEN** 注册收尾的回调导航已成功，随后的 `GET /api/auth/session` 因临时 502、网络抖动或未及时出现 `accessToken` 而失败
- **THEN** 系统在退避后仅重新调用 `GET /api/auth/session`，不再请求原始 `continue_url`
- **AND** session 读取阶段最多尝试 5 次，取得非空 `accessToken` 即结束，耗尽预算则报告 session 读取失败

#### Scenario: 回调与 session 遇停止信号立即中止

- **WHEN** 注册收尾任一阶段抛出任务停止信号
- **THEN** 系统立即向上抛出停止信号，不进入重试退避

#### Scenario: GET /api/auth/session 请求头不含 Content-Type 且单次成功即止

- **WHEN** 系统发起 `GET /api/auth/session` 获取 `accessToken`
- **THEN** 发出的请求头不包含 `Content-Type` 字段，调用方直接查询通用 NextAuth 头构造时仍使用其默认值
- **AND** 获取到非空 `accessToken` 后不再发起 `client_auth_session_dump` 或第二次 `GET /api/auth/session`
