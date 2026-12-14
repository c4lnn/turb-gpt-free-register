# 06 OAuth 回调与会话建立

[返回总览](README.md) · [新号](03-new-account.md) · [已有账号](04-existing-account.md) · [续建](05-account-onboarding.md)

回调负责让登录态落到当前会话，读取会话负责确认取得访问令牌。服务端建档成功、收到跳转地址或成功打开落地页都不能单独证明已认证。

```text
有效继续地址 --> 一次回调导航 --> 重定向 / 条件选区 --> 落地
                      |                                 |
                  导航错误退出                           v
                                            读取会话 --> 有访问令牌 --> 07
                                                ^  |
                                                +--+ 仅重试读取，有次数上限
```

## 谁启动回调

| 入口 | 如何交接 | 选区规则 |
| --- | --- | --- |
| 普通已有账号登录 | `run_auth_flow()` 的终步调用注册业务提供的 `finalize`；只有有效会话才返回 `AuthResult`，业务方设置 `authenticated=True` | 认证步骤和回调中均要求唯一有效的个人工作区 |
| 新号或获准续建 | 同一循环将 `workspace` 保留给通用回调导航；资料创建后若无继续地址，注册业务先尝试用会话中的工作区补出下一跳 | 通用工作区选择，以实际获准建档为界，不只看初始 `account_kind=existing` |

所有注册分支都经 `_finalize_registration_session()` 调用 `complete_auth_session()`。空的 `continue_url` 会失败，不能跳过回调读取本地旧登录态。认证完成后返回的 `GET /authorize/continue` 是合法导航，与 [02 入口分类](02-authentication-entry.md) 无关。

## 回调与选区

1. `follow_oauth_callback()` 逐跳发起 GET，不让客户端自动跟随。按当前地址解析相对 `Location`，注册回调各跳沿用 Auth 根来源。新号初始回调的重定向保留用户导航标记，普通登录和续建使用各自调用参数。
2. 遇到受支持的重定向且有 `Location` 才继续；没有该头时退出跳转循环。普通落地页不依赖正文提取令牌，工作区等需要元信息的页面保留处理。最终 HTTP 错误阻断会话读取，超过 30 次跳转报错。
3. 如果回调实际落在 HTTP 200 的工作区页面，需要在当前导航中完成选区。个人路径只接受带类型的个人候选；通用路径可结合会话、地址及页面提取。无可用工作区不能继续。

**个人候选规则**：登录中的显式工作区步骤读 `page.payload.workspaces`，回调落页则从会话取得候选。仅统计 `kind=personal` 且 ID 为非空字符串的记录，按 ID 去重后恰有一个才可用。没有合格项或多个不同 ID 都停止。

需要选择时，`POST /api/accounts/workspace/select` 使用选中的 `workspace_id`。先取响应头 `Location`，否则从 JSON 继续地址字段获取下一跳；个人路径还校验目标是否合法。无地址或响应失败时，不能回到已消耗的认证起点。

## 为什么会看到多次 session

回调结束后，注册入口通过 `GET /api/auth/session` 读取会话。`fetch_session()` 要求返回非空 `accessToken`，成功后交回会话信息和访问令牌。原有授权导航不会随着读取重试重新执行。

| 失败位置 | 当前处理 |
| --- | --- |
| 回调本身 | 通常标记 `callback`；停止、重定向超限和无效参数按异常传播。不会为回调失败读取旧会话 |
| 会话读取 | 注册入口最多读取 5 次，含首次。普通读取异常在相邻尝试间等待 1、2、4、8 秒；耗尽标记 `session`。停止或重定向超限直接传播 |
| 已取得会话 | 终止本轮的认证步骤循环，进入 [07 注册后 2FA](07-two-factor-auth.md)，仍须 [08 保存](08-persistence.md) |

这里的 5 次是注册调用方传入的读取上限，不是所有调用者的默认值，也不是 [09 整轮预算](09-failure-and-retry.md)。

2FA 独立重认证的回调与读取各一次；查活各最多三次，且仅原有临时网络失败允许阶段内重试。查活回调最终失败不读取旧会话，已成功的回调不因读取失败重放。各入口的完整流程不由全局重试包裹。

## 成功结果与会话所有权

共享认证只借用会话，不创建后台任务、不保存账号、不关闭连接。`AuthResult.session_info` 是令牌的唯一来源，`access_token` 从其中派生；失败或停止不交付可用结果。已有因子验证成功不等于建档、绑定或业务结算成功。

注册持有原会话直到同会话 2FA、账号保存和后置业务结束；独立重认证子会话在自身作用域释放。主动设置任务释放自己的会话。查活创建方在交付前失败时释放，成功交付后由持有方在同会话套餐消费结束后释放。业务结果不携带活动会话；每份连接只释放一次，清理异常不覆盖原失败或已确认的业务结果。

**核对依据**：[注册收尾](../../core/openai/register/registration_flow.py)、[回调和会话](../../core/openai/account/account_export.py)、[工作区选择](../../core/openai/auth/openai_auth.py)。[管道测试](../../tests/test_registration_pipeline.py)：`test_finalize_registration_session_does_not_replay_failed_callback`、`test_finalize_registration_session_retries_only_fetch_session_without_replaying_callback`、`test_new_and_approved_profile_continuation_keep_generic_workspace_callback`、`test_login_callback_workspace_requires_typed_personal_cookie_for_both_entries`。
