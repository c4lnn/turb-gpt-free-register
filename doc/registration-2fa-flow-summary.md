# 2FA（TOTP）链路总结与对齐决策

本文记录注册后同会话开启 TOTP 的 NetLog 证据及本地重认证回退行为。登录时的 TOTP 验证见[密码注册链路总结](registration-password-flow-summary.md)。

---

## 范围、捕获边界与比较约定

- Chrome 158 NetLog 提供 HTTP/2 出站头、可还原的请求体和可解码的响应。OSS 快照的用途限于解释其源码构造，见 [OSS 对照](registration-2fa-oss-comparison.md)。
- **注册后同会话快路径**使用 `captures/register-password-2fa(auth侧设过密码).json`。`7402` 正式 CSRF → `7411` signin 进入已设密续建，`8251` 完成 callback 和首页落地。数字为该 NetLog 的 `source.id`。
  - TOTP 从 `9931 mfa_info`（未启用）开始，经 `10024 enroll` → `10087 activate_enrollment` → `10094 mfa_info`（已启用）→ `10096 factor_decision` → `10111 /settings/security`，最后 `10362/10493 mfa_info` 复查。
  - **辅助请求** `9475 GET /api/auth/session` 的 `accessToken`、`account.id` 分别匹配上述 `mfa*` 请求的 Bearer、`chatgpt-account-id`。
- **脱敏要求**：下文不复述 Cookie、Bearer token、`csrfToken`、OTP/TOTP 码、secret、邮箱、密码、`oai-did`/`oai-device-id`/`oai-session-id`/`chatgpt-account-id`/`auth_page`/PKCE/OAuth `state` 等动态敏感值，仅保留字段名、固定非敏感枚举值和内容匹配结论。

---

## 一、现行本地快路径 2FA 链路概览

本地 `new_password`、`new_passwordless` 与 `existing` 分支通过 `_finalize_registration_session()` 收尾并传 `include_high_entropy=True`。`ENABLE_2FA=True` 时，同会话快路径沿用该开关（`registration_flow.py:750–799`）。

1. **查询服务端状态**。`get_mfa_enabled()` 发 `GET /backend-api/accounts/mfa_info`，省略 `Content-Type`（`openai_auth.py:1636–1668`）。
   - 已启用时，有本地 formal/pending secret 就尝试恢复，没有 secret 则记 `failed`。这两种情况都省略 enroll。
   - 未启用或查询未确认时，进入 `_setup_registration_totp()` → `setup_2fa_inline()`（`registration_flow.py:388–426`、`account_export.py:788–805`）。
2. **申请 TOTP 密钥并早落盘**：`_enroll_totp()`（`core/openai/account/account_export.py:695-722`）→ `POST https://chatgpt.com/backend-api/accounts/mfa/enroll`（JSON `{"factor_type": "totp"}`，显式带 `Origin: https://chatgpt.com`）。拿到 `secret` 与 `session_id` 后，**在激活之前**先调用 `on_pending_secret(secret)` 写入 pending 表；若持久化抛 `CredentialPersistenceError` 直接中断，不发 `activate` 也不走慢路径。
3. **计算动态码并激活**。`_activate_totp()` 提交 `code`、`factor_type`、同次 `session_id` 和 `Origin: https://chatgpt.com`（`account_export.py:725–753`）。非 200 时由 `_setup_registration_totp()` 决定是否转重认证。注册回退的设备上下文限制见 [OSS 对照](registration-2fa-oss-comparison.md) §7.1。
4. **激活后诊断复核**：`_verify_mfa_after_activation()`（`core/openai/account/account_export.py:756-778`）→ `GET https://chatgpt.com/backend-api/accounts/mfa_info`（延续同高熵开关且不带 `Content-Type`）。仅记日志，不推翻前一步 HTTP 200。
5. **与 OSS 快路径的差异**。本地在 `enroll` 后、激活前保存 pending secret，初查已启用时跳过 `enroll`。激活非 200 时由注册编排处理回退，OSS 会先在同一会话复核。若账号已保存但 `ENABLE_2FA=True` 要求的绑定未完成，本地将任务记为部分成功。注册路径在 2FA 后进入账号保存（`registration_flow.py:760–890`）。

---

## 二、快路径与共享 `mfa*` 接口决策

- `mfa_info` GET 省略 `Content-Type`，`enroll` 和 `activate_enrollment` POST 附带同源 `Origin`。同会话快路径显式延续六项高熵 CH，独立补绑和慢路径共享调用维持默认关闭（§3）。`captures/login-password-2fa.json` 的已有账号登录主链延续六项高熵到 callback，捕获范围截止登录。
- `9931/10024/10087/10094/10096` 记录 `originator: Codex Browser`、`x-openai-codex-window-type`、`x-openai-rate-limit-join-workspace`、`x-openai-web-frontend`。本地采用通用 Web 头模板（`session.py:819–833`）。
- 需要绑定且各步骤成功时，本地快路径依次查询状态、申请密钥、激活并复核。浏览器的安全页并发请求和激活后的 SMS 推荐是独立的页面行为，证据见 §3。

---

## 三、快路径字段对照

以下请求头、请求体和响应均来自同一份续建 NetLog。对应 fetch 使用 `Accept: */*`、ChatGPT 根路径 Referer 与 `same-origin / cors / empty`。POST 请求体按 HTTP/2 流从 `SSL_SOCKET_BYTES_SENT` 还原。

| 请求 | 位置 / 字段 | NetLog 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| `9931/10024/10087/10094/10096 mfa*` | UA、低熵 / 高熵 CH、语言、`Priority` | Chrome 158 / Windows / `zh-CN,zh;q=0.9`，六项高熵 CH、`u=1, i` | `session.py:543–567, 727–738, 759–777, 819–833` 按会话画像构造，`registration_flow.py:760–799` 开启快路径高熵 | 字段与档位对应，画像值不同，浏览器选择算法无法判断 |
| 同上 | `oai-did`、`oai-device-id`、`oai-language`、`chatgpt-account-id` 与诊断头 | 请求带设备、语言与账户头。账户 ID 匹配 `9475` 的账户上下文。未见 `oai-client-*`、`oai-session-id`、Datadog 和 `x-openai-target-*` | `session.py:635–676, 819–833, 924–947` 构造诊断、设备、语言和 target 头，未构造 `oai-did` 与 `chatgpt-account-id` 请求头 | 保留为观察。OSS `_make_headers()` 也未构造账户头，且调用时未传 `target_url`，因此省略 `oai-device-id`（`协议/webui/two_factor.py:74–93`、`协议/auth_flow.py:1781–1808`） |
| 同上 | `Authorization` | Bearer 值匹配 `9475` 返回的 `accessToken` | `registration_flow.py:750–799` 将收尾 token 传给快路径 | 同一会话的 token 传递可核对 |
| `GET mfa_info` | `Content-Type`、`mfa_enabled` | `9931/10094/10362/10493` 均无 `Content-Type`。`9931` 为 `false`、`10094` 为 `true` | `openai_auth.py:1636–1668` 省略该头，解析严格布尔值 | 核心状态查询对应 |
| `POST mfa/enroll` | `Origin`、JSON `factor_type` / `source` | `10024` 带 ChatGPT Origin 和 JSON Content-Type，请求含 `factor_type=totp`、`source=settings`，响应含 `secret`、`session_id`、`factor` | `account_export.py:678–722` 显式加 Origin，读取 `secret` 和 `session_id`，只构造 `factor_type` | `source` 保留观察 |
| `POST mfa/user/activate_enrollment` | `Origin`、JSON `code` / `session_id` / `source` | `10087` 带 ChatGPT Origin，提交 `code`、`factor_type=totp`、匹配 `10024` 响应的 `session_id` 以及 `source=settings`。响应返回 `success=true` | `account_export.py:678–692, 725–753` 显式加 Origin，使用同次 enroll 的 `session_id`，TOTP 由本地库计算，未构造 `source` | `session_id` 传递对应，浏览器计算过程无法判断 |
| `POST mfa/factor_decision` | 请求用途 | `10096` 返回 SMS 推荐，`10111` 请求安全页 | `account_export.py:788–805` 核心绑定流程无对应请求 | 记录为激活后的推荐 |

---

## 四、本地 2FA 回退与重认证

1. 注册快路径抛出普通绑定异常且有已保存密码时，`_setup_registration_totp()` 用同代理新建 `BrowserSession`，调用 `setup_2fa()`。凭据持久化异常会直接结束该次绑定。独立补绑在带现有 access token 且启用对应分支时，先用该 token 尝试绑定（`registration_flow.py:388–426`、`account_export.py:808–887`）。
2. `_trigger_reauth()` 重新取 CSRF，signin 显式传 `reauth=password&max_age=0`。随后跟随 authorize 并探测认证状态，按服务端结果处理密码、邮箱 OTP 或 callback。注册回退的设备上下文限制见 [OSS 对照](registration-2fa-oss-comparison.md) §7.1（`account_export.py:508–560, 890–971`）。
3. 到达 callback 时，`_exchange_new_token()` 在回调成功后查询 `/api/auth/session`，读取新 `accessToken`。`setup_2fa()` 按调用配置复核是否已启用并恢复本地 secret，或用新 token 执行 enroll、保存 pending secret、激活及诊断查询（`account_export.py:657–675, 973–997`）。

---

## 五、重新核查与后续实施约束

1. **快路径与 `existing` 分支已落地范围（本地单测已覆盖，未做真实站点实测）**：
   - 快路径和 `existing` 的业务调用在注册编排中显式传高熵开关，`mfa_info`、`enroll` 和 `activate_enrollment` 的构造见 §3。Sentinel `/req`、独立补绑和慢路径沿用各自的头模板。
   - `Codex Browser` 宿主壳头、UA/平台/语言、`factor_decision` 与安全页伴随请求不补；前端诊断头（含 `oai-did`）、`chatgpt-account-id`、`"source": "settings"` 保持观察态，未改写。
2. **证据边界**。本地测试覆盖头与参数透传（`test_session_navigation_headers.py`、`test_request_header_consumers.py`、`test_openai_auth_registration_flow.py`、`test_account_export_twofa.py`、`test_registration_pipeline.py`、`test_account_liveness.py`）。真实站点接受情况需单独取证。
3. **重查触发条件**：仅当真实发包或新抓包出现以下反例时再调整观察项：
   - 报工作区/权限缺失 → 优先核查 `chatgpt-account-id`；
   - `mfa/enroll` 或 `activate_enrollment` 明确返回参数校验证据 → 核查 `"source": "settings"`；
   - 新发包证据指向前端诊断头或设备头 → 按 §3 的快路径样本核查对应字段。
4. **源码索引**。`core/openai/register/registration_flow.py:388–426, 750–808`、`core/openai/account/account_export.py:481–997`、`core/openai/auth/openai_auth.py:1586–1668`、`core/openai/transport/session.py:543–628, 727–907, 924–947`、`core/openai/account/twofa_service.py:120–182`。
