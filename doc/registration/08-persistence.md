# 08 持久化与任务收尾

[返回总览](README.md) · [前置：认证与 2FA 判定](07-two-factor-auth.md) · [失败和停止](09-failure-and-retry.md)

**有账号 ID 不等于注册完成。** 保存确认密码时就可能有本地 ID；正常收尾要求本次取得访问令牌、完成账号保存并拿到返回的 ID。是否满足配置要求的 2FA 决定完整成功还是部分成功。

```text
早期写入：候选密码 / 确认密码 / 待确认因子（按需）
完整保存：已取得会话和 2FA 判定结果
  +-- 写入账号，关联池行标记 used --> 批次归档 --> 按配置排队检查套餐
  +-- 保存函数返回 --> 记录后置 Flow 结果 --> 计算 success 与 partial
  +-- 调用方处理最终结果
```

## 邮箱与账号是不同状态

| 状态 | 真实依据 | 收尾边界 |
| --- | --- | --- |
| 未领取 | 自动任务尚未通过完整预检，或仅有手动地址文本 | 不结算、不释放，不提供原池注册重试 |
| 已占用 | 实际领取或人工预占；后台持久化可核实的 `email_acquisition`，池行为 `registering` 且归属本任务 | 跨轮保持；只在任务最终失败、停止或完整保存时处理一次；回调异常不能丢失已取得的占用 |
| 完整账号已保存 | `is_complete_account()` 成立，不仅是非空 `account_id` 或已保存密码 | 保护账号与池行，不重新注册；仅按独立资格补跑 Codex |

## 三种写入的边界

| 时点 | 写入与读取 | 不能据此推断 |
| --- | --- | --- |
| [设密前后](03-new-account.md) | 先保存候选，再保存确认的密码。仅设密的新记录可处于 `password_set`；同邮箱已有完整记录不会因早期写入而降级 | 暂存不代表已取得会话、已占用完邮箱或已交付账号 |
| [2FA 处理中](07-two-factor-auth.md) | 待确认的因子与正式凭据分开保存。确认后可提升；慢路径刷新令牌时外层更新本次待保存的值 | 登记成功本身不等于激活成功 |
| `account_persistence` | `save_account_data()` 整理会话用户、账号、过期信息、邮箱来源与本轮进度，调用 `insert_account()` 合并同邮箱记录。完整写入关联池行，标记 `used`；保存批次归档，按配置决定是否排队检查套餐 | 账号写入、衍生输出和后台任务提交不是一个原子操作。后续出错时应按实际完整记录判断，不能仅凭任务失败强制回池 |

数据库写入和任务快照的时点不同：传给账号保存函数的 `extra.registration` 已标记 `account_saved=True`，阶段为 `account_persistence`；保存函数返回后外层才更新进度。任务正常结束的 `registration.auth_step` 为 `complete`。字段含义见 [10](10-state-reference.md)。

## 后置 Flow 与独立补跑

账号保存返回后，阶段切到 `flow`。`trigger_flow()` 按配置决定是否触发，结果放在 `flow` 中。普通失败或异常只记录该项失败，流程继续判定注册结果；停止异常向外传播。CLI 对 Flow 另计统计，不能用 Flow 的成功数代替注册成功数。

此次注册将 `codex.status` 置为 `not_started`，不会在这里启动 Codex OAuth。已有完整账号的独立补跑与注册整轮重试是两种操作，不通过重新设密来补跑。

## 如何判定结果

| 实际条件 | `run_registration()` 对调用方的表现 | 后台处理 |
| --- | --- | --- |
| 有访问令牌与保存返回 ID，且配置关闭或 2FA 已满足 | `success=True`、`partial=False` | `success` |
| 有访问令牌与保存返回 ID，但要求的 2FA 未满足 | `success=False`、`partial=True`，附原因 | `partial_success`，保留账号，不做失败回池 |
| 正常返回但未满足保存条件，或最终一轮发生普通失败 | 两者均为假；异常路径另带阶段、类别等 | `failed`，只结算仍符合条件的邮箱 |
| 准备阶段抛出普通异常 | 可能尚无单轮返回字典 | 后台捕获、分类并写失败；CLI 包装为失败项 |
| `StopRequested` 或后台收尾时已接受停止 | 停止异常不转换为普通注册失败 | `_finish_registration_job()` 先判断停止，再判断成功或失败，提交 `stopped`；已写入的完整账号不撤销 |

例如，重认证刷新令牌后绑定失败，仍将本次新令牌交给账号保存；保存成功才可能得到 `partial_success`，原因来自配置要求的 2FA 未满足。账号保存失败则仍是 `failed`，不能因共享认证已交付结果而记部分成功。随后 Flow 失败不改变上述判定；关闭 2FA 且账号保存成功时，注册结果仍为 `success`。

**核对依据**：[注册编排](../../core/openai/register/registration_flow.py)、[保存入口](../../core/openai/account/account_export.py)、[账号存储](../../core/infra/db.py)、[后置 Flow](../../core/link/flow_trigger.py)、[任务服务](../../core/openai/register/registration_service.py)。[凭据测试](../../tests/test_registration_credential_persistence.py) 的 `test_complete_save_reuses_same_id_and_merges_password`、`test_pending_save_does_not_write_derived_outputs_or_mark_pool_used` 与 [管道测试](../../tests/test_registration_pipeline.py) 的 `test_partial_success_when_account_saved_but_2fa_not_completed` 覆盖暂存、合并和终态。
