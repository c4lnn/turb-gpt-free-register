# Spec Delta

## ADDED Requirements

### Requirement: 已有账号登录按认证响应选择个人工作区

注册中的已有账号常规登录与 2FA 慢路径重认证在收到 `page.type="workspace"` 的认证响应时，系统 SHALL 在检查回调地址是否缺失之前处理选区。系统 SHALL 从 `page.payload.workspaces` 中按 `kind="personal"` 筛选有效的非空 `id`，按 ID 去重并要求结果唯一。系统 SHALL 在当前会话直接向 `POST /api/accounts/workspace/select` 提交该 `id` 作为 `workspace_id`，并以选区响应的可用下一跳启动一次 OAuth 回调。无法确认唯一的有效个人工作区、选区状态与响应继续地址冲突或选区失败时，系统 MUST 显式结束登录收尾。

#### Scenario: 个人工作区在组织工作区之后

- **WHEN** 已有账号完成 TOTP 校验，响应返回 `page.type="workspace"`、指向 `/workspace` 的 `continue_url`，候选列表依次包含组织工作区和唯一有效的个人工作区
- **THEN** 系统在同一会话中将个人工作区的 `id` 提交给 `workspace/select`，并从选区响应给出的下一跳完成回调及 session 读取
- **AND** 本分支直接使用结构化候选，MUST NOT 先发 `GET /workspace` 或为取得已存在的候选补发 `client_auth_session_dump`

#### Scenario: 2FA 重认证的邮箱 OTP 响应明确选区但缺少继续地址
- **WHEN** 2FA 慢路径 OTP 验证成功，响应给出 `page.type="workspace"` 与唯一有效的个人候选，但没有 `continue_url`
- **THEN** 系统从完整响应取得个人工作区 ID 并在当前会话提交选区，随后以选区响应的下一跳完成回调及 session 读取

#### Scenario: 无法唯一确定有效个人工作区

- **WHEN** 已有账号完成验证后要选择工作区，但候选只含组织工作区、缺少有效的个人工作区 ID，或含多个不同的有效个人工作区 ID
- **THEN** 系统显式报告工作区选择失败，不提交选区、不启动 OAuth 回调

#### Scenario: 明确选区请求继承当前认证上下文

- **WHEN** 系统提交已有账号认证响应所要求的选区请求
- **THEN** 请求沿用当前会话、文档导航 ID 和非空的 `openai-auth-page`，并应用当前入口的业务请求头。注册 `existing` 分支携带六项高熵 Client Hints，2FA 慢路径沿用其默认高熵开关
- **AND** 选区请求使用为本次选区取得的 `authorize_continue` flow 的 Sentinel 凭据

#### Scenario: 选区失败或未给出可用下一跳

- **WHEN** `workspace/select` 返回错误、抛出异常，或没有给出可用的下一跳地址
- **THEN** 系统显式结束本次收尾，不启动回调或 session 读取

## MODIFIED Requirements

### Requirement: 认证终步与回调中的工作区选择兜底

`create_account` 成功但未返回 `continue_url` 时，系统 SHALL 尝试从当前 `oai-client-auth-session` Cookie 提取 `workspace_id`。回调导航落到 `/workspace` HTTP 200 页面且调用方使用通用选区规则时，系统 SHALL 按 Cookie、页面 URL 查询参数、页面 HTML 的顺序提取 ID 并调用 `workspace/select` 获取下一跳。注册的已有账号常规登录与 2FA 慢路径重认证在此类页面 MUST 从当前 Cookie 的有类型候选中确认唯一有效的个人工作区。未取得可用下一跳时，系统 MUST 显式失败。

#### Scenario: 账号创建响应缺失 continue_url 但 Cookie 携带 workspace_id

- **WHEN** `create_account` 返回成功但响应缺少 `continue_url`，且会话 Cookie `oai-client-auth-session` 中已带有 `workspace_id` 或 `workspaces[0].id`
- **THEN** 系统向 `https://auth.openai.com/api/accounts/workspace/select` 提交 `{"workspace_id": "<id>"}` 并使用响应返回的下一跳 URL 继续完成 OAuth 回调

#### Scenario: 回调重定向中途落入 /workspace 200 页面

- **WHEN** 调用方使用通用选区规则，回调某跳到达路径包含 `/workspace` 的 HTTP 200 页面
- **THEN** 系统保留完整 HTML，并按 Cookie、URL 查询参数、HTML 的优先级提取 `workspace_id`，调用 `workspace/select` 后继续逐跳回调

#### Scenario: 注册已有账号或 2FA 重认证回调只有无类型的工作区 ID

- **WHEN** 注册的已有账号常规登录或 2FA 慢路径重认证在回调中到达 `/workspace`，Cookie、URL 和页面提供的信息无法确认唯一有效的个人工作区
- **THEN** 系统显式报告工作区选择失败，不提交无法确认类型的 ID

#### Scenario: 无法提取 workspace_id 或已有账号缺少 continue_url 时直接失败

- **WHEN** 通用选区无法取得有效的 `workspace_id`，或注册的已有账号常规登录或 2FA 重认证完成验证后既没有可用 `continue_url` 也没有明确选区状态
- **THEN** 系统显式中止本次收尾
- **AND** 系统 MUST NOT 仅凭 Cookie 的工作区 ID 为缺少选区状态的登录发起选区，也 MUST NOT 重发 `/oauth/authorize` 尝试补齐地址

### Requirement: 2FA 慢路径重认证复用统一回调并在错误状态码下阻断旧态读取

2FA 慢路径 SHALL 使用同一次重认证的会话完成逐跳 OAuth 回调，并应用本规范的个人工作区规则。应用层 SHALL 只启动一次回调导航。回调失败时 MUST 结束本次收尾，MUST NOT 重放回调或读取 session。回调成功后，应用层 SHALL 在同一会话执行一次 `GET /api/auth/session`，传输层尝试另计。取得非空 `accessToken` 后，系统 SHALL 在复核绑定状态或尝试绑定前把该 token 交给调用方。注册回退更新待保存的 token，独立 2FA 立即更新账号的 token。回调失败或未取得有效 token 时，系统 MUST 结束该次绑定。

注册触发慢路径且使用服务端设备模式的新会话时，系统 MUST 在重认证 signin 前从该会话绑定服务端设备 ID。无法绑定时，系统 SHALL 结束该次重认证。

#### Scenario: 2FA 重认证回调返回 403 时不拉取旧 session
- **WHEN** 2FA 重认证的回调返回 HTTP 403
- **THEN** 系统报告失败，不重放回调、不读取 `/api/auth/session`，也不使用旧 token 开始绑定

#### Scenario: 2FA 重认证经跨站或 /workspace 回调成功后刷新 AT
- **WHEN** 2FA 重认证回调经跨站导航或个人选区成功落地，且 session 可读取有效 `accessToken`
- **THEN** 各跳导航头符合目标站契约，系统在同一会话读取一次 `/api/auth/session`
- **AND** 系统交付该 `accessToken`

#### Scenario: 2FA 重认证未取得有效 AT 时结束绑定
- **WHEN** 2FA 重认证回调成功，但 session 读取失败或响应缺少有效 `accessToken`
- **THEN** 系统结束该次绑定

#### Scenario: 重认证取得新 AT 后绑定失败
- **WHEN** 2FA 重认证取得非空 `accessToken`，随后绑定失败
- **THEN** 新 AT 已在绑定前交付，注册回退在最终保存账号时使用该 AT，独立 2FA 已更新账号的 AT

#### Scenario: 注册回退的重认证会话完成设备绑定
- **WHEN** 注册进入使用服务端设备模式的新会话进行 2FA 重认证
- **THEN** 系统在重认证 signin 前绑定该会话的服务端设备 ID，后续探测沿用该设备上下文
- **AND** 未能取得服务端设备 ID 时，该次重认证在 signin 前结束
