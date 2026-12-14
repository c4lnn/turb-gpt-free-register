# 2FA（TOTP）链路总结与对齐决策

本文记录注册后同会话开启 TOTP 的 NetLog 证据及本地重认证回退行为。登录时的 TOTP 验证见[密码注册链路总结](registration-password-flow-summary.md)。

---

## 范围、捕获边界与比较约定

- Chrome 158 NetLog 提供 HTTP/2 出站头、可还原的请求体和可解码的响应。OSS 快照的用途限于解释其源码构造，见 [OSS 对照](registration-2fa-oss-comparison.md)。
- **注册后同会话快路径**使用 `captures/register-password-2fa(auth侧设过密码).json`。`7402` 正式 CSRF → `7411` signin 进入已设密续建，`8251` 完成 callback 和首页落地。数字为该 NetLog 的 `source.id`。
  - TOTP 从 `9931 mfa_info`（未启用）开始，经 `10024 enroll` → `10087 activate_enrollment` → `10094 mfa_info`（已启用）→ `10096 factor_decision` → `10111 /settings/security`，最后 `10362/10493 mfa_info` 复查。
  - **辅助请求** `9475 GET /api/auth/session` 的 `accessToken`、`account.id` 分别匹配首个对应鉴权消费者 `9931 mfa_info` 的 Bearer、`chatgpt-account-id`。
  - `9475` 带 `Cache-Control: no-cache`、`Pragma: no-cache`，以及值均为 `/api/auth/session` 的 `x-openai-target-path`、`x-openai-target-route`。本地 `core/openai/account/account_export.py:318–338`、`core/openai/transport/session.py:784–792, 930–952` 未显式构造这四项，自动 target 规则不覆盖 `/api/auth/*`。本次保留差异，不修改 session 请求或读取流程，不补入其他样本主链；静态构造不等于本地实发或线上接受证明。
- **脱敏要求**：下文不复述 Cookie、Bearer token、`csrfToken`、OTP/TOTP 码、secret、邮箱、密码、`oai-did`/`oai-device-id`/`oai-session-id`/`chatgpt-account-id`/`auth_page`/PKCE/OAuth `state` 等动态敏感值，仅保留字段名、固定非敏感枚举值和内容匹配结论。

---

## 一、现行本地快路径 2FA 链路概览

认证步骤只由 `core/openai/auth/auth_flow.py` 推进；`account_export.py` 负责 2FA 入口、严格重认证初始化和凭据交付。`core/openai/account/totp_enrollment.py:enroll_totp()` 是三条绑定路径共用的唯一执行实现，接收已授权会话与可选 pending 回调，不重新登录、不自行写库。注册提供 pending 持久化，主动设置不新增注册专属中间写入；已确认启用时不重复登记。会话仍归业务调用方持有，认证和绑定服务均不关闭它。

明确新号路径和邮箱验证页的 `passwordless_signup` 都进入 `new_password`。本地新号及获准续建由注册编排建档；`existing` 授权后的认证交给 `run_auth_flow()`。两条路径都通过 `_finalize_registration_session()` 委托 `complete_auth_session()` 收尾，固定回调导航 `Referer: https://auth.openai.com/` 并传 `include_high_entropy=True`。只有实际重定向要求时才访问首页；选区 POST 保留自身来源，session fetch 使用 ChatGPT 根来源，查活与 2FA 慢路径的回调来源仍独立。选区 POST 省略六项高熵但不更换会话画像，后续回调和 session 继续带高熵。`ENABLE_2FA=True` 时，同会话快路径延续该开关（`core/openai/register/registration_flow.py:76–102`、`auth_flow.py`、`account_export.py:374`）。

1. **查询服务端状态**。`get_mfa_enabled()` 发 `GET /backend-api/accounts/mfa_info`，省略 `Content-Type`（`openai_auth.py:1662`）。
   - 已启用时，有本地 formal/pending secret 就尝试恢复，没有 secret 则记 `failed`。这两种情况都省略 enroll。
   - 未启用或查询未确认时，进入 `_setup_registration_totp()` → `setup_2fa_inline()`（`registration_flow.py:274–312`、`totp_enrollment.py`）。
2. **申请 TOTP 密钥并早落盘**：`_enroll_totp()`（`core/openai/account/totp_enrollment.py`）→ `POST https://chatgpt.com/backend-api/accounts/mfa/enroll`（JSON `{"factor_type": "totp"}`，显式带 `Origin: https://chatgpt.com`）。拿到 `secret` 与 `session_id` 后，在激活之前先调用 `on_pending_secret(secret)` 写入 pending 表；持久化抛 `CredentialPersistenceError` 时直接中断，不发 activate 也不走慢路径。
3. **计算动态码并激活**。`_activate_totp()` 提交 `code`、`factor_type`、同次 `session_id` 和 `Origin: https://chatgpt.com`（`totp_enrollment.py`）。仅接受传输层实际交付的 HTTP 200；所有非 200 均抛异常，4xx / 5xx 保留原 HTTP 异常，其余状态补抛携带原响应的 `HTTPError`。不解析响应 JSON，空正文、非 JSON、缺少 `success` 或 `success=false` 都不新增失败条件；HTTP 200 接受不等于已确认远端 TOTP 启用。失败由所属入口处理，注册回退先绑定新会话的服务端设备 ID，见 §4。
4. **激活后诊断复核**：`_verify_mfa_after_activation()`（`core/openai/account/totp_enrollment.py`）→ `GET https://chatgpt.com/backend-api/accounts/mfa_info`（延续同高熵开关且不带 `Content-Type`）。普通查询失败或报告未启用均仅记诊断，不推翻已接受的 HTTP 200，不因此重放激活或转慢路径；停止信号继续上抛。
5. **与 OSS 快路径的差异**。本地在 enroll 后、激活前保存 pending secret，初查已启用时跳过 enroll。激活非 200 时抛错，由注册编排按已有密码等条件决定回退，不先在原会话补查；OSS 会先在同一会话复核。pending secret 保留供后续恢复，若账号已保存但 `ENABLE_2FA=True` 要求的绑定最终未完成，本地将任务记为部分成功。正常成功路径不增加请求，新识别出的非 200 可能进入原有回退并增加该失败路径的请求。

---

## 二、快路径与共享 `mfa*` 接口决策

- `mfa_info` GET 省略 `Content-Type`，`enroll` 和 `activate_enrollment` POST 附带同源 `Origin`。同会话快路径显式延续六项高熵 CH，独立补绑和慢路径共享调用维持默认关闭（§3）。`captures/login-password-2fa.json` 的已有账号登录主链延续六项高熵到 callback，捕获范围截止登录。
- **设备、账号与诊断头暂不调整**。快路径 `mfa_info`、`enroll` 与 `activate_enrollment` 保留当前 `oai-device-id`、`oai-language`、`oai-client-*`、`oai-session-id`、Datadog 与 `x-openai-target-*` 构造；不新增 `oai-did`、`chatgpt-account-id` 请求头，也不因捕获未记录而移除既有诊断头。字段证据见 §3；保留观察态不代表已与 NetLog 全量对齐或已获服务端接受。
- **宿主壳头暂不添加**。`9931/10024/10087/10094/10096` 记录 `originator: Codex Browser`、`x-openai-codex-window-type`、`x-openai-rate-limit-join-workspace`、`x-openai-web-frontend`。本地继续采用通用 Web 头模板（`core/openai/transport/session.py:824–838`），不添加这些字段，属于当前对齐范围外的已知差异。
- 需要绑定且各步骤成功时，本地快路径依次查询状态、申请密钥、激活并复核。浏览器的安全页并发请求和激活后的 SMS 推荐是独立的页面行为，证据见 §3。

---

## 三、快路径字段对照

以下请求头、请求体和响应均来自同一份续建 NetLog。对应 fetch 使用 `Accept: */*`、ChatGPT 根路径 Referer 与 `same-origin / cors / empty`。POST 请求体按 HTTP/2 流从 `SSL_SOCKET_BYTES_SENT` 还原。

| 请求 | 位置 / 字段 | NetLog 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| `9931/10024/10087/10094/10096 mfa*` | UA、低熵 / 高熵 CH、语言、`Priority` | Chrome 158 / Windows / `zh-CN,zh;q=0.9`，六项高熵 CH、`u=1, i` | `session.py:543–567, 727–738, 759–777, 819–833` 按会话画像构造，`registration_flow.py:274–312` 将快路径高熵开关传给绑定 helper | 字段与档位对应，画像值不同，浏览器选择算法无法判断 |
| `9931/10024/10087/10094 mfa*` | `oai-did`、`oai-device-id`、`oai-language`、`chatgpt-account-id` 与诊断头 | 请求带设备、语言与账户头。账户 ID 匹配 `9475` 的账户上下文。未见 `oai-client-*`、`oai-session-id`、Datadog 和 `x-openai-target-*` | `core/openai/transport/session.py:645–651, 824–838, 930–952` 保留设备、语言、前端诊断和 target 头，未构造 `oai-did` 与 `chatgpt-account-id` 请求头 | 暂不调整，保留观察态；不新增上述设备别名和账户头，不删改现有诊断头，不视为全量对齐 |
| 同上 | 宿主壳头 | 记录 `originator: Codex Browser`、`x-openai-codex-window-type`、`x-openai-rate-limit-join-workspace`、`x-openai-web-frontend` | `core/openai/transport/session.py:824–838` 使用通用 Web 头模板，不添加宿主壳头 | 暂不添加，明确排除在当前对齐范围外；捕获已记录，不属于 NetLog 缺失 |
| 同上 | `Authorization` | Bearer 值匹配 `9475` 返回的 `accessToken` | `registration_flow.py:76–102` 将共享收尾返回的 token 交给注册后的 MFA 分支 | 同一会话的 token 传递可核对 |
| `GET mfa_info` | `Content-Type`、`mfa_enabled` | `9931/10094/10362/10493` 均无 `Content-Type`。`9931` 为 `false`、`10094` 为 `true` | `openai_auth.py:1662` 省略该头，解析严格布尔值 | 核心状态查询对应 |
| `POST mfa/enroll` | `Origin`、JSON `factor_type` / `source` | `10024` 带 ChatGPT Origin 和 JSON Content-Type，请求含 `factor_type=totp`、`source=settings`，响应含 `secret`、`session_id`、`factor` | `totp_enrollment.py` 显式加 Origin，读取 `secret` 和 `session_id`，只构造 `factor_type` | `source` 保留观察 |
| `POST mfa/user/activate_enrollment` | `Origin`、JSON `code` / `session_id` / `source`、响应 `success` | `10087` 带 ChatGPT Origin，提交 `code`、`factor_type=totp`、匹配 `10024` 响应的 `session_id` 以及 `source=settings`；该响应为 HTTP 200、`success=true` | `totp_enrollment.py` 显式加 Origin，使用同次 enroll 的 `session_id`，TOTP 由本地库计算，未构造 `source`；仅按 HTTP 200 接受，不读取 `success` | `session_id` 传递对应，浏览器计算过程无法判断；响应只证明该成功样本，不证明其他响应或完整业务成功判定 |
| `POST mfa/factor_decision` | 请求用途 | `10096` 返回 SMS 推荐，`10111` 请求安全页 | `totp_enrollment.py` 核心绑定流程无对应请求 | 记录为激活后的推荐 |

---

## 四、本地 2FA 回退与重认证

2FA 使用固定目的和入口 `AuthPurpose.TWOFA_REAUTH` / `AuthEntry.TWOFA_REAUTH`；即使 authorize 已落在已知页面仍执行 `probe_registration_state()`。仅提供密码、邮箱 OTP、个人选区和一次回调/一次 session 读取操作，不授权 profile、已有 TOTP 或普通登录。停止与 pending 写入异常独立上抛，不进入现有 token 的认证回退。

主动设置队列在复核或绑定前写回新 token，绑定失败不撤销该写回；最终结果由原任务占用标识保护，已失效任务不能覆盖更新的设置。`twofa_service.py` 在 `finally` 唯一释放会话及中继，清理异常不替换成功或失败结果。

1. 注册快路径抛出普通绑定异常且有已保存密码时，`_setup_registration_totp()` 用同代理新建 `BrowserSession(server_device_id=True)`，先调用 `initialize_server_device()` 有界获取并绑定服务端设备 Cookie，再进入 `setup_2fa()`。绑定失败或收到停止信号时，不发重认证 signin。凭据持久化异常不进入慢路径。主动补绑保留普通会话构造和现有 AT 优先分支；仅获准重认证时，在正式 CSRF 成功后、构造 signin 前绑定 Jar 中唯一有效的 ChatGPT `oai-did`，signin 消费该次响应的 `csrfToken`，不增加设备 warmup、辅助 CSRF、代理探测或旧 AT 预热。绑定后步骤重试必须保持身份；Cookie 不可用或变化时以 `reauth_device_context` 停止，不切换身份。后续 SDK 冲突仍按原校验拒绝（`registration_flow.py:_setup_registration_totp()`、`registration_preflight.py:initialize_server_device()`、`account_export.py:_trigger_reauth_with_retry()`、`twofa_service.py:_run_twofa()`）。
2. `_trigger_reauth()` 获取正式 CSRF；主动任务在成功响应后完成设备绑定，再由 signin 显式传 `reauth=password&max_age=0`。随后跟随 authorize 并通过 `POST /api/accounts/authorize/continue` 严格探测重认证状态。此请求不用于注册入口分类。`setup_2fa()` 将完整状态交给与注册 `existing` 共用的 `run_auth_flow()`，不再为共享步骤重新握手。慢路径保留已保存密码、邮箱 OTP 的取码窗口、手动输入和临时失败策略，支持明确的个人选区状态；遇到 profile、已有 TOTP、未知、冲突或重复状态时失败（`account_export.py:_trigger_reauth(), setup_2fa()`、`auth_flow.py:run_auth_flow()`）。
   - 共享验密仅接受 HTTP 200；所有非 200（包括其他 2xx 和 3xx）均停止本次重认证，不转邮箱 OTP、不继续 TOTP、选区、回调或开始新的 MFA 绑定。明确账号不可用仍按账号类处理，其余 HTTP 失败保留原响应供挑战头等结构化分类，不能统称密码错误。验密不自动跟随重定向，不消费失败正文的继续地址；仅沿用指定网络异常的传输层有界重试，不新增 HTTP 状态码重试。无密码或入口不支持密码的直接 OTP，以及成功验密后该入口支持的邮箱 OTP / 个人选区仍保留，原有拒绝已有 TOTP 和 profile 的边界不变。
   - 验密失败沿用入口的外层失败结算，保留原 AT、正式密码、候选密码和已保存的 secret，不用旧 AT 代替本次重认证成功；注册已保存账号但要求的 2FA 最终未完成时仍记部分成功。这是本地规则，不是 NetLog 或 OSS 的失败响应结论。
3. 共享 `complete_auth_session()` 只启动一次逐跳回调；失败不读 session、不重放回调。新号回调及同一次 HTTP 重定向链发送 `Sec-Fetch-User: ?1`，无需点击检测；已有账号（含获准续建）和 2FA 慢路径仅首跳按入口决定、后续关闭。workspace HTTP 200 后选区 POST 开启的新导航链不继承该头。成功后，注册最多读取 5 次 session，2FA 慢路径读取 1 次，取得非空 `accessToken` 即停止；session fetch 不携带 `Sec-Fetch-User`。`setup_2fa()` 在复核或绑定前交付新 AT：注册回退更新待保存变量，独立 2FA 立即更新数据库，因此后续绑定失败不会丢失该 AT（`account_export.py:224, 374`、`registration_flow.py:76–102`、`twofa_service.py:158–175`）。新号 callback / 首页的 `19353` 捕获证据与本地整链策略边界见[密码注册链路总结](registration-password-flow-summary.md#22-逐请求的头)。
4. 注册同会话激活失败由注册编排决定是否转同代理新会话。主动设置只允许现有 AT 初查 401，或首次登记明确被拒、要求近期认证且能确认所有尝试均未写入时，跳过旧 AT 预热并重认证一次。当前普通登记响应不能证明全程未写入。主动设置和重认证后的激活失败均停止，不返回候选密钥、不重复绑定。已保存的 pending secret 和已交付的新 AT 不因失败清除；后续确认远端已启用时仍可恢复 pending secret。

---

## 五、已有账号登录的个人工作区

`captures/login-password-2fa-workspace.json` 覆盖正式 CSRF `4371`（响应 token 由 signin `4379` 消费）至 `5582` OAuth 回调和首页落地。正式 CSRF 前请求不纳入主链比较；回调后的初始化请求不纳入登录收尾。该样本是注册入口已有账号登录的证据，不证明独立 2FA 重认证的线上接受情况。

| 请求 | 位置 / 字段 | NetLog 值或来源证据 | 本地值及构造来源 | 结论 |
| --- | --- | --- | --- | --- |
| `5529 mfa/verify` → `5570 workspace/select` | `page.type`、`page.payload.workspaces`、JSON `workspace_id` | 验证响应为 `workspace`，候选依次为 `organization`、`personal`；按连接及 HTTP/2 stream 93 还原的选区请求体只含 `workspace_id`，匹配第二项个人 ID | `auth_flow.py` 直接消费完整响应；`openai_auth.py:982–1005, 1086–1141` 筛选非空字符串个人 ID、去重并要求唯一 | 本地不依赖候选位置；缺 ID、仅组织或多个不同个人 ID 时失败，不先 GET workspace 或补 dump |
| `5564 Sentinel /req` → `5570 workspace/select` | `flow`、主凭据 | 选区头中的主凭据为 `authorize_continue`，其 challenge 内容匹配 `5564`；未发送 SO 头 | `openai_auth.py:1100–1106` 为本次选区新取并校验主凭据，`consume_so=False` | 匹配当前选区 flow；SO 元数据不是 SO token |
| `5529` → `5570` | `openai-auth-page`、文档导航 ID、invocation ID | 选区的 `openai-auth-page` 匹配 MFA 响应继续地址参数；文档 ID 相同，invocation ID 不同 | `openai_auth.py:1086–1106` 复用会话状态；`session.py:858–874` 保留 Auth 页和文档 ID，按请求生成诊断字段 | 内容传递可核对；浏览器内部 ID 生成算法无法判断 |
| `5570 workspace/select` | UA、Client Hints、语言、fetch 头 | Chrome 158 / Windows / `zh-CN,zh;q=0.9`；只有三项低熵 CH，六项高熵均未记录；Auth 根 Referer、同源 Origin、`same-origin/cors/empty`、`u=1, i` | `openai_auth.py:1093–1100` 固定低熵构造，`session.py:546–570, 860–877` 取当前会话画像；注册和慢路径的选区均省略六项高熵，注册选区后的回调/session 仍带高熵，慢路径仍不带 | 选区高熵缺失状态对应捕获，画像值仍不同；源码构造不证明浏览器画像来源一致或线上已接受 |
| `5570` → `5582` | 响应 `continue_url` → 回调 URL | 选区响应地址与实际 callback 请求完整匹配，随后重定向至首页 | `auth_flow.py` 将地址原样交给共享收尾，`account_export.py:372–406` 执行回调和 session 读取 | 地址传递对应；捕获未记录独立 session GET，不补入浏览器主链 |
| `5582` callback / 首页 | `Referer` | 两跳均为 `https://auth.openai.com/` | `core/openai/register/registration_flow.py:76–102` 在注册专用收尾固定根来源，共享回调保留入口值 | 明确个人选区后的注册导航对应捕获；2FA 慢路径不因复用共享收尾而改为该来源 |

两个登录入口的回调若到达 `/workspace` HTTP 200，必须从当前 Cookie 的有类型候选中确认唯一个人 ID；仅有无类型 ID 时失败。该 Cookie 分支是本地规则，不是上述直接选区样本的实发证据。新号、获准续建的建档兜底及查活通用回调仍按 Cookie → URL → HTML 提取 ID（`account_export.py:224–313`、`openai_auth.py:1041–1083`）。

直接选区、回调内选区及建档兜底选区统一使用上述低熵例外，保留 Origin、Referer、Priority、非空 `auth_page`、关联 ID 与各自原有凭据规则。`5570` 只证明该次直接个人选区的实发字段；其余选区路径统一低熵是本地约定，不代表样本已覆盖。

---

## 六、重新核查与后续实施约束

1. **快路径与 `existing` 分支已落地范围（本地单测已覆盖，未做真实站点实测）**：
   - 快路径和 `existing` 的业务调用显式开启高熵，但 `workspace/select` 统一省略六项高熵且不影响后续请求；`mfa_info`、`enroll` 和 `activate_enrollment` 的构造见 §3。Sentinel `/req`、独立补绑和慢路径沿用各自的头模板。
   - 设备、账号与诊断头暂不调整，宿主壳头暂不添加，具体字段边界见 §2–3；这两项不视为全量对齐。UA/平台/语言不改写，`factor_decision` 与安全页伴随请求不补，`"source": "settings"` 继续保持观察态。
2. **证据边界**。本地测试覆盖头与参数透传（`test_session_navigation_headers.py`、`test_request_header_consumers.py`、`test_openai_auth_registration_flow.py`、`test_account_export_twofa.py`、`test_registration_pipeline.py`、`test_account_liveness.py`）。真实站点接受情况需单独取证。
3. **重查触发条件**：仅当真实发包或新抓包出现以下反例时再调整观察项：
   - 报工作区/权限缺失 → 优先核查 `chatgpt-account-id`；
   - `mfa/enroll` 或 `activate_enrollment` 明确返回参数校验证据 → 核查 `"source": "settings"`；
   - 新发包证据指向前端诊断头或设备头 → 按 §3 的快路径样本核查对应字段。
4. **源码索引**。`core/openai/auth/auth_flow.py`、`core/openai/register/registration_flow.py:76–102, 274–312`、`core/openai/register/registration_preflight.py:67–106`、`core/openai/account/account_export.py:224–406, 555–606, 678–809, 838–990`、`core/openai/auth/openai_auth.py:982–1083, 1086–1141, 1662`、`core/openai/transport/session.py:543–628, 727–907, 924–947`、`core/openai/account/twofa_service.py:120–182`。
