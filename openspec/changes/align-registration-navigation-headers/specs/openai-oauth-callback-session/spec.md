# Spec Delta

## ADDED Requirements

### Requirement: 注册入口回调导航统一使用 Auth 根 Referer

纯协议注册入口的 `new_password`、`new_passwordless`、`existing`、获准续建及选区后回调导航 MUST 使用 `Referer: https://auth.openai.com/`；同一收尾中实际发生的 Auth 中转、ChatGPT callback 与首页落地导航 SHALL 保持该值，不以最后认证页面或上一跳 URL 替换。该调整 MUST NOT 增加请求、强制访问首页，或改变选区 POST、session fetch、查活与 2FA 慢路径的来源策略；其他回调头和收尾规则 SHALL 保持各入口现有契约。

#### Scenario: 两类新号完成回调及首页落地

- **WHEN** `new_password` 或 `new_passwordless` 完成认证与建档，沿返回的继续地址完成回调，服务端将其重定向到首页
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
