# Proposal

## Why

注册在调用设密接口前先把密码状态记为 `submission_unknown`。当前即使传输层确认设密请求在建立连接时失败、请求从未发出，注册也会直接结束任务。代理池已经按轮随机抽取，现有规范却要求多候选时出口必须不同。

## What Changes

- 对 `POST /api/accounts/user/register` 的连接建立失败，只有当传输层能确认本次调用的每次尝试均未发送请求时，才恢复 `not_attempted`，并在剩余预算内用同一邮箱和已保存的候选密码开始新一轮。
- 设密可能已经提交时保留 `submission_unknown`、候选密码和现有失败结算。明确拒绝设密及确认设密成功后的失败按各自的规则结束。
- 使用代理池时，每轮新会话独立随机抽取，允许连续抽到同一个代理。固定代理和直连按调用方原有选择执行。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `registration-failure-outcome`：定义可证明未发送的设密失败如何进入整轮重试，以及每轮代理选择、邮箱占用与停止结算规则。
- `openai-registration-session-classification`：明确设密请求从未发出时仅结束本轮，后续轮次仍须满足设密成功且保存密码后才推进的条件。

## Impact

- 影响 `core/infra/wreq_session.py` 的失败信息和 `core/openai/register/registration_flow.py` 的状态判定及日志。沿用现有同会话重试和整轮预算。
- 回归覆盖 `tests/test_wreq_session.py` 和 `tests/test_registration_pipeline.py`。实现时同步 `doc/registration-failure-outcome.md` 与 `doc/transport-transient-retry.md`，核对其他项目文档中的同类描述。
- `fix-registration-and-credential-consistency` 和 `require-password-success-for-signup` 已实现，二者的增量规范分别与本变更重叠。同步主规范或归档时先处理这两项，再同步本变更。
