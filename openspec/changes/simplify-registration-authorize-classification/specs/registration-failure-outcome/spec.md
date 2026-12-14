# Spec Delta

## REMOVED Requirements

### Requirement: 注册失败时按结构化信号判定失败类别

**Reason**: 注册入口不再发起兜底探测。原要求的探测传输异常、挑战 403、普通 403 和 502 四种场景不再可达，不能继续要求按探测结果分类。

**Migration**: 由「注册失败按结构化信号分类并区分未识别落点」替代。保留其余结构化分类、验密失败和任务记录规则。未匹配的正常落点使用独立错误码，既有任务记录不迁移。

## ADDED Requirements

### Requirement: 注册失败按结构化信号分类并区分未识别落点

注册任务失败时，系统 SHALL 判定失败类别并记录到任务记录。失败类别取值为 `network`、`account`、`unknown` 之一。判定 SHALL 只依据异常类型与异常对象携带的结构化字段，MUST NOT 对错误消息文本做关键词匹配。

#### Scenario: 传输层异常归为网络类
- **WHEN** 注册因 `requests.ConnectionError`、`requests.Timeout` 或 `requests.ProxyError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: 预检出口观测的传输层异常归为网络类
- **WHEN** 注册预检对 `cloudflare.com/cdn-cgi/trace` 的请求因 `requests.ConnectionError`、`requests.Timeout` 或 `requests.ProxyError` 失败
- **THEN** 失败类别为 `network`，不是 `unknown`
- **AND** 该失败在账号创建之前发生，可以触发整轮重试

#### Scenario: 预检出口观测的 HTTP 非 200 仍归为未知类
- **WHEN** 预检的出口观测请求返回非 200 状态码（407 除外），或其响应无法解析
- **THEN** 失败类别为 `unknown`

#### Scenario: Sentinel 请求的网络失败归为网络类
- **WHEN** 注册因 category 为 `sentinel_network_failed` 的 `SentinelRequestError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: Sentinel 服务返回错误或响应无效归为网络类
- **WHEN** 注册因 category 为 `sentinel_service_failed` 或 `sentinel_challenge_failed` 的 `SentinelRequestError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: Sentinel 求解失败归为网络类
- **WHEN** 注册因 category 为 `protocol_error`、`flow_mismatch`、`invalid_challenge`、`no_requirements`、`empty_main_token` 或 `token_context_mismatch` 的 `SentinelSDKError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: 代理连接失败归为网络类
- **WHEN** 注册因 category 为 `proxy` 的 `RegistrationGeoError` 失败
- **THEN** 失败类别为 `network`

#### Scenario: 账号已废归为账号类
- **WHEN** 注册因 `AccountUnusableError` 失败
- **THEN** 失败类别为 `account`

#### Scenario: 409 和 5xx 归为未知类
- **WHEN** 注册因 `requests.HTTPError` 失败，状态码为 409（含 `already exists`）或 5xx，且响应头未标识 Cloudflare 挑战
- **THEN** 失败类别为 `unknown`

#### Scenario: 带 CF 挑战标记的通用 HTTP 错误归为网络类
- **WHEN** 注册请求因 `requests.HTTPError` 失败，且响应头 `cf-mitigated` 的值为 `challenge`，与状态码无关
- **THEN** 失败类别为 `network`

#### Scenario: 非 CF 的 403 归为未知类
- **WHEN** 注册因 `requests.HTTPError` 失败，状态码为 403，响应没有 `cf-mitigated: challenge` 头
- **THEN** 失败类别为 `unknown`

#### Scenario: 地域门禁失败归为未知类
- **WHEN** 注册因 category 为 `geo_mismatch`、`geo_incomplete`、`geo_service` 或 `geo_parse` 的 `RegistrationGeoError` 失败
- **THEN** 失败类别为 `unknown`

#### Scenario: 本地环境缺失归为未知类
- **WHEN** 注册因 category 为 `sdk_missing`、`node_missing`、`requirements_missing`、`sdk_exec_failed`、`closed` 或 `timeout` 的 `SentinelSDKError` 失败
- **THEN** 失败类别为 `unknown`

#### Scenario: 其余结构化失败归为未知类
- **WHEN** 注册因 `_RegistrationFailure` 或其他未命中更具体结构化分类的认证步骤失败
- **THEN** 失败类别为 `unknown`

#### Scenario: 验密普通非 200 响应归为未知类
- **WHEN** 已有账号验密因非 200 响应失败，该响应既未明确标识账号不可用，也不带 `cf-mitigated: challenge`
- **THEN** 失败类别为 `unknown`，即使错误正文含密码错误码、密码错误文案或下一步认证地址
- **AND** 任务保留脱敏的 HTTP 诊断，不把该失败统称为密码错误

#### Scenario: 验密挑战响应保留网络分类
- **WHEN** 已有账号验密因带 `cf-mitigated: challenge` 的 HTTP 响应失败，且未命中账号不可用分类
- **THEN** 失败类别为 `network`，原响应头仍可用于分类
- **AND** 当前任务失败，不因该网络分类切换 OTP 或启动新一轮

#### Scenario: 注册任务提交线程池失败归为未知类
- **WHEN** 首次注册或人工重试的注册任务提交线程池失败
- **THEN** 任务状态为 `failed`，失败类别为 `unknown`

#### Scenario: 失败类别写入任务记录
- **WHEN** 注册任务以失败结束
- **THEN** 任务记录的失败类别字段为本次判定结果
- **AND** 后续读取该任务记录的代码可以直接取得失败类别，不需要解析错误消息

#### Scenario: 注册入口未识别的落点不是网络故障
- **WHEN** 注册导航正常结束但无法识别最终落点
- **THEN** 该轮记录 `error_stage=classification`、`error_code=authorize_landing_unknown`、`failure_category=unknown`，账号类型为 `unknown`
- **AND** 不产生已取消探测的 `classification_probe_failed` 或 `classification_probe_challenge`，不把未知落点解释为网络故障、密码错误或账号不可用

#### Scenario: 导航错误不转换为落点不明确
- **WHEN** 导航本身出现 HTTP 错误、传输异常、明确拒绝或挑战响应，即使出错 URL 不属于已知分类路径
- **THEN** 按既有错误规则处理，不以 `authorize_landing_unknown` 为由开启新一轮，不在 authorize 步骤内重放导航

#### Scenario: 其他分类错误不能借用未知落点资格
- **WHEN** 已知落点的 dump 数据无效、认证证据冲突、邮箱状态冲突或出现不支持的后续认证状态
- **THEN** 保留各自的阶段、错误码和失败类别，不因账号类型或失败类别等于 `unknown` 而重试

#### Scenario: 旧任务的探测错误保留原义
- **WHEN** 读取已保存的注册入口探测错误或有效的 dump 分类错误
- **THEN** 保留原记录，不把旧错误解释为本次任务的可重试落点，不据此触发注册

### Requirement: 注册未知落点使用已有整轮预算

系统 SHALL 仅为注册入口正常导航后的 `classification / authorize_landing_unknown` 增加一项非网络类重试资格，前提是账号尚未分类、本轮尚未提交设密请求、未进入确认密码持久化阶段且未停止。当前轮 MUST 立即结束，有剩余轮次时用同一任务和邮箱、按既有轮间等待和新会话规则从头开始。MUST NOT 新增一套预算、重复领取邮箱或提前结算。任务终态以实际结束任务的结果为准。

#### Scenario: 未知落点后下一轮分类成功
- **WHEN** 第 1 轮正常落到未知路径，第 2 轮识别为新号或已有账号并完成任务
- **THEN** 两轮使用同一邮箱和不同会话，轮间池条目保持 `registering` 且回池次数不变
- **AND** 最终任务记录成功，不保留首轮的错误码、失败类别或错误消息；首轮日志仍可查

#### Scenario: 不同原因共用预算
- **WHEN** 总轮数为 3，首轮因符合条件的网络异常结束，随后两轮均为未知落点
- **THEN** 总共只运行 3 轮，最后一轮结束后不再等待或启动新一轮；默认间隔下仅在轮间等待 5 秒和 10 秒
- **AND** 最终只按最后一轮的未知落点结算，不累计此前轮次的网络回池次数

#### Scenario: 未知落点耗尽预算时只结算一次
- **WHEN** 最后一轮仍为未知落点，包括配置总轮数为 1 的情形
- **THEN** 任务为 `failed`，保留 `classification / authorize_landing_unknown` 和 `unknown`，不把历史账号数据当作本次认证成功
- **AND** 仍由本任务占用且未建档的池中邮箱只结算一次为 `failed`，`network_release_count` 不变；已建档、已释放或不归本任务占用的邮箱不被修改

#### Scenario: 后续其他错误取代先前的未知落点
- **WHEN** 未知落点之后的一轮进入已有账号分支并验密失败，或以另一种不可重试的错误结束
- **THEN** 按该轮的真实原因结束和结算，不继承落点错误码或继续重试的资格

#### Scenario: 未知落点后的等待可被停止
- **WHEN** 未知落点一轮结束后，用户在下一轮开始前请求停止
- **THEN** 不再发起导航，任务为 `stopped`，遵循主动停止规则释放符合条件的邮箱且不计回池次数

### Requirement: 未识别的 authorize 落点可安全追溯

每次未识别时，系统 SHALL 在任务日志中以 `WARNING` 明确关联当前轮次和上限、最终 HTTP 状态、脱敏后的最终落点、无法归类的原因和下一步处理。若任务因此失败，最终错误消息 MUST 包含最后一轮的脱敏落点和原因。落点诊断仅保留主机名及安全路径，MUST NOT 输出 URL 用户信息、查询串、片段、动态敏感标识、Cookie、凭据或响应正文。

#### Scenario: 记录最终地址而不是起始地址或中间跳
- **WHEN** 第 1/3 轮经过重定向后，最终响应为 HTTP 200，地址为 `https://auth.example.test/unexpected?state=private-state#private-fragment`
- **THEN** 警告包含 `1/3`、`200`、`auth.example.test/unexpected`、未匹配已知落点的说明和将执行整轮重试的决定
- **AND** 整个落点日志和错误输出都不包含 `private-state` 或 `private-fragment`

#### Scenario: 最后一轮不同于先前落点
- **WHEN** 先前轮次落在 `/first`，最后一轮落在 `/last` 且仍无法分类
- **THEN** 每轮的警告标明各自落点，最后一轮明确说明预算耗尽，不声称仍会重试
- **AND** 任务错误保留最后的主机和 `/last`，不以 `/first` 或通用失败文案代替

#### Scenario: 无法取得安全地址时仍有诊断
- **WHEN** 未识别落点的地址为空或无法安全解析，或者没有可用的状态码
- **THEN** 缺失地址用 `<unknown-url>` 表示，缺失状态用 `unknown` 表示，仍记录轮次、原因和决定
- **AND** 不为补全诊断再次请求，不将原始地址或响应作为兜底输出

## MODIFIED Requirements

### Requirement: 账号创建之前的网络类失败整轮重试

当失败类别为 `network`、账号类型为未知或新号、设密请求尚未提交且本轮未进入已确认密码的持久化阶段时，系统 SHALL 在剩余预算内使用同一邮箱重跑完整注册流程。`POST /api/accounts/user/register` 因连接建立失败抛错时，只有传输层确认本次调用的所有尝试均未发送请求，系统才 SHALL 将密码状态记为 `not_attempted`，允许整轮重试。任一次可能已发送且设密结果未知时，系统 MUST 保留 `submission_unknown` 并结束任务。明确拒绝设密或已确认设密成功后发生失败时，系统 MUST 结束任务。已保存的候选密码 SHALL 保留供同邮箱后续使用。

网络故障和未识别落点共用总轮数。除注册未知落点外，非网络失败 MUST NOT 触发整轮重试。

总轮数默认 3 轮且 SHALL 可配置。每轮 SHALL 重建会话，不复用上一轮的设备 ID、Cookie 或熔断状态。使用代理池时，每轮 SHALL 从当前候选中独立随机抽取，允许抽到相同代理。固定代理、显式直连与空池直连 SHALL 沿用原路由。

#### Scenario: 首轮网络类失败后重抽代理

- **WHEN** 第 1 轮在正式 CSRF 步骤因网络错误失败，尚有剩余轮次，且流程使用代理池
- **THEN** 系统以同一邮箱创建第 2 轮的新会话，重新从池中随机抽取代理
- **AND** 第 2 轮不复用第 1 轮的设备 ID、Cookie 或熔断状态，抽到相同代理时照常执行

#### Scenario: 设密调用所有尝试均在连接建立阶段失败

- **WHEN** 新号的设密调用耗尽同会话重试，并确认每次尝试均在发送请求前因连接建立失败，且仍有整轮预算
- **THEN** 系统将该轮密码状态记为 `not_attempted`，用同一邮箱启动下一轮
- **AND** 新一轮沿用候选密码，邮箱在轮次之间保持占用且回池次数不变

#### Scenario: 最后一次连接建立失败无法否定前一次可能已提交

- **WHEN** 设密调用中有一次超时且无法确认请求未发送，随后一次在连接建立阶段失败
- **THEN** 系统以 `submission_unknown` 结束任务，按现有 `network` 规则结算邮箱
- **AND** 系统保留候选密码供后续任务使用，不启动新一轮，不推进 OTP 或建档

#### Scenario: 设密调用发生发送后中断或只能取得通用连接错误

- **WHEN** 设密请求发送后发生连接中断，或设密调用抛出无法确认所有尝试均未发送请求的通用连接错误
- **THEN** 系统保留 `submission_unknown`，不整轮重试，按现有失败分类处理邮箱

#### Scenario: 三轮全部失败后放弃

- **WHEN** 默认预算的 3 轮均因符合整轮重试条件的网络错误终止，包括设密调用始终因连接建立失败而未发送请求的情形
- **THEN** 任务以失败结束，失败类别为 `network`
- **AND** 只在最终失败时处理一次邮箱池条目，达到回池次数上限时标记为 `failed`，否则置为 `available`

#### Scenario: 第二轮成功

- **WHEN** 第 1 轮因符合整轮重试条件的网络错误失败，第 2 轮注册成功
- **THEN** 任务以成功结束，任务记录不保留第 1 轮的失败类别

#### Scenario: 后一轮以非网络类失败终止

- **WHEN** 第 1 轮因符合整轮重试条件的网络错误失败，第 2 轮因不带 `cf-mitigated: challenge` 头的 HTTP 403 失败
- **THEN** 任务以失败结束，失败类别为 `unknown`，邮箱池条目标记为 `failed`

#### Scenario: 账号已创建后的失败不重试

- **WHEN** 设密已确认成功，随后因网络类错误失败
- **THEN** 系统不开始新的一轮，任务以 `network` 失败结束
- **AND** 邮箱池条目置为 `available`，除非已达到回池次数上限

#### Scenario: 非网络类失败不重试

- **WHEN** 第 1 轮因不带 `cf-mitigated: challenge` 头的 HTTP 403 或明确拒绝设密而失败，未命中注册未知落点例外
- **THEN** 系统不开始新的一轮，任务以失败结束

#### Scenario: CF 挑战的 403 触发整轮重试

- **WHEN** 第 1 轮在正式 CSRF 的同会话重试耗尽后，因带 `cf-mitigated: challenge` 头的 HTTP 403 失败
- **THEN** 系统以同一邮箱开始第 2 轮，按每轮代理选择规则创建新会话

#### Scenario: 账号创建之前的 Sentinel 求解失败触发整轮重试

- **WHEN** 第 1 轮在设密请求发送之前因 `SentinelRequestError` 或求解类 `SentinelSDKError` 失败
- **THEN** 系统以同一邮箱开始第 2 轮

#### Scenario: 账号创建之后的 Sentinel 求解失败不重试

- **WHEN** 设密确认成功之后因 `SentinelRequestError` 或求解类 `SentinelSDKError` 失败
- **THEN** 系统不开始新的一轮，任务以失败结束，失败类别为 `network`
- **AND** 邮箱池条目置为 `available`，除非已达到回池次数上限

#### Scenario: 已有账号登录失败不重试

- **WHEN** 流程按已有账号登录分支执行后因网络类失败
- **THEN** 系统不开始新的一轮

#### Scenario: 重试期间邮箱保持占用

- **WHEN** 第 1 轮失败且第 2 轮尚未开始
- **THEN** 邮箱池条目保持 `registering`，回池次数不变，且不被其他任务领取

#### Scenario: 单轮执行中用户停止

- **WHEN** 某一轮执行过程中用户请求停止，该轮尚未因失败结束
- **THEN** 系统不开始新的一轮，任务标记为 `stopped`
- **AND** 系统按主动停止结算规则处理邮箱

#### Scenario: 轮次之间用户停止

- **WHEN** 第 1 轮网络类失败后，系统在等待下一轮期间收到用户停止请求
- **THEN** 系统不开始新的一轮，任务标记为 `stopped`
- **AND** 系统按主动停止结算规则处理邮箱，此前未提交池结算的轮次不计入网络类失败次数

#### Scenario: 非池模式下重试沿用原路由

- **WHEN** 代理池只有一个候选，或注册由调用方指定固定代理或直连，或当前代理池为空
- **THEN** 在失败满足整轮重试条件时，系统照常开启新会话，并按配置使用唯一候选、固定代理或直连

#### Scenario: 服务端已有账号的邮箱回池后再次注册

- **WHEN** 邮箱因 `network` 类别失败回到 `available`，之后被任意任务领取并执行注册
- **THEN** 注册流程按服务端返回的账号类型进入已有账号登录分支或新号分支
- **AND** 已保存的候选密码属于中间凭据，该邮箱仍须完成账号保存才能计入完整账号

