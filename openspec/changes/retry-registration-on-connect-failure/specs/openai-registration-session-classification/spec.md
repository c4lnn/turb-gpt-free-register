# Spec Delta

## MODIFIED Requirements

### Requirement: 新号设密成功后才继续 OTP 与建档

纯协议注册的 `new_password` 和 `new_passwordless` 分支 MUST 确认 `POST /api/accounts/user/register` 设密成功，并持久化本次密码后，才推进后续认证。设密成功仅能由该请求的 HTTP 200 JSON 对象响应确认，正文不得声明业务失败。设密被拒或结果未确认时，系统 MUST 结束当前轮次，不得以失败响应或设密前的验证状态继续发码、重发、验证 OTP 或建档。是否允许开始下一轮，以及最终的失败类别和邮箱结算，SHALL 按 `registration-failure-outcome` 执行。

系统 SHALL 在首次提交设密前按邮箱保存候选密码。后续同邮箱的注册轮次和任务 MUST 复用已保存的候选密码。候选密码 MUST 与已确认密码区分。如果后续任务进入 `existing` 分支、支持密码登录且没有已确认密码，流程 SHALL 使用该候选密码验密，仅在验密成功并保存账号时将其保存为正式密码。

#### Scenario: 明确拒绝设密后结束两类新号注册

- **WHEN** `new_password` 或 `new_passwordless` 的设密请求被服务端明确拒绝，即使响应包含 OTP 步骤或发码地址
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
