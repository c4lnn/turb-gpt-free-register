# Spec Delta

## MODIFIED Requirements

### Requirement: OAuth 回调统一采用逐跳手动重定向

新号注册、已有账号登录、查活及 2FA 重认证的 OAuth 回调 SHALL 关闭底层自动重定向，按 301/302/303/307/308 和 `Location` 手动逐跳跟随，上限为 30 次重定向。每跳 MUST 按目标站与来源重建导航头及 `Sec-Fetch-Site`。

`new_password` 的初始回调及同一次 HTTP 重定向链 MUST 发送 `Sec-Fetch-User: ?1`，不要求点击检测或人工交互。`existing`（含续建）、查活及 2FA 慢路径 SHALL 保持首跳按入口决定、后续跳省略的策略。该头 MUST NOT 传播到 session 或其他 fetch。

`/workspace` HTTP 200 后通过选区 POST 获取新地址时，原导航链 SHALL 结束；选区 POST 及其后新导航链 MUST NOT 继承原链的 `Sec-Fetch-User`。

#### Scenario: 新号回调经 auth 中转跨站落到 chatgpt.com 首页
- **WHEN** `new_password` 从 `https://auth.openai.com/authorize/continue` 开始回调，先后收到 302 指向 `https://chatgpt.com/api/auth/callback/openai` 与 `https://chatgpt.com/` 并最终返回 HTTP 200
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

### Requirement: 注册入口回调导航统一使用 Auth 根 Referer

纯协议注册入口的 `new_password`、`existing`、获准续建及选区后回调导航 MUST 使用 `Referer: https://auth.openai.com/`；同一收尾中实际发生的 Auth 中转、ChatGPT callback 与首页落地导航 SHALL 保持该值，不以最后认证页面或上一跳 URL 替换。该调整 MUST NOT 增加请求、强制访问首页，或改变选区 POST、session fetch、查活与 2FA 慢路径的来源策略；其他回调头和收尾规则 SHALL 保持各入口现有契约。

#### Scenario: 两类新号完成回调及首页落地

- **WHEN** 新号由明确新号落点或 `/email-verification` 的 dump 识别，两类入口均归为 `new_password`，完成认证与建档后沿返回的继续地址回调并重定向至首页
- **THEN** 所有实际回调导航与首页 GET 均使用 `Referer: https://auth.openai.com/`
- **AND** 新号原有的同一次 HTTP 重定向链 `Sec-Fetch-User` 发送策略保持不变

#### Scenario: 已有账号经过密码邮箱 OTP 或 TOTP 后回调

- **WHEN** 注册入口的 `existing` 分支从密码页、邮箱验证页或 TOTP 验证页完成认证，并取得回调地址
- **THEN** 回调及实际重定向落地导航的 `Referer` 均为 Auth 根路径，不使用 `/log-in/password`、`/email-verification` 或 `/mfa`
- **AND** 该分支保留首跳按入口决定、后续 HTTP 重定向关闭 `Sec-Fetch-User` 的策略

#### Scenario: 获准续建完成资料创建后回调

- **WHEN** 注册入口的已有账号符合 `post_signup` 或 `onboarding` 续建条件，完成资料创建后进入回调
- **THEN** 回调和实际首页导航均使用 Auth 根 `Referer`，不使用 `/about-you`
- **AND** 续建资格、业务请求顺序及已有账号的回调头策略不变

#### Scenario: 明确个人选区后直接回调

- **WHEN** 注册入口根据认证响应中的明确选区状态选择唯一个人工作区，并取得下一跳地址
- **THEN** 该地址及后续实际回调与首页导航均使用 Auth 根 `Referer`，不使用 `/workspace`
- **AND** 选区 POST 沿用原有来源与低熵 Client Hints 例外，后续注册回调和 session 继续使用原有高熵策略

#### Scenario: 回调到 workspace 页面后继续导航

- **WHEN** 注册入口的回调中途落到 `/workspace` HTTP 200，并通过原有选区规则取得下一跳地址
- **THEN** 选区 POST 保留其原有页面来源，选区后的 callback 与实际落地导航仍使用 Auth 根 `Referer`
- **AND** 该新导航链不继承原链的 `Sec-Fetch-User`，不改变工作区候选选择、错误处理或请求顺序

#### Scenario: 查活与 2FA 慢路径的来源隔离

- **WHEN** 查活或 2FA 慢路径以自身来源参数执行共享回调，包括由注册后绑定失败触发的慢路径重认证
- **THEN** 系统保留该入口传入的 `Referer`，不因注册入口的新策略而统一改为 Auth 根路径

#### Scenario: session fetch 不继承 Auth 根来源

- **WHEN** 注册回调成功后读取 `GET /api/auth/session`
- **THEN** session 请求仍使用 `Referer: https://chatgpt.com/` 与 `Accept: */*`，不继承回调导航来源
- **AND** session 读取预算、无 `Content-Type` 和无 `Sec-Fetch-User` 的契约不变
