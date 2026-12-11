# Design

## Context

注册在首次授权后完成账号分类。`setup_2fa()` 用 `reauth=password`、`max_age=0` 发起独立重认证，授权后探测登录状态。两个入口已经各自建立当前会话和起始状态，授权后的步骤可以从这里交给同一个函数。2FA 目前在入口、验密和 OTP 验证后检查 `continue_url`，OTP 验证只保留地址。`follow_oauth_callback()` 在 `/workspace` 页面按 Cookie、查询参数和 HTML 提取单个 ID，而个人工作区选择需要类型信息。

`captures/login-password-2fa-workspace.json` 覆盖正式 CSRF（`4371`，响应中的 token 由 signin `4379` 消费）到 OAuth 回调落地（`5582`）。`mfa/verify`（`5529`）的 `page.payload.workspaces` 提供有类型的候选，恢复出的 `workspace/select` 请求体（`5570`）匹配第二项 `personal`。紧随验证后的 dump（`5541`）重复提供了相同的候选 ID。选区响应的地址与实际回调完全匹配。

## Goals / Non-Goals

- 注册的 `existing` 分支与 2FA 慢路径从各自的授权状态进入同一个登录函数，在当前会话中处理认证并取得 session。
- 新号及获准的 `post_signup` / `onboarding` 续建由注册入口建档。查活沿用自己的认证编排与通用回调选区。

## Decisions

1. **从当前授权状态接入。** 在 `core/openai/auth/` 抽取一个共享的已有账号登录函数，接收 `BrowserSession`、完整认证状态、凭据和邮箱 OTP 上下文。注册在 `existing` 分类后接入，2FA 完成独立握手和严格状态探测后接入。成功时返回完整 session 和 AT。共享函数提供步骤和验密结果，注册入口据此更新任务进度、失败分类及已验证候选密码的保存状态。
2. **按入口处理验证差异。** 注册保留密码优先、密码被拒后转邮箱 OTP、已有 TOTP 验证以及现有 OTP 发码和重试规则。2FA 保留已保存密码要求、邮箱 OTP 接收时间窗口和手动输入、OTP 验证及临时失败处理。2FA 慢路径遇到 TOTP challenge 继续显式失败。共享循环拒绝未知、冲突和重复的状态，向调用方传递停止信号及原始异常链。两条入口分别应用自己的请求头约定。
3. **将建档状态交还注册入口。** 注册在进入 `existing` 分支、验密成功和 OTP 验证成功时检查 `post_signup` / `onboarding` 证据。到达 `profile` 时将该状态和续建所需上下文交回注册入口，由它按原条件决定是否建档。新号与获准续建在建档后沿用通用选区和共享回调收尾。2FA 重认证遇到建档状态时显式失败。
   `_finalize_registration_session()` 可作为注册收尾入口，负责注册失败分类，并委托同一个回调与 session 读取实现。
4. **先识别明确选区，再检查终步地址。** 严格探测、验密和 OTP 验证都保留完整认证响应。共享函数识别 `page.type="workspace"`，检查继续地址与状态是否冲突，从候选中筛选 `kind="personal"` 并按非空 ID 去重。复用 `select_workspace_continue_url()` 提交唯一有效的 ID，沿用当前 `auth_page`、文档导航 ID 和入口业务头，使用当前选区所需的 Sentinel 凭据。捕获 `5570` 的 `openai-auth-page` 匹配 `5529` 响应继续地址中的参数，文档导航 ID 与 MFA 请求相同，invocation ID 按请求变化，选区凭据对应 `5564` 的 `authorize_continue` flow。捕获中的选区请求记录三项低熵 Client Hints。
5. **回调内按同一规则校验个人候选。** 两个登录入口的回调到达 `/workspace` HTTP 200 页面时，从当前 Cookie 的有类型候选确认唯一的个人工作区。只有无类型的 ID 时显式失败。建档和查活的通用回调仍按 Cookie、URL、HTML 顺序提取 ID。
6. **共用回调和 session 读取。** 每次登录只启动一次 OAuth 回调导航，沿用当前会话、逐跳导航头和入口的 Referer。回调出错即结束。成功后读取 `GET /api/auth/session`，注册最多 5 次，2FA 慢路径 1 次，取得非空 AT 即停止。注册入口负责任务与邮箱结算。2FA 在复核或绑定前交付本次重认证的 AT，注册回退更新待保存的 AT，独立 2FA 立即写回数据库。
7. **初始化注册回退的设备上下文。** 注册快路径回退继续使用同代理的新会话与 `server_device_id=True`。复用注册预检中有界获取并绑定服务端设备 ID 的逻辑，在重认证 signin 前完成绑定。绑定失败时结束该次重认证。

## Risks / Trade-offs

- 只有组织候选或无类型的 ID 时，登录以选区失败结束，避免在错误工作区建立会话。
- 当前 NetLog 覆盖注册侧已有账号的一次选区。两个入口的实现与失败边界通过本地回归用例验证，真实站点接受情况按各入口单独取证。
