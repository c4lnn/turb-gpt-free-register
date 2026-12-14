# 05 半成品账号续建

[返回总览](README.md) · [来自已有账号登录](04-existing-account.md) · [共用的资料创建](03-new-account.md#资料创建)

这里的“半成品”指已经能走已有账号认证、但仍需要完成注册资料的账号。典型情况是前一次设密已确认，本地只保存了密码，此次服务端把同一邮箱识别为已有账号。**本地只有密码、没有完整登录态，并不足以授权补资料。**

```text
existing --> 在登录过程中观察续建标记和本地记录
  +-- 共享循环已交回有效会话 --> 07
  +-- 当前步骤 profile --> 注册业务检查本轮记录的续建资格
                        +-- 获准 --> 共用建档 --> 06 --> 07
                        +-- 未获准 --> 停止，不提交资料
```

## 资格从哪里来

`post_signup_onboarding` 是本轮注册局部标志，初值为假。共享认证循环通过 `AuthActions.observe` 把入口状态、成功验密后的完整状态以及成功邮箱验证后的完整状态交给注册业务观察。两次认证的观察结果不共享；查活和 2FA 重认证没有注册观察及建档操作。

1. `_extract_email_verification_mode()` 优先取 `page.payload.email_verification_mode`，否则取顶层同名字段，去除首尾空白并转为小写。
2. 只有 `post_signup` 或 `onboarding` 进入本地记录判断。它们是登录过程中观察到的续建证据，不是 [02 的入口摘要分类](02-authentication-entry.md) 接受的两种模式。
3. `_can_continue_post_signup_profile()` 当时按邮箱查询账号。若记录已有非空 `access_token`，此次观察不授予资格。如果没有记录或读到的令牌为空，则满足本地条件。**读取抛错时当前实现也按没有记录处理**；该判断不是“查询已成功且证明没有账号”。
4. 一次观察同时满足两项条件即将标志置真。后续响应不必重复携带相同模式；标志不写入账号、不跨轮保留。

## 看到资料页后怎么处理

| 实际状态 | 本轮资格 | 结果 |
| --- | --- | --- |
| 已有账号返回 `profile` | 有 | 当前循环调用获准的 [资料创建](03-new-account.md#资料创建)，随后继续本轮状态；不重新设密、握手或启动另一套推进循环 |
| 已有账号返回 `profile` | 无 | `error_stage=profile`、`error_code=existing_profile_unexpected`。停止，不提交资料，不进入回调 |
| 登录已完成回调并返回会话 | 任意 | 不补资料，直接进入 [07](07-two-factor-auth.md) |
| 认证验证失败或步骤冲突 | 任意 | 不把失败解释成需要补资料，按 [09](09-failure-and-retry.md) 处理 |

续建成功仍保留 `account_kind=existing`。从资料创建返回后，工作区处理使用 [06 通用回调路径](06-oauth-session.md)，不能把普通已有账号的个人工作区限制照搬过来。取得登录态并完成 [08 最终保存](08-persistence.md) 后，才有本次完整账号的交付结果。

## 对照场景

- **允许**：入口、成功验密或成功邮箱验证任一处出现续建模式，观察时没有非空的本地访问令牌；随后请求补资料，允许本轮建档。见 `test_continuation_evidence_at_each_observation_remains_registration_only`、`test_e2e_auth_password_semi_finished_account_continues_post_signup_to_create_account`。
- **拒绝**：普通登录中意外出现资料页，之前没有取得资格。即便有姓名和生日也不允许改写账号。见 `test_existing_profile_transition_is_rejected_without_modification`。

依据：[注册编排](../../core/openai/register/registration_flow.py) 的 `observe_login_state()` 和 `create_profile()`、[单次认证循环](../../core/openai/auth/auth_flow.py)、[注册管道测试](../../tests/test_registration_pipeline.py)。
