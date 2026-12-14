# 03 新号注册

[返回总览](README.md) · [入口分类](02-authentication-entry.md) · [续建只复用资料创建](05-account-onboarding.md)

`new_password` 有两个来源：明确的新号落点，或邮箱验证页的摘要给出 `passwordless_signup` 且没有相冲突的登录方式。两者都先设密；入口在邮箱验证页不代表已完成设密，也不是此时就提交验证码的依据。

```text
读取凭据 --> 选择候选 --> 提交设密 --> 确认写入
  +-- 循环读取下一状态
       +-- otp / totp  --> 验证后重新判断
       +-- profile     --> 提交资料后重新判断
       +-- workspace / callback --> 06 取得会话
       +-- 未知或重复 --> 停止
```

## 密码的三个确认点

| 位置 | 判断与状态 | 中断后能确定什么 |
| --- | --- | --- |
| 提交前 | 先取同邮箱的 `registration_password_candidate`，其次取 `registration_password`。没有可复用值时生成候选并由 `save_registration_password_candidate()` 保存 | 候选写入失败不提交。候选存在只说明有待使用的值，不证明服务端接受 |
| 提交时 | `POST /api/accounts/user/register` 使用本轮邮箱和选定的密码。调用前即置 `password_state=submission_unknown`；不自动跟随重定向。只接受直接 HTTP 200、可解析 JSON 对象、没有有效 `error` 且 `success` 不为 false 的响应 | 明确拒绝记 `rejected`。只有传输层明确标记请求未发送才恢复 `not_attempted`；含糊的通信或解析结果不能推定未提交 |
| 返回后 | 返回有效对象才置 `confirmed` 和 `password_effective=True`，先保存确认凭据，再处理下一步。此时 `auth_step=credential_persistence` | 已确认密码不是完整登录态。其后的邮箱验证或资料提交失败也不回滚已确认的密码 |

写入前 `credential_persistence=unknown`。保存抛错时读回同邮箱记录：密码匹配且有账号 ID，仍可确认 `saved`；能读但不匹配为 `failed`（`credential_write_failed`）；读回不可用或缺少写入标识时不能确认（`credential_write_unconfirmed`）。失败即停止，不能通过再提交一次密码来验证写入结果。

## 接下来由响应决定

`run_auth_flow()` 从完整分类结果开始，先调用注册业务的设密操作；服务端确认和本地确认密码保存均成功后，才按 `get_auth_step()` 推进下一步。新号、已有账号及续建共用这一个循环，每轮独立记录已经执行的步骤；重复设密、重复验证、重复建档或不支持的状态均以 `auth_transition / auth_step_unknown` 停止。邮箱验证内部的有限重发不是新的一次状态跳转。

### 邮箱验证

仅当设密结果需要 `otp`，才在发码前更新取信时间下界，按响应的 `continue_url` 导航（缺省为 `GET /api/accounts/email-otp/send`），要求最终落在邮箱验证页。其他分支复用以下验证逻辑，但发码选择见 [04 登录](04-existing-account.md)。

- `_validate_registration_otp()` 优先用传入的 `otp_code`，否则等待时间下界之后的邮件。是否附加验证所需的辅助凭据由 `SEND_SENTINEL_ON_EMAIL_OTP_VALIDATE` 控制。
- `POST /api/accounts/email-otp/validate` 使用本次邮箱验证码。成功响应成为新状态；若明确为无效或过期，且尚有机会，刷新时间下界、请求重发并清空原码。最多验证三次，最后一次出错或其他异常直接向外传播。
- 若状态是 `totp`，验证的是已有因子，需本地已有相应凭据；不是在此设置新的 2FA。见 [04 验证与登录返回](04-existing-account.md)。

### 资料创建

只有 `step=profile` 才提交资料。新号允许进入；`existing` 必须先通过 [05 续建判断](05-account-onboarding.md)。这里使用任务提供的姓名、生日提交 `POST /api/accounts/create_account`，由响应决定后续步骤。没有继续地址时，编排尝试从当前会话取得工作区并选择；仍无可用下一步时不能声称认证完成。

若验证后直接返回 `callback`，跳过资料提交。注册编排将 `workspace` 交由通用回调处理。两条路径都以 [06 取得会话](06-oauth-session.md) 为下一目标；服务端接收资料本身不会产生本地完整账号。

## 失败与依据

是否允许整轮重试同时取决于失败原因和上述提交边界，见 [09](09-failure-and-retry.md)。本地暂存与最终保存的区别见 [08](08-persistence.md)。

- [注册编排](../../core/openai/register/registration_flow.py)：`_persist_registration_password()`、`_validate_registration_otp()`、`_run_registration_round()`；[认证方法](../../core/openai/auth/openai_auth.py)：`register_user()`、`navigate_email_otp_send()`、`create_account()`。
- [管道测试](../../tests/test_registration_pipeline.py)：`test_password_persistence_failure_stops_all_later_authentication`、`test_direct_callback_does_not_submit_profile_or_request_its_proof`、`test_profile_branch_submits_once_after_validation_without_an_extra_navigation`；[凭据测试](../../tests/test_registration_credential_persistence.py)：`test_pending_record_is_recoverable_and_not_complete`。
