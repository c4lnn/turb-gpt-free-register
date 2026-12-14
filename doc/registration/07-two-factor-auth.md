# 07 注册后 2FA 处理

[返回总览](README.md) · [前置：已取得会话](06-oauth-session.md) · [后续：持久化与结果](08-persistence.md)

[登录阶段](04-existing-account.md) 的 TOTP 用于证明已有因子的持有权。本阶段处理的是另一个问题：本次任务是否要求双因素认证、是否已满足，以及还有哪些凭据可安全保存。能登录不等于新绑定成功。

```text
已认证 --> 按配置判断
  +-- 关闭 --> disabled_by_config
  +-- 开启 --> 查询绑定状态
                +-- 已启用 --> 核对本地凭据，不重复绑定
                +-- 未启用或未确认 --> 同会话绑定
                                       +-- 可回退时独立重认证与复核

结果交给 08 保存；配置要求未满足且账号保存成功时为部分成功。
```

## 先判定是否需要设置

[`ENABLE_2FA`](../../config/twofa.py) 的代码默认值为 `False`，以调用时读取的配置为准。开启时，`get_mfa_enabled()` 用本轮访问令牌读取 `GET /backend-api/accounts/mfa_info`。只有 HTTP 200、JSON 对象中的 `mfa_enabled` 为布尔值才给出确定结果。缺字段、解析问题或普通查询异常记为无法确认，不代表服务端一定关闭了 2FA。

| 条件 | 注册编排的处理 | `twofa_status` |
| --- | --- | --- |
| 配置关闭 | 跳过设置，已经满足任务配置 | `disabled_by_config` |
| 已启用，有本地正式或待确认凭据 | 尝试将待确认凭据转为正式凭据，检查最终是否有可用值 | 有则 `already_enabled`，否则 `failed` |
| 已启用，本地无对应凭据 | 不重复绑定；当前任务无法确认具备可用因子 | `failed` |
| 明确未启用，或状态未确认 | 尝试同会话绑定，满足条件才进入独立重认证 | 成功取得凭据为 `enabled`，否则 `failed` |

## 同会话绑定与待确认写入

`account_export.py` 保留 `setup_2fa_inline()` 与 `setup_2fa()` 业务入口，选择当前授权或重认证；[单次绑定服务](../../core/openai/account/totp_enrollment.py) 的 `enroll_totp()` 是唯一的登记、pending 交付、激活和普通复核实现，不发起认证、不访问数据库、不关闭借用会话。注册提供 pending 持久化回调；主动设置不自动写入注册专属的中间凭据。

`setup_2fa_inline()` 复用当前已认证会话。`POST /backend-api/accounts/mfa/enroll` 要求 HTTP 200 且返回密钥和此次登记的会话标识。本地先用 `save_pending_totp_secret()` 保存待确认凭据，再请求 `POST /backend-api/accounts/mfa/user/activate_enrollment` 确认此次登记。

**登记和激活不是同一结果。** 激活只接受 HTTP 200；后续状态复核用于诊断，普通复核失败或仍报告未启用不会单独推翻该次 200。成功返回后由注册编排尝试提升本地凭据。若待确认写入发生 `CredentialPersistenceError`，本次不继续激活，也不靠另起会话绕过存储失败。

## 独立重认证与恢复

重认证创建独立 `AuthContext`，目的和入口均为 `TWOFA_REAUTH`，由 [共享认证循环](../../core/openai/auth/auth_flow.py) 唯一推进。`setup_2fa()` 提供握手、严格探测及单步请求，不另设登录循环。现有 token 已能完成绑定时不重认证；已确认启用时恢复已有 secret，不重复登记。pending 写入失败和停止信号原样传播，不作为重认证回退理由。

**主动设置**与上表的注册入口不同。主动任务由 `twofa_service.py` 持有会话及任务占用。现有 AT 快路径不要求设备 Cookie，也不更换初始设备 ID；只有按下表规则获准重认证，才在现有正式 `GET /api/auth/csrf` 成功后、构造首次 signin 前读取真实 Cookie Jar，将唯一有效的 ChatGPT `oai-did` 绑定到 `session.device_id`。Cookie 须来自 `chatgpt.com` 或 `.chatgpt.com` 的根路径、非空且未过期；多个有效候选即失败，即使值相同也不任选。不要求该响应重新下发已有 Cookie，signin 使用本次响应的 `csrfToken`，不增加设备 warmup、辅助 CSRF、代理探测或旧 AT 预热。

本轮首次绑定后固定身份。原有 CSRF／signin 临时故障仍按既有步骤预算重试；绑定前 CSRF 失败不固定设备值，绑定后每次 signin 前必须确认 Cookie 仍是同一唯一有效值。缺失、冲突或变化时停止，不改写 Cookie 或重新绑定。后续 Auth Cookie 与已绑定身份冲突时，仍由原 SDK 校验拒绝，不采用返回 token 的 ID 继续认证。注册、注册回退、查活和 Codex 不启用此主动任务策略。

三次可能的状态查询用途不同：

| 查询 | 确认状态后的处理 | 查询失败 |
| --- | --- | --- |
| 现有 AT 初查 | HTTP 200 且明确启用只恢复本地密钥，缺失或恢复失败即停；明确未启用才用当前 AT 绑定 | 只有 HTTP 401 允许重认证，不再用旧 AT 预热。403、限流、服务异常、网络失败、未知响应都停止 |
| 新 AT 写回后复查 | 已启用只恢复，明确未启用才登记 | 包括再次 401 在内一律停止，保留新 AT |
| 激活 HTTP 200 后诊断 | 未启用不推翻已接受的激活 | 普通异常只记诊断，停止信号继续上抛 |

首次登记只有在明确被拒、要求近期认证且能证明所有传输尝试均未写入时，才可与初查 401 共用一次完整重认证。当前 HTTP 接口没有可验证的全程未写入保证，单凭状态码、错误文案或缺少密钥不能放行。激活失败或写入结果未知不在业务层自动重放；传输层原有超时重试不变。失败不据此判定账号失效或清空凭据。最终密钥写入须匹配任务占用，清理异常不改变业务结果。

主动设置日志按时间显示本次任务的入队、会话创建、MFA 初查，以及实际发生的重认证、回调、复查和绑定步骤。过程消息保留原日志级别，任务成功为 `INFO`、停止为 `WARNING`、失败为 `ERROR`。并发任务的日志互相隔离，不记录凭据和原始会话详情。

任务日志和保存的错误摘要使用相同的分类。例如 `mfa_recheck_unauthorized` 表示新授权被拒，`mfa_initial_server` 表示初查服务错误，`enroll_write_unknown` 表示登记结果不明，须先核对远端状态。`retryable` 仅作提示，不自动调度。SDK 失败另列 `sdk_stage`、`sdk_category`，不以之前的 401 代替最终失败原因。

设备准备失败使用 `error_stage=reauth`、`failure_category=device_context`、`error_code=reauth_device_context` 和 `retryable=False`；首次无法取得唯一有效 Cookie 的 `device_context_reason` 为 `cookie_unavailable`，绑定后无法维持身份为 `identity_changed`。只输出这两个原因枚举，不输出设备 ID、Cookie 或原始异常。结果字段写入任务返回值，并纳入日志及数据库既有错误摘要文本，没有新增独立数据库列；无失败 HTTP 响应时不填 `http_status`，不沿用初查的 401，也不伪造 SDK 分类。停止信号独立传播；设备准备失败不写新 AT 或密钥、不清除旧凭据，后续绑定失败不撤销已写回的新 AT。

`token_context_mismatch` 的失败摘要还包含以下布尔诊断，任务结果、日志和保存的错误文本保留相同字段：

| 字段 | 含义 |
| --- | --- |
| `sdk_c_present` / `sdk_id_present` / `sdk_flow_present` | 返回 token 是否包含对应字段，显式 `null` 也算存在 |
| `sdk_c_type_match` / `sdk_id_type_match` / `sdk_flow_type_match` | 返回字段的类型是否与当前预期相同；缺失或 `null` 为不一致 |
| `sdk_c_match` / `sdk_id_match` / `sdk_flow_match` | 返回字段是否分别匹配本次 challenge、SDK 设备 ID 和 SDK flow |
| `sdk_input_device_id_changed` / `sdk_input_flow_changed` | 构造出的 challenge 请求体与 SDK 初始化输入是否不同，包含类型变化 |
| `sdk_input_cookie_changed` / `sdk_input_profile_changed` | SDK 初始化到请求体构造时，Cookie 或浏览器画像输入是否变化；画像比较包含嵌套字段 |
| `sdk_cookie_device_id_present` | 初始化 Cookie 中是否已有可由宿主识别的 `oai-did`；缺失与空值分别记录为不存在和存在 |
| `sdk_cookie_device_id_matches_input` | 初始化 Cookie 的 `oai-did` 是否等于显式设备 ID；Cookie 缺失时为 `False`，须结合存在性判断 |
| `sdk_projected_cookie_device_id_present` | SDK 代码执行前，实际投影的 Cookie 中是否包含 `oai-did` |
| `sdk_token_id_matches_projected_cookie` | 返回的 `token.id` 是否匹配上述投影快照中的 `oai-did` |

输入变化只描述这两个采样点，不代表已证明它导致求解失败，也不能证明请求发送后或 SDK 内部状态没有变化。诊断不记录原始值，不改变校验、请求内容或重试策略。

如果初始化 Cookie 中已有 `oai-did`，但它不匹配显式设备 ID，而返回 ID 匹配实际投影的 Cookie ID，则支持设备身份来源不一致的判断。Cookie 原本缺失时，宿主会沿用既有规则补入显式 ID，不能把这种情况当作原始 Cookie 一致。投影比较使用 SDK 执行前的快照，不代表已验证 SDK 内部的取值算法；失败前的旧日志无法补做这些比较。

**注册快路径**出现可回退的异常，且有本次生效或已保存的登录密码时，`_setup_registration_totp()` 使用同一路由创建独立会话，结束时单独关闭。没有可用密码则这条路径不能继续。它不重领邮箱，也不消耗一次新的注册轮次。

1. 慢路径初始化设备状态，发起重认证并严格判断返回的认证步骤。此处的严格探测用于重认证，不是 [02 注册入口](02-authentication-entry.md) 的未知落点处理。
2. `run_auth_flow()` 仅处理此入口支持的密码、邮箱验证、个人选区及回调。验密拒绝、要求补资料、出现 TOTP 步骤、未知或重复步骤都不能作为新的普通登录继续。慢路径使用独立的邮箱验证处理，回调后的会话读取一次，不套用注册收尾的五次读取上限。
3. 重认证取得新的访问令牌时先回传给外层。复核发现服务端已启用则尝试恢复本地待确认凭据；无法恢复时失败，不再重复登记。仍未启用才继续登记和激活。

## 失败如何影响账号

设置出现普通异常时，注册编排保留已取得的登录态并尝试保存，包括慢路径已刷新、但后续绑定未完成的情况。只有账号完整保存且配置要求仍未满足，任务才是 `partial_success`。如果账号保存本身失败，不能用 2FA 的结果代替保存结果。主动停止由 [09](09-failure-and-retry.md) 说明。

**核对依据**：[注册编排](../../core/openai/register/registration_flow.py)、[绑定及重认证](../../core/openai/account/account_export.py)、[状态查询](../../core/openai/auth/openai_auth.py)。[2FA 测试](../../tests/test_account_export_twofa.py) 的 `test_inline_setup_persists_before_activation_and_stops_on_persistence_failure`、`test_activation_rejects_non_200_without_http_error`、`test_reauth_rejects_profile_totp_unknown_repeat_and_missing_callback` 和 [注册管道测试](../../tests/test_registration_pipeline.py) 的 `test_registration_saves_refreshed_at_when_reauth_binding_fails` 分别覆盖写入顺序、激活判定、重认证限制与部分结果。
