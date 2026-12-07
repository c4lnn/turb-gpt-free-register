# 密码注册链路总结

本文记录当前密码注册、已有账号分流和回调建会话的本地行为，以及 Chrome 158 NetLog 可支持的请求字段和状态传递。源码构造、浏览器捕获和本地测试分别列证。

## 范围

- 正常分支从正式 CSRF 到 callback 落地或取得 `accessToken`。正式 CSRF 指后续 signin 消费其 `csrfToken` 的那次请求。设备 warmup、trace、providers、入口页与登录后初始化不纳入主链。密码注册对照省略设置密码前的首次发码。
- 样本分别为 `captures/register-password(全新号).json`（首次设密注册）、`captures/register-password-2fa(auth侧设过密码).json`（已设密续建，快路径见 [2FA 链路总结](registration-2fa-flow-summary.md)）和 `captures/login-password-2fa.json`（已有账号密码 + TOTP 登录）。下文数字为各自 NetLog 的 `source.id`，同一重定向链可能共享 ID，使用路径区分各跳。三份样本独立取证。
- POST 请求体从 NetLog 的 `SSL_SOCKET_BYTES_SENT` 原始发送字节还原，按连接和 HTTP/2 流关联到出站请求，并核对长度。请求头、载荷和响应均按各自样本取证。
- Cookie、凭据、设备和会话标识及动态 query 值均脱敏，仅记录字段、固定枚举和内容匹配结论。

## 一、主链请求序列

| 阶段 | 新号 NetLog | 已设密续建 NetLog | 已有账号登录 NetLog | 本地位置 |
| --- | --- | --- | --- | --- |
| 正式 CSRF → signin | `18411 → 18420` | `7402 → 7411` | `8929 → 8947` | `registration_flow.py:538–548` |
| `/oauth/authorize` → `/email-verification` | `18425` | `7418` | `8952` | `registration_flow.py:553–560`、`openai_auth.py:492–541` |
| 首次 `client_auth_session_dump` | `18673`，`passwordless_signup` | `7696`，`passwordless_login` | `9203`，`passwordless_login` | `registration_flow.py:216–248` |
| 设置或验证密码 | `18860 user/register` | `8004 password/verify`，响应 `post_signup` | `9465 password/verify`，响应 `mfa_challenge` | `registration_flow.py:583–616, 617–666` |
| 邮件 OTP | `18900 email-otp/send` → `/email-verification`，`19226 email-otp/validate` | `7761 passwordless/send-otp`，`8108 email-otp/validate`；发码早于 `8004` | `9252 passwordless/send-otp` 早于 `9465`，随后走 TOTP | `registration_flow.py:291–315, 608–613, 631–716` |
| 资料建号或 TOTP | `19336 create_account` | `8237 create_account` | `9580 mfa/issue_challenge` → `9673 mfa/verify` | `registration_flow.py:717–748` |
| `/api/auth/callback/openai` → `/` | `19353` | `8251` | `9680` | `registration_flow.py:750–754`、`account_export.py:222–310` |

三个 callback 落地页均记录了含 `accessToken` 的响应。新号和已有账号登录样本未记录独立 session GET。续建样本内 `9475` 是快路径 2FA 所用 session 的辅助来源，详见 [2FA 链路总结](registration-2fa-flow-summary.md)。续建与已有登录的浏览器样本都先发了 passwordless OTP，本地有可用密码时优先验密，分支条件见 §4.6。

## 二、请求头构造

### 2.1 三类请求头模板

下表为 `core/openai/transport/session.py` 的本地模板。高熵 CH 指 `sec-ch-ua-arch`、`sec-ch-ua-bitness`、`sec-ch-ua-full-version`、`sec-ch-ua-full-version-list`、`sec-ch-ua-model`、`sec-ch-ua-platform-version`。

| 字段 | fetch（CSRF / signin / Auth JSON / Sentinel） | Auth 导航 | 通用 |
| --- | --- | --- | --- |
| `accept` | 通常 `*/*`；Auth JSON 默认 `application/json`，个别调用覆盖 | HTML 类型列表 | — |
| `content-type` | 按场景设置 JSON、表单或纯文本；值为 `None` 时省略 | 不带 | — |
| `origin` | 按目标域 | 不带 | — |
| `referer` | 调用方传入 | 调用方传入 | — |
| `sec-fetch-site` | `same-origin` | 按目标域与 Referer 推断 | — |
| `sec-fetch-mode` | `cors` | `navigate` | — |
| `sec-fetch-dest` | `empty` | `document` | — |
| `sec-fetch-user` | 不带 | 仅 `user_initiated=True` 时 `?1` | — |
| `upgrade-insecure-requests` | 不带 | `1` | — |
| `priority` | `u=1, i` | `u=0, i` | — |
| `cache-control` / `pragma` | 仅 `no_cache=True` 时 `no-cache` | 不带 | — |
| UA、`accept-language`、低熵 CH | ✓ | ✓ | ✓ |
| 六项高熵 CH | 按开关 | 按开关 | 按开关 |
| trace / Datadog / invocation / document ID | 仅 Auth JSON（不含 `client_auth_session_dump`） | 不带 | 不带 |
| `openai-auth-page` | Auth JSON 与 `client_auth_session_dump`（`session.auth_page` 非空时） | 不带 | 不带 |
| Sentinel 凭据 | 按请求附加 | 不带 | 不带 |

| 字段组 | 本地构造职责 |
| --- | --- |
| UA、语言与 Client Hints | [`BrowserSession`](../core/openai/transport/session.py#L543) 从当前画像取值，低熵按字段保留回退，高熵显式开启时要求六项齐全（[`_attach_high_entropy_client_hints()`](../core/openai/transport/session.py#L759)）。[注册编排](../core/openai/register/registration_flow.py#L538) 自正式 CSRF 开启并传至各业务分支、callback 各跳、最终 session 和同会话 2FA。预热和共享消费者各按自己的开关，Sentinel `/req` 不带高熵。 |
| 内容协商、来源与 Fetch Metadata | [fetch 和导航模板](../core/openai/transport/session.py#L678-L757) 组合场景参数。fetch 保留调用方 Referer，可选 `Origin`、`Content-Type` 与成对 no-cache；导航省略空 Referer，按目标和来源计算 site，用户触发时发送 `Sec-Fetch-User`。正式 CSRF 与 signin 共享由 [`chatgpt_auth.py`](../core/openai/auth/chatgpt_auth.py#L21-L31) 构造的登录 Referer。 |
| `Priority` | [标准 fetch 与导航模板](../core/openai/transport/session.py#L727-L757) 分别选择 `u=1, i` 和 `u=0, i`，场景可关闭。三个 NetLog 的正式 CSRF/signin、Auth 业务 fetch 与已发出的 Sentinel `/req` 记录 `u=1, i`。authorize、`18900` 发码导航、callback 和落地 GET 记录 `u=0, i`。 |
| Auth 动态上下文 | [`openai_auth.py`](../core/openai/auth/openai_auth.py#L47-L105) 从落页 URL、重定向与 `continue_url` 同步非空 `auth_page`，由 [Auth 头构造器](../core/openai/transport/session.py#L835-L871) 按条件附加。Auth JSON 另加请求级 RUM/trace/invocation 和当前 document-navigation ID，[dump](../core/openai/transport/session.py#L835-L853) 省略这些关联头及 `Content-Type`、`Origin`。 |
| Sentinel 凭据 | [`attach_sentinel_credentials()`](../core/openai/transport/session.py#L43-L49) 仅附加调用方已验证并选择发送的凭据，SO 取决于当前 challenge 和消费者合同。 |
| Cookie 与传输层 | [wreq 会话](../core/infra/wreq_session.py#L94) 管理原生 Jar 和实发报文的 `Accept-Encoding`、`Content-Length` 及 HTTP/2 伪头等字段。Cookie 由 Jar 按目标匹配，业务端不显式补 `Host`、`Connection` 或 Cookie。 |

### 2.2 逐请求的头

| # | 请求 | Referer | `sec-fetch-site` | `sec-fetch-user` | `priority` | 高熵 | Sentinel 凭据 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | CSRF | 完整 `login_with?...` | same-origin | — | `u=1, i` | 6 | — |
| 2 | signin | 同上 | same-origin | — | `u=1, i` | 6 | — |
| 3 | authorize | `https://chatgpt.com/` | cross-site | — | `u=0, i` | 6 | — |
| 4 | email-verification（authorize 落页） | `https://chatgpt.com/` | cross-site | — | `u=0, i` | 6 | — |
| 4a | `client_auth_session_dump` | `https://auth.openai.com/` | same-origin | — | `u=1, i` | 6 | — |
| 5 | Sentinel `/req` | frame.html `?sv=...` | same-origin | — | `u=1, i` | **0** | — |
| 6 | user/register | `https://auth.openai.com/` | same-origin | — | `u=1, i` | 6 | 主凭据 |
| 7 | email-otp/send | `https://auth.openai.com/` | same-origin | `?1` | `u=0, i` | 6 | — |
| 8 | email-verification（发码后落页） | `https://auth.openai.com/` | same-origin | `?1` | `u=0, i` | 6 | — |
| 9 | Sentinel `/req` | 同 #5 | same-origin | — | `u=1, i` | **0** | — |
| 10 | email-otp/validate | `https://auth.openai.com/` | same-origin | — | `u=1, i` | 6 | 主凭据 + SO |
| 11 | Sentinel `/req` | 同 #5 | same-origin | — | `u=1, i` | **0** | — |
| 12 | create_account | `https://auth.openai.com/` | same-origin | — | `u=1, i` | 6 | 主凭据 + SO |
| 13 | callback | `https://auth.openai.com/` | cross-site | 新号无，`existing` 首跳可带 | `u=0, i` | 6 | — |
| 14 | 首页 | 沿回调来源 | 按目标重新计算 | — | `u=0, i` | 6 | — |
| — | `/api/auth/session` | `https://chatgpt.com/` | same-origin | — | `u=1, i` | 6 | — |

说明：

- 正式 CSRF 和 signin 使用成对的 `Cache-Control` / `Pragma: no-cache`。三个样本均记录这两个字段。新号 `18425` 未带 `Sec-Fetch-User`，`18900` 发码及落页带 `?1`。浏览器 `19353` 的 callback 和首页都带 `?1`，本地新号显式关闭，`existing` 仅允许首跳带（`registration_flow.py:750–754`、`account_export.py:222–310`）。
- 三个样本所列业务请求均带六项高熵 CH，记录 HTTP/2 出站头的 Sentinel `/req` 均为零项。值取本地冻结画像，捕获只能支持其各自字段集合和观察值。
- 新号只列内容匹配的 Sentinel 配对。`18836 → 18860`（`username_password_create`）仅见主凭据，`19158 → 19226`（`email_otp_validate`）和 `19315 → 19336`（`oauth_create_account`）另见 SO 头。`so.required` 等响应元数据不构成 SO token。

## 三、请求体、query 与跨请求传递

### 3.1 query 与请求体

| 请求 | 位置 | 字段 | 本地来源 |
| --- | --- | --- | --- |
| signin | query | `prompt`、`screen_hint`、`auth_session_logging_id`、`login_hint` | 固定值、当前会话和邮箱 |
| signin | form | `callbackUrl`、`csrfToken`、`json` | 固定值和正式 CSRF 响应 `csrfToken` |
| authorize | query | `audience`、`auth_session_logging_id`、`ccaps`、`client_id`、`code_challenge`、`code_challenge_method`、`device_id`、`login_hint`、`prompt`、`redirect_uri`、`response_type`、`scope`、`screen_hint`、`state` | signin 响应 URL，附加校正规则见 §4.5 |
| Sentinel `/req` | body | `p`、`id`、`flow` | SDK 输出、设备 ID 和步骤名 |
| `user/register` | JSON | `password`、`username` | 生成的密码和邮箱 |
| `email-otp/send` | URL | 继续地址 | `user/register` 响应的 `continue_url` |
| `email-otp/validate` | JSON | `code` | 邮箱验证码 |
| `create_account` | JSON | `name`、`birthdate` | 调用方输入或本地生成 |
| callback | query | `code`、`scope`、`state` | 业务响应的 `continue_url` |

- signin 表单以新号 `18420`、续建 `7411`、已有账号登录 `8947` 的实际载荷为据，三次的 `csrfToken` 分别匹配各自的正式 CSRF 响应。
- 新号 `18860`、`19226`、`19336` 的 JSON 分别记录 `password, username`、`code`、`name, birthdate`，紧凑序列化与本地键序对应（`openai_auth.py:686–721, 768–798, 833–879`）。续建 `8004`、`8108`、`8237` 分别记录 `password`、`code`、`name, birthdate`。
- 已有账号登录 `9465` 发送 `password`。`9580 mfa/issue_challenge` 发送 `id`、`type`、`force_fresh_challenge`，`9673 mfa/verify` 发送 `id`、`type`、`code`。两个 MFA 请求复用同一 `id`，`type` 均为 `totp`。本地构造见 `openai_auth.py:1438–1528, 1615–1633`。

### 3.2 跨请求传递

| 值 | 来源 | 消费者 |
| --- | --- | --- |
| CSRF token | 正式 CSRF 响应 `csrfToken` | signin 表单 |
| authorize URL | signin 响应 `url` | 三份 NetLog 中内容匹配各自 authorize 起始 URL。本地会校正 `device_id` 等上下文 |
| OAuth `state` / PKCE | signin 返回 authorize URL 的 state 与 PKCE challenge，相关 Cookie 由服务端管理 | callback 消费返回的 state 和 code，PKCE verifier 随适用 Cookie 传递 |
| 设备 ID【辅助来源】 | 设备 warmup 后绑定 `oai-did` Cookie（[`registration_preflight.py`](../core/openai/register/registration_preflight.py#L64)） | 正式 CSRF/signin Referer、authorize `device_id`、Sentinel 的 `id` 与凭据校验 |
| 登录上下文 logging ID | 创建会话时生成、派生或复用传入值（`session.py:160–166`） | 正式 CSRF/signin Referer、signin 和 authorize query |
| 验证页与 callback URL | 本链上一步的 `continue_url` 或重定向 `Location` | 发码导航、验证页和 callback 各跳 |
| Sentinel 主凭据 | 本次匹配的 challenge 响应 `token`，§2.2 所列匹配验证请求头 `c` | `user/register`、`email-otp/validate` 和 `create_account` |
| SO 凭据 | 当前 challenge 要求时由 SDK 返回 | 消费者按步骤校验并发送 |
| session Cookie | callback 和落地响应 `Set-Cookie` | 后续适用 `chatgpt.com` 请求 |

### 3.3 Auth JSON 的动态关联头

每次构造常规 Auth JSON 头（如新号 `18860`、`19226`、`19336` 对应请求）生成以下请求级字段和当前文档关联字段（`session.py:593–610`）。

- 新的 64-bit `x-datadog-trace-id` 和 `x-datadog-parent-id`；`traceparent` 的 trace/parent 是这两个值的十六进制形式。
- 新的 UUID `x-access-flow-invocation-id`。
- 当前的 `x-openai-document-navigation-id`。

Sentinel `/req`、文档导航和 dump 不带这些关联头。`passwordless/send-otp` 捕获与本地的 RUM 差异见 §4.1。

## 四、分歧与对齐

以下对照列出影响本地行为的保留差异与关键证据。

### 4.1 请求头

| 请求 | 位置 / 字段 | NetLog 证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| 正式 CSRF / signin | Referer、缓存、Origin | 新号 `18411/18420`、续建 `7402/7411`、登录 `8929/8947` 共用 `/auth/login_with`，两个禁缓存头齐全。所有 signin 均带 ChatGPT Origin | `chatgpt_auth.py:21–31, 90–132, 149–203`、`session.py:789–817` | 字段对应。动态值只按同次会话核对 |
| Auth JSON 和 Sentinel `/req` | Origin、Referer | 新号 `18860/19226/19336` 带 Auth 同源 Origin、根路径 Referer。三个配对的 `/req`（`18836/19158/19315`）带 Sentinel Origin 和 frame Referer | `session.py:855–871, 899–907`。OSS `_common_headers()` 只在提供的目标跨源时发 Origin（`协议/auth_flow.py:1759–1762`） | 本地按用途构造 Origin，浏览器捕获与 OSS 静态源码分别列证 |
| `client_auth_session_dump` | `Accept`、RUM/trace 与来源字段 | `18673`、`7696`、`9203` 都带 `Accept: */*`、六项高熵、`Priority: u=1, i` 和 `openai-auth-page`。均无 `Origin`、`Content-Type`、RUM、invocation 或 document-navigation ID | `session.py:835–853`，`openai_auth.py:1196–1223` | 字段集合对应 |
| `passwordless/send-otp` | `Content-Type`、关联头 | `7761`、`9252` 带同源 `Origin`、`openai-auth-page`、invocation/document-navigation ID、高熵 CH，均无 `Content-Type` 和 Datadog / W3C trace | `openai_auth.py:1401–1423` 使用空请求体、`Accept: */*` 及通用 Auth 头，所以仍构造 Datadog / W3C trace | 记录现行差异，线上影响未验证 |
| 业务 fetch 与文档导航 | UA、低熵 / 高熵 CH、语言 | 上述 Chrome 158 三样本关键主链为 Windows、`zh-CN,zh;q=0.9`。2FA 后端的宿主头另见 [2FA 链路总结](registration-2fa-flow-summary.md) | `session.py:543–567, 759–777` 使用当前会话的 Chrome/macOS 和语言画像 | 字段集合核对与画像值分开。浏览器画像内部选择、JS 时区与 TLS 指纹无法由 HTTP 头判同 |

### 4.2 请求序列

- 新号 `18425 → 18673 → 18860` 没有 `GET /create-account/password`。本地首次提交设密前按邮箱保存候选密码，同邮箱后续尝试复用该值。设密仅由直接返回的 HTTP 200 JSON 对象且正文未声明业务失败确认。确认密码落库后才推进 OTP 或建档。连接建立失败且所有尝试均确认未发送时，可按预算整轮重试。明确拒绝或结果未知时保留候选密码，按失败类别结束任务。OSS `register_password()` 仍尝试密码页 GET。[注册设密实现](../core/openai/register/registration_flow.py#L575)
- `passwordless/send-otp` 在已设密续建 `7761` 和已有账号登录 `9252` 有独立记录。本地仅在 `existing` 的待发码条件调用。
- 本地只启动一次应用层 OAuth 回调导航。回调失败即结束收尾。回调成功后独立读取同一会话的 `GET /api/auth/session`，最多尝试 5 次，拿到 `accessToken` 即按配置进入同会话 2FA。传输层按单跳请求判断是否重试。收尾无需额外读取 dump。[注册收尾源码](../core/openai/register/registration_flow.py#L76-L138)

### 4.3 Cookie

`Set-Cookie` 的作用域及目标请求选取由服务端响应和 wreq Cookie Jar 负责（`core/infra/wreq_session.py:94–105, 151–233`）。正式 CSRF、signin、Auth 跳转和 callback 的 Cookie 属各自会话。本地使用设备 warmup 得到的 `oai-did`。NetLog 只能为捕获窗内可关联的 Cookie 提供来路，窗外的 Cookie 或 JS 写入来源无法判断。

### 4.4 保留差异的说明

**`document-navigation-id`。** 新号 `18425` 验证页响应头与 `18860` 请求头内容匹配，`18900` 发码后落页响应头与 `19226/19336` 请求头内容匹配。其它样本不能据此默认有相同的传递。

本地不读取该响应头。`BrowserSession` 初始化和轮换时生成 UUID4（`session.py:169, 613–620`），收到 authorize 最终响应后轮换并同步页上下文（`openai_auth.py:524–527`），发码导航在请求前轮换（`openai_auth.py:723–764`），POST resend 不轮换（`openai_auth.py:1540–1571`）。Auth JSON 复用当前文档 ID，同一文档内的 `auth_page` 可随 JSON `continue_url` 更新。OSS 也自生成 ID，轮换差异见 [OSS 对照](registration-2fa-oss-comparison.md) §6。浏览器产生标识的算法和服务端校验要求无法判断。

### 4.5 authorize URL 校正规则

本地以 #2 signin 响应的 URL 为底稿，不原样使用，会做以下处理（`core/openai/auth/chatgpt_auth.py:34-55,195-201`）：

- 删除 `ext-passkey-client-capabilities`、`ext-oai-did`、`ui_locales`、`auth_return_target_category`。
- 强制 `device_id` 使用当前已绑定的设备；设备未初始化时直接失败。
- 缺失时补 `auth_session_logging_id`、`screen_hint`、`login_hint`、固定的 `ccaps`。
- 解析并重新序列化 query；保留服务端给的 OAuth `state`、PKCE 等参数，不自行替换。
- 仅当目标主机是 `auth.openai.com` 时处理，其他 URL 原样返回。

三个 NetLog 中 signin 响应 `url` 均与同次 authorize 起始 URL 匹配（`18420 → 18425`、`7411 → 7418`、`8947 → 8952`）。捕获不证明浏览器采用与本地相同的校正规则。

**性质：保留的上下文兼容策略，不是抓包的必然要求。**

### 4.6 落点分类、Chrome 158 `client_auth_session_dump` 与已有账号分流

三个 NetLog 的分支索引见 §1，以下条件来自本地源码。

1. **同步快速路径与 `/email-verification` 权威分类**：
   - `get_registration_state()`（`core/openai/auth/openai_auth.py:1168`）保持纯同步 URL 分类不发网络请求：`/create-account*`、`/about-you` 直接判 `new_password`，`/log-in*` 直接判 `existing`，未知落点才进 `probe_registration_state()`。
   - `authorize/continue` 探测的传输异常进入整轮重试判定。HTTP 失败在 `classification_probe` 阶段以 `unknown` 结束当前任务。带 `cf-mitigated: challenge` 的 HTTP 403 使用 `classification_probe_challenge`，其他 HTTP 失败使用 `classification_probe_failed`。任务占用的未建档邮箱按 `unknown` 结算，状态为 `failed`，回池次数不变。[探测失败规则](registration-failure-outcome.md#authorizecontinue-兜底探测)
   - 当 `registration_flow.py` 中的 `_classify_registration_entry()`（`core/openai/register/registration_flow.py:216`）命中 `classification_source == "landing_url"` 且落点含 `/email-verification` 时，显式调用 `fetch_client_auth_session_dump()`（`openai_auth.py:1196`，使用 `BrowserSession.get_auth_session_dump_headers()` `session.py:835`，含 `Accept: */*`、`Priority: u=1, i`、6 项高熵 CH、可选 `openai-auth-page`，不含 `Content-Type`/`Origin`/`x-access-flow-invocation-id`/`x-openai-document-navigation-id`/RUM）与 `classify_email_verification_session_dump()`（`openai_auth.py:1226`）：
     - `email_verification_mode == "passwordless_signup"`（且 `login_methods` 不含 `password`）→ 白板新号 `new_password`（`classification_source="client_auth_session_dump"`）。
     - `email_verification_mode == "passwordless_login"` → 已有 Auth 账号 `existing`（保留 `login_methods` 与 `passwordless_email_otp_send_pending`）。
     - 只有 HTTP 200 才读取分类 JSON 并同步 `auth_page`。201 或 302 即使携带有效分类正文也终止分类。4xx 和 5xx 保留结构化错误信号，传输层失败或 CF 挑战按 `registration-failure-outcome` 判定是否整轮重试。JSON 无法解析或缺少有效 `email_verification_mode` 时显式失败。

2. **`existing` 分支密码优先、`passwordless/send-otp` 与 `post_signup` 半成品续建**：
   - 经 `client_auth_session_dump`（`passwordless_login` 且 `login_methods` 含 `password`）或 `/log-in*` 落点进入 `existing` 时，优先使用已确认密码，没有已确认密码时可尝试本地保留的候选密码。验密前不发送 `passwordless/send-otp` 或 `email-otp/send`。候选密码只有验密成功并保存账号时才转为正式密码。[验密路由](../core/openai/register/registration_flow.py#L617)
   - `existing` 分支可从入口状态、验密成功响应或邮箱 OTP 验证成功响应识别 `post_signup` / `onboarding`。本地尚无非空 `access_token` 时才记录续建标记。后续到达 `about_you` 时有该标记即可继续 `create_account` → callback/session，否则以 `existing_profile_unexpected` 中止。[续建条件](../core/openai/register/registration_flow.py#L207)
   - 入口待发码且没有可用本地密码时，调用 `send_passwordless_otp()`。密码被明确拒绝后的分支还会检查错误响应是否已指向 `email-otp/send`，据此选择发码方式（`registration_flow.py:617–696`）。

3. **逐跳 `openai-auth-page` 状态同步与模块隔离**：
   - `BrowserSession`（`session.py:617–628, 835–871`）维护会话级 `auth_page`。新号 `18425` 验证页 query 与 `18673`、`18860` 的 `openai-auth-page` 匹配，`18900` 发码落页 query 与 `19226` 的同名头匹配。Auth JSON 的 `continue_url` 可继续推进本地状态。Sentinel `/req`、NextAuth 与 ChatGPT 后端头构造不附加该字段。
   - 查活、独立 2FA 与 Codex OAuth 各自管理会话及回调策略。

## 五、已验证与未验证

| 核对项 | 方法与结果 |
| --- | --- |
| 线级请求头与跳转 | 从三个现存 NetLog 的 HTTP/2 出站事件读取字段及非敏感值，按 `source.id` 关联各跳。头构造职责、差异及 CH 分布见 §2、§4。 |
| 动态值来源 | 按各 NetLog 的请求 ID 还原 HTTP/2 DATA 载荷并解码响应。分别核对 §3 的 CSRF 表单匹配、signin URL、落页 `auth_page`、document-navigation ID 与 Sentinel 主凭据。 |
| trace 与 Datadog | 新号 `18860/19226/19336`、续建 `8004/8108/8237`、登录 `9465/9580/9673` 的 `traceparent` 完整数值与两项 Datadog ID 分别匹配。该关系不证明浏览器的随机源、位宽和零值处理与本地相同。 |
| 本地回归入口 | `tests/test_session_navigation_headers.py`、`tests/test_request_header_consumers.py`、`tests/test_openai_auth_registration_flow.py`、`tests/test_registration_pipeline.py`、`tests/test_registration_failure.py` 分别覆盖头构造、透传、入口分类和分支行为。 |

### 证据边界

- 本文没有对真实站点执行本地注册或 2FA。真实站点对 header、Cookie 背景、页面 GET 省略及 CF / MFA 403 的影响仍需独立证据。
- 本地在 [wreq 传输上的 Chrome/macOS 画像](../core/openai/transport/session.py#L70) 与捕获的 Windows Chrome 158 分层比较。HTTP 共享配置无法证明 TLS、SDK Node VM 或浏览器 JS 画像相同。语言和时区由 `registration_geo.py:327–548` 冻结，Accept-Language 无法证明真实浏览器的语言选择策略或 JS 时区。
- 本地 SDK 的 Cookie 投影、操作等待与 OTP 重试由 `session.py:426–462`、`config/humanize.py:16–29`、`registration_flow.py:324–350` 及 SDK 宿主控制。捕获只能核对实际 HTTP 传递及响应，无法确定真实 `document.cookie` 可见范围或重试上限。

## 六、相关文档

2FA 分支与 OSS 对照见下表。

| 文档 | 内容 |
| --- | --- |
| [registration-2fa-flow-summary.md](registration-2fa-flow-summary.md) | 同会话 TOTP 快路径的捕获证据及本地回退行为 |
| [registration-2fa-oss-comparison.md](registration-2fa-oss-comparison.md) | 与 OSS 的流程对照：已有账号登录、2FA 快 / 慢路径、session 刷新时机 |

## 七、重新核查条件

本轮对照按「处理决策已明确，保留上述验证限制」收口，不表述为「所有实现细节完全一致」。后续仅在实际失败或发包证据指出具体错配时，重新核查对应项；不因实现路径不同而无证据地增加页面请求、补凭据或复制捕获值。

讨论某一项时应区分三种情况：

1. **已有捕获支持的字段或传递规则**：不能仅因内部实现未知而反复改写。
2. **明确保留的本地策略**：可以讨论取舍，但不能写成浏览器的必然行为。
3. **确实未验证的行为**：明确写无法判断，不以相同字段名、相邻请求或某次 403 推导因果。

没有任何证据证明某项保留差异会导致或已经解决 Cloudflare / MFA 403。静态构造差异不能直接视为服务端拒绝原因，本地测试通过也不等于真实站点已接受。

OSS 源码位置：`../turb-gpt-free-register-oss-20260928/vendor/gpt-register-tool/协议/auth_flow.py`。
