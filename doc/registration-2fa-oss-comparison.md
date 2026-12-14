# 当前注册与 2FA 流程对比 OSS

## 1. 范围与结论

本文对比当前仓库与 `../turb-gpt-free-register-oss-20260928` 快照中的协议注册、已有账号登录、OAuth 回调和 TOTP 绑定。OSS 结论限于该固定快照，浏览器实发证据来自各分支的 Chrome 158 NetLog。

对比对象：

- 当前仓库：`main.py`、`core/openai/register/registration_flow.py`、`core/openai/auth/auth_flow.py`、`core/openai/auth/openai_auth.py`、`core/openai/auth/chatgpt_auth.py`、`core/openai/account/account_export.py`、`core/openai/transport/session.py`、`core/openai/account/twofa_service.py`。
- OSS：`协议/auth_flow.py`、`协议/webui/two_factor.py`、`协议/webui/registrar.py`、`协议/_turb_bridge.py`，均相对于下述快照源码根目录。

本地源码及 `captures/` 相对于当前仓库根目录。OSS 的 `协议/...` 相对于快照的 `vendor/gpt-register-tool/`。NetLog 样本及捕获范围见 [密码注册链路总结](registration-password-flow-summary.md)和 [2FA 链路总结](registration-2fa-flow-summary.md)。

结论：两边主链路相似，但不是逐请求等价。主要差异如下：

1. 本地在落到 `/email-verification` 时读取 `client_auth_session_dump` 识别新号与已有 Auth 账号。OSS 在新号 OTP 验证之后读取 dump，再调用 `create_account()`。
2. 本地注册回调成功后读取 `/api/auth/session`，首次取得 `accessToken` 即结束读取。OSS 在非 refresh-only 且存在 callback 或 continue URL 时，会在 2FA hook 和可选 OAuth/Codex 交换之后再刷新 session，即使未执行交换也会刷新。
3. 当前代码对 Sentinel 主凭据按 flow 和设备严格绑定，但 2FA 慢路径的 `probe_registration_state()` 对 `authorize_continue` 特意不消费 SO；OSS 保留实例级 Sentinel，并有可选的跨 flow 复用补丁。
4. 两边普通注册的 `document-navigation-id` 轮换点大致对应；当前慢速 2FA 与查活重认证的 authorize 响应轮换时点与 OSS 一致，服务端接受情况仍需实时验证。
5. 注册后 2FA 的常见未启用路径都涉及同一组四个 backend 请求，但头构造、触发位置和失败收尾不同；分支可能提前结束。

本文以静态源码说明实现。实际请求数量会受服务端分支、重试、workspace 跳转和配置开关影响。浏览器实发结论按各 NetLog 的捕获范围和本次会话匹配结果记述。

## 2. 注册主流程

### 2.0 比较边界与辅助输入来源

本地与 OSS 都以正式 CSRF → signin 为主链起点。正式 CSRF 是响应 `csrfToken` 被后续 signin 表单消费的请求。依据为 `core/openai/auth/chatgpt_auth.py:90–132, 185–189`、`core/openai/register/registration_flow.py:429–439` 和 OSS `协议/auth_flow.py:2173–2209, 2324–2334, 3828–3831`。

新号和已有账号分支由 authorize 落点 / 状态分类开始分流，分别保留密码、OTP、TOTP、profile 等条件节点；截止 callback/session、可选 2FA 及现有收尾。慢速 2FA 的重新登录也从自身正式 CSRF → signin 起，不与先前注册会话拼接。下述图表表示源码的条件性控制流，不表示某份捕获覆盖了全部节点。

正式 CSRF 之前的 trace、设备 warmup、providers、入口页面及国家探测统一排除，不逐项审计顺序、请求头或响应；省略不代表这些请求未发生或两边前置流程一致。仅保留影响正式 CSRF / signin 和后续请求的辅助来源：

- **设备 Cookie / 设备 ID【辅助来源】**：本地注册以 `BrowserSession(server_device_id=True)` 创建空设备 ID，`initialize_server_device()` 在设备 warmup【辅助请求】后读取服务端 `oai-did` Cookie 并绑定到 `session.device_id`，不消费这次 warmup 的 CSRF 响应 token；注册触发 2FA 回退的新会话也在重认证 signin 前完成该绑定。依据：`core/openai/transport/session.py:100,125,148–158`、`core/openai/register/registration_preflight.py:67–106`、`core/openai/register/registration_flow.py:274–312`、`core/openai/auth/chatgpt_auth.py:23–55`。OSS warmup【辅助请求】以 CookieJar 中存在 `oai-did` 为判据，signin 经 `_resolve_device_id()` 读取设备值；依据：OSS `协议/auth_flow.py:1981–2007,2291–2316`。这是各自源码的数据依赖，不证明捕获中的初始 Cookie 也由相同请求生成。
- **UA / Client Hints、语言与时区画像【辅助来源】**：两边从各自会话画像构造 HTTP 头；本地注册预检提供出口 / 画像冻结的输入，OSS 采用其初始化画像。只保留这些输入对主链字段的影响，头构造见第 4.4 节及 `core/openai/register/registration_preflight.py:27-62`。HTTP 头画像、Sentinel SDK 的 JS 环境和传输后端指纹是不同层，不能由共用配置推断等同真实浏览器。
- **邮箱与登录上下文【辅助来源】**。本地用入口邮箱与会话 `auth_session_logging_id` 构造 `login_with` Referer，共享给正式 CSRF 和 signin。logging ID 可复用输入、由 seed 派生或生成 UUID。OSS 用邮箱服务创建邮箱，signin 缺少 logging ID 时生成并复用实例值。依据为 `session.py:160–166`、`chatgpt_auth.py:23–31, 170–178`、`registration_flow.py:429–439` 和 OSS `协议/auth_flow.py:2310–2334, 3824–3830`。

### 2.1 当前仓库

当前 `core.openai.register.registration_flow.run_registration()` 的典型顺序；`main.py` 只负责 CLI 参数和批量循环，并调用同一入口：

```text
[正式 CSRF]
  +-- GET chatgpt.com/api/auth/csrf     # get_csrf_token；响应 token 传给紧随其后的 signin
  +-- POST chatgpt.com/api/auth/signin/openai
  +-- GET signin 返回的 authorize URL，跟随重定向
  |
[分类]
  +-- /email-verification：GET client_auth_session_dump，区分 passwordless_signup / passwordless_login
  |     +-- dump 无效或请求失败：结束分类，按失败类别处理
  +-- /create-account*、/about-you → new_password；/log-in* → existing
  +-- 正常导航后仍无法识别 → 本轮停止分类，按剩余整轮预算处理
  |
[新账号：new_password，含 dump 的 passwordless_signup]
  +-- Sentinel/req(username_password_create)
  +-- POST /api/accounts/user/register
  +-- 成功后先持久化密码；返回 OTP 状态时再导航发码
  +-- 设密失败：所有尝试均确认未发送且有预算时开启新一轮，其余按失败类别结算邮箱
  |
[已有账号：run_auth_flow()]
  +-- 有可用本地密码且入口支持密码时优先验密；仅 HTTP 200 继续，非 200 停止认证
  +-- 无可用密码或入口不支持密码时按状态直接邮箱 OTP
  +-- 处理邮箱 OTP / 已有 TOTP；保留完整响应
  +-- profile：交回注册入口，仅 post_signup/onboarding 且本地无 AT 时允许续建
  +-- workspace：按 kind=personal 和非空 ID 去重，要求唯一，直接 POST workspace/select
  |     使用本次 authorize_continue Sentinel；选区 POST 固定低熵，不为已有候选先 GET workspace 或补 dump
  +-- callback：共享 complete_auth_session()，应用个人工作区规则
  |
[新号及获准续建：注册入口建档]
  +-- 新号设密后的 OTP 按原策略验证，profile 时 create_account
  |     缺 continue_url 且 Cookie 含 workspace_id 时保留通用选区兜底
  +-- 通过 _finalize_registration_session() 委托共享收尾，保留通用回调选区
  |
[共享回调与 session]
  +-- 回调只启动一次、手动逐跳；失败不重放且不读 session
  +-- 新号初始回调及同一次 HTTP 重定向链发送 Sec-Fetch-User: ?1，无需点击检测
  |     existing（含续建）、查活和 2FA 慢路径仅首跳按入口决定；每跳重建 Sec-Fetch-Site
  +-- /workspace 200：已有账号只选可确认的个人 ID；建档与查活保留通用提取
  |     选区 POST 低熵；其后新导航链不继承 Sec-Fetch-User，不改变原有导航高熵策略
  +-- 普通 chatgpt.com 落地以 stream=True 跳过成功响应正文
  +-- 注册回调成功后等待 post_auth，再读同一会话 session，最多 5 次、取得 AT 即止
  |
[2FA] 可选：查询服务端状态并绑定 TOTP；已启用时只恢复本地 secret
[落库] 保存账号
[后置] 触发 flow（结果只记录，不影响账号保存）
```

关键实现位置为 `registration_flow.py:76–102, 132–200, 383–606`（分类、注册与建档），`auth_flow.py`（唯一认证推进循环），`openai_auth.py:49–107, 451–497, 982–1173, 1319–1383`（Auth 页、导航、选区与状态探测），`chatgpt_auth.py:90–203`（正式 CSRF / signin）和 `account_export.py:224–406`（回调及 session）。

当前注册的特点：

- `/email-verification` 优先按 HTTP 200 的 dump 响应分类。非 200、缺字段或无法解析时进入失败处理，4xx 和 5xx 保留结构化错误分类。其他明确落点直接按 URL 分类。未识别的正常落点以 `classification / authorize_landing_unknown` 结束本轮，不探测、不推测账号类型。详见[失败处理](registration-failure-outcome.md#未识别的-authorize-落点)。
- `new_password` 在首次提交 `user/register` 前按邮箱保存候选密码，后续尝试复用同一密码。设密端点直接返回 HTTP 200 且 JSON 对象未报告业务失败时，先保存确认后的密码，再按响应推进后续认证。连接建立失败且确认所有尝试均未发送时按预算整轮重试。设密被拒或发送结果未知时保留候选密码并结束任务。
- 已有账号将当前授权状态交给 `run_auth_flow()`；有已确认密码时优先使用它，否则可尝试候选密码。无可用密码或入口不支持密码时，按待发码标志与继续地址直接选择 OTP 发码方式。验密仅接受 HTTP 200，任何非 200 都停止认证，不消费错误正文的继续地址或入口待发码标记，也不转 OTP。注册在入口、验密成功和 OTP 验证成功三个识别点保留 `post_signup` / `onboarding` 与本地无 AT 的续建条件；其余已有账号进入 profile 时以 `existing_profile_unexpected` 停止。明确 workspace 状态直接选择唯一的个人候选；仅新号或获准续建的 create_account 缺地址时保留 Cookie ID 兜底。
- 对明确无效或过期的验证码最多提交三次。前两次失败后 POST resend 并取当前码。其余失败按各自类别处理。

### 2.2 OSS 协议引擎

OSS `AuthFlow.run_register()` 的典型顺序：

```text
get_csrf_token()                       # 正式 CSRF；不是设备 warmup
  +-- GET chatgpt.com/api/auth/csrf     # 响应 token 传给 get_auth_url()
get_auth_url()
  +-- POST chatgpt.com/api/auth/signin/openai
auth_oauth_init()
  +-- GET auth.openai.com authorize 重定向链
signup()
  +-- 优先按 authorize 落地 URL 分类
  +-- 未知时：Sentinel/req(authorize_continue)
                  -> POST /api/accounts/authorize/continue

新账号路径：
  +-- GET /create-account/password
  +-- Sentinel/req(username_password_create)
  +-- POST /api/accounts/user/register
  +-- GET /api/accounts/email-otp/send
  +-- Sentinel/req(email_otp_validate)
  +-- POST /api/accounts/email-otp/validate
  +-- GET /api/accounts/client_auth_session_dump
  +-- Sentinel/req(oauth_create_account)
  +-- POST /api/accounts/create_account

已有账号路径：
  +-- 按 login_password / passwordless / OTP / MFA 状态分支
  +-- 必要时 resend 或 send OTP，并 POST /api/accounts/email-otp/validate
  +-- 必要时 about-you/create_account

共同收尾（常规非 refresh-only；可选开关也允许部分交换在 callback 前执行）：
  +-- 手动跟踪 redirect chain，捕获 callback
  +-- 有 callback 时消费它，设置 NextAuth session cookie
  +-- GET chatgpt.com/api/auth/session
  +-- 2FA hook（如果启用且有 access token）
  +-- 若存在 callback 或 continue_url：
        +-- GET client_auth_session_dump
        +-- 按开关可选 OAuth/Codex exchange
        +-- 非 refresh-only 时再次 GET chatgpt.com/api/auth/session（未交换时也会执行）
```

关键实现位置：

- 主流程：OSS `协议/auth_flow.py:3810-4199`
- OAuth 初始化与分类：OSS `协议/auth_flow.py:2291-2647`
- 密码注册、发码：OSS `协议/auth_flow.py:2695-2913`
- OTP、建号：OSS `协议/auth_flow.py:3034-3182`
- redirect/session：OSS `协议/auth_flow.py:3346-3624`

### 2.3 正式 CSRF 之后的端点顺序差异表

| 阶段 | 当前仓库 | OSS | 差异影响 |
|---|---|---|---|
| 正式 CSRF | `get_csrf_token()` 的响应 token 传给 `signin_openai()` | `get_csrf_token()` 的响应 token 传给 `get_auth_url()` | 两边均以被 signin 消费的响应 token 定义起点；设备 / 画像等辅助输入见第 2.0 节，不按端点出现次数判断。 |
| OAuth signin | POST `/api/auth/signin/openai` 后跟随 authorize | 相同 | signin 的 Origin、Referer、query 和设备上下文构造不同，见第 3、4 节。 |
| 账号分类 | `/email-verification` 读取 dump，其他明确落点按 URL，无法识别则结束本轮 | 优先落地 URL，未知才探测 | 新号 `18673`、续建 `7696`、登录 `9203` 的 dump 响应和本地决策见[密码注册链路总结](registration-password-flow-summary.md) §4.6。 |
| 密码页 | 注册直接调用 `user/register` | `register_password()` 尝试 GET 密码页 | 新号 NetLog `18425 → 18673 → 18860` 未见密码页 GET，本地轮换差异见 §6。 |
| 设置密码 | POST `/api/accounts/user/register`，确认成功后先保存密码。连接建立失败且确认所有尝试均未发送时按预算重跑 | 同一端点，成功时通过回调尽早保存，非 200 返回后可尝试 OTP | 设密失败时的后续路径以及请求头、Sentinel fallback 和持久化失败处理有差异。 |
| 密码后发码 | 成功后只有返回 OTP 状态才导航服务端继续地址 | 新号路径主动 GET `/email-otp/send` | 当前依赖状态解析；OSS 新号路径更固定。 |
| OTP 验证后 | 按响应状态继续，可能进入 TOTP、profile 或 callback | 新号先 GET `client_auth_session_dump`，再 `create_account()` | OSS 新号多一个尽力而为的 dump 请求，且建号顺序固定。 |
| callback | 注册收尾调用一次 `follow_oauth_callback(..., raise_for_status=True)`，共享函数用 `allow_redirects=False` 手动逐跳，支持 `/workspace` 选区和跳过普通落地页的成功响应正文 | `follow_redirect_chain()` 手动逐跳并捕获 callback | 本地逐跳消费 callback，OSS 将捕获与消费分开。 |
| session | 共享收尾在回调成功后读取同一会话的 `GET /api/auth/session`，GET 省略 `Content-Type`；注册最多 5 次，2FA 慢路径 1 次 | 常规非 refresh-only 下有 callback 才消费，再 GET session。有 callback 或 continue URL 时收尾再次 GET | 本地取得 token 即停止读取，OSS 收尾可多一次成功读取。 |

## 3. 跳转来源与 Referer

### 3.1 当前仓库

当前导航请求使用不同的头构造器：

- ChatGPT 页面导航：`get_chatgpt_navigate_headers()`。
- Auth 页面导航：`get_auth_navigate_headers()`。
- Auth JSON/XHR：`get_auth_headers()`。
- Auth 初次 `client_auth_session_dump` 使用 `get_auth_session_dump_headers()`，省略 `Origin`、`Content-Type` 和 RUM / invocation / document-navigation ID。
- NextAuth `/api/auth/*` 使用独立的 CSRF、signin 和 session 头构造器。

主要来源：

| 请求 | 当前 Referer/来源 |
|---|---|
| 注册正式 `get_csrf_token()` | 使用与 signin 共享的完整 `https://chatgpt.com/auth/login_with?...` Referer；显式注册参数下移除 GET Content-Type，并添加 `cache-control/pragma: no-cache`。无密码的标准邮箱 OTP 登录保留 `/auth/login` 默认上下文；有密码的查活 full-web 分支另选 `PASSWORD_TOTP_LOGIN`，构造并传递完整 `login_with` Referer。 |
| 注册 signin | 查询参数为 `prompt=login`、`auth_session_logging_id`、`screen_hint=login_or_signup`、`login_hint`；Referer 与正式 CSRF 共享，由 `callback_path`、`screen_hint`、`login_hint`、`auth_session_logging_id`、`ext-oai-did` 构造；另有 `Origin: https://chatgpt.com` 和两个 no-cache 头；form 的 `callbackUrl=https://chatgpt.com/`，`csrfToken` 来自正式 CSRF。查活有密码分支也显式共享同一 Referer；无密码标准分支仍使用原默认策略。 |
| authorize | `https://chatgpt.com/`。 |
| `/api/accounts/client_auth_session_dump`、`/api/accounts/passwordless/send-otp` | Auth 根路径 Referer。带 `openai-auth-page` 时取当前 Auth 页上下文。 |
| `POST /api/accounts/authorize/continue` 状态探测 | 仅用于 2FA 慢路径重认证，使用 `/create-account` Referer，不发送 `screen_hint`。注册入口不调用此接口。 |
| `/api/accounts/user/register` | `https://auth.openai.com/`。 |
| `/api/accounts/email-otp/send` | 注册密码后导航用 `https://auth.openai.com/`；已有账号首次发码用 `https://auth.openai.com/create-account/password`；查活/默认重发用 `/email-verification`；登录 follow-send 用 `/log-in/password`。 |
| `/api/accounts/email-otp/resend` | `https://auth.openai.com/email-verification`。 |
| `/api/accounts/email-otp/validate` | 注册调用为 `https://auth.openai.com/`；查活和 2FA 慢路径保留 `https://auth.openai.com/email-verification`。 |
| `/api/accounts/create_account` | `https://auth.openai.com/`。 |
| 注册 callback | `new_password`、`existing`、获准续建及选区后的回调均固定使用 `https://auth.openai.com/`，实际首页重定向继续使用该来源（`core/openai/register/registration_flow.py:76–102`）。查活与 2FA 慢路径仍保留各自入口来源；选区 POST 与 session fetch 不继承注册导航策略。 |
| `/api/auth/session` | `https://chatgpt.com/`。 |

依据为 `chatgpt_auth.py:23–55, 90–203`、`session.py:727–907`、`auth_flow.py`、`openai_auth.py:451–497, 1086–1141` 和 `account_export.py:224–406, 555–606, 678–701`。慢速 2FA 的 reauth signin 使用根路径 Referer 和 ChatGPT Origin。

注册、查活与 2FA 重认证共用 `follow_oauth_callback()`：手动处理最多 30 次跳转，按目标主机重建导航头，普通 ChatGPT 落地启用 stream。`new_password` 的初始回调（包括 `GET /authorize/continue`）及同一次 HTTP 重定向链发送 `Sec-Fetch-User: ?1`，不检测本地点击；`existing`（含获准续建）、查活和 2FA 慢路径保持仅首跳按入口决定、后续关闭。workspace HTTP 200 经选区 POST 取得新地址后，后续新导航链不继承该头，session fetch 也不携带；不额外请求首页。`19353` 只直接支持新号 callback / 首页两跳，不能据此认定所有中转跳均有捕获。注册已有账号与 2FA 慢路径在 `/workspace` 200 页必须从当前 Cookie 的有类型候选确认唯一个人 ID；新号、获准续建和查活保留 Cookie → query → HTML 的通用提取。若认证终步既缺继续地址又缺明确选区状态，不仅凭 Cookie 为已有账号补做选区。见 `account_export.py:224`、`registration_flow.py:595–601`、`auth_flow.py` 及[密码注册链路总结](registration-password-flow-summary.md#22-逐请求的头)。

### 3.2 OSS

OSS 普通注册的正式 CSRF / signin 使用固定登录 Referer，后续来源部分对应当前实现，手动 redirect chain 会在每一跳更新 Referer：

- 正式 CSRF 与 signin：`https://chatgpt.com/auth/login`；signin 不显式添加 Origin，query 中含 `ext-oai-did`；form 的 `csrfToken` 来自正式 CSRF 响应，`callbackUrl=/`。
- OAuth 初始化：`Referer: https://chatgpt.com/`，跨站 `sec-fetch-site=cross-site`。
- 密码页：`https://auth.openai.com/create-account`。
- OTP 验证：`https://auth.openai.com/email-verification`。
- 建号：`https://auth.openai.com/about-you`。
- redirect chain：每次跳转将上一跳 URL 作为下一跳 Referer。
- callback 消费：使用 `https://auth.openai.com/` 作为简化 Referer。

依据：OSS `协议/auth_flow.py:2173-2209,2291-2346,2377-2389,2701-2723,3034-3068,3138-3162,3346-3433,3570-3624`。

重要差异：OSS `send_otp()` 代码虽然注释记录真实文档导航不应携带 Sentinel，但实现仍从实例字段添加 `_last_sentinel_token` 和 `_last_sentinel_so_token`；当前 `navigate_email_otp_send()` 使用纯导航头，不携带 Sentinel。见 OSS `协议/auth_flow.py:2792-2821` 与当前 `core/openai/auth/openai_auth.py:686–728`。

## 4. 请求头差异

### 4.1 Auth JSON 请求

当前 `BrowserSession.get_auth_headers()` 默认添加：

- `Accept: application/json`
- `Content-Type: application/json`，调用方传 `None` 时省略
- `Sec-Fetch-Site/Mode/Dest`
- Referer、priority、`Origin: https://auth.openai.com`
- `traceparent`、`tracestate`
- `x-access-flow-invocation-id`
- `x-openai-document-navigation-id`
- `x-datadog-*`

若当前 Auth 文档有非空 `auth_page`，额外加入 `openai-auth-page`。该值由导航 URL 或 Auth JSON `continue_url` 同步。`passwordless/send-otp` 显式关闭诊断 trace，不生成或发送 `traceparent`、`tracestate` 与任何 `x-datadog-*`，保留 invocation / document-navigation ID、非空 `auth_page` 和其他业务头；相邻 Auth 请求仍按默认策略生成 trace。续建样本 `7761`、登录样本 `9252` 的头字段与该例外对应，不证明随机值生成来源一致或已获线上接受。Sentinel `/req`、NextAuth、文档导航与 ChatGPT backend 使用各自模板。源码为 `openai_auth.py:49–107, 1434–1450`、`session.py:605–616, 860–877`。

OSS 将 Auth JSON 头拆成 `_auth_json_headers()`，每次调用生成新的 `x-access-flow-invocation-id`，并挂当前 `x-openai-document-navigation-id`；`_common_headers()` 本身不带这两个一次性头。见 OSS `协议/auth_flow.py:1704-1840`。

OSS 的 `_auth_json_headers()` 只用于注册 / 登录链的 Auth JSON POST：`authorize/continue`、`user/register`、`passwordless/send-otp`、`email-otp/resend`、`email-otp/validate`、`create_account`（`协议/auth_flow.py:2510,2755,2827,2851,3065,3142`）。`email-otp/send`（`send_otp()`，`2793-2822`）改用 `_common_headers()`；已有账号的 `password/verify`（`login_password_verify()`，`2978-3001`）与 `mfa/verify`（`submit_mfa_totp()`，`3002-3033`）也改用 `_common_headers()` 并手动补 JSON Content-Type，因此不带上述两个一次性头。

本地没有这层二分，而是按用途拆 builder：

| 请求类型 | OSS | 本地 |
|---|---|---|
| 注册 / 登录链 Auth JSON POST | `_auth_json_headers()` | `get_auth_headers()`；`passwordless/send-otp` 使用 `Accept: */*`，省略 `Content-Type` 与诊断 trace，保留 invocation / document-navigation ID |
| `password/verify`、`mfa/verify` | `_common_headers()` + 手动 JSON Content-Type，无一次性头 | `get_auth_headers()`，含一次性头 |
| `email-otp/send`（GET） | `_common_headers()`，XHR 形态 | `get_auth_navigate_headers()`，文档导航形态 |
| NextAuth csrf / signin | `_common_headers()` | `get_nextauth_headers()` |
| ChatGPT backend / Sentinel | `_common_headers()` / SDK 专用头 | `get_chatgpt_headers()` / `get_sentinel_headers()` |
| 文档导航 | `_navigation_headers()` | `get_auth_navigate_headers()` / `get_chatgpt_navigate_headers()` |
| 注册入口 dump | 入口按 landing 分类，新号验码后另取 dump | `get_auth_session_dump_headers()`，仅使用基础 fetch 和非空 `openai-auth-page` |

本地 `password/verify`、`mfa/issue_challenge`、`mfa/verify` 使用 Auth fetch 头构造器。OSS 通过 `mfa-challenge` 页面表达 issue 状态。源码差异见 `openai_auth.py:1472–1556, 1641–1659` 和 OSS `协议/auth_flow.py:2978–3033`。各分支 NetLog 的字段和来源证据见[密码注册链路总结](registration-password-flow-summary.md)及[2FA 链路总结](registration-2fa-flow-summary.md)。

### 4.2 Origin

- 当前 `get_auth_headers()` 对 Auth JSON 请求固定添加同源 `Origin: https://auth.openai.com`。注册 `signin_openai()` 使用 NextAuth 头并显式设置 `Origin: https://chatgpt.com`；慢速 2FA 的 reauth signin 也显式设置同一 Origin。
- OSS `_common_headers()` 只有提供的 `target_url` 与 Referer 跨源时才添加 Origin，未提供目标时视为同源；其 signin 未传 `target_url`，不显式添加 Origin。

依据为 `chatgpt_auth.py:170–189`、`account_export.py:508–544`、`session.py:695–701, 727–738, 804–817, 835–871` 和 OSS `协议/auth_flow.py:1704–1762, 2291–2326`。

### 4.3 `oai-device-id`

- 当前 `get_auth_headers()` 本身不添加 `oai-device-id`，但 backend API 的 `get_chatgpt_headers()` 会添加；`get_mfa_enabled()` 还显式设置该头。
- 当前对 `chatgpt.com/backend-api/*`、`backend-anon/*` 和 `ces/*` 自动添加 target path/route 诊断头。
- OSS `_common_headers()` 仅在传入的 `target_url` 为 ChatGPT backend 端点时添加 `oai-device-id`；未提供目标 URL 时不添加。其 2FA 协议 helper 未传目标 URL，不能仅因目标实际是 backend API 就推断该头存在。

依据为 `session.py:635–676, 819–833, 924–947`、`openai_auth.py:1662` 和 OSS `协议/auth_flow.py:1704–1808`、`协议/webui/two_factor.py:74–93`。

### 4.4 Client Hints、画像与 trace

第 2.0 节合并说明了正式主链使用的画像辅助来源；这里只保留头构造层的比较：

- 本地 HTTP 头从 `browser_profile` 取 UA、语言和 Client Hints，正式注册阶段开启六项高熵，并贯穿 `existing`、callback、session 和快路径 2FA；`workspace/select` 在直接选区、回调和建档兜底中均固定省略六项高熵，保留当前画像的适用低熵头，不改变后续请求策略。`5570` 支持该次直接个人选区的字段集合，其他选区路径采用同一低熵规则是本地约定。Sentinel `/req` 继续使用基础画像头。Auth JSON 默认每次构造 Datadog / W3C trace，只有 `passwordless/send-otp` 显式关闭且不改写会话 trace 字段。依据为 `session.py:546–570, 605–616, 860–877`、`openai_auth.py:1093–1100, 1434–1450` 和 `auth_flow.py`。
- OSS 在 `_common_headers()` 生成指纹头与 Datadog/W3C trace，导航头由 `_navigation_headers()` 单独构造。见 OSS `协议/auth_flow.py:1704-1840`。Chromium 画像的 Client Hints 规则不能一概推广到非 Chromium 画像。

这里只能确认各自源码输入与构造规则；未对两边真实站点 wire 做逐请求指纹头集合核验，不能声称字段集合或值完全一致。HTTP 头画像、SDK 的 JS 环境与传输后端指纹不能互相替代；共用画像也不证明与浏览器内部采集、随机源或运行时行为一致。

### 4.5 文档导航 Accept

本地 Auth 与 ChatGPT 共享导航模板使用 `Accept: text/html,application/xhtml+xml,application/xml;q=0.9,image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7`，`image/jxl` 位于 XML 与 AVIF 之间（`core/openai/transport/session.py:745–762, 879–903`）。预热、查活、2FA 与 Codex 的既有导航调用继承该值，fetch 的端点契约不变。

全新号 `18425/18900/19353`、续建 `7418/8251`、登录 `8952/9680`、个人选区登录 `4394/5582` 的出站导航记录上述列表，各自捕获范围见[密码注册链路总结](registration-password-flow-summary.md#范围)。四份 NetLog 独立取证，正式 CSRF 前的请求不纳入主链审计。callback/首页的 `19353/8251/9680/5582` 同时支持注册根 `Referer`；额外 Auth 中转与回调内选区仍是本地契约，不代表样本均已覆盖。

### 4.6 NextAuth session 的保留差异

续建样本 `9475 GET /api/auth/session` 位于 callback 落地之后，仅作为同会话 2FA 的辅助 session/token 来源，首个对应鉴权消费者为 `9931 mfa_info`，见[2FA 链路总结](registration-2fa-flow-summary.md#范围捕获边界与比较约定)。不将该请求补入其他样本的注册主链。

| 请求 | 位置 / 字段 | NetLog 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| `9475 GET /api/auth/session` | `Cache-Control`、`Pragma` | 两项均为 `no-cache` | `core/openai/account/account_export.py:318–338` 使用 NextAuth fetch；`core/openai/transport/session.py:784–792` 未显式添加这两项 | 保留差异，不修改 session 请求或读取预算 |
| 同上 | `x-openai-target-path`、`x-openai-target-route` | 两项均为 `/api/auth/session` | `core/openai/transport/session.py:930–952` 的自动 target 规则仅覆盖 backend/ces，不覆盖 `/api/auth/*` | 保留差异，本次不补这两项 |

以上是浏览器实发与源码静态构造的对照，不是本地真实发包证明；捕获无法证明这四项为服务端必要条件，也不证明保留策略已经获得线上接受。


## 5. Sentinel 刷新与复用

### 当前仓库

当前注册、已有账号认证和 2FA 慢路径在到达相应操作时获取对应 Sentinel；下表不表示各分支必定执行。注册回退先按第 7.1 节初始化服务端设备上下文。

| 操作 | flow | 业务请求与 SO 策略 |
|---|---|---|
| 2FA 慢路径严格探测 | `authorize_continue` | POST `/api/accounts/authorize/continue` 不发送 `screen_hint`；只发送主 token，不消费、不校验或发送 SO，即使 challenge 声明 SO required。 |
| 已有账号待发码 | `authorize_continue` | 注册 `existing` 的 `POST /api/accounts/passwordless/send-otp` 按条件调用，只消费主凭据。 |
| 个人工作区选择 | `authorize_continue` | 两个共享登录入口的 `POST /api/accounts/workspace/select` 为本次选区新取主凭据，`consume_so=False`；通用建档和查活选区保持各自原有规则。 |
| 密码验证 | `password_verify` | POST `/api/accounts/password/verify`；每次新取主 token，仅在当前 challenge 要求时发送 SO。 |
| MFA challenge | 无 | POST `/api/accounts/mfa/issue_challenge`；不携带主/SO token。 |
| MFA verify | `verify_mfa` | POST `/api/accounts/mfa/verify`；每次新取匹配 flow 的主 token，仅在当前 challenge 要求时发送 SO。 |
| 设置密码 | `username_password_create` | POST `/api/accounts/user/register`；有当前 challenge 的有效 SO 时发送。 |
| OTP 验证 | `email_otp_validate` | POST `/api/accounts/email-otp/validate`；有当前 challenge 的有效 SO 时发送。 |
| 建账号 | `oauth_create_account` | POST `/api/accounts/create_account`；有当前 challenge 的有效 SO 时发送。 |

`request_sentinel_token()` 在同一 SDK 上下文完成 requirements、challenge 和 solve，`build_sentinel_header()` 校验主凭据和当前上下文。默认消费 SO 时要求匹配当前 challenge。密码和 MFA verify 按本次 `required` 决定是否发送 SO。2FA 慢路径的 `probe_registration_state()` 与注册的 `send_passwordless_otp()` 显式设 `consume_so=False`，按各自用途仅发送主凭据。

注册 OTP 的 `SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE` 默认是 `True`；关闭时 `_validate_registration_otp()` 可不带 Sentinel。2FA 慢路径的邮箱 OTP 验证独立获取 `email_otp_validate` 凭据，不受该注册开关控制；其有限重试复用当前凭据和验证码，完整响应交回共享循环。独立 Codex 的 `authorize_continue` flow 仍按默认策略消费并校验 SO，不受状态探测及个人选区例外影响。

密码验证、MFA challenge 和 MFA verify 均使用 Auth JSON 的根路径 Referer、`Origin: https://auth.openai.com`、JSON `Content-Type`、同源 CORS `Sec-Fetch-*` 和独立 `x-access-flow-invocation-id`，并复用当前认证文档的 `x-openai-document-navigation-id`。challenge 的 `Accept` 为 `*/*`，密码验证和 MFA verify 为 `application/json`。Auth Sentinel runner 仅允许受控的 Auth flow；verify MFA 不回退到 `password_verify` 或 `authorize_continue`。

依据为 `core/openai/auth/openai_auth.py:500–588, 642–849, 1086–1141, 1319–1383, 1409–1659`、`core/openai/auth/auth_flow.py`、`registration_flow.py:210–235, 479–516`、`account_export.py:678–701, 838–990` 和 `config/openai_protocol.py:44–45`。

### OSS

OSS 正常实现也会在密码注册、OTP 验证和 `create_account` 前刷新 token，但存在两个降级层：

1. Sentinel 获取失败时，部分路径会继续使用实例上一次的 token。
2. OTP 验证缺 SO 时记录 warning 后仍继续提交，而不是立即终止。

已有账号重认证另有差异：`login_password_verify()` 和 `submit_mfa_totp()` 直接读取实例缓存的主/SO token，不为 `password_verify` 或 `verify_mfa` 单独刷新 flow；TOTP 路径直接 POST `/api/accounts/mfa/verify`，没有 `mfa/issue_challenge` 请求。

此外，`协议/_turb_bridge.py` 提供 `TURB_SENTINEL_REUSE` 实验开关。默认关闭；开启后，`email_otp_validate` 和 `oauth_create_account` 可以直接复用上一个 token。该行为可能因服务端按 flow 校验而返回 400/409。

依据：OSS `协议/auth_flow.py:2725-2767, 2978-3023, 3034-3109, 3121-3149`；OSS `协议/_turb_bridge.py:210-250`。

## 6. `document-navigation-id` 刷新时机

### 普通注册

普通注册与 OSS 在 authorize HTTP 响应后的轮换边界一致；当前在检查响应状态之前轮换，OSS 在记录落点之前轮换。收到响应前的传输异常不轮换。

当前主要轮换点：

1. `BrowserSession` 初始化时生成初始 ID。
2. `follow_authorize()` 收到最终 HTTP 响应后、状态检查前轮换文档 ID，并清空旧 `auth_page`。成功后从重定向各跳及落页提取最新非空值。
3. 新号提交 `user/register` 前沿用当前文档 ID，注册编排不调用密码页导航 helper。
4. 发码导航前轮换文档 ID，返回时从重定向各跳和落页取最新的非空 `auth_page`。POST resend 沿用当前文档 ID。
5. Auth JSON 请求读取当前文档 ID。JSON 的 `continue_url` 可以更新 `auth_page`，无需轮换文档 ID。

OSS 主要轮换点：

1. `AuthFlow` 初始化时生成初始 ID。
2. `auth_oauth_init()` 收到 authorize HTTP 响应后轮换，再保存落地 URL；请求在响应前发生传输异常时不会执行该轮换。
3. `register_password()` 总会尝试 GET `/create-account/password`，并在尝试结束后轮换；即使 GET 抛出异常也会轮换。
4. `send_otp()` 在 GET `/api/accounts/email-otp/send` 前轮换。
5. OTP validate 与 `create_account` 共用之后的 ID。

因此 OSS 尝试打开密码页并额外轮换，本地直接沿用 authorize 落页的 ID。新号 NetLog `18425 → 18860` 与 `18900 → 19226/19336` 支持浏览器响应头到请求头的内容匹配。本地和 OSS 使用自生成值，见[密码注册链路总结](registration-password-flow-summary.md) §4.4。

依据为 `session.py:169, 602–628`、`openai_auth.py:49–107, 451–497, 686–728`、`registration_flow.py:479–516` 和 OSS `协议/auth_flow.py:210, 1810–1840, 2384–2395, 2695–2723, 2792–2817`。

### 慢速 2FA 重认证

当前注册后慢速 2FA、独立 2FA 与账号查活的 reauth 分支共用 `_follow_reauth_with_retry()`，轮换边界如下：

1. 实际 authorize GET 每当返回 HTTP 响应，立即轮换 `document-navigation-id`，再进行状态检查或重试决策；因此 HTTP 错误响应也会推进 ID。
2. authorize GET 在收到响应前发生传输异常时不轮换；重试收到响应后才按同一边界轮换。
3. 慢速 2FA 随后调用 `authorize_continue`；在没有新的文档级导航时，密码验证、邮箱 OTP 验证等 Auth JSON 请求复用最终成功导航的 ID。若服务端指示 GET `/api/accounts/email-otp/send`，该后续文档导航自身仍按既有规则轮换 ID。查活 reauth 使用相同导航 helper，但其后直接验证邮箱 OTP，不经过该状态探测。

这与 OSS `auth_oauth_init()` 在 authorize 响应后的轮换时点一致；源码及历史离线测试记录只能说明客户端预期，本文未重新运行测试，不能证明服务端只接受该序列，也未用同一账号、同一出口的实时 HTTP trace 验证线上接受结果。

依据为 `account_export.py:441–479, 547–560, 898–927`、`openai_auth.py:1319–1383, 1559–1638`、`account_liveness.py:351–434` 和 OSS `协议/auth_flow.py:2351–2437`。

## 7. 2FA 绑定流程

### 7.1 当前仓库注册后的 2FA

本地 `account_export.py` 只选择授权来源并提供单步请求；`auth/auth_flow.py:run_auth_flow()` 按固定目的唯一推进认证，2FA 使用 `TWOFA_REAUTH` 目的和入口，保留严格探测。`account/totp_enrollment.py:enroll_totp()` 是注册同会话、现有 token 与重认证后绑定的唯一实现，负责登记、入口提供的 pending 交付、HTTP 200 激活和诊断，不拥有会话、不发起认证、不写业务数据库。主动设置不添加注册专属 pending 写入；已启用则恢复已有 secret，不重复登记。

`twofa_service.py` 持有任务占用与会话；新 token 在复核或绑定前写回，绑定失败不回滚。最终设置结果须匹配当前占用标识，清理只释放资源，不改变业务结果。

当 `ENABLE_2FA=False` 时跳过整个注册后 2FA；默认值见 `config/twofa.py:15`。

开启后，`_setup_registration_totp()` 的主要分支如下（`registration_flow.py:274–312`）。慢路径与注册已有账号认证复用 `run_auth_flow()`。

```text
已有 access_token
  +-- GET /backend-api/accounts/mfa_info
  |     +-- 已启用且本地有正式或 pending secret：恢复/提升 secret，不重复 enroll
  |     +-- 已启用但本地无 secret：不重复绑定，标记 2FA 失败
  |     +-- 未确认或未启用：setup_2fa_inline()
  |           +-- POST mfa/enroll -> 持久化 pending secret
  |           +-- POST mfa/user/activate_enrollment -> HTTP 200 接受后 GET mfa_info 诊断
  |
  +-- 普通快路径异常且存在已保存密码：同代理新建 server_device_id=True 会话
        +-- initialize_server_device() 绑定服务端设备，失败或停止则不发 signin
        +-- 正式 GET /api/auth/csrf -> POST signin/openai?reauth=password&max_age=0
        +-- GET authorize -> 严格 authorize_continue 探测
        +-- 共享登录处理密码 / 邮箱 OTP / 个人 workspace；拒绝 profile 和已有 TOTP
        +-- 共享逐跳 callback，成功后只读一次 /api/auth/session
        +-- 在复核或绑定前交付新 AT
        +-- GET mfa_info；已启用则尝试恢复 pending secret
        +-- 否则 POST mfa/enroll -> 保存 pending secret -> activate -> GET mfa_info 诊断
```

注册回退不传 `access_token`，因此不执行慢路径的可选 authenticated bootstrap；缺少已保存密码或 pending secret 持久化报 `CredentialPersistenceError` 时不回落慢路径。共享循环保留 2FA 的已保存密码、邮箱 OTP 取码窗口、手动输入和重试规则；邮箱 OTP 的完整响应可直接提供个人选区候选，不要求先有 `continue_url`。TOTP、profile、未知、冲突和重复状态均显式失败。

共享 `verify_login_password()` 对注册、2FA 重认证和查活统一仅接受 HTTP 200；其他 2xx、3xx 和 HTTP 错误均终止该次认证，不继续 OTP、选区、回调或新的 MFA 绑定。明确账号不可用仍按原账号类处理，其余 HTTP 失败携带原响应供分类：挑战头归 `network`，普通 HTTP 失败归 `unknown`，不统称密码错误。仅沿用指定传输异常的有界重试，不新增 HTTP 状态码重试；注册 `existing` 即使归 `network` 也不整轮重试。失败保留正式密码、候选密码、原 AT、邮箱池状态和回池次数，不提升候选密码，也不以旧登录态代替本轮成功。无密码或入口不支持密码时直接 OTP、成功验密后入口支持的认证步骤保持原规则，已有 TOTP / profile 的慢路径拒绝边界不变。验密失败沿用外层失败结算，已取得登录态后的凭据保留与注册 2FA 部分成功规则不变。这些是当前本地契约，不推定固定 OSS 快照或成功 NetLog 具有相同失败行为。

注册回退在重认证 signin 前调用 `initialize_server_device()`，复用预检中的有界设备 Cookie 获取与绑定逻辑，但不额外探测地域。无法绑定时结束该次重认证。此入口不启用主动任务的 CSRF 后设备绑定策略（`registration_preflight.py:67–106`、`registration_flow.py:274–312`）。

主动 2FA 以 `BrowserSession(proxy=..., fingerprint_seed=...)` 创建普通会话，现有 AT 快路径不变；只有获准重认证时，才在现有正式 CSRF 成功后、构造 signin 前，将真实 Jar 中唯一有效的 ChatGPT `oai-did` 绑定为本轮设备 ID。signin 使用该次响应的 `csrfToken`，不要求重新下发已有有效 Cookie，不增加设备 warmup、辅助 CSRF、代理探测或旧 AT 预热。绑定后步骤重试若 Cookie 不可用或变化则停止，不重新绑定或改写 Cookie；后续 Auth Cookie 与绑定值冲突仍由原 SDK 校验拒绝（`account_export.py:462–524, 598–637`、`twofa_service.py:248–258`）。此处说明本地行为，不将现有捕获视为主动重认证的实发成功证据。

主动任务设备准备失败输出 `reauth_device_context`，仅允许 `cookie_unavailable`、`identity_changed` 两个原因，`retryable=False`；无失败 HTTP 响应时不填状态码，不继承 MFA 初查的 401，也不伪造 SDK 失败。任务结果、日志及保存的错误摘要使用相同安全字段，凭据与任务占用规则不变；完整字段说明见 [2FA 说明](registration/07-two-factor-auth.md)。

慢路径取得新 token 后，在状态复核或 enroll 前调用 `on_access_token`：注册回退更新当前注册变量，最终保存账号时写入；独立任务立即更新数据库。普通绑定失败后仍保留该 AT，注册要求启用 2FA 而未满足时记部分成功。activation 的 HTTP 200 不受普通诊断异常或未启用结果推翻，停止信号继续上抛。

注册同会话绑定、独立任务的现有 AT 尝试及重认证后的绑定共用 `_activate_totp()`：仅接受传输层实际交付的 HTTP 200，所有非 200 均抛异常，保留原响应及 4xx / 5xx 的原 HTTP 错误。不解析响应 JSON，因此空正文、非 JSON、缺少 `success` 或 `success=false` 都不新增失败条件；HTTP 200 接受不等于远端已启用 TOTP 的确认。激活函数不新增重试、重认证或状态补查，也不改变自动重定向策略。

本地注册快路径激活非 200 时按条件使用同代理新会话；主动设置或重认证后激活失败则停止，保留 pending secret，不把候选密钥当作已绑定结果。主动设置只有现有 AT 初查 401，或首次登记明确被拒、要求近期认证且能确认所有尝试均未写入时，才跳过旧 AT 预热并重认证一次。普通登记错误响应不足以证明未写入。这是本地决策，不是对服务端写入语义的推断。

依据：`core/openai/register/registration_flow.py:76–102, 274–312`、`core/openai/auth/auth_flow.py`、`core/openai/account/account_export.py:372–406, 756–809, 818–990`、`core/openai/account/twofa_service.py:158–175`。

### 7.2 OSS 2FA

OSS 由 `want_2fa` 控制。协议引擎正常情况下在拿到 access token、尚未进行 Codex 授权时执行 hook；未启用时的典型绑定顺序如下，已启用或失败时可能提前结束：

```text
GET  /backend-api/accounts/mfa_info
POST /backend-api/accounts/mfa/enroll
POST /backend-api/accounts/mfa/user/activate_enrollment
GET  /backend-api/accounts/mfa_info
```

OSS 可能在 hook 未成功后再次尝试快路径；仍未成功且有密码时，fallback 新建独立 `AuthFlow`，重走 login 正式链。慢路径成功消费 callback、取得新的 access token 后再调用同一组 MFA helper，已启用或失败时同样可能提前结束。见 OSS `协议/webui/registrar.py:339-375,529-588`、`协议/webui/two_factor.py:113-199,232-408`。

OSS 的浏览器引擎另有 `_bind_2fa_via_api()`，直接使用 Playwright API context 的 cookie 和 access token；这条路径不应与协议引擎的 `_common_headers()` 结果混为一谈。见 OSS `协议/browser_flow.py:1039-1121`。

### 7.3 快路径 API 对照

| 请求 | 当前仓库 | OSS |
|---|---|---|
| 查询状态 | GET `/backend-api/accounts/mfa_info` | 相同 |
| 申请 TOTP | POST `/backend-api/accounts/mfa/enroll`，JSON `{"factor_type":"totp"}` | 相同 |
| 激活 | POST `/backend-api/accounts/mfa/user/activate_enrollment` | 相同 |
| 复核 | GET `/backend-api/accounts/mfa_info` | 相同 |
| Authorization | Bearer access token | Bearer access token |
| device/language | 显式带 `oai-device-id`、`oai-language` | 协议 helper 未显式设置这两个字段，也未向 `_common_headers()` 传 `target_url`；浏览器引擎使用简单头 |
| target headers | backend API 自动补 target path/route | 协议 helper 未显式构造这两个 target 字段 |
| Referer | `https://chatgpt.com/` | 协议 helper 使用具体 endpoint URL |
| activate 成功后 | HTTP 200 接受后调用 `_verify_mfa_after_activation()`，未启用结果或普通异常只作诊断 | 等待后查询状态，复核结果不改变已成功的绑定返回 |
| activate 非 200 | 所有非 200 均抛错，不先做同一会话复核；普通快路径异常由上层按条件转慢路径，设备绑定和重认证成功后才复核 | 等待后复核 `mfa_info`，factor ID 匹配时可接受已生效的绑定 |

当前实现：`core/openai/register/registration_flow.py:274–312`、`core/openai/account/account_export.py:709–809, 818–835, 838–990`、`core/openai/auth/openai_auth.py:1662`、`core/openai/transport/session.py:819–836, 924–947`。

OSS 实现：`协议/webui/two_factor.py:74-199`。

**快路径请求头保留边界**：

- **设备、账号与诊断头暂不调整**：保留现有设备、语言、`oai-client-*`、`oai-session-id`、Datadog 和 target 头，不新增 `oai-did`、`chatgpt-account-id` 请求头，也不按捕获中的缺失状态删除诊断头。
- **宿主壳头暂不添加**：不引入 `originator: Codex Browser`、`x-openai-codex-window-type`、`x-openai-rate-limit-join-workspace`、`x-openai-web-frontend`。

上述差异对应 `captures/register-password-2fa(auth侧设过密码).json` 的 `9931/10024/10087/10094`；本地构造见 `core/openai/transport/session.py:645–651, 824–838, 930–952`。两项均不视为已与 NetLog 全量对齐，也不以 OSS 采用相似构造推断服务端接受。逐字段证据及重查条件见 [2FA 链路总结](registration-2fa-flow-summary.md) §2、§3、§6。

### 7.4 已有账号登录时的 TOTP challenge

`captures/login-password-2fa.json` 的成功登录样本记录 `9465 password/verify` → `9580 mfa/issue_challenge` → `9673 mfa/verify`，后两次请求共享同一 factor ID。当前实现为密码请求获取 `password_verify` Sentinel，issue 请求省略 Sentinel，verify 请求获取 `verify_mfa` Sentinel，并在本次 challenge 要求时附带 SO。

OSS `login_password_verify()` 与 `submit_mfa_totp()` 使用实例缓存的 Sentinel/SO；TOTP 路径直接请求 `/api/accounts/mfa/verify`，没有对应的 `issue_challenge` 请求。

当前代码在识别 `account_deactivated` 等账号不可用错误后，结束本次已有账号认证。查活标记账号为 `deactivated`，注册编排按失败结果返回并保留已识别的 existing 邮箱状态。

依据：当前 `core/openai/auth/openai_auth.py:212–246, 307–319, 1438–1528, 1615–1633`、`core/openai/account/account_liveness.py:768–776`、`core/openai/register/registration_flow.py:736–785`。OSS 见 `协议/auth_flow.py:2978–3033`。

## 8. Session 与 token 刷新时机

### 当前仓库

1. 注册收尾在应用层只调用一次 `follow_oauth_callback(..., raise_for_status=True)`。回调失败即结束收尾。回调成功后在同一会话独立读取 `GET /api/auth/session`，省略 `Content-Type`，最多尝试 5 次，取得 `accessToken` 即结束。单跳沿用传输层规则，连接重置直接上抛。
2. 2FA 慢路径通过 `run_auth_flow()` 调用同一 `complete_auth_session()`，仅启动一次回调。回调失败不读旧 session；回调成功只读取一次 session。认证响应和 `/workspace` 200 回调统一要求唯一的有效个人候选，选区字段及内容匹配证据见 [2FA 链路总结](registration-2fa-flow-summary.md#五已有账号登录的个人工作区)。
3. 注册回退的 `on_access_token` 更新内存中的 token，账号保存时才写入；独立 2FA 后台入口的回调在 enroll 前立即更新数据库。
4. 注册账号最终保存当前 `access_token`。

依据：`core/openai/register/registration_flow.py:76–102`、`core/openai/auth/auth_flow.py`、`core/openai/account/account_export.py:224–406`、`core/openai/account/twofa_service.py:158–175`。

### OSS

1. 在可选的 callback 前交换之外，`follow_redirect_chain()` 手动跟踪并尝试捕获 callback，不主动消费 callback code。
2. 非 refresh-only 且有 callback 时，`_consume_callback_for_session()` 主动 GET callback，使 NextAuth 设置 session cookie。
3. 非 refresh-only 时 `get_auth_session()` 获取 access token；启用 2FA hook 且已有 token 时，在 hook 中使用当前 token。
4. 若存在 callback 或 continue_url，读取 `client_auth_session_dump`，并按开关可选执行 OAuth/Codex token exchange。
5. 在同一条件下，只要不是 refresh-only 就再次 GET `/api/auth/session`，不要求 exchange 实际发生，以覆盖可能更新的 cookie/access token。

依据：OSS `协议/auth_flow.py:3346-3433,3522-3624,4116-4190`。

OSS 的第二次 session 读取由收尾条件触发。常规流程对 callback 消费和单次 session 读取均无应用层失败重试循环。

## 9. 已确认差异与未确认项

### 已确认的源码差异

- 本地在 `/email-verification` 入口读 `client_auth_session_dump` 并同步 `openai-auth-page`，OSS 新号在验码后读 dump。密码页 GET 和文档 ID 处理见 §6。
- OSS 常规非 refresh-only 收尾在 callback 或 continue_url 存在时再次拉取 session，未发生 exchange 也会刷新；当前注册主流程没有同等的固定收尾刷新。
- 当前注册正式 CSRF 与 signin 显式共享完整动态 `/auth/login_with` Referer 和 no-cache 头，signin 另加 ChatGPT Origin；OSS 两者使用 `/auth/login` Referer，signin 不显式添加 Origin；本地 signin form 的 callbackUrl 为 ChatGPT 绝对根 URL，OSS 为 `/`。当前 Auth JSON 固定添加同源 Origin；OSS 按提供的目标与 Referer 判断。依据见第 2.0、3.1 / 3.2、4.2 节。
- 当前发码导航 GET 不带 Sentinel；OSS `send_otp()` 会从实例字段带缓存 Sentinel。
- 本地 2FA 重认证的 `authorize_continue` 状态探测和注册 `passwordless/send-otp` 仅消费主 Sentinel。OSS 支持默认关闭的 Sentinel 跨 flow 复用实验。
- 当前已有账号 TOTP 验证包含 `mfa/issue_challenge`；OSS 直接调用 `mfa/verify`。
- 当前 2FA 默认关闭；OSS 由 `want_2fa` 运行选项控制。注册快路径失败后的当前设备 ID 静态限制见第 7.1 节。

### 仍需实时抓包才能确认的内容

- 同一分支下两边最终发出的完整 header 字节是否一致；尤其是 HTTP client 自动补充的大小写、Cookie、Accept-Encoding 和 TLS 层行为。
- 慢速 2FA 重认证中服务端是否接受当前客户端按 authorize HTTP 响应边界生成的 document-navigation-id 序列，以及是否存在 HTTP client 未观察到的隐藏导航。
- 服务端在当前代码的状态循环中是否始终返回与 OSS 固定顺序一致的 `continue_url`。
- 启用 Sentinel 复用后，服务端是否按 flow 拒绝 OSS 的复用 token。
- callback 重定向链的实际 hop 数及是否进入 workspace/select。

## 10. 源码索引

### 当前仓库

- `main.py:85-172`：CLI 入口、批量循环与 `run_registration()` 调用。
- `core/openai/register/registration_flow.py:76–102, 152–235, 274–380, 383–735`。注册收尾、入口分类与分支、OTP/TOTP、2FA 与落库。
- `core/openai/register/registration_preflight.py:27-101`：设备 Cookie / 画像的辅助输入来源，不是正式 CSRF 主链起点。
- `core/openai/auth/chatgpt_auth.py:23-55,90-203`：login referer、CSRF、signin 和 authorize 上下文。
- `core/openai/auth/openai_auth.py:49–107, 451–588`。`auth_page` 同步、authorize 导航与 Sentinel。
- `core/openai/auth/openai_auth.py:642–849, 1176–1383, 1434–1659`。注册请求、dump 分类、发码与已有账号验密、OTP / MFA。
- `core/openai/auth/sentinel_runner.py:71-79,190-227`：受控 flow 与同一 challenge 主凭据校验。
- `core/openai/transport/session.py:148–170, 584–628`。设备、登录上下文、RUM、document-navigation ID 与 `auth_page`。
- `core/openai/transport/session.py:727–947`。fetch 和导航、Client Hints、各域头模板及 backend target 头。
- `core/openai/account/account_export.py:222-360,481-560`：统一逐跳 OAuth callback、`/workspace` 兜底、session 和重认证导航。
- `core/openai/account/account_export.py`：重认证握手、OTP、2FA 业务入口与 token 交付。
- `core/openai/account/totp_enrollment.py`：唯一的 enroll、pending 交付、HTTP 200 激活与普通诊断。
- `core/openai/account/twofa_service.py:118-214`：独立 2FA 后台任务。
- `core/openai/codex/codex_oauth.py:821-848`：Codex 登录邮箱/OTP 提交。
- `config/twofa.py:15-42`：2FA 默认配置和重认证参数。
- `config/openai_protocol.py:44-62`：OTP Sentinel、bootstrap 和网络重试配置。
- `config/openai_protocol.py:64-72`：正式 CSRF 的 403 同会话重试、传输层链路瞬断重试配置。

### OSS

- `协议/auth_flow.py:2173-2209,2291-2647`：正式 CSRF、signin、authorize 初始化、账号分类；设备 Cookie 辅助来源见 `1981-2007`。
- `协议/auth_flow.py:2695-2913`：密码注册和 OTP 投递。
- `协议/auth_flow.py:3034-3182`：OTP 验证和 create_account。
- `协议/auth_flow.py:3346-3624`：redirect chain、callback 消费和 session。
- `协议/auth_flow.py:3810-4199`：完整注册主流程与刷新时机。
- `协议/webui/two_factor.py:71-199`：MFA API 快路径。
- `协议/webui/two_factor.py:232-408`：独立登录重认证慢路径。
- `协议/webui/registrar.py:339-375, 529-588`：2FA hook 与 fallback。
- `协议/browser_flow.py:1039-1121`：浏览器引擎的独立 2FA API 路径。
- `协议/_turb_bridge.py:210-250`：Sentinel 复用实验开关。

