# 2FA（TOTP）链路总结与对齐决策

本文总结当前本地 2FA（TOTP）绑定链路：涵盖 **分支 A（注册后同会话快路径，参考 `captures/har/11.1-密码注册-快路径设置2fa.har`）** 与 **分支 B（既有账号开启 2FA 时触发的重认证慢路径 + 绑定，参考 `captures/saz/2fa.saz`）** 的请求语义、字段差异与后续改造决策。

**状态：已完成源码静态核对与双抓包交叉验证，并确定快路径与共享 `mfa*` 接口的改动/观察边界；尚未修改本地代码，也未在真实站点实测。** 文中任何差异都不直接等同于服务端拒绝原因，也不代表对齐后真实站点必然放行。

---

## 范围、捕获边界与比较约定

- **比较原则**：严格按流程分支独立对照；两份抓包保持独立，**不拼接账号或 session**。OSS 快照（`../turb-gpt-free-register-oss-20260928/vendor/gpt-register-tool/` 下的 `协议/...`）仅辅助解释源码构造，不代替原生抓包证据。
- **分支 A（注册后同会话快路径）**：以 `captures/har/11.1-密码注册-快路径设置2fa.har`（2026-11-01，完整 815 entries，**序号从 0 开始**）为参考。
  - **起点与截止点**：TOTP 子分支从 `#592 GET /backend-api/accounts/mfa_info`（`mfa_enabled=false`）开始，经 `#609` `mfa/enroll` → `#618` `mfa/user/activate_enrollment` → `#619` `mfa_info`（`mfa_enabled=true`），截止 `#621` `mfa/factor_decision` 及 `#701/#733` 后续复查；不补写该捕获前段未覆盖的正式 CSRF/signin。
  - **辅助证据**：仅在说明 `#592/#609/#618/#619` 请求 `Authorization` 与 `chatgpt-account-id` 的内容匹配来路时，引用同次捕获 `#471 GET /api/auth/session`【辅助请求】。
- **分支 B（既有账号重认证慢路径 + 2FA 绑定）**：以 `captures/saz/2fa.saz`（Fiddler HTTP/1.1 线级抓包，2026-11-30，`raw/001`–`raw/391`，按 `_m.xml` `ClientBeginRequest` 确认下述关键编号与时间顺序一致）为参考。
  - **起点与截止点**：从点击开启 2FA 前的 `#050 GET /backend-api/accounts/mfa_info` 及正式重认证 `#057 GET /api/auth/csrf` → `#058 POST /api/auth/signin/openai` 开始，经 `#060` authorize 403 → `#070-#098` Cloudflare 过盾 → `#099 POST /oauth/authorize` 302 → `#102 /email-verification` → `#220 passwordless/send-otp` → `#275 email-otp/validate` → `#277 callback` → `#278 /settings/security` → `#316 enroll` → `#358 activate_enrollment` → `#360 factor_decision` / `#361 mfa_info` → `#364 /settings/security`，截止 `#382 mfa_info`。
  - **省略与辅助证据**：前置 `#046-#049, #051-#056` 安全页接口、`client_auth_session_dump`（`#204/#206/#219/#222/#223`）以及 Sentinel 资源（`#205 sdk.js`、`#210 frame.html`）仅在说明状态传递或字段来路时作辅助引用，不扩展为页面初始化审计；静态资源、Telemetry（`rgstr`/`rum`/`bazaar`/`telemetry`）、WebSocket 与浏览器扩展请求统一略过。Sentinel 仅展开捕获内确认内容匹配的 challenge：`#217 → #220`、`#227 → #275`；无捕获内匹配消费者的 `#212`、`#262` 不作延伸推断。
- **脱敏要求**：下文不复述 Cookie、Bearer token、`csrfToken`、OTP/TOTP 码、secret、邮箱、密码、`oai-did`/`oai-device-id`/`oai-session-id`/`chatgpt-account-id`/`auth_page`/PKCE/OAuth `state` 等动态敏感值，仅保留字段名、固定非敏感枚举值和内容匹配结论。

---

## 一、现行本地快路径 2FA 链路概览

在 `core/openai/register/registration_flow.py:620-665` 中，`_finalize_registration_session()` 取得 `access_token` 后（且 `ENABLE_2FA=True`）：

1. **初查服务端状态**：调用 `get_mfa_enabled(session, access_token)`（`core/openai/auth/openai_auth.py:1303-1327`）→ `GET https://chatgpt.com/backend-api/accounts/mfa_info`。
   - 返回 `mfa_enabled=True` 时不再重复 `enroll`：有本地 formal/pending secret 则直接 `promote_pending_totp_secret()` 恢复，无 secret 则记为 `failed`。
   - 返回 `mfa_enabled=False` 或状态查询异常未确认时，进入 `_setup_registration_totp()` → `setup_2fa_inline()`（`core/openai/register/registration_flow.py:261-273`、`core/openai/account/account_export.py:752-767`）。
2. **申请 TOTP 密钥并早落盘**：`_enroll_totp()`（`core/openai/account/account_export.py:678-699`）→ `POST https://chatgpt.com/backend-api/accounts/mfa/enroll`（JSON `{"factor_type": "totp"}`）。拿到 `secret` 与 `session_id` 后，**在激活之前**先调用 `on_pending_secret(secret)` 写入 pending 表；若持久化抛 `CredentialPersistenceError` 直接中断，不发 `activate` 也不走慢路径。
3. **计算动态码并激活**：`human_delay("form")` 后调用 `_activate_totp()`（`core/openai/account/account_export.py:702-727`）→ `POST https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment`（JSON `{"code": "<6位>", "factor_type": "totp", "session_id": "<...>"}`）。非 200 直接 `raise_for_status()` 交由 `_setup_registration_totp()` 决定是否转慢路径重认证（注意当前注册慢路径回退新建会话时受限于 `server_device_id=True` 未绑定设备上下文，见 `doc/registration-2fa-oss-comparison.md` §7.1）。
4. **激活后诊断复核**：`_verify_mfa_after_activation()`（`core/openai/account/account_export.py:730-742`）→ `GET https://chatgpt.com/backend-api/accounts/mfa_info`。仅记日志，不推翻前一步 HTTP 200。
5. **与 OSS 快路径的核心工程差异（已确认保留）**：本地在 `enroll` 后激活前先落盘 `pending` secret、初查已启用则不重复 `enroll`、激活非 200 不在同会话 `sleep(2)` 复查、`ENABLE_2FA=True` 未完成会标记任务失败（账号本身仍落库）、不在 2FA 后跑 `client_auth_session_dump` / Codex / 二次 `/api/auth/session`；这些属工程安全边界，不按 OSS 改回。

---

## 二、快路径与共享 `mfa*` 接口最终决策矩阵

结合 `doc/registration-password-flow-summary.md` 取舍方法论与 `11.1-...har` / `2fa.saz` 双抓包证据，2FA 快路径与 `mfa*` 共享四步的决策分为以下三类：

### 2.1 应当对齐的项（明确改动目标）

| 位置 / 字段 | 抓包事实（`11.1-...har` & `2fa.saz`） | 本地现状 | 最终决策 |
| --- | --- | --- | --- |
| **GET `mfa_info` 的 `Content-Type`** | `11.1 #592/#619/#701/#733` 与 `2fa.saz #050/#317/#361/#382` 均**不带** `Content-Type`；同仓 `core/openai/commerce/chatgpt_plan.py:169` 与 `fetch_session()` 的 GET 也均移除 | `get_mfa_enabled()`（`core/openai/auth/openai_auth.py:1309`）沿用 `get_chatgpt_headers()`，导致 GET 误带 `content-type: application/json` | **对齐去掉**：GET 无请求体不发 `Content-Type` |
| **POST `enroll` / `activate` 的 `Origin`** | `11.1 #609/#618` 与 `2fa.saz #316/#358` 均带 `Origin: https://chatgpt.com`；与全仓同源 POST 全带 `Origin` 一致（见 `doc/registration-password-flow-summary.md` §4.4） | `_enroll_totp()` / `_activate_totp()`（`core/openai/account/account_export.py:683,712`）未带 `Origin` | **对齐补齐**：POST 显式带 `origin: https://chatgpt.com`，GET 保持不带 |
| **注册主链 2FA 的六项高熵 Client Hints** | `11.1-...har`（DevTools HAR 导出）未记录高熵；**Fiddler 线级 `2fa.saz` 显示 `#050/#316/#317/#358/#360/#361/#382` 全部带齐 6 项高熵 Client Hints**，而 Sentinel `/req`（`#212/#217/#227/#262`）不带 | `registration_flow.py:610-615` 回调阶段传 `include_high_entropy=True`，但随后的 `get_mfa_enabled()` 与 `setup_2fa_inline()` 调用 `get_chatgpt_headers()`（`session.py:805-810`），目前仅调 `_get_browser_profile_headers()` 发 3 项低熵 | **注册主链对齐补齐**：按 `AGENTS.md` “新号业务与最终 session 延续同一画像、其他共享消费者保持原行为”，仅在注册主链快路径 2FA 透传 `include_high_entropy=True`；`setup_2fa` 独立补绑等共享调用保持原行为 |
| **`Referer` / `Accept` / `Priority` / Fetch Metadata** | `Referer: https://chatgpt.com/`、`Accept: */*`、`Sec-Fetch-*` 为 `same-origin / cors / empty`；`11.1` 带 `priority: u=1, i`，`2fa.saz`（HTTP/1.1 Fiddler）未记录 `Priority` | 现行 `get_chatgpt_headers()` 经 `_attach_fetch_headers(..., priority=True)`（`session.py:712-724,807-809`）已全部构造 | **保持不变**（`Priority` 沿用 HAR 的 `u=1, i`，标注 SAZ 未记录，见 `doc/registration-password-flow-summary.md` §4.1） |

### 2.2 有意保留不同的项（不对齐）

| 维度 | 抓包事实 | 本地取舍 | 依据 |
| --- | --- | --- | --- |
| **`Codex Browser` 宿主壳头** | `11.1 #592/#609/#618/#619` 与 `2fa.saz #050/#316/#317/#358/#360/#361/#382` 均带 `originator: Codex Browser`、`x-openai-codex-window-type: browser`、`x-openai-rate-limit-join-workspace: 1`、`x-openai-web-frontend: codex_webview`（`2fa.saz` 另有 `x-openai-rejoin-pro-cta: 1`） | **不抄**。当前捕获目录已有 `11.1-...har`、`落点明确-passwordless-at.har`、`1.saz`、`2fa.saz` 共 4 份捕获带该宿主壳（分别命中 113/52/54/78 条请求），属 Codex WebView 客户端壳特征，不是通用 ChatGPT Web 必带头 | 不跨端照搬宿主壳特征（`doc/registration-password-flow-summary.md` §4.1） |
| **UA / 平台 / 语言** | `11.1` 为 `Chrome 155 / Windows / pt-BR`；`2fa.saz` 为 `Chrome 158 / Windows / zh-CN` | **不抄**。保持 `wreq/chrome152` + macOS + 出口/配置画像内部自洽 | 画像内部自洽（`doc/registration-password-flow-summary.md` §5） |
| **并发安全页接口与 `mfa/factor_decision`** | 抓包伴随 `security_settings/info`、`security/recommendations`、`eligibility`、`sessions`、`user_events`、`biometric-factors` 与激活后 `POST /backend-api/accounts/mfa/factor_decision` | **不补发**，仅发核心 4 步（`mfa_info → enroll → activate → mfa_info`）。`11.1 #621` 与 `2fa.saz #360` 均证实 `factor_decision` 请求 `{"entrypoint": "post_totp"}`、返回 `{"recommended_factors": ["sms"]}`，随后导流 `/settings/security?mfa_sms_enrollment=true&entry=post-totp`，仅用于引导补绑 SMS | 不无证据地增加无关页面请求（`doc/registration-password-flow-summary.md` §7） |

### 2.3 先置为观察的差异项（暂不改动，遇失败再重查）

| 观察项 | 抓包事实（`11.1-...har` & `2fa.saz`） | 本地现状与当前处置 | OSS（`协议/webui/two_factor.py`） | 触发重查条件 |
| --- | --- | --- | --- | --- |
| **前端诊断与上下文头** | 两份抓包的 `mfa*` 请求均**不带** `oai-client-build-number`、`oai-client-version`、`oai-session-id`、`x-datadog-*`、`x-openai-target-path`、`x-openai-target-route`；但携带 `oai-did` 请求头（与 `oai-device-id` 及 `oai-did` Cookie 同值）、`oai-device-id`、`oai-language` | `get_chatgpt_headers()`（`session.py:626-661,805-810`）+ `_attach_openai_target_headers_for_url()`（`session.py:878-900`）仍附加 `oai-client-*`、`oai-device-id`、`oai-language`、`oai-session-id`、`x-datadog-*`、`x-openai-target-*`，不另设 `oai-did` 请求头。**先置为观察，暂不立刻摘除** | `_make_headers()` 调 `flow._common_headers(referer)`（`:81-82`，未传 `target_url`）：**带** `traceparent`/`tracestate`/`x-datadog-*`（`auth_flow.py:1786`）；因 `_wants_device_id_header("")` 为 `False` **实际不带 `oai-device-id`**（`auth_flow.py:1781-1808`）；**无** `oai-client-*`、`oai-session-id`、`oai-language`、`x-openai-target-*` 与 `oai-did` 请求头（仅作 Cookie） | 尽管双抓包已排除“HAR 漏抓”可能，按 `§7` 在未见线上 MFA 403 / 风控拒收前暂保留现状；一旦报错优先对照裁减 |
| **`chatgpt-account-id` 请求头** | `11.1 #592/#609/#618/#619/#621`（匹配 `#471 account.id`）与 `2fa.saz #050/#316/#317/#358/#360/#361/#382`（匹配 `#278` HTML 初始 `account.id`）均携带 | 本地 2FA 暂未附加；同仓 `core/openai/commerce/chatgpt_plan.py:175-177` 已有从 token claims 提取 `account_id` 附加该头的模式 | **没有对应构造**：`_make_headers()` 与 `auth_flow.py:1704-1787` 均未设置 `chatgpt-account-id` | 遇多工作区账号、权限拒绝或服务端校验报错时优先补齐核查 |
| **Body 中的 `"source": "settings"`** | `11.1 #609/#618` 与 `2fa.saz #316/#358` 的 `enroll` / `activate_enrollment` 请求体均包含 `"source": "settings"` | 本地（`account_export.py:686,716-720`）未构造 | **未构造**：`enroll` 仅发 `{"factor_type": "totp"}`，`activate_enrollment` 仅发 `{"code", "factor_type", "session_id"}`（`:137-161`） | 仅在服务端明确返回参数缺失 / 400 / 403 校验证据时补入 |
| **`factor_decision` 关联影响** | `11.1 #621` 与 `2fa.saz #360` 在激活后并发请求 | 本地没有对应实现，按 2.2 节不补发 | **没有对应实现**：`_enroll_and_activate()`（`:113-199`）不请求 `/backend-api/accounts/mfa/factor_decision` | 仅保留作状态机关联观察备注，除非风控/后续状态异常指向它 |

---

## 三、分支 A（及共享 `mfa*` 四步）五列字段对照表

下表以 `11.1-...har`（0-based `#592–#733`）为主、`2fa.saz` 相同四接口作线级交叉印证，汇总当前本地静态构造与抓包差异（只展开差异和来源未明项；一致的 `Accept: */*`、`Referer: https://chatgpt.com/`、`Sec-Fetch-*` 不逐行重复）。

| 请求 | 位置 / 字段 | HAR / SAZ 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| 共用：`mfa_info` / `enroll` / `activate` | 头 `user-agent`、`sec-ch-ua`、`sec-ch-ua-mobile`、`sec-ch-ua-platform`、`accept-language` | `11.1` 为 `Chrome 155 / Windows / pt-BR`；`2fa.saz` 为 `Chrome 158 / Windows / zh-CN`；浏览器的画像与语言选择来源未记录 | 固定 `wreq/chrome152` + macOS，语言取会话 `browser_profile` 与地理画像。`session.py:542-566` | **字段集合对应，版本/平台/语言值不同；浏览器选择来源无法判断** |
| 共用：`mfa_info` / `enroll` / `activate` | 头 6 项高熵 Client Hints | `11.1` 未记录；`2fa.saz` `#050/#316/#317/#358/#361/#382` 线级全部带齐 6 项，浏览器内部生成细节未记录 | `get_chatgpt_headers()`（`session.py:805-810`）当前仅调 `_get_browser_profile_headers()`，**源码未显式启用高熵**，未复用注册主链的 `_attach_high_entropy_client_hints()`（`session.py:745-763`） | **已决策对齐（仅注册主链快路径透传 `include_high_entropy=True`）** |
| 共用：`mfa_info` / `enroll` / `activate` | 头 `oai-did`、`oai-device-id`、`oai-language`、`chatgpt-account-id`、`oai-client-*`、`oai-session-id`、`x-datadog-*`、`x-openai-target-*`、Codex 宿主壳头 | 两份捕获均带 `oai-did`（与 `oai-device-id` / `oai-did` Cookie 同值）、`oai-device-id`、`oai-language`、`chatgpt-account-id`（分别匹配 `#471` / `#278 account.id`）及 Codex 宿主壳头；**均未出现** `oai-client-*`、`oai-session-id`、`x-datadog-*`、`x-openai-target-*` | `get_chatgpt_headers()` + `_attach_openai_target_headers_for_url()`（`session.py:626-661,805-810,878-900`）附带 `oai-client-*`、`oai-device-id`、`oai-language`、`oai-session-id`、`x-datadog-*`、`x-openai-target-*`；未构造 `oai-did` 请求头、`chatgpt-account-id` 与 Codex 壳头 | **宿主壳不抄；其余先置为观察（双抓包已确认非导出过滤导致，待实测/失败触发重查）** |
| 共用：`mfa_info` / `enroll` / `activate` | 头 `Authorization`（Bearer AT） | `11.1` 全程匹配同捕获 `#471 GET /api/auth/session`【辅助请求】返回的 `accessToken`；`2fa.saz` `#050` 为登录前 `AT_1`，`#316–#382` 切换为匹配 `#278` HTML 的重认证 `AT_2` | 注册快路径取自 `_finalize_registration_session()` 返回的 `access_token`（`registration_flow.py:610-656`），传给 `get_mfa_enabled()` 与 `setup_2fa_inline()` | **Bearer 消费链对应；快路径与慢路径 AT 刷新边界不同** |
| `GET /backend-api/accounts/mfa_info`（`11.1 #592/#619/#701/#733`；`2fa.saz #050/#317/#361/#382`） | 头 `Content-Type`；响应 `mfa_enabled` 等 | GET 均**无** `Content-Type`；激活前 `mfa_enabled=false`、`factors.totp=[]`；激活后 `mfa_enabled=true`、`native_default_factor_id` 匹配 `enroll` 返回 `factor.id` | `get_mfa_enabled()`（`openai_auth.py:1303-1327`）使用 `get_chatgpt_headers()`，**误附带 `content-type: application/json`**；解析 `payload["mfa_enabled"]` 严格布尔值 | **已决策对齐去掉 GET 的 `Content-Type`；OSS `two_factor.py` 的 GET 也无 `Content-Type`** |
| `POST /backend-api/accounts/mfa/enroll`（`11.1 #609`；`2fa.saz #316`） | 头 `Origin`；Body `factor_type`/`source`；响应 `secret`/`session_id`/`factor` | 带 `Origin: https://chatgpt.com`、`Content-Type: application/json`；Body 为 `{"factor_type":"totp","source":"settings"}`；200 返回 `secret`、`email`、`session_id`、`factor`（`2fa.saz #316` 确认含 `factor.id`、`factor_type="totp"`） | `_enroll_totp()`（`account_export.py:678-699`）使用 `get_chatgpt_headers()`，**源码未构造 `Origin`**；Body 仅 `{"factor_type":"totp"}`（少 `"source"`）；读取 `secret` 与 `session_id` | **已决策补齐 `Origin`；`source` 置为观察；响应关键字段读取匹配** |
| `POST /backend-api/accounts/mfa/user/activate_enrollment`（`11.1 #618`；`2fa.saz #358`） | 头 `Origin`；Body `code`/`factor_type`/`session_id`/`source`；响应 `success` | 带 `Origin: https://chatgpt.com`；Body 含 `factor_type="totp"`、`session_id`（内容匹配同次 `enroll` 响应）、6 位 `code`、`source="settings"`；200 返回 `{"success":true}`；浏览器 TOTP 计算过程未记录 | `_activate_totp()`（`account_export.py:702-727`）**源码未构造 `Origin`**；Body 为 `pyotp.TOTP(secret).now()` + `factor_type` + 同次 `session_id`，少 `"source"` | **已决策补齐 `Origin`；`source` 置为观察；`session_id` 传递对应，本地与浏览器生成 `code` 来源无法判同** |
| `POST /backend-api/accounts/mfa/factor_decision`（`11.1 #621`；`2fa.saz #360`） | Body `entrypoint`；响应 `recommended_factors` | 请求体 `{"entrypoint":"post_totp"}`，200 返回 `{"recommended_factors":["sms"]}`，随后导流 `#622` / `#364 /settings/security?mfa_sms_enrollment=true&entry=post-totp` | **没有对应实现**（`registration_flow.py` / `account_export.py` 均不发送） | **保持不补发（已证实仅用于后置 SMS 推荐导流，记入观察备注）** |

---

## 四、`2fa.saz` 揭示的慢路径重认证分支边界（独立对照，不混入快路径）

`2fa.saz` 同时提供了**此前缺失的“慢路径重认证（`reauth=password`）”原生浏览器线级证据**。因为 `11.1-...har` 仅覆盖注册快路径，下表单独记录 `2fa.saz` 与当前本地慢路径 `setup_2fa()`（`core/openai/account/account_export.py:508-960`）的独立对照，供后续单独排查或改造慢路径时使用（**不把下列慢路径形态直接套用到快路径**）。

### 4.1 关键现象与 JWT 实证

1. **触发机制**：重认证前 `#046–#056` 使用的 `AT_1` 虽在抓包前约 40 秒刚签发（`iat=1796047653`、`amr=['otp', 'urn:openai:amr:otp_email']`），但 JWT 内 `pwd_auth_time`（毫秒时间戳）仍停留在约 13 天前建号时刻；点击启用 2FA 后浏览器发起 `reauth=password&max_age=0`。
2. **OTP 完成 `reauth=password`**：尽管参数标注 `reauth=password`，实际全程未提交密码，而是通过 `passwordless/send-otp` + `email-otp/validate` 完成重认证；重认证后签发的 `AT_2`（`amr` 仍为 `['otp', 'urn:openai:amr:otp_email']`）更新了 `session_id` 和 `iat`（`1796047789`），并把 `pwd_auth_time` 刷新到了当前秒级（`1796047788070` 毫秒）。

### 4.2 慢路径重认证差异五列表（`2fa.saz` vs 本地 `setup_2fa()`）

| 请求 | 位置 / 字段 | `2fa.saz` 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| `#057 CSRF → #058 POST chatgpt.com/api/auth/signin/openai` | query 参数；form `callbackUrl`；缓存头 | `#057` 带 `Pragma/Cache-Control: no-cache`；`#058` query 为 `prompt=login`、`screen_hint=login_or_signup`、`current_workspace_id`（匹配 `ChatGPT-Account-Id`）、`reauth=password`、`max_age=0`、`login_hint`，**无 `connection=password` 与 `ext-oai-did`**，无 `no-cache`；`callbackUrl=https://chatgpt.com/settings/security?action=enable&factor=totp`；均带 6 项高熵 CH | `_trigger_reauth()`（`account_export.py:508-544`）：`get_nextauth_csrf_headers` / `get_nextauth_signin_headers` 默认 `no_cache=False`、`include_high_entropy=False`；query 传 `connection=password`、`login_hint`、`reauth=password`、`max_age=0`、`ext-oai-did`；`callbackUrl=https://chatgpt.com/?action=enable&factor=totp` | **参数、高熵 CH、缓存头与 `callbackUrl` 均有差异；未实测服务端对两组参数的兼容性** |
| `#060 GET → #099 POST auth.openai.com/oauth/authorize` | query；Cloudflare 403/Turnstile；响应落点 | `#060` 携带 `#058` 响应 URL（`device_id` 与 `OAI-Device-Id` 同值），遇 CF 403（Set-Cookie `__cf_bm`）后经 `#070–#098` Turnstile 过盾，`#099` POST 带 3 项 Turnstile 表单字段 302 落到 `#102 /email-verification?auth_page=...` | `_follow_reauth()`（`account_export.py:547-560`）直接 `GET auth_url`（无 Turnstile 交互过盾能力）；且注册回退入口（`registration_flow.py:283`）传 `server_device_id=True`，`session.device_id` 初始为空 | **条件性 CF 403 过盾本地无对应实现；注册慢路径回退另存在空设备 ID 源码限制** |
| `#102–#275` `/email-verification` 探测与发码 | 节点存在性；`openai-auth-page`；Sentinel 匹配；Datadog | **不调 `authorize/continue`**；辅助请求 `#204/#206 client_auth_session_dump` 显示 `reauth=true` 与 `passwordless_email_otp_send_pending=true`；`#217 (flow=authorize_continue)` 主 token 内容匹配 `#220 POST /api/accounts/passwordless/send-otp`（不带 SO，不带 `x-datadog-*`/`traceparent`）；`#102` 与 `#220 continue_url` 的 `auth_page` 依次匹配后续请求头 `openai-auth-page`；均带 6 项高熵 CH（Sentinel `/req` `#212/#217/#227/#262` 只带 3 项低熵） | `setup_2fa()`（`account_export.py:859-888`）必调 `probe_registration_state()`（`authorize/continue`），且 `request_login_otp()`（`openai_auth.py:1255-1281`）仅走 `/email-otp/send` 或 `/email-otp/resend`，**没有 `passwordless/send-otp` 实现**；未构造 `openai-auth-page`；慢路径各 Auth 请求默认 `include_high_entropy=False` | **分支发码路径、Sentinel 消费、新头与高熵策略均不同；若后续对齐慢路径须按此独立重建流程** |
| `#275 POST auth.openai.com/api/accounts/email-otp/validate` | Sentinel/SO；Datadog；6 项高熵 CH；`openai-auth-page` | `#227 (flow=email_otp_validate)` 主 token 内容匹配 `#275` `openai-sentinel-token`，同时携带 `openai-sentinel-so-token`、更新后的 `openai-auth-page`、`x-access-flow-invocation-id`、同文档 `x-openai-document-navigation-id`、`traceparent`/`tracestate: dd=s:1;o:rum`、4 项 `x-datadog-*` 与 6 项高熵 CH；返回 `continue_url` 指向 `#277` | `_validate_reauth_otp()`（`account_export.py:631-655`）使用 `get_auth_headers()`（默认未传 `include_high_entropy=True`），带 Sentinel/SO、invocation/navigation ID、W3C/Datadog trace；无 `openai-auth-page` | **trace/Sentinel 主字段对应，缺 `openai-auth-page` 与高熵开关** |
| `#277 callback → #278 GET /settings/security` | 重认证后 `AT_2` 来源 | `#277` 302 跳转到 `#278 /settings/security?action=enable&factor=totp`；**未请求 `GET /api/auth/session`**，`AT_2` 直接在 `#278` 响应 HTML 的初始 `session.accessToken` 中下发 | `_exchange_new_token()`（`account_export.py:657-675`）调用 `follow_oauth_callback()` 后**额外请求 `GET /api/auth/session`** 读取新 `accessToken` | **AT 取得方式不同：SAZ 为落地页 SSR 直出，本地为 callback 后再调 `/api/auth/session`** |

---

## 五、重新核查与后续实施约束

1. **快路径落地实现边界（下一阶段编码范围）**：
   - `get_mfa_enabled()`、`setup_2fa_inline()` / `_enroll_totp()` / `_activate_totp()` 按 2.1 节对齐：GET `mfa_info` 去 `Content-Type`、POST `enroll` / `activate` 补 `origin: https://chatgpt.com`、仅在注册主链快路径 2FA 透传 `include_high_entropy=True`（共享消费者如独立补绑维持原行为）。
   - `Codex Browser` 宿主壳头、UA/平台/语言、`factor_decision` 与安全页伴随请求不补；前端诊断头（含 `oai-did`）、`chatgpt-account-id`、`"source": "settings"` 保持观察态，不提前改写。
2. **证据限制**：本文全部差异基于静态源码与 `11.1-...har` / `2fa.saz` 既有捕获分析，不包含真实站点的 2FA smoke 或本地回归重跑结论。
3. **重查触发条件**：仅当真实发包或新抓包出现以下反例时再调整观察项：
   - 报工作区/权限缺失 → 优先核查 `chatgpt-account-id`；
   - `mfa/enroll` 或 `activate_enrollment` 明确返回参数校验证据 → 核查 `"source": "settings"`；
   - MFA 接口出现风控/403 指向冗余前端头或设备头 → 对照 `2fa.saz` 核查裁减 `oai-client-*`/`oai-session-id`/`x-datadog-*`/`x-openai-target-*` 与 `oai-did` 请求头。
4. **索引源码位置**：`core/openai/register/registration_flow.py:261-296,610-665`、`core/openai/account/account_export.py:481-960`、`core/openai/auth/openai_auth.py:1057-1099,1206-1327`、`core/openai/transport/session.py:542-810,866-900`、`core/openai/commerce/chatgpt_plan.py:165-178`、`core/openai/account/twofa_service.py:120-182`、`config/openai_protocol.py:28`。
