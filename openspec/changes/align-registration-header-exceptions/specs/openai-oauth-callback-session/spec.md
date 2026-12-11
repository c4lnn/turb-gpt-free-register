# Spec Delta

## MODIFIED Requirements

### Requirement: OAuth 回调统一采用逐跳手动重定向

新号注册、已有账号登录、查活及 2FA 重认证的 OAuth 回调 SHALL 关闭底层自动重定向，按 301/302/303/307/308 和 `Location` 手动逐跳跟随，上限为 30 次重定向。每跳 MUST 按目标站与来源重建导航头及 `Sec-Fetch-Site`。

`new_password` 与 `new_passwordless` 的初始回调及同一次 HTTP 重定向链 MUST 发送 `Sec-Fetch-User: ?1`，不要求点击检测或人工交互。`existing`（含续建）、查活及 2FA 慢路径 SHALL 保持首跳按入口决定、后续跳省略的策略。该头 MUST NOT 传播到 session 或其他 fetch。

`/workspace` HTTP 200 后通过选区 POST 获取新地址时，原导航链 SHALL 结束；选区 POST 及其后新导航链 MUST NOT 继承原链的 `Sec-Fetch-User`。

#### Scenario: 新号回调经 auth 中转跨站落到 chatgpt.com 首页
- **WHEN** `new_password` 或 `new_passwordless` 从 `https://auth.openai.com/authorize/continue` 开始回调，先后收到 302 指向 `https://chatgpt.com/api/auth/callback/openai` 与 `https://chatgpt.com/` 并最终返回 HTTP 200
- **THEN** 系统使用 `allow_redirects=False` 手动发出全部三跳请求，每跳均携带 `Sec-Fetch-User: ?1`
- **AND** 在同源 Auth Referer 下，第 1 跳 `Sec-Fetch-Site` 为 `same-origin`，第 2、3 跳为 `cross-site`
- **AND** 即使没有任何本地点击事件，也直接执行上述请求，不增加人工确认步骤

#### Scenario: 已有账号与查活回调首跳带激活语义且后续跳转清零并修正跨站头
- **WHEN** 已有账号或查活流程以首跳发送 `Sec-Fetch-User` 的入口策略，从同源 Referer 的 `https://auth.openai.com/authorize/continue` 出发，经 302 跨站跳转到 `https://chatgpt.com/api/auth/callback/openai` 再落到 `https://chatgpt.com/`
- **THEN** 系统关闭自动重定向并手动跟随全部三跳
- **AND** 第 1 跳携带 `Sec-Fetch-User: ?1` 且 `Sec-Fetch-Site` 为 `same-origin`，第 2、3 跳去掉 `Sec-Fetch-User` 且 `Sec-Fetch-Site` 为 `cross-site`

#### Scenario: 回调重定向超过 30 次上限
- **WHEN** 回调链连续返回超过 30 次 3xx 重定向与有效 `Location`
- **THEN** 系统中止跟随并抛出重定向超限错误

#### Scenario: 新号直接从 ChatGPT callback 开始导航
- **WHEN** 新号的继续地址直接指向 ChatGPT OAuth callback，随后重定向至首页
- **THEN** callback 与首页导航均携带 `Sec-Fetch-User: ?1`
- **AND** 随后的 `/api/auth/session` 不携带该头，仍省略 `Content-Type` 并保持注册高熵策略

#### Scenario: 新号的不同 HTTP 重定向状态保持同一发送策略
- **WHEN** 新号回调导航收到 301、302、303、307 或 308 中任一种状态及有效 `Location`，包含相对地址或跨站目标
- **THEN** 后续导航仍携带 `Sec-Fetch-User: ?1`，并按解析后的目标重建导航头
- **AND** 不将回调导航策略用于前置 authorize、邮件发码或任何 fetch 请求

#### Scenario: 选区响应开启的新导航链不继承原链策略
- **WHEN** 新号回调链到达 `/workspace` HTTP 200，系统完成既有选区 POST 并获得新的继续地址
- **THEN** 到达 workspace 页的导航可携带原链的 `Sec-Fetch-User: ?1`，但选区 POST 不携带该头
- **AND** 选区后的首个导航及其后续 HTTP 重定向均不携带该头，保持既有选区后导航策略

#### Scenario: 获准续建与 2FA 慢路径保持各自导航策略
- **WHEN** `existing` 分支获准建档续建，或 2FA 慢路径完成重认证并进入回调
- **THEN** 系统不因发生建档或使用共享收尾而套用新号规则，首跳仍按其入口决定，后续跳不携带 `Sec-Fetch-User`
- **AND** 明确关闭首跳该字段的调用方在整条链中均不携带该字段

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
- **THEN** 请求沿用当前会话、文档导航 ID 和非空的 `openai-auth-page`，按 `openai-registration-existing-high-entropy` 的选区例外省略六项高熵 Client Hints，保留当前画像支持的低熵头及其他业务头
- **AND** 选区请求使用为本次选区取得的 `authorize_continue` flow 的 Sentinel 凭据

#### Scenario: 选区失败或未给出可用下一跳
- **WHEN** `workspace/select` 返回错误、抛出异常，或没有给出可用的下一跳地址
- **THEN** 系统显式结束本次收尾，不启动回调或 session 读取
