# 04 已有账号登录

[返回总览](README.md) · [前置：入口分类为 existing](02-authentication-entry.md)

`run_auth_flow()` 借用注册会话，沿用本轮完整分类结果，不重新握手。注册业务提供验证、状态观察、获准建档和收尾操作；共享循环统一判定下一步，不把资料页作为半成功结果交回另一套循环。本篇描述注册调用的普通登录，独立重认证的限制见 [07](07-two-factor-auth.md)。

```text
已有账号 --> 观察入口状态 --> 选择首次验证
  +-- 循环读取当前步骤
       +-- otp / totp / workspace --> 处理并更新状态
       +-- profile --> 注册业务按 05 授权建档 --> 回到同一循环
       +-- callback --> 完成 06 --> 返回成功结果与开放会话 --> 07
       +-- 冲突、未知或重复 --> 失败
```

## 密码还是邮箱验证

外层先取已确认的 `registration_password`，没有才看候选密码。是否尝试由入口步骤和可用登录方式共同决定，不能只看本地是否存有密码。

| 当前证据 | 登录选择 |
| --- | --- |
| 已有本地密码，当前步骤明确要求密码 | 优先验密 |
| 已有本地密码，从 `/log-in` 路径进入，初始为邮箱验证 | 仍优先验密，不因初始步骤为 `otp` 就先发码 |
| 摘要标明 `passwordless_login`，入口为邮箱验证 | 仅当有可用密码且 `login_methods` 或归一化方式列表支持 `password` 时优先验密 |
| 未选择验密 | 按待发码标记、继续地址及已有验证状态决定是否需要投递，不将此分支解释成验密失败后的回退 |

`POST /api/accounts/password/verify` 只有 HTTP 200 才能按成功响应继续。非 200 结束本次认证；不消费响应中可能出现的发码提示或继续地址，不自动转邮箱验证。错误类别由结构化异常决定，不把每个拒绝都等同密码错误。方法成功返回后才写 `password_state=verified`、`password_effective=True`，并再次观察续建标志。候选密码可在确认有效后随完整账号保存；失败不能据此提升候选或覆盖旧登录态。

## 邮箱验证的交接

| 状态 | 行为 |
| --- | --- |
| `passwordless_email_otp_send_pending` 为真且不走密码优先 | `POST /api/accounts/passwordless/send-otp`，使用返回的下一状态 |
| 仅 `otp_delivery_required` 为真 | 走普通 `GET /api/accounts/email-otp/send`，进入待验证状态 |
| 服务端明确给出邮箱发码继续路径 | `request_login_otp()` 跟随对应 GET。需要投递但只有已知密码或邮箱验证步骤时，可走 `POST /api/accounts/email-otp/resend` |
| 已在邮箱验证状态，无待发标记、无明确发码跳转 | 使用当前验证状态，不为等码重复投递 |

投递时更新取信时间下界。验证由外层传入的 [邮箱验证逻辑](03-new-account.md#邮箱验证) 负责；成功后清掉本次传入的验证码，再观察响应。验密成功也可能要求继续邮箱验证，不能把“密码已验证”当成“会话已取得”。

## 验证与登录返回

- **`totp`**：检查已有因子和本地正式或待确认的 TOTP 凭据。`verify_login_totp()` 在已有 MFA 挑战下完成验证，缺少因子、凭据或验证失败均不能宣称已登录。此处不创建新因子。
- **`workspace`**：根据当前页面候选选择唯一的个人工作区，再以选择结果继续。无合格候选或存在多个不同候选时停止，不能选第一个代替判断。详见 [06](06-oauth-session.md)。
- **`profile`**：在当前循环调用注册业务的受限建档操作，由 [05](05-account-onboarding.md) 检查本轮资格。未经授权不修改账号、不进入回调；获准建档后继续同一循环并使用通用选区。
- **`callback`**：要求有继续地址，调用 [06 回调与会话](06-oauth-session.md)。只有本次回调成功且 `session_info.accessToken` 非空才返回 `AuthResult`；访问令牌从该会话信息派生，业务方置 `authenticated=True` 后进入 [07](07-two-factor-auth.md)。

每次推进前检查停止请求。步骤不受支持、重复或证据冲突时终止，普通登录不会回到注册入口再试；已有账号失败不按新号结算邮箱。见 [09](09-failure-and-retry.md)。

**核对依据**：[共享认证](../../core/openai/auth/auth_flow.py) 的 `_prioritize_password()` 与 `run_auth_flow()`、[注册业务操作](../../core/openai/register/registration_flow.py) 的 `_prepare_registration_login_otp()` 与 `_run_registration_round()`，[认证方法](../../core/openai/auth/openai_auth.py) 的 `get_auth_step()` 与 `request_login_otp()`。[管道测试](../../tests/test_registration_pipeline.py)：`test_existing_password_failure_stops_job_without_consuming_otp_hints`、`test_e2e_existing_passwordless_only_uses_passwordless_send_otp`、`test_e2e_complete_existing_account_password_2fa_and_direct_otp`、`test_existing_workspace_failure_never_starts_callback_or_saves_account`。
