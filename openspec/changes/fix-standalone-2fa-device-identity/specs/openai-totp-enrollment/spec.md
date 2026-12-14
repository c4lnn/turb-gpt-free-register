# Spec Delta

## ADDED Requirements

### Requirement: 主动 2FA 仅在既有重认证准入后准备设备身份

主动设置 2FA SHALL 保留现有 AT 优先策略，只有首次 MFA 查询返回 401，或首次登记满足既有明确拒绝、要求近期认证且确认所有尝试均未写入的条件时，才准备重认证设备身份。准备过程 MUST NOT 增加完整重认证额度、设备 warmup、代理探测或旧 AT 预热，也不得改变注册、注册回退、查活和 Codex 的设备初始化。

#### Scenario: 现有 AT 已满足本次设置
- **WHEN** 初查明确已启用并可恢复本地密钥，或明确未启用且现有 AT 绑定成功
- **THEN** 任务沿原快路径完成，不发起 CSRF、设备 warmup 或重认证，不为本次设备绑定策略改变会话身份

#### Scenario: 初查不是认证拒绝
- **WHEN** 初查遇到非 401 HTTP 错误、最终传输失败或未知状态
- **THEN** 按原规则结束，不进入设备准备或重认证

#### Scenario: 通过现有准入进入重认证
- **WHEN** 首次查询 401，或首次登记同时满足既有的三个回退条件
- **THEN** 在同一任务获准的唯一一次完整重认证内准备设备身份，不再使用旧 AT 预热

### Requirement: 主动 2FA 在正式 signin 前绑定真实设备 Cookie

获准的主动 2FA 重认证 SHALL 在现有正式 CSRF 请求成功后、构造及发送首次 signin 前，将当前 Cookie Jar 中唯一有效的 ChatGPT `oai-did` 绑定为本轮显式设备 ID。有效值 MUST 来自 `chatgpt.com` 或 `.chatgpt.com` 的根路径、非空且未过期的 Cookie；存在多个符合条件的 Cookie 时不得任选。signin MUST 消费该次正式响应的 `csrfToken`，不得增加辅助 CSRF 请求或以本地派生 ID 兜底。

#### Scenario: Cookie 身份不同于会话初始身份
- **WHEN** 正式 CSRF 成功后存在唯一有效的 ChatGPT 设备 Cookie，且它不同于本地初始设备 ID
- **THEN** 在首次 signin 的 query 和请求头构造前绑定 Cookie 值，signin 的 `ext-oai-did` 使用绑定值
- **AND** Cookie 保持原值，signin 使用本次正式 CSRF 响应的 token，绑定不额外发出网络请求

#### Scenario: 已有 Cookie 本次未被重新下发
- **WHEN** 正式 CSRF 成功且当前 Jar 已有唯一有效的设备 Cookie，但该响应没有重新下发它
- **THEN** 可以绑定当前有效 Cookie，不要求额外 warmup 或重新下发的证据

#### Scenario: 缺失或不适用的设备 Cookie
- **WHEN** 正式 CSRF 成功，但设备 Cookie 缺失、空白、过期，或仅存在于其他域名或非根路径
- **THEN** 设备准备失败，不发送 signin，不合成或覆盖 Cookie，不回退到本地初始设备 ID

#### Scenario: 存在多个有效候选
- **WHEN** 根路径有多个适用的 ChatGPT 设备 Cookie，包括 host-only 与 domain Cookie 同时存在
- **THEN** 将设备上下文视为不可唯一确定并停止，不按插入顺序或值是否相同任选

#### Scenario: 正式 CSRF 自身失败
- **WHEN** 正式 CSRF 未满足原有成功条件，即使错误响应下发了设备 Cookie
- **THEN** 按既有握手步骤重试或失败规则处理，不仅凭 Cookie 发起 signin

### Requirement: 主动 2FA 绑定身份在本轮重认证内保持连续

首次 signin 前绑定的设备 ID SHALL 在本轮重认证中保持不变，供后续设备字段、Sentinel 请求及 SDK 预期共同使用。步骤级重试 MUST 在发送下一次 signin 前确认 Cookie 身份仍一致；不可用或变化时停止。SDK token 与当前上下文的原有一致性校验 MUST 保留；发生后续冲突时不得采用返回 token 的 ID 改写预期、覆盖 Cookie、重新绑定或启动另一轮认证。

#### Scenario: 临时故障重试时身份未变
- **WHEN** 首次 signin 前已绑定设备身份，握手遇到原规则允许重试的临时故障，随后正式 CSRF 成功且 Cookie 身份不变
- **THEN** 在原步骤预算内沿用同一会话和绑定身份，新的 signin 仅消费该次正式 CSRF token，不重复初始化身份

#### Scenario: 绑定前的 CSRF 重试
- **WHEN** 正式 CSRF 首次失败、尚未绑定或发送 signin，随后按原预算成功并得到有效 Cookie
- **THEN** 以成功时的当前唯一有效 Cookie 完成首次绑定，不把失败尝试中的值当作已固定身份

#### Scenario: 步骤重试期间设备变化
- **WHEN** 首次绑定后，下一次握手尝试的正式 CSRF 成功，但 Cookie 身份不可用或不同于绑定值
- **THEN** 以设备上下文失败结束，不发送该次 signin，不换设备、不新建会话、不增加重认证次数

#### Scenario: 后续 SDK 可见 Cookie 与绑定身份冲突
- **WHEN** Auth 导航或后续响应使 SDK 可见的 Cookie 身份与绑定身份不同，导致 SDK 返回 token 的 ID 不匹配
- **THEN** 保留 `token_context_mismatch` 及现有布尔诊断，不携带该 token 提交密码或验证码，不重解、不切换身份或重新认证

#### Scenario: 身份连续时完成正常设置
- **WHEN** 后续 Cookie、设备字段与 SDK 上下文一致，且本次认证成功取得新 AT
- **THEN** 按原规则先写回新 AT，再复查 MFA 并决定恢复密钥或绑定；后续失败不撤销已写回的 AT

### Requirement: 主动 2FA 设备准备失败提供安全诊断

设备 Cookie 不可用或握手步骤重试时身份变化 SHALL 作为业务阶段 `reauth`、类别 `device_context`、错误码 `reauth_device_context` 的不可自动重试失败。原因字段 `device_context_reason` MUST 仅允许 `cookie_unavailable` 或 `identity_changed`。任务结果、日志及持久化错误摘要 MUST 保留相同的安全分类，不包含 Cookie、设备 ID、CSRF、凭据或原始异常。失败不得清除凭据或认定账号失效；停止信号须独立传播。

#### Scenario: 缺少唯一有效设备 Cookie
- **WHEN** 首次绑定前不能取得唯一有效的设备 Cookie
- **THEN** 输出 `device_context_reason=cookie_unavailable` 和 `retryable=False`，不将先前的 MFA 401 当作本次错误状态，也不伪造 SDK 失败或 HTTP 状态

#### Scenario: 已绑定后不能维持身份
- **WHEN** 后续握手尝试中设备 Cookie 缺失、失效、歧义或不同于已绑定身份
- **THEN** 输出 `device_context_reason=identity_changed` 和 `retryable=False`，结束本次任务，保留原凭据及任务占用校验

#### Scenario: 收到停止请求
- **WHEN** 正式 CSRF 响应后、设备绑定或 signin 前收到停止请求
- **THEN** 按停止处理，不作为设备错误、SDK 错误或重试理由，不发送后续认证或绑定请求；会话和中继仍由原持有方唯一释放
