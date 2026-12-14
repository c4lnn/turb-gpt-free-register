# Spec Delta

## MODIFIED Requirements

### Requirement: 移除新号注册编排中的冗余 GET /create-account/password 请求
在 `registration_flow.py` 执行新号注册分支（`new_password`）时，完成 `/oauth/authorize` 入口分类后，流程 MUST NOT 在调用 `register_user()` 之前额外发起 HTTP `GET /create-account/password` 导航请求或触发多余的 `document_navigation_id` 轮换，而是直接保持当前导航上下文并携带 `Referer: https://auth.openai.com/` 与 `ap#1` 调用 `register_user()`。`openai_auth.py` 中独立导出的 `navigate_create_account_password()` 辅助函数 SHALL 继续保留以维持向后兼容。

#### Scenario: 白板新号设密直接提交 user/register 而不发 GET /create-account/password
- **WHEN** `run_registration` 在 `/email-verification` 分类后执行 `new_password` 分支
- **THEN** 注册编排过程中 MUST NOT 发出 `GET /create-account/password` 请求
- **AND** `POST /api/accounts/user/register` SHALL 继续复用 `/oauth/authorize` 落地时建立的 `x-openai-document-navigation-id` 与 `Referer: https://auth.openai.com/`

### Requirement: 新号设密成功后才继续 OTP 与建档

纯协议注册的 `new_password` 分支 MUST 确认 `POST /api/accounts/user/register` 设密成功，并持久化本次密码后，才推进后续认证。设密成功仅能由该请求的 HTTP 200 JSON 对象响应确认，正文不得声明业务失败。设密被拒或结果未确认时，系统 MUST 结束当前轮次，不得以失败响应或设密前的验证状态继续发码、重发、验证 OTP 或建档。是否允许开始下一轮，以及最终的失败类别和邮箱结算，SHALL 按 `registration-failure-outcome` 执行。

系统 SHALL 在首次提交设密前按邮箱保存候选密码。后续同邮箱的注册轮次和任务 MUST 复用已保存的候选密码。候选密码 MUST 与已确认密码区分。如果后续任务进入 `existing` 分支、支持密码登录且没有已确认密码，流程 SHALL 使用该候选密码验密，仅在验密成功并保存账号时将其保存为正式密码。

#### Scenario: 明确拒绝设密后结束两类新号注册

- **WHEN** `new_password` 的设密请求被服务端明确拒绝，即使响应包含 OTP 步骤或发码地址
- **THEN** 任务在设密阶段失败，密码状态记录为 `rejected`，保留候选密码供同邮箱后续任务使用，不继续 OTP 或建档
- **AND** 该明确拒绝沿用 `unknown` 类失败结算，符合结算条件的池中邮箱标为 `failed`，网络类回池次数保持原值

#### Scenario: 非成功响应不能确认设密

- **WHEN** 设密返回 HTTP 201 或重定向，即使正文含有后续认证地址，或 HTTP 200 正文无法解析为 JSON 对象、声明业务失败
- **THEN** 任务在设密阶段失败，密码状态保持 `submission_unknown`，保留候选密码，不继续 OTP 或建档

#### Scenario: 设密请求发出后结果未知

- **WHEN** 新号提交设密请求后因连接中断或超时未收到可确认的响应
- **THEN** 任务失败，密码状态保持 `submission_unknown`，保留候选密码，不推进 OTP 或建档，且不整轮重试
- **AND** 任务按既有 `network` 规则结算符合条件的邮箱

#### Scenario: 连接建立失败且确认设密请求未发出

- **WHEN** 新号设密调用因连接建立失败结束，传输层确认所有尝试均未发送请求，且任务仍有整轮预算
- **THEN** 系统按 `registration-failure-outcome` 开始新一轮，使用已保存的候选密码重新执行注册流程
- **AND** 新一轮仍须取得有效设密响应并保存密码，才能推进 OTP 或建档

#### Scenario: 确认设密后先保存密码再继续

- **WHEN** 新号收到有效设密成功响应
- **THEN** 系统先保存密码，再按响应指示推进后续认证
- **AND** 密码保存失败时不继续后续认证，密码保存成功后发生的 OTP 或建档失败不移除已保存的密码

## ADDED Requirements

### Requirement: 注册入口无法识别最终落点时停止本轮分类

注册导航正常结束但最终落点未命中任何已知注册或登录规则时，系统 MUST 保持账号类型为 `unknown`，以 `classification` 阶段的 `authorize_landing_unknown` 结束本轮，按 `registration-failure-outcome` 决定是否进入下一轮。注册分类 MUST NOT 发起 `POST /api/accounts/authorize/continue` 或只为该探测准备的请求，不得根据页面正文、本地凭据或默认值猜测账号类型。只有 `new_password` 和 `existing` 是有效的注册入口分类。

#### Scenario: 已知落点无需二次确认
- **WHEN** 注册导航直接落到 `/create-account*`、`/about-you` 或 `/log-in*`
- **THEN** 前两种进入 `new_password`，后一种进入 `existing`；不发起 dump 或注册入口兜底探测
- **AND** `/email-verification` 仍由 dump 区分新号和已有账号，其 `passwordless_signup` 仍按新号设密流程处理，不产生独立的无密码注册分支

#### Scenario: 未命中的最终落点不再触发探测和业务提交
- **WHEN** 注册导航经过重定向后正常落到未识别的 `/unclassified`，即使页面携带看似可用的下一步信息或本地保存了密码
- **THEN** 本轮的注册认证请求止于该导航，不再探测、读取 dump、设密、验密、发送或验证 OTP、建档、选区或进入回调
- **AND** 不创建、覆盖或提升任何凭据，不产生 `new_passwordless`，也不交给已有账号登录流程

#### Scenario: 已知邮箱验证页分类失败不是未知落点
- **WHEN** 已落到 `/email-verification`，但 dump 解析失败、缺少有效模式或返回冲突的账号证据
- **THEN** 仍以 `classification_probe` 阶段的分类失败处理，不改写为 `authorize_landing_unknown`，不另行探测
- **AND** dump 的 HTTP、传输及账号不可用异常仍按原有规则处理

#### Scenario: 探测取消仅限注册入口
- **WHEN** 2FA 慢路径重认证需要严格探测，或已完成认证的流程取得合法的 `/authorize/continue` 回调导航地址
- **THEN** 这两种操作仍遵循各自的契约，包括相应的认证状态传递和失败处理，不套用注册未知落点规则
- **AND** 已有账号的合法无密码登录和邮箱 OTP 路径仍然可用
